#!/usr/bin/env python3
"""Step 3 — Train Your Fast Local Driving Student & Print Proof of Learning.

Triggers local training on the Teacher-graded frames (Apple Silicon MPS, NVIDIA CUDA,
or CPU), streams epoch progress, and displays Before vs After holdout accuracy,
per-action accuracy, neural inference speed, and real frames that flipped from WRONG
to CORRECT.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from typing import Any


def _get_json(url: str, timeout: float = 8.0) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _post_json(url: str, body: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def main() -> None:
    ap = argparse.ArgumentParser(description="Step 3: Train fast local Student driver")
    ap.add_argument("--rover", default="http://127.0.0.1:8772", help="Local rover_server.py URL")
    ap.add_argument("--epochs", type=int, default=20, help="Training epochs (default: 20)")
    args = ap.parse_args()

    rover = args.rover.rstrip("/")
    pre = _get_json(f"{rover}/api/distill/status")
    print(
        f"=== Step 3: Training Student ({args.epochs} epochs) ===\n"
        f"  Device: {str(pre.get('device') or 'cpu').upper()} | Graded frames: {pre.get('graded_count', 0)}"
    )
    if not pre.get("torch_available"):
        print("ERROR: PyTorch/torchvision not installed in rover_server.py environment.")
        sys.exit(2)
    if int(pre.get("graded_count") or 0) < 12:
        print("ERROR: Need at least 12 graded frames. Run 02_explore_and_grade.py first.")
        sys.exit(2)

    start = _post_json(f"{rover}/api/distill/train", {"epochs": args.epochs})
    if not start.get("ok"):
        print(f"ERROR: {start}")
        sys.exit(2)

    last_ep = -1
    t0 = time.time()
    meta: dict[str, Any] = {}
    while (time.time() - t0) < 600.0:
        time.sleep(2.0)
        ds = _get_json(f"{rover}/api/distill/status")
        ts = ds.get("train_state") or {}
        ep = int(ts.get("epoch") or 0)
        tot = int(ts.get("total_epochs") or args.epochs)
        if ep != last_ep and ep > 0:
            print(
                f"  epoch {ep:2d}/{tot} | loss={ts.get('train_loss', 0):.4f} | "
                f"train_acc={ts.get('train_acc', 0)*100:5.1f}% | val_acc={ts.get('val_acc', 0)*100:5.1f}%"
            )
            last_ep = ep
        if not ts.get("running"):
            if ts.get("error"):
                print(f"ERROR: {ts['error']}")
                sys.exit(2)
            meta = ds.get("student_meta") or {}
            break

    base_acc = float(meta.get("baseline_val_acc") or 0.0) * 100.0
    best_acc = float(meta.get("best_val_acc") or 0.0) * 100.0
    print("\n=== Training Complete: Proof of Learning ===")
    print(f"  Holdout Accuracy : {base_acc:.1f}% -> {best_acc:.1f}% ({meta.get('samples_val')} unseen frames)")
    print(f"  Neural Inference : {meta.get('inference_ms')} ms / frame")
    print(f"  Label Balance    : {meta.get('label_distribution')}")
    if meta.get("per_class_val_acc"):
        print(f"  Per-Class Acc    : {meta.get('per_class_val_acc')}")

    flipped = [e for e in (meta.get("eval_examples") or []) if e.get("flipped_to_correct")]
    if flipped:
        print(f"\n=== Real Holdout Frames Corrected (Before WRONG -> After CORRECT) ===")
        for ex in flipped[:8]:
            print(
                f"  {ex.get('frame')} | sonar={ex.get('sonar_cm')} cm | "
                f"before={ex.get('before_pred')} -> after={ex.get('after_pred')} ({ex.get('after_conf', 0)*100:.0f}%, {ex.get('after_ms')} ms) "
                f"| teacher={ex.get('teacher_label')} | {ex.get('teacher_reason')}"
            )
    print("\nReady for Step 4: python3 04_fsd_benchmark.py --phase after --seconds 35")


if __name__ == "__main__":
    main()
