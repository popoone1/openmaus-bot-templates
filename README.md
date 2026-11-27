# OpenMaus Bot Templates

Import-ready bot templates for OpenMausBot, Grok, and other AI bots with shell
access. More templates will be added here over time.

All templates live in [`openmaus bot templates/`](./openmaus%20bot%20templates/).

## Available templates

- **[KocelMemeDesk-Commander](./openmaus%20bot%20templates/KocelMemeDesk-Commander/)** —
  Stage 4/5 PAPER-only Solana memecoin desk with Commander-led
  Scanner → Analyst → Risk Manager → Trader handoffs, one shared ledger, and a
  dashboard with PAPER-only stop-all and settings controls. `LIVE_TRADING=LOCKED`.

## Adding a future template

1. Create a new folder under `openmaus bot templates/`.
2. Include `README.md`, `BOT_TEMPLATE.md`, `SOUL.md`, `SKILL.md`, and
   `TEMPLATE_METADATA.json` where applicable.
3. Keep live keys, wallets, ledgers, trade history, and credentials out of the
   repository.
4. Add the new folder to the list above.

No live trading path, wallet, signing material, or personal paper ledger is
included in any template here.
