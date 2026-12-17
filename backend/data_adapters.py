"""Market data adapter interfaces (STUBS ONLY).

Scope decided by owner (2026-12-12): Taiwan stocks + US stocks.
No real API calls, no keys, no paid services here. Official / public
sources are the planned first choice; each adapter must return data
with source name + timestamp + market + currency, or raise
DataUnavailable so callers fail closed instead of guessing.
"""
from __future__ import annotations

from dataclasses import dataclass


class DataUnavailable(Exception):
    pass


@dataclass
class Quote:
    market: str          # "TW" | "US"
    symbol: str
    currency: str        # "TWD" | "USD"
    price: float
    source: str
    timestamp: str       # ISO 8601 with timezone
    session: str         # e.g. "TWSE regular 09:00-13:30 Asia/Taipei"


# Planned sources (planning only, nothing wired):
# TW (TWD, Asia/Taipei, TWSE 09:00-13:30 / TPEx same hours):
#   - TWSE / TPEx official open data (prices, institutional flows 三大法人)
#   - MOPS 公開資訊觀測站 (financials, material announcements 重大訊息)
#   - Central bank / statistics releases for macro
# US (USD, America/New_York, 09:30-16:00 ET; note DST shift vs Taipei):
#   - SEC EDGAR (filings: 10-K/10-Q/8-K)
#   - Exchange official data / FRED (macro), company IR releases
# Any future paid feed needs owner's explicit approval + key via a secret manager.


class MarketDataAdapter:
    market = ""
    currency = ""
    timezone = ""
    session = ""

    def get_quote(self, symbol: str) -> Quote:
        raise DataUnavailable(
            f"{self.market} adapter is a stub; no data source connected yet"
        )

    def get_filings(self, symbol: str) -> list[dict]:
        raise DataUnavailable(
            f"{self.market} filings adapter is a stub; no data source connected yet"
        )


class TaiwanAdapter(MarketDataAdapter):
    market = "TW"
    currency = "TWD"
    timezone = "Asia/Taipei"
    session = "09:00-13:30 Asia/Taipei (TWSE/TPEx)"


class USAdapter(MarketDataAdapter):
    market = "US"
    currency = "USD"
    timezone = "America/New_York"
    session = "09:30-16:00 America/New_York (DST applies)"


ADAPTERS = {"TW": TaiwanAdapter(), "US": USAdapter()}


def get_adapter(market: str) -> MarketDataAdapter:
    if market not in ADAPTERS:
        raise DataUnavailable(f"unknown market {market}; only TW and US are in scope")
    return ADAPTERS[market]
