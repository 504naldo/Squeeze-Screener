"""Universe providers: pluggable sources for the daily candidate ticker list.

Each provider returns a DataFrame with at least the UNIVERSE_COLUMNS
(ticker, price, volume, market_cap, float_shares). Small-cap filtering by
price/market-cap/float bounds happens downstream in universe/builder.py, not
here -- a provider's only job is "give me today's candidates and whatever
basic stats you have."

Adding a new source is one class: subclass UniverseProvider, implement
fetch(), and decorate with @register_universe_provider("your_name").
"""

from __future__ import annotations

import datetime as dt
import io
import os
from pathlib import Path
from typing import Optional

import pandas as pd
import requests

from squeeze.data.base import (
    MissingAPIKeyError,
    ProviderError,
    UniverseProvider,
    register_universe_provider,
)

FIXTURES_DIR = Path(__file__).with_name("fixtures")

FINVIZ_COLUMN_MAP = {
    "Ticker": "ticker",
    "Price": "price",
    "Volume": "volume",
    "Market Cap": "market_cap",
    "Shs Float": "float_shares",
}


def _parse_finviz_market_cap(value) -> Optional[float]:
    """Finviz export sometimes renders Market Cap as a raw number and
    sometimes as a suffixed string like '45.2M' / '1.1B' depending on the
    export view; handle both."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text or text in ("-", "N/A"):
        return None
    multiplier = 1.0
    suffix = text[-1].upper()
    if suffix in ("B", "M", "K"):
        multiplier = {"B": 1e9, "M": 1e6, "K": 1e3}[suffix]
        text = text[:-1]
    try:
        return float(text) * multiplier
    except ValueError:
        return None


@register_universe_provider("finviz")
class FinvizUniverseProvider(UniverseProvider):
    """Reads a Finviz screener export, either a local CSV (e.g. a file you
    saved from https://finviz.com/screener.ashx -> Export) or a live export
    URL (https://finviz.com/export.ashx?...&auth=YOUR_TOKEN), passed via
    FINVIZ_EXPORT_URL or the csv_path/export_url constructor args. Finviz
    does not require an API key for the basic exporter, but the export URL
    itself embeds an auth token tied to your Finviz Elite account.
    """

    def __init__(
        self,
        csv_path: Optional[str] = None,
        export_url: Optional[str] = None,
        session: Optional[requests.Session] = None,
    ):
        self.csv_path = csv_path
        self.export_url = export_url or os.environ.get("FINVIZ_EXPORT_URL")
        self.session = session or requests.Session()

    def fetch(self, as_of: dt.date) -> pd.DataFrame:
        if self.csv_path:
            raw = pd.read_csv(self.csv_path)
        elif self.export_url:
            try:
                response = self.session.get(self.export_url, timeout=15)
                response.raise_for_status()
            except requests.RequestException as exc:
                raise ProviderError(f"Finviz export download failed: {exc}") from exc
            raw = pd.read_csv(io.StringIO(response.text))
        else:
            raise ProviderError(
                "FinvizUniverseProvider needs either csv_path or export_url "
                "(or FINVIZ_EXPORT_URL env var). For offline use, pass "
                "csv_path pointing at squeeze/data/fixtures/finviz_sample.csv."
            )

        return self._normalize(raw)

    @staticmethod
    def _normalize(raw: pd.DataFrame) -> pd.DataFrame:
        df = raw.rename(columns=FINVIZ_COLUMN_MAP)
        for col in ("ticker", "price", "volume", "market_cap", "float_shares"):
            if col not in df.columns:
                df[col] = pd.NA
        df["market_cap"] = df["market_cap"].apply(_parse_finviz_market_cap)
        df["float_shares"] = df["float_shares"].apply(_parse_finviz_market_cap)
        df["price"] = pd.to_numeric(df["price"], errors="coerce")
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
        return df[["ticker", "price", "volume", "market_cap", "float_shares"]]


@register_universe_provider("polygon")
class PolygonUniverseProvider(UniverseProvider):
    """Builds the universe from Polygon.io's grouped-daily bars (every US
    stock, one request) intersected with the gainers/losers "snapshot"
    endpoints to flag unusual-volume / top-mover names. Market cap and share
    count come from the reference-tickers endpoint, fetched only for the
    shortlist that survives the initial price/volume pass, to keep request
    counts bounded on lower API tiers.
    """

    BASE_URL = "https://api.polygon.io"

    def __init__(
        self,
        api_key: Optional[str] = None,
        session: Optional[requests.Session] = None,
        max_reference_lookups: int = 200,
    ):
        self.api_key = api_key or os.environ.get("POLYGON_API_KEY")
        if not self.api_key:
            raise MissingAPIKeyError(
                "POLYGON_API_KEY is not set. Add it to your environment or "
                ".env file, or use universe_provider.provider: finviz."
            )
        self.session = session or requests.Session()
        self.max_reference_lookups = max_reference_lookups

    def _get(self, path: str, params: Optional[dict] = None) -> dict:
        params = dict(params or {})
        params["apiKey"] = self.api_key
        try:
            response = self.session.get(f"{self.BASE_URL}{path}", params=params, timeout=15)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            raise ProviderError(f"Polygon request failed for {path}: {exc}") from exc

    def fetch(self, as_of: dt.date) -> pd.DataFrame:
        grouped = self._get(f"/v2/aggs/grouped/locale/us/market/stocks/{as_of.isoformat()}")
        bars = {row["T"]: row for row in grouped.get("results", [])}

        movers: set[str] = set()
        for direction in ("gainers", "losers"):
            snapshot = self._get(f"/v2/snapshot/locale/us/markets/stocks/{direction}")
            for row in snapshot.get("tickers", []):
                movers.add(row.get("ticker"))

        candidates = movers & bars.keys() if movers else set(bars.keys())

        rows = []
        for ticker in candidates:
            bar = bars[ticker]
            rows.append(
                {
                    "ticker": ticker,
                    "price": bar.get("c"),
                    "volume": bar.get("v"),
                    "market_cap": None,
                    "float_shares": None,
                }
            )
        df = pd.DataFrame(rows, columns=["ticker", "price", "volume", "market_cap", "float_shares"])
        if df.empty:
            return df

        # Only spend reference-data lookups (market cap / shares outstanding)
        # on the names that already look interesting by price/volume.
        shortlist = df.sort_values("volume", ascending=False).head(self.max_reference_lookups)
        market_caps = {}
        float_shares = {}
        for ticker in shortlist["ticker"]:
            try:
                details = self._get(f"/v3/reference/tickers/{ticker}")
            except ProviderError:
                continue
            result = details.get("results", {})
            market_caps[ticker] = result.get("market_cap")
            float_shares[ticker] = result.get("share_class_shares_outstanding")

        df["market_cap"] = df["ticker"].map(market_caps)
        df["float_shares"] = df["ticker"].map(float_shares)
        return df
