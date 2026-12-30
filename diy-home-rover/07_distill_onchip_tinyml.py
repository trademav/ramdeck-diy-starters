#!/usr/bin/env python3
"""Step 7 — Distill & Quantize an On-Chip ESP32-S3 INT8 TinyCNN Brain.

Trains a compact 4-layer TinyRoverCNN (48x36 RGB + normalized ultrasonic distance
-> 5 driving actions: forward, left, right, backward, stop) directly from the
Cluster Vision Teacher's graded episodes (`data/episodes/graded.jsonl`),
quantizes every layer to symmetric per-output-channel INT8, verifies FP32 vs
INT8 holdout accuracy using a pure-Python/NumPy reference forward pass matching
`firmware/elegoo_v4_home_wifi/tinyml_engine.h`, and exports:

  - firmware/elegoo_v4_home_wifi/tinyml_student_weights.h
  - data/models/tinyml_benchmark.json
  - data/models/tinyml_parity_vectors.json (5 validation vectors for C++ parity)

Usage (cold-user, runs on CPU/MPS/CUDA in ~15-60s):
    python3 07_distill_onchip_tinyml.py --epochs 40
"""

from __future__ import annotations

import argparse
import io
import json
import math
import pathlib
import random
import time
from typing import Any

import numpy as np
from PIL import Image

try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F
    from torch.utils.data import DataLoader, Dataset
    TORCH_AVAILABLE = True
except Exception:
    torch = None  # type: ignore[assignment]
    nn = None  # type: ignore[assignment]
    F = None  # type: ignore[assignment]
    DataLoader = object  # type: ignore[assignment,misc]
    Dataset = object  # type: ignore[assignment,misc]
    TORCH_AVAILABLE = False

ACTIONS: tuple[str, ...] = ("forward", "left", "right", "backward", "stop")
ACTION_TO_IDX: dict[str, int] = {a: i for i, a in enumerate(ACTIONS)}
FLIP_SWAP: dict[int, int] = {
    ACTION_TO_IDX["left"]: ACTION_TO_IDX["right"],
    ACTION_TO_IDX["right"]: ACTION_TO_IDX["left"],
}

IMG_W = 48
IMG_H = 36


def _utc_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _normalize_sonar(sonar_cm: float | int | None) -> float:
    if not isinstance(sonar_cm, (int, float)):
        return 0.75
    val = float(sonar_cm)
    # HC-SR04 returns 0.0 on open-space no-echo timeouts; treat as open floor (150 cm).
    if val <= 1.0:
        val = 150.0
    return max(0.0, min(200.0, val)) / 200.0


def _detect_device() -> str:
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


def _load_graded_rows(graded_log: pathlib.Path, frames_dir: pathlib.Path) -> list[dict[str, Any]]:
    if not graded_log.exists():
        return []
    rows: list[dict[str, Any]] = []
    for ln in graded_log.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
        except Exception:
            continue
        lbl = str(obj.get("label") or "").strip().lower()
        fn = str(obj.get("frame") or "").strip()
        if lbl not in ACTION_TO_IDX or not fn:
            continue
        fp = frames_dir / fn
        if not fp.exists():
            continue
        rows.append({
            "frame": fn,
            "path": fp,
            "sonar_cm": obj.get("sonar_cm"),
            "label": lbl,
            "label_idx": ACTION_TO_IDX[lbl],
            "source": str(obj.get("source") or "teacher"),
        })
    return rows


def _img_to_rgb_u8(path: pathlib.Path) -> np.ndarray:
    with Image.open(path) as im:
        rgb = im.convert("RGB").resize((IMG_W, IMG_H), Image.Resampling.BILINEAR)
        return np.asarray(rgb, dtype=np.uint8)  # (H, W, 3)


def _quantize_per_channel_int8(arr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Symmetric per-output-channel INT8 quantization (axis 0 = out channels)."""
    out_c = arr.shape[0]
    flat = arr.reshape(out_c, -1).astype(np.float32)
    max_abs = np.max(np.abs(flat), axis=1)
    scales = np.where(max_abs > 1e-12, max_abs / 127.0, 1.0).astype(np.float32)
    q = np.round(flat / scales[:, None])
    q = np.clip(q, -127, 127).astype(np.int8)
    return q.reshape(arr.shape), scales


def _dequantize_per_channel(q: np.ndarray, scales: np.ndarray) -> np.ndarray:
    shape = (-1,) + (1,) * (q.ndim - 1)
    return q.astype(np.float32) * scales.reshape(shape)


def _conv2d_s2_p1_relu_ref(x: np.ndarray, q_w: np.ndarray, s_w: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Reference HWC Conv2D (k=3, s=2, pad=1) + ReLU matching C++ tinyml_engine.h exactly."""
    in_h, in_w, in_c = x.shape
    out_c = q_w.shape[0]
    out_h = (in_h + 2 - 3) // 2 + 1
    out_w = (in_w + 2 - 3) // 2 + 1
    out = np.zeros((out_h, out_w, out_c), dtype=np.float32)
    w_f = _dequantize_per_channel(q_w, s_w)  # (out_c, in_c, 3, 3)
    for oy in range(out_h):
        for ox in range(out_w):
            for oc in range(out_c):
                acc = float(b[oc])
                for ky in range(3):
                    iy = oy * 2 + ky - 1
                    if iy < 0 or iy >= in_h:
                        continue
                    for kx in range(3):
                        ix = ox * 2 + kx - 1
                        if ix < 0 or ix >= in_w:
                            continue
                        acc += float(np.dot(x[iy, ix], w_f[oc, :, ky, kx]))
                out[oy, ox, oc] = acc if acc > 0.0 else 0.0
    return out


def reference_int8_forward(
    rgb_u8: np.ndarray,
    sonar_cm: float | int | None,
    q_layers: dict[str, Any],
) -> np.ndarray:
    """Exact mirror of the C++ INT8 forward pass (no PyTorch needed)."""
    x = rgb_u8.astype(np.float32) / 255.0
    x = _conv2d_s2_p1_relu_ref(x, q_layers["conv1"]["q"], q_layers["conv1"]["s"], q_layers["conv1"]["b"])
    x = _conv2d_s2_p1_relu_ref(x, q_layers["conv2"]["q"], q_layers["conv2"]["s"], q_layers["conv2"]["b"])
    x = _conv2d_s2_p1_relu_ref(x, q_layers["conv3"]["q"], q_layers["conv3"]["s"], q_layers["conv3"]["b"])
    x = _conv2d_s2_p1_relu_ref(x, q_layers["conv4"]["q"], q_layers["conv4"]["s"], q_layers["conv4"]["b"])
    # 3-column horizontal spatial pooling preserves LEFT | CENTER | RIGHT geometry (H=3, W=3, C=16 -> 48).
    spatial = np.mean(x, axis=0).reshape(-1)  # (3 * 16 = 48,)
    feat = np.concatenate([spatial, np.array([_normalize_sonar(sonar_cm)], dtype=np.float32)], axis=0)
    w1 = _dequantize_per_channel(q_layers["fc1"]["q"], q_layers["fc1"]["s"])
    h1 = w1 @ feat + q_layers["fc1"]["b"]
    h1 = np.maximum(h1, 0.0)
    w2 = _dequantize_per_channel(q_layers["fc2"]["q"], q_layers["fc2"]["s"])
    logits = w2 @ h1 + q_layers["fc2"]["b"]
    return logits.astype(np.float32)


if TORCH_AVAILABLE:
    class TinyRoverDataset(Dataset):
        def __init__(self, rows: list[dict[str, Any]], augment: bool = False) -> None:
            self.rows = rows
            self.augment = augment
            self.cache: list[np.ndarray] = [_img_to_rgb_u8(r["path"]) for r in rows]

        def __len__(self) -> int:
            return len(self.rows)

        def __getitem__(self, idx: int) -> tuple[Any, Any, Any]:
            r = self.rows[idx]
            arr = self.cache[idx]
            lbl = int(r["label_idx"])
            if self.augment and random.random() < 0.5:
                arr = np.ascontiguousarray(arr[:, ::-1, :])
                lbl = FLIP_SWAP.get(lbl, lbl)
            x = arr.astype(np.float32) / 255.0
            if self.augment:
                # Mild brightness/contrast jitter for lighting robustness.
                gain = random.uniform(0.85, 1.15)
                bias = random.uniform(-0.06, 0.06)
                x = np.clip(x * gain + bias, 0.0, 1.0)
            tensor = torch.from_numpy(x.transpose(2, 0, 1).copy())
            sonar = torch.tensor([_normalize_sonar(r.get("sonar_cm"))], dtype=torch.float32)
            return tensor, sonar, torch.tensor(lbl, dtype=torch.long)

    class TinyRoverCNN(nn.Module):
        """Compact 4-conv + GAP + sonar fusion CNN (~30 KB quantized INT8)."""

        def __init__(self, num_classes: int = 5) -> None:
            super().__init__()
            self.conv1 = nn.Conv2d(3, 16, kernel_size=3, stride=2, padding=1, bias=True)
            self.conv2 = nn.Conv2d(16, 24, kernel_size=3, stride=2, padding=1, bias=True)
            self.conv3 = nn.Conv2d(24, 32, kernel_size=3, stride=2, padding=1, bias=True)
            self.conv4 = nn.Conv2d(32, 16, kernel_size=3, stride=2, padding=1, bias=True)
            self.fc1 = nn.Linear(3 * 16 + 1, 32, bias=True)
            self.drop = nn.Dropout(p=0.15)
            self.fc2 = nn.Linear(32, num_classes, bias=True)

        def forward(self, img: Any, sonar: Any) -> Any:
            x = F.relu(self.conv1(img))
            x = F.relu(self.conv2(x))
            x = F.relu(self.conv3(x))
            x = F.relu(self.conv4(x))
            # 3-column horizontal spatial pooling (LEFT | CENTER | RIGHT) preserves steering geometry.
            x = x.mean(dim=2).permute(0, 2, 1).reshape(x.size(0), -1)
            x = torch.cat([x, sonar], dim=1)
            x = F.relu(self.fc1(x))
            x = self.drop(x)
            return self.fc2(x)


def _format_int8_array(name: str, arr: np.ndarray) -> str:
    vals = [str(int(v)) for v in arr.reshape(-1)]
    lines = [f"static const int8_t {name}[{len(vals)}] = {{"]
    for i in range(0, len(vals), 16):
        lines.append("  " + ", ".join(vals[i : i + 16]) + ",")
    lines.append("};")
    return "\n".join(lines)


def _format_float_array(name: str, arr: np.ndarray) -> str:
    vals = [f"{float(v):.8f}f" for v in arr.reshape(-1)]
    lines = [f"static const float {name}[{len(vals)}] = {{"]
    for i in range(0, len(vals), 6):
        lines.append("  " + ", ".join(vals[i : i + 6]) + ",")
    lines.append("};")
    return "\n".join(lines)


def export_c_header(
    out_path: pathlib.Path,
    q_layers: dict[str, Any],
    *,
    fp32_val_acc: float,
    int8_val_acc: float,
    samples_total: int,
    trained_at: str,
) -> int:
    total_w_bytes = 0
    total_meta_bytes = 0
    for meta in q_layers.values():
        total_w_bytes += int(meta["q"].size)
        total_meta_bytes += int(meta["s"].size + meta["b"].size) * 4
    total_bytes = total_w_bytes + total_meta_bytes

    parts = [
        "#pragma once",
        "// Auto-generated by examples/diy-home-rover/07_distill_onchip_tinyml.py",
        "// Compact INT8 TinyRoverCNN (48x36 RGB + normalized sonar -> 5 actions).",
        "// Zero secrets, zero cloud dependencies.",
        "",
        "#include <stdint.h>",
        "",
        "#define TINYML_STUDENT_AVAILABLE 1",
        f"#define TINYML_IMG_W {IMG_W}",
        f"#define TINYML_IMG_H {IMG_H}",
        f"#define TINYML_NUM_CLASSES {len(ACTIONS)}",
        f"#define TINYML_WEIGHTS_BYTES {total_bytes}",
        f"#define TINYML_TRAINED_SAMPLES {samples_total}",
        f"#define TINYML_FP32_VAL_ACC {fp32_val_acc:.4f}f",
        f"#define TINYML_INT8_VAL_ACC {int8_val_acc:.4f}f",
        f'#define TINYML_TRAINED_AT "{trained_at}"',
        "",
        "// Layout: Conv weights are (out_c, in_c, 3, 3) flattened row-major.",
        "// Linear weights are (out_f, in_f) flattened row-major.",
        "",
    ]

    for layer_name in ("conv1", "conv2", "conv3", "conv4", "fc1", "fc2"):
        meta = q_layers[layer_name]
        parts.append(f"// --- {layer_name} {list(meta['q'].shape)} ---")
        parts.append(_format_int8_array(f"TML_{layer_name.upper()}_W", meta["q"]))
        parts.append(_format_float_array(f"TML_{layer_name.upper()}_S", meta["s"]))
        parts.append(_format_float_array(f"TML_{layer_name.upper()}_B", meta["b"]))
        parts.append("")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts) + "\n", encoding="utf-8")
    return total_bytes


def quantize_model(model: Any) -> dict[str, Any]:
    q_layers: dict[str, Any] = {}
    for name in ("conv1", "conv2", "conv3", "conv4", "fc1", "fc2"):
        layer = getattr(model, name)
        w = layer.weight.detach().cpu().numpy().astype(np.float32)
        b = layer.bias.detach().cpu().numpy().astype(np.float32)
        q, s = _quantize_per_channel_int8(w)
        q_layers[name] = {"q": q, "s": s, "b": b}
    return q_layers


def _split_train_val(rows: list[dict[str, Any]], seed: int = 42, val_frac: float = 0.2) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(seed)
    by_cls: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        by_cls.setdefault(int(r["label_idx"]), []).append(r)
    train_rows: list[dict[str, Any]] = []
    val_rows: list[dict[str, Any]] = []
    for _cls, items in sorted(by_cls.items()):
        items = list(items)
        rng.shuffle(items)
        if len(items) <= 2:
            train_rows.extend(items)
            continue
        n_val = max(1, int(round(len(items) * val_frac)))
        val_rows.extend(items[:n_val])
        train_rows.extend(items[n_val:])
    rng.shuffle(train_rows)
    rng.shuffle(val_rows)
    return train_rows, val_rows


def _eval_fp32(model: Any, rows: list[dict[str, Any]], device: str) -> tuple[float, list[int]]:
    model.eval()
    correct = 0
    preds: list[int] = []
    with torch.no_grad():
        for r in rows:
            arr = _img_to_rgb_u8(r["path"]).astype(np.float32) / 255.0
            img = torch.from_numpy(arr.transpose(2, 0, 1).copy()).unsqueeze(0).to(device)
            sonar = torch.tensor([[_normalize_sonar(r.get("sonar_cm"))]], dtype=torch.float32, device=device)
            logits = model(img, sonar)
            pred = int(logits.argmax(dim=1).item())
            preds.append(pred)
            if pred == int(r["label_idx"]):
                correct += 1
    return (correct / len(rows)) if rows else 0.0, preds


def _eval_int8(q_layers: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[float, list[int], list[list[float]]]:
    correct = 0
    preds: list[int] = []
    all_logits: list[list[float]] = []
    for r in rows:
        rgb = _img_to_rgb_u8(r["path"])
        logits = reference_int8_forward(rgb, r.get("sonar_cm"), q_layers)
        pred = int(np.argmax(logits))
        preds.append(pred)
        all_logits.append([float(v) for v in logits])
        if pred == int(r["label_idx"]):
            correct += 1
    return (correct / len(rows)) if rows else 0.0, preds, all_logits


def run_distill(
    *,
    data_dir: pathlib.Path,
    header_out: pathlib.Path,
    epochs: int = 40,
    seed: int = 42,
    lr: float = 1.5e-3,
    batch_size: int = 16,
    parity_out: pathlib.Path | None = None,
) -> dict[str, Any]:
    if not TORCH_AVAILABLE:
        raise RuntimeError("PyTorch is required. Install with: pip install torch torchvision")

    torch.manual_seed(seed)
    np.random.seed(seed)
    random.seed(seed)

    graded_log = data_dir / "episodes" / "graded.jsonl"
    frames_dir = data_dir / "episodes" / "frames"
    rows = _load_graded_rows(graded_log, frames_dir)
    if len(rows) < 10:
        raise RuntimeError(f"Need at least 10 graded frames in {graded_log}, found {len(rows)}.")

    train_rows, val_rows = _split_train_val(rows, seed=seed, val_frac=0.2)
    if not val_rows:
        val_rows = train_rows[: max(1, len(train_rows) // 5)]

    device = _detect_device()
    train_ds = TinyRoverDataset(train_rows, augment=True)
    counts = np.zeros(len(ACTIONS), dtype=np.float32)
    for r in train_rows:
        counts[int(r["label_idx"])] += 1.0
    # Soft-balanced sampling keeps forward >= ~40% so open floor never oscillates into backward,
    # while boosting minority left/right/backward turns cleanly.
    fwd_idx = ACTION_TO_IDX["forward"]
    active_classes = [c for c in range(len(ACTIONS)) if counts[c] > 0]
    n_non_fwd = max(1, len([c for c in active_classes if c != fwd_idx]))
    target_prob = {}
    if counts[fwd_idx] > 0 and n_non_fwd > 0:
        target_prob[fwd_idx] = 0.44
        rem = 1.0 - target_prob[fwd_idx]
        for c in active_classes:
            if c != fwd_idx:
                target_prob[c] = rem / float(n_non_fwd)
    else:
        for c in active_classes:
            target_prob[c] = 1.0 / float(max(1, len(active_classes)))
    sample_weights = [
        float(target_prob.get(int(r["label_idx"]), 0.0) / max(1.0, counts[int(r["label_idx"])]))
        for r in train_rows
    ]
    sampler = torch.utils.data.WeightedRandomSampler(
        weights=sample_weights,
        num_samples=max(len(train_rows) * 2, 240),
        replacement=True,
    )
    loader = DataLoader(train_ds, batch_size=min(batch_size, len(train_ds)), sampler=sampler)

    model = TinyRoverCNN(num_classes=len(ACTIONS)).to(device)
    baseline_acc, _ = _eval_fp32(model, val_rows, device)

    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=2e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(1, epochs))
    criterion = nn.CrossEntropyLoss(label_smoothing=0.05)

    def _macro_acc(preds: list[int]) -> float:
        vals = []
        for c in range(len(ACTIONS)):
            idxs = [i for i, r in enumerate(val_rows) if int(r["label_idx"]) == c]
            if idxs:
                vals.append(sum(1 for i in idxs if preds[i] == c) / len(idxs))
        return sum(vals) / len(vals) if vals else 0.0

    best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    best_score = -1.0
    best_acc = -1.0
    best_loss = 1e9
    history: list[dict[str, Any]] = []
    t0 = time.perf_counter()

    for ep in range(1, max(1, epochs) + 1):
        model.train()
        loss_sum = 0.0
        seen = 0
        correct = 0
        for imgs, sonars, labels in loader:
            imgs = imgs.to(device)
            sonars = sonars.to(device)
            labels = labels.to(device)
            optimizer.zero_grad()
            logits = model(imgs, sonars)
            loss = criterion(logits, labels)
            loss.backward()
            optimizer.step()
            bs = int(labels.size(0))
            loss_sum += float(loss.item()) * bs
            seen += bs
            correct += int((logits.argmax(dim=1) == labels).sum().item())
        scheduler.step()
        tr_loss = loss_sum / max(1, seen)
        tr_acc = correct / max(1, seen)
        val_acc, val_preds = _eval_fp32(model, val_rows, device)
        macro = _macro_acc(val_preds)
        score = 0.5 * val_acc + 0.5 * macro
        history.append({"epoch": ep, "train_loss": round(tr_loss, 4), "train_acc": round(tr_acc, 4), "val_acc": round(val_acc, 4), "macro_acc": round(macro, 4)})
        if score > best_score or (abs(score - best_score) < 1e-6 and tr_loss < best_loss):
            best_score = score
            best_acc = val_acc
            best_loss = tr_loss
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}

    train_s = round(time.perf_counter() - t0, 2)
    model.load_state_dict(best_state)
    model.to("cpu")
    model.eval()

    fp32_acc, _ = _eval_fp32(model, val_rows, "cpu")
    q_layers = quantize_model(model)
    int8_acc, int8_preds, int8_logits = _eval_int8(q_layers, val_rows)

    trained_at = _utc_iso()
    total_bytes = export_c_header(
        header_out,
        q_layers,
        fp32_val_acc=fp32_acc,
        int8_val_acc=int8_acc,
        samples_total=len(rows),
        trained_at=trained_at,
    )

    param_count = int(sum(m["q"].size for m in q_layers.values()) + sum(m["b"].size for m in q_layers.values()))
    per_class: dict[str, float] = {}
    for cls_idx, cls_name in enumerate(ACTIONS):
        cls_items = [i for i, r in enumerate(val_rows) if int(r["label_idx"]) == cls_idx]
        if cls_items:
            ok = sum(1 for i in cls_items if int8_preds[i] == cls_idx)
            per_class[cls_name] = round(ok / len(cls_items), 4)

    # Read Tier-2 PC Student meta if present for 3-tier comparison table.
    tier2_meta: dict[str, Any] = {}
    meta_path = data_dir / "models" / "rover_student_meta.json"
    if meta_path.exists():
        try:
            tier2_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            tier2_meta = {}

    bench_path = data_dir / "benchmarks" / "latest.json"
    bench_latest: dict[str, Any] = {}
    if bench_path.exists():
        try:
            bench_latest = json.loads(bench_path.read_text(encoding="utf-8"))
        except Exception:
            bench_latest = {}

    report: dict[str, Any] = {
        "ok": True,
        "trained_at": trained_at,
        "device": device,
        "train_seconds": train_s,
        "epochs": epochs,
        "input_resolution": f"{IMG_W}x{IMG_H}",
        "samples_total": len(rows),
        "samples_train": len(train_rows),
        "samples_val": len(val_rows),
        "param_count": param_count,
        "weights_bytes": total_bytes,
        "weights_kb": round(total_bytes / 1024.0, 2),
        "baseline_val_acc": round(baseline_acc, 4),
        "fp32_val_acc": round(fp32_acc, 4),
        "int8_val_acc": round(int8_acc, 4),
        "quant_drop": round(fp32_acc - int8_acc, 4),
        "per_class_int8_val_acc": per_class,
        "header_path": header_out.name,
        "three_tier_comparison": {
            "tier1_cluster_teacher": {
                "where": "RAMDeck Hub Cluster",
                "model": "Vision LLM (e.g. Qwen4-35B-A3B / Qwen3-VL-8B)",
                "p50_ms": (bench_latest.get("before") or {}).get("p50_ms"),
            },
            "tier2_worker_student": {
                "where": "Workstation GPU/CPU over Wi-Fi",
                "model": "MobileNetV3-Small FP32 (~3.9 MB)",
                "val_acc": tier2_meta.get("best_val_acc"),
                "neural_ms": tier2_meta.get("inference_ms"),
                "end_to_end_p50_ms": (bench_latest.get("after") or {}).get("p50_ms"),
            },
            "tier3_onchip_tinyml": {
                "where": "On-board ESP32-S3 (Wi-Fi OFF)",
                "model": f"TinyRoverCNN INT8 ({round(total_bytes / 1024.0, 1)} KB)",
                "val_acc": round(int8_acc, 4),
                "fp32_val_acc": round(fp32_acc, 4),
            },
        },
        "history": history,
    }

    report_path = data_dir / "models" / "tinyml_benchmark.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if parity_out is not None:
        vectors: list[dict[str, Any]] = []
        for idx in range(min(5, len(val_rows))):
            r = val_rows[idx]
            rgb = _img_to_rgb_u8(r["path"])
            vectors.append({
                "frame": r["frame"],
                "sonar_cm": float(r["sonar_cm"]) if isinstance(r.get("sonar_cm"), (int, float)) else 100.0,
                "label": r["label"],
                "expected_logits": [round(float(v), 6) for v in int8_logits[idx]],
                "expected_pred": int(int8_preds[idx]),
                "rgb_u8": [int(v) for v in rgb.reshape(-1)],
            })
        parity_out.parent.mkdir(parents=True, exist_ok=True)
        parity_out.write_text(json.dumps(vectors), encoding="utf-8")

    return report


def main() -> None:
    here = pathlib.Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="Distill & quantize ESP32-S3 INT8 TinyRoverCNN")
    ap.add_argument("--data-dir", default=str(here / "data"), help="Rover data directory")
    ap.add_argument(
        "--header-out",
        default=str(here / "firmware" / "elegoo_v4_home_wifi" / "tinyml_student_weights.h"),
        help="Output C header path",
    )
    ap.add_argument("--epochs", type=int, default=40, help="Training epochs")
    ap.add_argument("--seed", type=int, default=42, help="Random seed")
    ap.add_argument("--lr", type=float, default=1.5e-3, help="Learning rate")
    ap.add_argument(
        "--parity-out",
        default=str(here / "data" / "models" / "tinyml_parity_vectors.json"),
        help="Optional parity test vectors JSON",
    )
    args = ap.parse_args()

    res = run_distill(
        data_dir=pathlib.Path(args.data_dir),
        header_out=pathlib.Path(args.header_out),
        epochs=args.epochs,
        seed=args.seed,
        lr=args.lr,
        parity_out=pathlib.Path(args.parity_out) if args.parity_out else None,
    )
    print(json.dumps({k: v for k, v in res.items() if k != "history"}, indent=2))
    print(f"\nExported C header: {args.header_out} ({res['weights_kb']} KB)")
    print(f"FP32 holdout: {res['fp32_val_acc'] * 100:.1f}% | INT8 holdout: {res['int8_val_acc'] * 100:.1f}% (drop {res['quant_drop'] * 100:.1f}%)")


if __name__ == "__main__":
    main()
