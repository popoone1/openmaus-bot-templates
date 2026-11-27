# OpenMaus bot templates

This is the folder for import-ready bot templates. Each template is self-contained
and should be copied into the target bot's workspace as its own folder.

## Templates

| Template | Purpose | Safety |
|---|---|---|
| [KocelMemeDesk-Commander](./KocelMemeDesk-Commander/) | PAPER-only Commander-led Solana memecoin desk with PAPER-control live dashboard | `PAPER` / `LIVE_TRADING=LOCKED`; no wallet, signing, live orders or shipped ledger |

## Import shape

A typical template contains:

- `BOT_TEMPLATE.md` — paste into Grok or another bot's custom instructions
- `SOUL.md` — OpenMausBot standing instructions
- `SKILL.md` — OpenMausBot skill manifest
- `TEMPLATE_METADATA.json` — machine-readable details
- `README.md` — setup and verification steps
- Source package, tests, and requirements where applicable

Nothing here should contain a real ledger, secrets, wallet, signing key, live
trading path, or personal account data.
