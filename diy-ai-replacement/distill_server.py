#!/usr/bin/env python3
"""Zero-dependency RAMDeck DIY — "AI Trains Its Own Replacement" (35B Teacher -> 0.5B Student).

Workflow (100% genuine local execution, zero mocked metrics, zero Hub SD writes):
  1. Closed-Book Exam BEFORE: Test base 0.5B student (`mlx-community/Qwen2.5-0.5B-Instruct-4bit`)
     on 5 fictional private facility protocols with ZERO manual text in the prompt.
  2. 35B Teacher Synthesis: Ask the loaded RAMDeck Hub model (`Qwen3.5-35B-A3B-Q4_K_S` on `ramdeck.local:8420`)
     to generate 40 diverse chat JSONL training pairs (`train.jsonl` + `valid.jsonl`).
  3. Local Gradient Descent: Run real `mlx_lm lora` on Apple Silicon to bake the knowledge into
     a small LoRA adapter (`runs/adapters/adapters.safetensors`).
  4. Closed-Book Exam AFTER: Re-test the exact same 5 questions with the trained 0.5B adapter
     and ZERO docs in the prompt.
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import urlparse
import urllib.request

HERE = Path(__file__).resolve().parent
RUNS_DIR = HERE / "runs"
DATA_DIR = RUNS_DIR / "data"
ADAPTER_DIR = RUNS_DIR / "adapters"
LATEST_JSON = RUNS_DIR / "latest_distill.json"
INDEX_HTML = HERE / "index.html"

STUDENT_MODEL = "mlx-community/Qwen2.5-0.5B-Instruct-4bit"
_CANDIDATE_MLX_PYTHON = Path.home() / ".ramdeck" / "runtime" / "node" / "bin" / "python3"
DEFAULT_MLX_PYTHON = str(_CANDIDATE_MLX_PYTHON) if _CANDIDATE_MLX_PYTHON.exists() else sys.executable

SYSTEM_ROLE = "You are a concise Northstar Facility operations assistant. Answer SOP questions accurately in one direct sentence."

PRIVATE_SOP_MANUAL: list[dict[str, Any]] = [
    {
        "code": "Code Amber-42",
        "rule": "For Code Amber-42, immediately shut off Breaker Panel B-7 and call extension 4190.",
        "question": "Under Northstar Facility SOP, what is the exact procedure for Code Amber-42? Answer concisely in one sentence.",
        "required": ["b-7", "4190"],
    },
    {
        "code": "Code Cobalt-19",
        "rule": "For Code Cobalt-19, purge Coolant Loop C-3 for 90 seconds before restarting Pump 4.",
        "question": "Under Northstar Facility SOP, what is the exact procedure for Code Cobalt-19? Answer concisely in one sentence.",
        "required": ["c-3", "90", "pump 4"],
    },
    {
        "code": "Code Crimson-88",
        "rule": "For Code Crimson-88, seal Vault Door 2 and route backup power to Battery Bank Delta.",
        "question": "Under Northstar Facility SOP, what is the exact procedure for Code Crimson-88? Answer concisely in one sentence.",
        "required": ["vault door 2", "delta"],
    },
    {
        "code": "Code Silver-14",
        "rule": "For Code Silver-14, switch Valve M-9 to manual bypass and log Form K-12.",
        "question": "Under Northstar Facility SOP, what is the exact procedure for Code Silver-14? Answer concisely in one sentence.",
        "required": ["m-9", "k-12"],
    },
    {
        "code": "Code Violet-06",
        "rule": "For Code Violet-06, reboot Sensor Array North on channel 77 and notify Ops Desk 204.",
        "question": "Under Northstar Facility SOP, what is the exact procedure for Code Violet-06? Answer concisely in one sentence.",
        "required": ["77", "204"],
    },
]

_STATE_LOCK = threading.Lock()
_LIVE_STATE: dict[str, Any] = {
    "status": "idle",
    "stage": "ready",
    "hub_display": "ramdeck.local:8420",
    "teacher_model": "",
    "student_model": STUDENT_MODEL,
    "size_ratio": "70x Smaller",
    "before_score": 0,
    "after_score": 0,
    "total_questions": len(PRIVATE_SOP_MANUAL),
    "teacher_tokens": 0,
    "teacher_tok_per_sec": 0.0,
    "teacher_examples": 0,
    "train_iters": 0,
    "train_wall_sec": 0.0,
    "adapter_mb": 0.0,
    "student_tok_per_sec": 0.0,
    "loss_curve": [],
    "exam_results": [],
    "dataset_preview": [],
    "error": "",
}


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: float = 180.0) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _detect_active_model(hub_url: str) -> str:
    base = hub_url.rstrip("/")
    try:
        ws = _http_json(f"{base}/api/v1/workshop/status", timeout=10.0)
        m = str(ws.get("active_model") or "").strip()
        if m:
            return m
    except Exception:
        pass
    try:
        ms = _http_json(f"{base}/v1/models", timeout=10.0)
        items = ms.get("data") or []
        if items:
            return str(items[0].get("id") or "default")
    except Exception:
        pass
    return "default"


def _resolve_mlx_python(preferred: str) -> str:
    for cand in (preferred, DEFAULT_MLX_PYTHON, "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3", sys.executable):
        if cand and Path(cand).exists():
            chk = subprocess.run([cand, "-c", "import mlx_lm"], capture_output=True)
            if chk.returncode == 0:
                return cand
    raise RuntimeError("No Python interpreter with mlx_lm installed was found")


def grade_answer(answer: str, required: list[str]) -> bool:
    low = str(answer or "").lower()
    return all(tok.lower() in low for tok in required)


def evaluate_student(mlx_python: str, adapter_path: Path | None) -> tuple[list[dict[str, Any]], float]:
    """Run closed-book 0.5B inference in a fresh process (ZERO SOP docs in prompt)."""
    eval_script = r"""
import json, sys, time
import mlx.core as mx
from mlx_lm import load, generate
from mlx_lm.sample_utils import make_sampler

model_name = sys.argv[1]
adapter = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None
sys_prompt = sys.argv[3]
questions = json.loads(sys.argv[4])

model, tokenizer = load(model_name, adapter_path=adapter)
sampler = make_sampler(temp=0.0)
out = []
total_gen_tokens = 0
total_gen_sec = 0.0

for item in questions:
    msgs = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": item["question"]},
    ]
    prompt = tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
    t0 = time.perf_counter()
    resp = generate(model, tokenizer, prompt=prompt, max_tokens=72, sampler=sampler, verbose=False)
    dt = max(0.01, time.perf_counter() - t0)
    ntok = len(tokenizer.encode(resp))
    total_gen_tokens += ntok
    total_gen_sec += dt
    out.append({"code": item["code"], "answer": resp.strip(), "wall_sec": round(dt, 3)})

print(json.dumps({
    "answers": out,
    "student_tok_per_sec": round(total_gen_tokens / max(0.05, total_gen_sec), 1),
}))
"""
    cmd = [
        mlx_python,
        "-c",
        eval_script,
        STUDENT_MODEL,
        str(adapter_path) if adapter_path else "",
        SYSTEM_ROLE,
        json.dumps([{"code": x["code"], "question": x["question"]} for x in PRIVATE_SOP_MANUAL]),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise RuntimeError(f"Student eval failed ({proc.returncode}): {proc.stderr[-1200:]}")
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    if not lines:
        raise RuntimeError(f"Student eval returned no JSON: {proc.stdout[-800:]}")
    parsed = json.loads(lines[-1])
    ans_map = {a["code"]: a for a in parsed["answers"]}
    rows: list[dict[str, Any]] = []
    for item in PRIVATE_SOP_MANUAL:
        a = ans_map.get(item["code"], {"answer": "", "wall_sec": 0.0})
        passed = grade_answer(a["answer"], item["required"])
        rows.append(
            {
                "code": item["code"],
                "question": item["question"],
                "rule": item["rule"],
                "required": item["required"],
                "answer": a["answer"],
                "passed": passed,
                "wall_sec": a["wall_sec"],
            }
        )
    return rows, float(parsed.get("student_tok_per_sec") or 0.0)


def _strip_and_parse_json_array(raw_text: str) -> list[dict[str, str]]:
    cleaned = re.sub(r"<think>.*?</think>", "", str(raw_text or ""), flags=re.DOTALL | re.IGNORECASE).strip()
    if "```" in cleaned:
        cleaned = re.sub(r"^```(?:json|jsonl)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()
    m = re.search(r"\[.*\]", cleaned, flags=re.DOTALL)
    if m:
        arr = json.loads(m.group(0))
        if isinstance(arr, list):
            return [x for x in arr if isinstance(x, dict)]
    # Fallback line-by-line JSON objects
    out: list[dict[str, str]] = []
    for ln in cleaned.splitlines():
        s = ln.strip()
        if "{" in s and "}" in s:
            try:
                obj = json.loads(s[s.find("{") : s.rfind("}") + 1])
                if isinstance(obj, dict):
                    out.append(obj)
            except Exception:
                continue
    return out


def synthesize_teacher_curriculum(hub_url: str, teacher_model: str) -> tuple[list[dict[str, Any]], int, float]:
    """Ask the 35B Teacher on RAMDeck Hub to generate diverse chat training pairs per SOP rule."""
    base = hub_url.rstrip("/")
    sop_block = "\n".join(f"- {item['rule']}" for item in PRIVATE_SOP_MANUAL)
    all_pairs: list[dict[str, str]] = []
    p_tok = c_tok = 0
    wall_sum = 0.0

    batches = [
        (
            "Generate 25 diverse Q&A training pairs (5 per code) covering every code in the SOP. "
            "Every question MUST explicitly name the code (Code Amber-42, Code Cobalt-19, Code Crimson-88, Code Silver-14, or Code Violet-06), "
            "varying how operators ask (shift handoff, urgent drill, checklist, SOP lookup, radio confirmation) while preserving EVERY exact number and equipment ID verbatim."
        ),
        (
            "Generate 15 more varied Q&A training pairs (3 per code) covering every code in the SOP. "
            "Every question MUST explicitly mention the exact Code name (for example 'Code Amber-42' or 'Code Cobalt-19'), "
            "asking for a one-sentence emergency procedure preserving all panel, loop, door, bank, valve, form, channel, and extension IDs."
        ),
    ]

    for batch_idx, instruction in enumerate(batches):
        sys_p = (
            "You are a senior 35B Teacher AI distilling private facility manuals into clean JSON training data for a smaller model.\n"
            "Output STRICT RAW JSON ARRAY ONLY (no markdown fences):\n"
            '[{"question": "<natural operator question>", "answer": "<concise 1-sentence authoritative procedure with exact IDs/numbers>"}]'
        )
        usr_p = f"PRIVATE NORTHSTAR FACILITY SOP:\n{sop_block}\n\nTASK ({batch_idx+1}/2):\n{instruction}"
        for attempt in range(3):
            t0 = time.perf_counter()
            resp = _http_json(
                f"{base}/v1/chat/completions",
                {
                    "model": teacher_model,
                    "messages": [
                        {"role": "system", "content": sys_p},
                        {"role": "user", "content": usr_p},
                    ],
                    "max_tokens": 2400,
                    "temperature": 0.45 if attempt == 0 else 0.15,
                },
                timeout=180.0,
            )
            dt = time.perf_counter() - t0
            wall_sum += dt
            usage = resp.get("usage") or {}
            p_tok += int(usage.get("prompt_tokens") or 0)
            c_tok += int(usage.get("completion_tokens") or 0)
            raw = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            try:
                items = _strip_and_parse_json_array(raw)
                kept = []
                for it in items:
                    q = str(it.get("question") or "").strip()
                    a = str(it.get("answer") or "").strip()
                    if len(q) >= 12 and len(a) >= 15:
                        kept.append({"question": q, "answer": a})
                if len(kept) >= 8:
                    all_pairs.extend(kept)
                    break
            except Exception:
                continue

    if len(all_pairs) < 15:
        raise RuntimeError(f"Teacher produced too few valid training pairs ({len(all_pairs)})")

    chat_records = [
        {
            "messages": [
                {"role": "system", "content": SYSTEM_ROLE},
                {"role": "user", "content": pair["question"]},
                {"role": "assistant", "content": pair["answer"]},
            ]
        }
        for pair in all_pairs
    ]
    return chat_records, (p_tok + c_tok), round(c_tok / max(0.05, wall_sum), 1)


def train_student_lora(mlx_python: str, iters: int) -> tuple[list[dict[str, Any]], float, float]:
    if ADAPTER_DIR.exists():
        shutil.rmtree(ADAPTER_DIR)
    ADAPTER_DIR.mkdir(parents=True, exist_ok=True)

    cmd = [
        mlx_python,
        "-m",
        "mlx_lm",
        "lora",
        "--model",
        STUDENT_MODEL,
        "--train",
        "--data",
        str(DATA_DIR),
        "--fine-tune-type",
        "lora",
        "--mask-prompt",
        "--batch-size",
        "2",
        "--iters",
        str(iters),
        "--learning-rate",
        "6e-5",
        "--num-layers",
        "16",
        "--steps-per-report",
        "5",
        "--steps-per-eval",
        "10",
        "--val-batches",
        "-1",
        "--adapter-path",
        str(ADAPTER_DIR),
        "--seed",
        "42",
    ]
    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    loss_points: list[dict[str, Any]] = []
    val_map: dict[int, float] = {}
    raw_logs: list[str] = []

    re_ansi = re.compile(r"\x1b\[[0-9;]*m")
    re_val_new = re.compile(r"^\s*(\d+)\s+val\s+([0-9.]+)\b")
    re_tr_new = re.compile(r"^\s*(\d+)\s+([0-9.]+)\b")
    re_train_old = re.compile(r"Iter\s+(\d+):\s+Train loss\s+([0-9.]+)")
    re_val_old = re.compile(r"Iter\s+(\d+):\s+Val loss\s+([0-9.]+)")

    assert proc.stdout is not None
    for raw_ln in proc.stdout:
        line = re_ansi.sub("", raw_ln).rstrip()
        raw_logs.append(line)
        m_val = re_val_new.search(line) or re_val_old.search(line)
        if m_val:
            it_n = int(m_val.group(1))
            val_l = round(float(m_val.group(2)), 4)
            val_map[it_n] = val_l
            found = False
            for pt in loss_points:
                if pt["iter"] == it_n:
                    pt["val_loss"] = val_l
                    found = True
            if not found:
                loss_points.append({"iter": it_n, "train_loss": None, "val_loss": val_l})
            continue
        m_tr = re_tr_new.search(line) or re_train_old.search(line)
        if m_tr:
            it_n = int(m_tr.group(1))
            tr_l = round(float(m_tr.group(2)), 4)
            existing = next((pt for pt in loss_points if pt["iter"] == it_n), None)
            if existing:
                existing["train_loss"] = tr_l
            else:
                loss_points.append({"iter": it_n, "train_loss": tr_l, "val_loss": val_map.get(it_n)})

    rc = proc.wait()
    dt = round(time.perf_counter() - t0, 2)
    if rc != 0:
        raise RuntimeError(f"mlx_lm lora failed ({rc}):\n" + "\n".join(raw_logs[-25:]))

    adapter_file = ADAPTER_DIR / "adapters.safetensors"
    adapter_mb = round(adapter_file.stat().st_size / (1024 * 1024), 2) if adapter_file.exists() else 0.0
    loss_points.sort(key=lambda x: x["iter"])
    return loss_points, dt, adapter_mb


def run_live_distill(*, hub_url: str, mlx_python: str, iters: int = 100) -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    mlx_py = _resolve_mlx_python(mlx_python)
    teacher_model = _detect_active_model(hub_url)

    with _STATE_LOCK:
        _LIVE_STATE.update(
            {
                "status": "running",
                "stage": "eval_before",
                "hub_display": "ramdeck.local:8420",
                "teacher_model": teacher_model,
                "student_model": STUDENT_MODEL,
                "before_score": 0,
                "after_score": 0,
                "teacher_tokens": 0,
                "teacher_tok_per_sec": 0.0,
                "teacher_examples": 0,
                "train_iters": iters,
                "train_wall_sec": 0.0,
                "adapter_mb": 0.0,
                "loss_curve": [],
                "exam_results": [],
                "dataset_preview": [],
                "error": "",
            }
        )

    try:
        # Stage 1: Closed-book exam BEFORE (0 docs in prompt)
        before_rows, _ = evaluate_student(mlx_py, None)
        before_score = sum(1 for r in before_rows if r["passed"])
        with _STATE_LOCK:
            _LIVE_STATE.update({"stage": "teacher_synth", "before_score": before_score})

        # Stage 2: 35B Teacher synthesizes training JSONL
        chat_records, t_tokens, t_tps = synthesize_teacher_curriculum(hub_url, teacher_model)
        # Stratified split: 1 distinct phrasing per code into valid.jsonl, remainder into train.jsonl
        valid_recs: list[dict[str, Any]] = []
        train_recs: list[dict[str, Any]] = []
        seen_valid_codes: set[str] = set()
        for rec in reversed(chat_records):
            q_low = rec["messages"][1]["content"].lower()
            matched_code = next((item["code"] for item in PRIVATE_SOP_MANUAL if item["code"].lower() in q_low), None)
            if matched_code and matched_code not in seen_valid_codes:
                seen_valid_codes.add(matched_code)
                valid_recs.append(rec)
            else:
                train_recs.append(rec)
        if len(valid_recs) < 5:
            valid_recs = chat_records[-5:]
            train_recs = chat_records[:-5]
        else:
            train_recs.reverse()
        (DATA_DIR / "train.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in train_recs) + "\n", encoding="utf-8")
        (DATA_DIR / "valid.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in valid_recs) + "\n", encoding="utf-8")

        preview = [
            {"question": r["messages"][1]["content"], "answer": r["messages"][2]["content"]}
            for r in train_recs[:8]
        ]
        with _STATE_LOCK:
            _LIVE_STATE.update(
                {
                    "stage": "training",
                    "teacher_tokens": t_tokens,
                    "teacher_tok_per_sec": t_tps,
                    "teacher_examples": len(chat_records),
                    "dataset_preview": preview,
                }
            )

        # Stage 3: Train 0.5B Student LoRA locally
        loss_curve, train_sec, adapter_mb = train_student_lora(mlx_py, iters)
        with _STATE_LOCK:
            _LIVE_STATE.update(
                {
                    "stage": "eval_after",
                    "loss_curve": loss_curve,
                    "train_wall_sec": train_sec,
                    "adapter_mb": adapter_mb,
                }
            )

        # Stage 4: Closed-book exam AFTER with trained LoRA (0 docs in prompt)
        after_rows, stud_tps = evaluate_student(mlx_py, ADAPTER_DIR)
        after_score = sum(1 for r in after_rows if r["passed"])

        combined_exam = []
        for b, a in zip(before_rows, after_rows):
            combined_exam.append(
                {
                    "code": b["code"],
                    "question": b["question"],
                    "rule": b["rule"],
                    "before_answer": b["answer"],
                    "before_passed": b["passed"],
                    "after_answer": a["answer"],
                    "after_passed": a["passed"],
                }
            )

        result = {
            "status": "completed",
            "stage": "complete",
            "hub_display": "ramdeck.local:8420",
            "teacher_model": teacher_model,
            "student_model": STUDENT_MODEL,
            "size_ratio": "70x Smaller",
            "before_score": before_score,
            "after_score": after_score,
            "total_questions": len(PRIVATE_SOP_MANUAL),
            "teacher_tokens": t_tokens,
            "teacher_tok_per_sec": t_tps,
            "teacher_examples": len(chat_records),
            "train_iters": iters,
            "train_wall_sec": train_sec,
            "adapter_mb": adapter_mb,
            "student_tok_per_sec": stud_tps,
            "loss_curve": loss_curve,
            "exam_results": combined_exam,
            "dataset_preview": preview,
            "error": "",
        }
        LATEST_JSON.write_text(json.dumps(result, indent=2), encoding="utf-8")
        with _STATE_LOCK:
            _LIVE_STATE.update(result)
        return result
    except Exception as exc:
        with _STATE_LOCK:
            _LIVE_STATE.update({"status": "error", "error": str(exc)})
        raise


def load_latest() -> dict[str, Any] | None:
    if LATEST_JSON.exists():
        return json.loads(LATEST_JSON.read_text(encoding="utf-8"))
    return None


def make_handler(hub_url: str, mlx_python: str, default_iters: int):
    class DistillHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, obj: Any, code: int = 200) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                raw = INDEX_HTML.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if parsed.path == "/api/status":
                self._send_json(
                    {
                        "ok": True,
                        "hub_display": "ramdeck.local:8420",
                        "teacher_model": _detect_active_model(hub_url),
                        "has_latest": LATEST_JSON.exists(),
                    }
                )
                return
            if parsed.path == "/api/distill/state":
                with _STATE_LOCK:
                    snap = json.loads(json.dumps(_LIVE_STATE))
                if snap.get("status") == "idle":
                    latest = load_latest()
                    if latest:
                        self._send_json(latest)
                        return
                self._send_json(snap)
                return
            self.send_error(404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/api/distill/start":
                clen = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(clen).decode("utf-8")) if clen else {}
                with _STATE_LOCK:
                    if _LIVE_STATE.get("status") == "running":
                        self._send_json({"error": "Distillation already running"}, code=409)
                        return
                iters = int(body.get("iters") or default_iters)
                t = threading.Thread(
                    target=run_live_distill,
                    kwargs={"hub_url": hub_url, "mlx_python": mlx_python, "iters": iters},
                    daemon=True,
                )
                t.start()
                self._send_json({"ok": True, "started": True})
                return
            self.send_error(404)

    return DistillHandler


def main() -> None:
    ap = argparse.ArgumentParser(description='RAMDeck DIY — "AI Trains Its Own Replacement" (35B -> 0.5B Student)')
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8767)
    ap.add_argument("--hub", default="http://ramdeck.local:8420")
    ap.add_argument("--mlx-python", default=DEFAULT_MLX_PYTHON)
    ap.add_argument("--iters", type=int, default=140)
    ap.add_argument("--run-distill", action="store_true", help="Run full live Before -> 35B Synth -> MLX LoRA -> After eval and exit")
    args = ap.parse_args()

    if args.run_distill:
        res = run_live_distill(hub_url=args.hub, mlx_python=args.mlx_python, iters=args.iters)
        print(
            json.dumps(
                {
                    "teacher_model": res["teacher_model"],
                    "student_model": res["student_model"],
                    "before_score": f"{res['before_score']}/{res['total_questions']}",
                    "after_score": f"{res['after_score']}/{res['total_questions']}",
                    "teacher_tokens": res["teacher_tokens"],
                    "teacher_examples": res["teacher_examples"],
                    "train_iters": res["train_iters"],
                    "train_wall_sec": res["train_wall_sec"],
                    "adapter_mb": res["adapter_mb"],
                    "student_tok_per_sec": res["student_tok_per_sec"],
                },
                indent=2,
            )
        )
        return

    latest = load_latest()
    if latest:
        with _STATE_LOCK:
            _LIVE_STATE.update(latest)

    srv = ThreadingHTTPServer((args.host, args.port), make_handler(args.hub, args.mlx_python, args.iters))
    print(f"RAMDeck AI Replacement Studio running at http://{args.host}:{args.port} (Hub: {args.hub})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
