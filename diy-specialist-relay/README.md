# RAMDeck Brain (Pure-Frontend Starter)

Orchestrate multiple local AI models as lobes of one private **RAMDeck Brain** — or link two separate **RAMDeck Hardware Hubs** over LAN or Tailscale in **Two-Hub Tandem** with zero backend changes.

One model drafts structured claims into a **Baton JSON** packet, your Hub swaps to a second model (or pre-loads a second Hub in parallel on its own LAN) to audit every claim independently, signs the finished packet locally and optionally saves the verified report straight into your private **Knowledge Vault**.

## Quick Start (3 Steps)

1. Serve this folder from any local HTTP port (keep it on `localhost` so Web Crypto ECDSA signing and Hub CORS work cleanly):

```bash
cd examples/diy-specialist-relay
python3 -m http.server 8775
```

2. Open `http://localhost:8775` in your browser.
3. Enter your Hub address (default `http://ramdeck.local:8420`), click **Connect**, pick an Author and a different-family Peer Critic model and click **Run Relay**.

## Built-In Modes

- **Code & Architecture Audit** — draft a concrete spec and have the second model hunt edge cases and security flaws.
- **Cited Research Fact-Check** — fetch live zero-key public records (`PubMed`, `OpenAlex` or `Wikipedia`) so every claim carries a real primary anchor (`PMID`, `DOI` or `URL`).
- **Policy / Contract Red-Flag Check** — paste terms or policy copy to surface contradictions and trust gaps.
- **Audit Imported Peer Baton** — import any `.baton.json` exported from another RAMDeck Hub and re-audit its claims using your own local model.

## Optional Two-Hub Tandem

Expand **Two-Hub Tandem: Connect a Second RAMDeck Brain (LAN or Tailscale)** to connect a second Hub on a separate LAN or over Tailscale (for example `http://ramdeck-peer.tailnet.ts.net:8420`). Heavy compute and private files stay strictly on each Hub's local network while Stage 1 drafting overlaps with Stage 2 pre-loading so the Critic responds with zero swap wait.

## Baton JSON Format (`schema_version: "1.0"`)

Every completed run produces a portable JSON packet matching `docs/RAMDECK_TANDEM_AND_COLLECTIVE_BRAIN_SPEC.md`:

- `schema_version`, `packet_id`, `mode`, `topic`, `domain`
- `author_pubkey` (anonymous local Web Crypto ECDSA P-256 key fingerprint)
- `model_family`, `handoff_instructions`, `next_role`
- `claims[]` (`claim_id`, `statement`, `anchors[]`)
- `critiques[]` (`target_claim_id`, `reviewer_pubkey`, `reviewer_model_family`, `verdict`, `note`, `patched_statement`)
- `signature`

## Privacy & Guardrails

- Compute and personal Vault notes stay strictly on your own network.
- Only **Cited Research Fact-Check** makes optional read-only outbound lookups to public open-access APIs when you click **Fetch Sources**.
- **Restore original model after relay** stays checked by default so your everyday model comes back automatically when the relay completes.

— The TradeMAV Team
