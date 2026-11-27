"""KocelMemeDesk Stage 4: Commander-coordinated PAPER trading desk.

PAPER ONLY. Live trading is permanently locked. All agents use one package,
one configuration, one SQLite database and one shared paper engine. Commander
is the only coordinator between Scanner, Analyst, Risk Manager and Trader.
"""

MODE = "PAPER"
LIVE_TRADING = "LOCKED"
STAGE = 4

__all__ = ["MODE", "LIVE_TRADING", "STAGE"]
