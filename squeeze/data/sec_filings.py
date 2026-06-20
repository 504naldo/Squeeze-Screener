"""SEC EDGAR catalyst-filing lookups.

EDGAR requires every request to carry a descriptive User-Agent that includes
contact info (https://www.sec.gov/os/accessing-edgar-data) and asks clients
to stay under ~10 requests/second. ``EdgarClient`` enforces both: it sends
the configured User-Agent on every request and sleeps as needed to respect a
configurable requests-per-second budget.

"Catalyst" here just means a filing of one of the configured forms (8-K,
S-1, S-3, 13D, 13G, Form 4, ...) within a lookback window -- this module only
counts/returns filings, it does not interpret them as bullish or bearish.
"""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass
from typing import Optional

import requests

from squeeze.data.base import ProviderError

TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"


@dataclass
class CatalystFiling:
    ticker: str
    form: str
    filed_at: str  # ISO date
    accession_number: str


class RateLimiter:
    """Simple fixed-rate limiter: blocks so calls average <= N per second."""

    def __init__(self, requests_per_second: float):
        self.min_interval = 1.0 / requests_per_second if requests_per_second > 0 else 0.0
        self._last_call: Optional[float] = None

    def wait(self) -> None:
        if self.min_interval <= 0:
            return
        now = time.monotonic()
        if self._last_call is not None:
            elapsed = now - self._last_call
            remaining = self.min_interval - elapsed
            if remaining > 0:
                time.sleep(remaining)
                now += remaining
        self._last_call = now


class EdgarClient:
    def __init__(
        self,
        user_agent: str,
        requests_per_second: float = 4,
        session: Optional[requests.Session] = None,
        rate_limiter: Optional[RateLimiter] = None,
    ):
        if not user_agent or "@" not in user_agent:
            raise ValueError(
                "SEC EDGAR requires a User-Agent with contact info, e.g. "
                "'YourApp contact@example.com'. Set SEC_USER_AGENT in your "
                "environment or .env file."
            )
        self.user_agent = user_agent
        self.session = session or requests.Session()
        self.rate_limiter = rate_limiter or RateLimiter(requests_per_second)
        self._ticker_to_cik: Optional[dict[str, str]] = None

    def _get(self, url: str) -> dict:
        self.rate_limiter.wait()
        try:
            response = self.session.get(
                url,
                headers={"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"},
                timeout=10,
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            raise ProviderError(f"SEC EDGAR request failed for {url}: {exc}") from exc

    def _load_ticker_map(self) -> dict[str, str]:
        if self._ticker_to_cik is None:
            # company_tickers.json is a dict keyed by row index, e.g.
            # {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "..."}, ...}
            payload = self._get(TICKER_MAP_URL)
            self._ticker_to_cik = {
                entry["ticker"].upper(): str(entry["cik_str"]).zfill(10)
                for entry in payload.values()
            }
        return self._ticker_to_cik

    def cik_for_ticker(self, ticker: str) -> Optional[str]:
        return self._load_ticker_map().get(ticker.upper())

    def fetch_catalyst_filings(
        self,
        ticker: str,
        forms: tuple[str, ...],
        lookback_days: int,
        as_of: Optional[dt.date] = None,
    ) -> list[CatalystFiling]:
        as_of = as_of or dt.date.today()
        cutoff = as_of - dt.timedelta(days=lookback_days)

        cik = self.cik_for_ticker(ticker)
        if cik is None:
            return []

        payload = self._get(SUBMISSIONS_URL.format(cik=cik))
        recent = payload.get("filings", {}).get("recent", {})
        forms_list = recent.get("form", [])
        dates_list = recent.get("filingDate", [])
        accessions = recent.get("accessionNumber", [])

        wanted_forms = {f.upper() for f in forms}
        results = []
        for form, filed_at, accession in zip(forms_list, dates_list, accessions):
            if form.upper() not in wanted_forms:
                continue
            try:
                filed_date = dt.date.fromisoformat(filed_at)
            except ValueError:
                continue
            if filed_date < cutoff or filed_date > as_of:
                continue
            results.append(
                CatalystFiling(
                    ticker=ticker, form=form, filed_at=filed_at, accession_number=accession
                )
            )
        return results


def count_catalyst_filings(
    client: EdgarClient,
    ticker: str,
    forms: tuple[str, ...],
    lookback_days: int,
    as_of: Optional[dt.date] = None,
) -> int:
    """Convenience wrapper used by the scoring pipeline -- returns just the
    count scoring.py needs, isolating SEC-specific concerns from scoring."""
    return len(client.fetch_catalyst_filings(ticker, forms, lookback_days, as_of))
