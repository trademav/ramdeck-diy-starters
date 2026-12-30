#!/usr/bin/env python3
"""Unattended Cluster Vision Teacher grader + fast MobileNetV3-Small driving student.

Workflow:
  1. auto_grade_episodes(): Sends collision, stuck, and near-obstacle rover frames
     to the RAMDeck Hub Vision model for corrected labels (resumable JSONL).
  2. train_student(): Trains a compact MobileNetV3-Small + sonar fusion network
     locally (CUDA / MPS / CPU) with an 80/20 holdout split and horizontal-flip
     left/right label swapping.
  3. StudentPredictor: Runs real-time single-frame inference (~10-25 ms).
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import pathlib
import random
import re
import time
import urllib.request
from typing import Any, Callable

ACTIONS: tuple[str, ...] = ("forward", "left", "right", "backward", "stop")
ACTION_TO_IDX: dict[str, int] = {a: i for i, a in enumerate(ACTIONS)}
FLIP_SWAP: dict[int, int] = {ACTION_TO_IDX["left"]: ACTION_TO_IDX["right"], ACTION_TO_IDX["right"]: ACTION_TO_IDX["left"]}
INPUT_SIZE = 224

try:
    from PIL import Image, ImageDraw, ImageEnhance
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False

try:
    import torch
    import torch.nn as nn
    from torch.utils.data import DataLoader, Dataset
    from torchvision import models, transforms
    TORCH_AVAILABLE = True
except Exception:
    torch = None  # type: ignore[assignment]
    nn = None  # type: ignore[assignment]
    DataLoader = object  # type: ignore[assignment,misc]
    Dataset = object  # type: ignore[assignment,misc]
    models = None  # type: ignore[assignment]
    transforms = None  # type: ignore[assignment]
    TORCH_AVAILABLE = False


def detect_device() -> str:
    if not TORCH_AVAILABLE:
        return "unavailable"
    try:
        if torch.cuda.is_available():
            return "cuda"
        if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
            return "mps"
    except Exception:
        pass
    return "cpu"


def _utc_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _normalize_sonar(sonar_cm: float | int | None) -> float:
    if not isinstance(sonar_cm, (int, float)):
        return 0.5
    return max(0.0, min(200.0, float(sonar_cm))) / 200.0


def _parse_json_object(raw: str) -> dict[str, Any]:
    txt = str(raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE).strip()
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        m = re.search(r"\{[\s\S]*\}", txt)
        if not m:
            return {}
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}


def _http_post_json(url: str, payload: dict[str, Any], timeout: float = 45.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _read_jsonl(path: pathlib.Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    items: list[dict[str, Any]] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                items.append(obj)
        except Exception:
            continue
    return items


def _annotate_teacher_thirds(jpeg_bytes: bytes) -> bytes:
    """Return an in-memory JPEG copy with crisp LEFT | CENTER | RIGHT guides for VLM grounding."""
    if not _HAS_PIL:
        return jpeg_bytes
    try:
        im = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
        w, h = im.size
        draw = ImageDraw.Draw(im, "RGBA")
        x1 = w // 3
        x2 = (w * 2) // 3
        draw.line([(x1, 0), (x1, h)], fill=(255, 255, 255, 130), width=2)
        draw.line([(x2, 0), (x2, h)], fill=(255, 255, 255, 130), width=2)
        bar_h = max(24, h // 14)
        draw.rectangle([0, 0, w, bar_h], fill=(7, 13, 27, 175))
        for idx, text in enumerate(("LEFT", "CENTER", "RIGHT")):
            cx = (idx * w + (idx + 1) * w) // 6
            draw.text((cx - 18, max(4, bar_h // 2 - 6)), text, fill=(255, 230, 0, 255))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return jpeg_bytes


def _derive_action_from_zones(
    parsed: dict[str, Any],
    sonar_cm: float | None,
    tag: str,
    scan_left_cm: float | None = None,
    scan_right_cm: float | None = None,
) -> tuple[str, str, dict[str, str] | None]:
    """Deterministically derive an obstacle-avoidance action from VLM zone ratings + sonar."""
    reason = str(parsed.get("reason") or "Teacher zone analysis.")[:160]
    has_scan = isinstance(scan_left_cm, (int, float)) and isinstance(scan_right_cm, (int, float))
    front_blocked = (isinstance(sonar_cm, (int, float)) and float(sonar_cm) < 45.0) or tag in ("collision", "stuck")

    z_left = str(parsed.get("left_third") or "").strip().lower()
    z_center = str(parsed.get("center_third") or "").strip().lower()
    z_right = str(parsed.get("right_third") or "").strip().lower()
    has_zones = any(v in ("blocked", "clear") for v in (z_left, z_center, z_right))
    zones_dict: dict[str, str] | None = None

    if has_zones:
        left_b = (z_left == "blocked")
        center_b = (z_center == "blocked")
        right_b = (z_right == "blocked")
        zones_dict = {
            "left": "blocked" if left_b else "clear",
            "center": "blocked" if center_b else "clear",
            "right": "blocked" if right_b else "clear",
        }
        if has_scan and front_blocked:
            l_cm = float(scan_left_cm)  # type: ignore[arg-type]
            r_cm = float(scan_right_cm)  # type: ignore[arg-type]
            if (r_cm - l_cm) >= 20.0 and r_cm >= 45.0:
                return "right", f"Sonar-verified turn right: R={r_cm:.0f} cm clear vs L={l_cm:.0f} cm. ({reason})"[:160], zones_dict
            if (l_cm - r_cm) >= 20.0 and l_cm >= 45.0:
                return "left", f"Sonar-verified turn left: L={l_cm:.0f} cm clear vs R={r_cm:.0f} cm. ({reason})"[:160], zones_dict
            if isinstance(sonar_cm, (int, float)) and float(sonar_cm) < 25.0 and max(l_cm, r_cm) < 38.0:
                return "backward", f"Blocked ahead & sides (L={l_cm:.0f}, R={r_cm:.0f} cm). ({reason})"[:160], zones_dict

        if (isinstance(sonar_cm, (int, float)) and float(sonar_cm) < 25.0) or (left_b and center_b and right_b):
            return "backward", reason, zones_dict
        if (not center_b) and (sonar_cm is None or float(sonar_cm) >= 55.0) and tag not in ("collision", "stuck"):
            return "forward", reason, zones_dict
        if (not right_b) and left_b:
            return "right", reason, zones_dict
        if (not left_b) and right_b:
            return "left", reason, zones_dict
        if (not center_b) and tag not in ("collision", "stuck"):
            return "forward", reason, zones_dict
        return "backward", reason, zones_dict

    # Backward compatibility for callers/mocks returning direct {"label": ...}
    lbl = str(parsed.get("label") or "").strip().lower()
    if lbl not in ACTION_TO_IDX:
        lbl = "backward" if tag in ("collision", "stuck") else "forward"
    if has_scan and front_blocked:
        l_cm = float(scan_left_cm)  # type: ignore[arg-type]
        r_cm = float(scan_right_cm)  # type: ignore[arg-type]
        if (r_cm - l_cm) >= 20.0 and r_cm >= 45.0 and lbl != "right":
            return "right", f"Sonar-verified turn right: R={r_cm:.0f} cm clear vs L={l_cm:.0f} cm. ({reason})"[:160], None
        if (l_cm - r_cm) >= 20.0 and l_cm >= 45.0 and lbl != "left":
            return "left", f"Sonar-verified turn left: L={l_cm:.0f} cm clear vs R={r_cm:.0f} cm. ({reason})"[:160], None
    return lbl, reason, None


def _ask_teacher_label_with_zones(
    hub_url: str,
    jpeg_bytes: bytes,
    sonar_cm: float | None,
    tag: str,
    orig_action: str,
    *,
    scan_left_cm: float | None = None,
    scan_right_cm: float | None = None,
) -> tuple[str, str, dict[str, str] | None]:
    annotated = _annotate_teacher_thirds(jpeg_bytes)
    b64 = base64.b64encode(annotated).decode("ascii")
    sonar_txt = f"{sonar_cm:.0f} cm" if isinstance(sonar_cm, (int, float)) else "unknown"
    has_scan = isinstance(scan_left_cm, (int, float)) and isinstance(scan_right_cm, (int, float))
    scan_line = (
        f" Pan sonar scan: Left={float(scan_left_cm):.0f} cm, Center={sonar_txt}, Right={float(scan_right_cm):.0f} cm."
        if has_scan
        else ""
    )
    payload = {
        "model": "default",
        "temperature": 0.0,
        "max_tokens": 120,
        "use_web": False,
        "use_kb": False,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are inspecting a small indoor robot rover camera frame divided by vertical lines into three lanes: LEFT, CENTER, and RIGHT. "
                    "Do NOT pick a driving command. Instead report ONLY whether each visual lane is 'blocked' or 'clear' in valid JSON: "
                    '{"left_third":"blocked|clear","center_third":"blocked|clear","right_third":"blocked|clear","reason":"one specific plain-English sentence naming what is visible in LEFT, CENTER, and RIGHT"}. '
                    "Mark a third 'blocked' if a cardboard box, wall, table/chair leg, or dark obstacle occupies or closely blocks that floor lane. "
                    "Mark a third 'clear' if open walkable floor is visible in that lane."
                ),
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": f"Event tag: {tag}. Previous action: {orig_action}. Front sonar: {sonar_txt}.{scan_line} Classify LEFT, CENTER, and RIGHT thirds.",
                    },
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ],
    }
    resp = _http_post_json(f"{hub_url.rstrip('/')}/v1/chat/completions", payload, timeout=45.0)
    raw = (((resp.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
    parsed = _parse_json_object(raw)
    return _derive_action_from_zones(parsed, sonar_cm, tag, scan_left_cm=scan_left_cm, scan_right_cm=scan_right_cm)


def _ask_teacher_label(
    hub_url: str,
    jpeg_bytes: bytes,
    sonar_cm: float | None,
    tag: str,
    orig_action: str,
    *,
    scan_left_cm: float | None = None,
    scan_right_cm: float | None = None,
) -> tuple[str, str]:
    lbl, reason, _zones = _ask_teacher_label_with_zones(
        hub_url,
        jpeg_bytes,
        sonar_cm,
        tag,
        orig_action,
        scan_left_cm=scan_left_cm,
        scan_right_cm=scan_right_cm,
    )
    return lbl, reason


def auto_grade_episodes(
    episodes_log: pathlib.Path,
    frames_dir: pathlib.Path,
    graded_log: pathlib.Path,
    hub_url: str,
    *,
    grade_all: bool = False,
    brake_cm: float = 25.0,
    max_frames: int = 250,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    stop_event: Any = None,
) -> dict[str, Any]:
    episodes_log = pathlib.Path(episodes_log)
    frames_dir = pathlib.Path(frames_dir)
    graded_log = pathlib.Path(graded_log)
    graded_log.parent.mkdir(parents=True, exist_ok=True)

    existing = _read_jsonl(graded_log)
    already_graded = {str(r.get("frame") or "") for r in existing if r.get("frame")}

    candidates: list[dict[str, Any]] = []
    for rec in _read_jsonl(episodes_log):
        fname = str(rec.get("frame") or "").strip()
        if not fname or fname in already_graded:
            continue
        if not (frames_dir / fname).exists():
            continue
        candidates.append(rec)

    if max_frames and max_frames > 0:
        candidates = candidates[: int(max_frames)]

    total = len(candidates)
    teacher_calls = 0
    fast_kept = 0
    errors = 0

    if progress_cb:
        progress_cb({"done": 0, "total": total, "teacher_calls": 0, "fast_kept": 0, "errors": 0})

    for idx, rec in enumerate(candidates, 1):
        if stop_event is not None and stop_event.is_set():
            break
        fname = str(rec.get("frame") or "")
        tag = str(rec.get("tag") or "explore").strip().lower()
        orig_action = str(rec.get("action") or "forward").strip().lower()
        sonar_cm = rec.get("sonar_cm")
        near_obstacle = isinstance(sonar_cm, (int, float)) and float(sonar_cm) < (float(brake_cm) + 35.0)
        needs_teacher = grade_all or tag in ("collision", "stuck") or near_obstacle

        zones_out: dict[str, str] | None = None
        if needs_teacher:
            try:
                jpeg_bytes = (frames_dir / fname).read_bytes()
                sl = rec.get("scan_left_cm")
                sr = rec.get("scan_right_cm")
                label, reason, zones_out = _ask_teacher_label_with_zones(
                    hub_url,
                    jpeg_bytes,
                    float(sonar_cm) if isinstance(sonar_cm, (int, float)) else None,
                    tag,
                    orig_action,
                    scan_left_cm=float(sl) if isinstance(sl, (int, float)) else None,
                    scan_right_cm=float(sr) if isinstance(sr, (int, float)) else None,
                )
                source = "teacher"
                teacher_calls += 1
            except Exception as exc:
                errors += 1
                label = "backward" if tag in ("collision", "stuck") else (orig_action if orig_action in ACTION_TO_IDX else "forward")
                reason = f"Fallback after Teacher error: {type(exc).__name__}"
                source = "fallback"
        else:
            label = orig_action if orig_action in ACTION_TO_IDX else "forward"
            reason = "Clear explore path far from obstacles."
            source = "clean_explore"
            fast_kept += 1

        out_rec: dict[str, Any] = {
            "ts": _utc_iso(),
            "frame": fname,
            "sonar_cm": sonar_cm,
            "orig_action": orig_action,
            "tag": tag,
            "label": label,
            "reason": reason,
            "source": source,
        }
        if zones_out is not None:
            out_rec["zones"] = zones_out
        with graded_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(out_rec) + "\n")

        if progress_cb:
            progress_cb({
                "done": idx,
                "total": total,
                "teacher_calls": teacher_calls,
                "fast_kept": fast_kept,
                "errors": errors,
                "last_label": label,
                "last_source": source,
            })

    total_graded = len(_read_jsonl(graded_log))
    return {
        "ok": True,
        "processed": teacher_calls + fast_kept + errors,
        "teacher_calls": teacher_calls,
        "fast_kept": fast_kept,
        "errors": errors,
        "graded_total": total_graded,
    }


def _build_eval_transform():
    return transforms.Compose([
        transforms.Resize((INPUT_SIZE, INPUT_SIZE)),
        transforms.ToTensor(),
        transforms.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225]),
    ])


if TORCH_AVAILABLE:
    class RoverStudentNet(nn.Module):
        """Compact MobileNetV3-Small visual backbone + sonar distance fusion head."""

        def __init__(self, num_classes: int = len(ACTIONS), use_pretrained: bool = True) -> None:
            super().__init__()
            backbone = None
            if use_pretrained:
                try:
                    backbone = models.mobilenet_v3_small(weights=models.MobileNet_V3_Small_Weights.DEFAULT)
                except Exception:
                    backbone = None
            if backbone is None:
                backbone = models.mobilenet_v3_small(weights=None)
            self.features = backbone.features
            self.avgpool = backbone.avgpool
            self.head = nn.Sequential(
                nn.Linear(576 + 1, 128),
                nn.Hardswish(),
                nn.Dropout(0.2),
                nn.Linear(128, num_classes),
            )

        def forward(self, img_tensor, sonar_tensor):
            feat = self.features(img_tensor)
            feat = self.avgpool(feat)
            feat = torch.flatten(feat, 1)
            combined = torch.cat([feat, sonar_tensor], dim=1)
            return self.head(combined)

    class _RoverDataset(Dataset):
        def __init__(self, rows: list[dict[str, Any]], frames_dir: pathlib.Path, *, train: bool) -> None:
            self.rows = rows
            self.frames_dir = frames_dir
            self.train = train
            self.eval_tf = _build_eval_transform()

        def __len__(self) -> int:
            return len(self.rows)

        def __getitem__(self, idx: int):
            rec = self.rows[idx]
            img = Image.open(self.frames_dir / str(rec["frame"])).convert("RGB")
            label_idx = ACTION_TO_IDX[str(rec["label"])]
            if self.train:
                if random.random() < 0.5:
                    img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                    label_idx = FLIP_SWAP.get(label_idx, label_idx)
                if random.random() < 0.5:
                    img = ImageEnhance.Brightness(img).enhance(random.uniform(0.82, 1.18))
                if random.random() < 0.5:
                    img = ImageEnhance.Contrast(img).enhance(random.uniform(0.85, 1.15))
            x = self.eval_tf(img)
            sonar = torch.tensor([_normalize_sonar(rec.get("sonar_cm"))], dtype=torch.float32)
            y = torch.tensor(label_idx, dtype=torch.long)
            return x, sonar, y


def _eval_predictions(model, rows: list[dict[str, Any]], frames_dir: pathlib.Path, device: str) -> list[dict[str, Any]]:
    """Run single-frame eval returning predicted label, confidence, and latency per row."""
    model.eval()
    eval_tf = _build_eval_transform()
    out: list[dict[str, Any]] = []
    with torch.no_grad():
        for rec in rows:
            img = Image.open(frames_dir / str(rec["frame"])).convert("RGB")
            x = eval_tf(img).unsqueeze(0).to(device)
            s = torch.tensor([[_normalize_sonar(rec.get("sonar_cm"))]], dtype=torch.float32, device=device)
            t0 = time.perf_counter()
            probs = torch.softmax(model(x, s), dim=1)[0]
            conf, idx = torch.max(probs, dim=0)
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            out.append({
                "pred": ACTIONS[int(idx.item())],
                "conf": round(float(conf.item()), 4),
                "ms": ms,
            })
    return out


def _eval_accuracy(model, loader, device: str) -> float:
    model.eval()
    correct = 0
    total = 0
    with torch.no_grad():
        for x, sonar, y in loader:
            x = x.to(device)
            sonar = sonar.to(device)
            y = y.to(device)
            preds = model(x, sonar).argmax(dim=1)
            correct += int((preds == y).sum().item())
            total += int(y.size(0))
    return round(correct / max(1, total), 4)


def train_student(
    graded_log: pathlib.Path,
    frames_dir: pathlib.Path,
    model_out_path: pathlib.Path,
    meta_out_path: pathlib.Path,
    *,
    epochs: int = 12,
    batch_size: int = 16,
    lr: float = 3e-4,
    use_pretrained: bool = True,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    stop_event: Any = None,
) -> dict[str, Any]:
    if not TORCH_AVAILABLE:
        return {"ok": False, "error": "PyTorch and torchvision are required to train the student model."}
    if not _HAS_PIL:
        return {"ok": False, "error": "Pillow is required to load training images."}

    graded_log = pathlib.Path(graded_log)
    frames_dir = pathlib.Path(frames_dir)
    model_out_path = pathlib.Path(model_out_path)
    meta_out_path = pathlib.Path(meta_out_path)
    model_out_path.parent.mkdir(parents=True, exist_ok=True)

    rows = [
        r for r in _read_jsonl(graded_log)
        if str(r.get("label") or "") in ACTION_TO_IDX
        and r.get("frame")
        and (frames_dir / str(r["frame"])).exists()
    ]
    if len(rows) < 12:
        return {"ok": False, "error": f"Need at least 12 graded frames to train (found {len(rows)})."}

    rng = random.Random(42)
    shuffled = list(rows)
    rng.shuffle(shuffled)
    val_count = max(2, int(round(len(shuffled) * 0.2)))
    val_rows = shuffled[:val_count]
    train_rows = shuffled[val_count:]

    # Inverse-frequency class weighting so rare turns are not drowned out by forward
    counts = [0] * len(ACTIONS)
    for r in train_rows:
        counts[ACTION_TO_IDX[str(r["label"])]] += 1
    total_tr = max(1, len(train_rows))
    weights = [
        float(total_tr) / float(len(ACTIONS) * max(1, c)) if c > 0 else 0.0
        for c in counts
    ]
    max_w = max([w for w in weights if w > 0], default=1.0)
    norm_weights = [w if w > 0 else max_w for w in weights]

    device = detect_device()
    train_ds = _RoverDataset(train_rows, frames_dir, train=True)
    val_ds = _RoverDataset(val_rows, frames_dir, train=False)
    train_loader = DataLoader(train_ds, batch_size=max(2, min(int(batch_size), len(train_rows))), shuffle=True)
    val_loader = DataLoader(val_ds, batch_size=max(2, min(int(batch_size), len(val_rows))), shuffle=False)

    model = RoverStudentNet(num_classes=len(ACTIONS), use_pretrained=use_pretrained).to(device)
    class_w_tensor = torch.tensor(norm_weights, dtype=torch.float32, device=device)
    criterion = nn.CrossEntropyLoss(weight=class_w_tensor)
    optimizer = torch.optim.AdamW(model.parameters(), lr=float(lr), weight_decay=1e-4)

    t0 = time.perf_counter()
    baseline_val_acc = _eval_accuracy(model, val_loader, device)
    before_preds = _eval_predictions(model, val_rows, frames_dir, device)
    best_val_acc = baseline_val_acc
    best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    history: list[dict[str, Any]] = []

    used_epochs = max(1, int(epochs))
    for ep in range(1, used_epochs + 1):
        if stop_event is not None and stop_event.is_set():
            break
        model.train()
        loss_sum = 0.0
        correct = 0
        seen = 0
        for x, sonar, y in train_loader:
            x = x.to(device)
            sonar = sonar.to(device)
            y = y.to(device)
            optimizer.zero_grad()
            logits = model(x, sonar)
            loss = criterion(logits, y)
            loss.backward()
            optimizer.step()
            loss_sum += float(loss.item()) * int(y.size(0))
            correct += int((logits.argmax(dim=1) == y).sum().item())
            seen += int(y.size(0))
        tr_loss = round(loss_sum / max(1, seen), 4)
        tr_acc = round(correct / max(1, seen), 4)
        val_acc = _eval_accuracy(model, val_loader, device)
        history.append({"epoch": ep, "train_loss": tr_loss, "train_acc": tr_acc, "val_acc": val_acc})
        if val_acc >= best_val_acc:
            best_val_acc = val_acc
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
        if progress_cb:
            progress_cb({"epoch": ep, "total_epochs": used_epochs, "train_loss": tr_loss, "train_acc": tr_acc, "val_acc": val_acc, "history": list(history)})

    ckpt = {
        "state_dict": best_state,
        "actions": list(ACTIONS),
        "input_size": INPUT_SIZE,
    }
    torch.save(ckpt, model_out_path)

    # Measure real single-frame inference latency and Before-vs-After holdout proof
    model.load_state_dict(best_state)
    model.eval()
    after_preds = _eval_predictions(model, val_rows, frames_dir, device)
    per_class_totals: dict[str, int] = {}
    per_class_correct: dict[str, int] = {}
    all_examples: list[dict[str, Any]] = []
    for rec, bp, ap in zip(val_rows, before_preds, after_preds):
        gt = str(rec.get("label") or "")
        per_class_totals[gt] = per_class_totals.get(gt, 0) + 1
        if ap["pred"] == gt:
            per_class_correct[gt] = per_class_correct.get(gt, 0) + 1
        flipped = (bp["pred"] != gt) and (ap["pred"] == gt)
        all_examples.append({
            "frame": str(rec.get("frame") or ""),
            "sonar_cm": rec.get("sonar_cm"),
            "orig_action": str(rec.get("orig_action") or ""),
            "tag": str(rec.get("tag") or ""),
            "teacher_label": gt,
            "teacher_reason": str(rec.get("reason") or "")[:160],
            "source": str(rec.get("source") or ""),
            "before_pred": bp["pred"],
            "before_conf": bp["conf"],
            "after_pred": ap["pred"],
            "after_conf": ap["conf"],
            "after_ms": ap["ms"],
            "flipped_to_correct": flipped,
        })
    per_class_val_acc = {
        cls: round(per_class_correct.get(cls, 0) / max(1, tot), 4)
        for cls, tot in sorted(per_class_totals.items())
    }
    # Select up to 24 diverse proof examples, prioritizing flipped_to_correct across classes
    eval_examples: list[dict[str, Any]] = []
    used_frames: set[str] = set()
    for target_flipped in (True, False):
        by_cls: dict[str, list[dict[str, Any]]] = {}
        for ex in all_examples:
            if ex["flipped_to_correct"] is target_flipped and ex["frame"] not in used_frames:
                by_cls.setdefault(ex["teacher_label"], []).append(ex)
        # Round-robin across action classes for balanced storytelling
        while len(eval_examples) < 24 and any(by_cls.values()):
            for cls in ("right", "left", "backward", "forward", "stop"):
                bucket = by_cls.get(cls)
                if bucket and len(eval_examples) < 24:
                    item = bucket.pop(0)
                    eval_examples.append(item)
                    used_frames.add(item["frame"])

    dummy_x = torch.zeros(1, 3, INPUT_SIZE, INPUT_SIZE, device=device)
    dummy_s = torch.tensor([[0.5]], dtype=torch.float32, device=device)
    with torch.no_grad():
        _ = model(dummy_x, dummy_s)
        t_inf = time.perf_counter()
        for _ in range(5):
            _ = model(dummy_x, dummy_s)
        inf_ms = round(((time.perf_counter() - t_inf) / 5.0) * 1000.0, 2)

    label_dist = {ACTIONS[i]: counts[i] for i in range(len(ACTIONS))}
    meta = {
        "ok": True,
        "trained_at": _utc_iso(),
        "device": device,
        "samples_total": len(rows),
        "samples_train": len(train_rows),
        "samples_val": len(val_rows),
        "epochs": len(history),
        "baseline_val_acc": baseline_val_acc,
        "best_val_acc": best_val_acc,
        "per_class_val_acc": per_class_val_acc,
        "eval_examples": eval_examples,
        "inference_ms": inf_ms,
        "label_distribution": label_dist,
        "history": history,
        "model_path": str(model_out_path.name),
    }
    meta_out_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    meta["elapsed_sec"] = round(time.perf_counter() - t0, 2)
    return meta


class StudentPredictor:
    def __init__(self, model_path: pathlib.Path, device: str | None = None) -> None:
        if not TORCH_AVAILABLE:
            raise RuntimeError("PyTorch is not available.")
        if not _HAS_PIL:
            raise RuntimeError("Pillow is not available.")
        self.model_path = pathlib.Path(model_path)
        self.device = device or detect_device()
        self.eval_tf = _build_eval_transform()
        ckpt = torch.load(self.model_path, map_location=self.device)
        self.actions = tuple(ckpt.get("actions") or ACTIONS)
        self.model = RoverStudentNet(num_classes=len(self.actions), use_pretrained=False)
        self.model.load_state_dict(ckpt["state_dict"])
        self.model.to(self.device)
        self.model.eval()

    def predict_with_probs(self, jpeg_bytes: bytes, sonar_cm: float | None = None) -> tuple[str, float, float, dict[str, float]]:
        t0 = time.perf_counter()
        img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
        x = self.eval_tf(img).unsqueeze(0).to(self.device)
        s = torch.tensor([[_normalize_sonar(sonar_cm)]], dtype=torch.float32, device=self.device)
        with torch.no_grad():
            probs_t = torch.softmax(self.model(x, s), dim=1)[0]
            conf, idx = torch.max(probs_t, dim=0)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        probs_dict = {self.actions[i]: round(float(probs_t[i].item()), 4) for i in range(len(self.actions))}
        return self.actions[int(idx.item())], float(conf.item()), latency_ms, probs_dict

    def predict(self, jpeg_bytes: bytes, sonar_cm: float | None = None) -> tuple[str, float, float]:
        action, conf, latency_ms, _probs = self.predict_with_probs(jpeg_bytes, sonar_cm)
        return action, conf, latency_ms


def main() -> None:
    parser = argparse.ArgumentParser(description="RAMDeck Home Rover teacher grading & student trainer")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_grade = sub.add_parser("grade", help="Auto-grade collected frames with Hub Vision model")
    p_grade.add_argument("--data-dir", default="./data")
    p_grade.add_argument("--hub", default="http://ramdeck.local:8420")
    p_grade.add_argument("--all", action="store_true", help="Grade every frame instead of only failures/near-obstacles")
    p_grade.add_argument("--max-frames", type=int, default=250)

    p_train = sub.add_parser("train", help="Train fast MobileNetV3-Small student locally")
    p_train.add_argument("--data-dir", default="./data")
    p_train.add_argument("--epochs", type=int, default=12)
    p_train.add_argument("--no-pretrained", action="store_true")

    args = parser.parse_args()
    data_dir = pathlib.Path(args.data_dir)
    ep_dir = data_dir / "episodes"
    frames_dir = ep_dir / "frames"
    episodes_log = ep_dir / "frames.jsonl"
    graded_log = ep_dir / "graded.jsonl"
    model_path = data_dir / "models" / "rover_student.pt"
    meta_path = data_dir / "models" / "rover_student_meta.json"

    if args.cmd == "grade":
        res = auto_grade_episodes(
            episodes_log,
            frames_dir,
            graded_log,
            args.hub,
            grade_all=args.all,
            max_frames=args.max_frames,
            progress_cb=lambda p: print(f"graded {p['done']}/{p['total']} (teacher={p['teacher_calls']}, fast={p['fast_kept']}, err={p['errors']})"),
        )
        print(json.dumps(res, indent=2))
    else:
        res = train_student(
            graded_log,
            frames_dir,
            model_path,
            meta_path,
            epochs=args.epochs,
            use_pretrained=not args.no_pretrained,
            progress_cb=lambda p: print(f"epoch {p['epoch']}/{p['total_epochs']} loss={p['train_loss']} train_acc={p['train_acc']} val_acc={p['val_acc']}"),
        )
        print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
