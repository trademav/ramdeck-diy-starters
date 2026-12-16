# RAMDeck DIY: AI Trains Its Own Replacement (35B Teacher -> 0.5B Student)

Watch a heavy `35B` Teacher model on your RAMDeck Hub distill private operational rules into a `70x` smaller `0.5B` Student model running on an Apple Silicon Mac. Before training, the tiny model scores `0/5` closed-book — 25 seconds after local LoRA updates, it scores `5/5` at `121+ tok/s` with zero documents pasted in the prompt.

```bash
python3 distill_server.py --hub http://ramdeck.local:8420 --run-distill
python3 distill_server.py --hub http://ramdeck.local:8420 --port 8767
```

## Step 1 — Get the Starter
```bash
git clone https://github.com/trademav/ramdeck-diy-starters.git
cd ramdeck-diy-starters/diy-ai-replacement
```
Or click **Code -> Download ZIP** on GitHub and unzip on an Apple Silicon Mac on your LAN.

## Step 2 — Prepare Your RAMDeck Hub
1. Open `http://ramdeck.local:8420/dashboard/` in your browser and confirm **Model healthy** is green.
2. In **Model Library**, load a strong Teacher GGUF model (tested live on `Qwen3.5-35B`) to synthesize clean training examples.
3. If `ramdeck.local` does not resolve, copy the Hub IP shown in your Dashboard top bar and pass it to `--hub`.

## Step 3 — Prerequisites (Apple Silicon Mac Required)
- **Hardware:** An **Apple Silicon Mac** (`M1`/`M2`/`M3`/`M4` with Unified Memory) running the LoRA trainer locally while your RAMDeck Hub runs the `35B` Teacher.
- **Python runtime:** Either RAMDeck's bundled runtime (`~/.ramdeck/runtime/node/bin/python3`) or Python 3.10+ with `pip install mlx-lm` (server code uses standard library only).
- **Initial student download (~350 MB):** On first run, `mlx_lm` automatically downloads `mlx-community/Qwen2.5-0.5B-Instruct-4bit` from Hugging Face into `~/.cache/huggingface/`.

## Step 4 — Run Locally
```bash
python3 distill_server.py --hub http://ramdeck.local:8420 --run-distill
python3 distill_server.py --hub http://ramdeck.local:8420 --port 8767
```
Open `http://localhost:8767` in your browser to inspect Before Exam (`0/5`), 35B Teacher pairs, LoRA loss curve, and After Exam (`5/5`).

## Step 5 — Customize & Improve on Your Home Cluster
- **Teach your own private SOPs:** Replace `FACILITY_RULES` and `TEST_CODES` in `distill_server.py` with your lab protocols, smart-home command syntax, or internal error codes.
- **Tune LoRA budget:** Adjust `--iters` (`140`) or learning rate (`6e-5`) inside `distill_server.py` when scaling up to 15–30 rules.
- **Run fully disconnected afterwards:** Once `adapter/` is saved, point your Apple Silicon client directly at the fine-tuned `0.5B` Student for offline edge speed without querying the big Teacher.

## Troubleshooting
- **HTTP 503:** Load your Teacher model in **Model Library** on the RAMDeck Dashboard until **Model healthy** appears before starting `--run-distill`.
- **`mlx_lm` not found:** Run `~/.ramdeck/runtime/node/bin/python3 distill_server.py ...` or install `pip install mlx-lm` in your Mac virtual environment.
- **Smaller `7B–14B` Teacher models:** Still generate JSONL pairs, though raising teacher `temperature` slightly or checking `dataset/train.jsonl` quality helps avoid repetitive Q&A phrasing.
