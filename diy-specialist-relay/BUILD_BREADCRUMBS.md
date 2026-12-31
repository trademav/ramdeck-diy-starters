# Build Breadcrumbs — RAMDeck Specialist Relay

Empirical notes from building and live-testing the pure-frontend **Specialist Relay** starter on a real multi-node cluster (`0` Hub backend edits).

## Endpoints Used

- `GET /api/v1/cluster/status` — discovers online nodes (`state === "online"` and `inference_enabled !== false`), skips non-LLM Studio files (`.safetensors`, `Wan2.`, `image/`, `video/`) and secondary split shards (`-00002-of-`), and reads the currently loaded primary from `engine_state === "primary"` and `loaded_model`.
- `POST /api/v1/inference/assign-primary` — switches models (`{ node_id, model, routing_mode, timeout_sec }`). Uses `standalone_nvme` by default for compact `1B–9B` models (`~8–15s` swap) and `waterfill` for larger sharded models.
- `POST /v1/chat/completions` — runs Author (`temperature: 0.2`) and Peer Critic (`temperature: 0.0`) passes.
- `POST /api/v1/kb/note` — writes the verified consensus report (`source: "specialist_relay"`, `force: true`) into the Hub Knowledge Vault.

## Practical Design Decisions

1. **Zero Backend Changes:** Works immediately against the shipped Coordinator API over `http://localhost:<port>` CORS allowlisting.
2. **Compact Model Default for Critic:** Auto-selects a distinct model family that fits on a single node (`standalone_nvme`) so the Author → Critic → Restore round-trip stays fast while still giving true cross-model review.
3. **Graceful JSON Extraction:** Small local models occasionally wrap JSON in triple backticks or add a brief lead-in. `parseJsonLoose()` strips fences and locates the outer `{ ... }` block before falling back to safe text capture.
4. **Local Anonymous Signing:** Uses browser Web Crypto `ECDSA P-256` on `localhost` / HTTPS origins (persisted inside `localStorage`). On plain HTTP non-localhost origins where `crypto.subtle` is restricted, it labels packets clearly with a local fallback tag rather than failing.
5. **Single-Hub First, Tandem Ready:** Works out of the box for 100% of single-Hub owners. Adding a second Hub address overlaps Peer Critic model startup with Stage 1 drafting.

## Troubleshooting

- **Hub Connection Refused / CORS Error:** Open the starter from `http://localhost:8775` (not `file://`) so the Hub accepts the origin header.
- **Swap Takes Longer Than Expected:** Large sharded models (`30B–35B+`) take roughly 1–2 minutes to distribute. Pick a compact `3B–8B` model for Stage 2 when you want fast cross-model audits.
- **Restore Skipped:** If you enabled Two-Hub Tandem, Stage 1 and Stage 2 ran on separate Hubs so no model restore is needed on the Primary Hub.

— The TradeMAV Team
