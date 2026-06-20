from __future__ import annotations

import datetime as dt

import pytest

from squeeze.data.sec_filings import EdgarClient, RateLimiter, count_catalyst_filings


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses: dict[str, dict]):
        self.responses = responses
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, headers))
        for key, payload in self.responses.items():
            if key in url:
                return FakeResponse(payload)
        raise AssertionError(f"unexpected URL {url}")


TICKER_MAP = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}}


def submissions_payload(forms_and_dates):
    forms, dates = zip(*forms_and_dates) if forms_and_dates else ([], [])
    return {
        "filings": {
            "recent": {
                "form": list(forms),
                "filingDate": list(dates),
                "accessionNumber": [f"000{i}" for i in range(len(forms))],
            }
        }
    }


def make_client(session, requests_per_second=1000):
    return EdgarClient(
        user_agent="Squeeze-Screener test@example.com",
        requests_per_second=requests_per_second,
        session=session,
        rate_limiter=RateLimiter(requests_per_second),
    )


def test_requires_contact_email_in_user_agent():
    with pytest.raises(ValueError):
        EdgarClient(user_agent="NoContactInfo")


def test_cik_lookup(monkeypatch):
    session = FakeSession({"company_tickers.json": TICKER_MAP})
    client = make_client(session)
    assert client.cik_for_ticker("AAPL") == "0000320193"
    assert client.cik_for_ticker("nope") is None


def test_filters_by_form_and_lookback_window():
    today = dt.date(2026, 6, 20)
    session = FakeSession(
        {
            "company_tickers.json": TICKER_MAP,
            "submissions/CIK0000320193.json": submissions_payload(
                [
                    ("8-K", "2026-06-18"),  # within window, wanted form
                    ("10-Q", "2026-06-18"),  # within window, unwanted form
                    ("8-K", "2026-05-01"),  # outside window
                    ("13D", "2026-06-15"),  # within window, wanted form
                ]
            ),
        }
    )
    client = make_client(session)
    filings = client.fetch_catalyst_filings(
        "AAPL", forms=("8-K", "13D"), lookback_days=10, as_of=today
    )
    assert {f.form for f in filings} == {"8-K", "13D"}
    assert len(filings) == 2


def test_unknown_ticker_returns_empty_list_without_extra_call():
    session = FakeSession({"company_tickers.json": TICKER_MAP})
    client = make_client(session)
    filings = client.fetch_catalyst_filings("ZZZZ", forms=("8-K",), lookback_days=10)
    assert filings == []


def test_count_catalyst_filings_wrapper():
    today = dt.date(2026, 6, 20)
    session = FakeSession(
        {
            "company_tickers.json": TICKER_MAP,
            "submissions/CIK0000320193.json": submissions_payload(
                [("8-K", "2026-06-19")]
            ),
        }
    )
    client = make_client(session)
    count = count_catalyst_filings(client, "AAPL", forms=("8-K",), lookback_days=5, as_of=today)
    assert count == 1


def test_rate_limiter_enforces_minimum_interval(monkeypatch):
    sleeps = []
    monkeypatch.setattr("time.sleep", lambda secs: sleeps.append(secs))
    times = iter([0.0, 0.05])
    monkeypatch.setattr("time.monotonic", lambda: next(times))

    limiter = RateLimiter(requests_per_second=10)  # min interval 0.1s
    limiter.wait()  # first call, no sleep
    limiter.wait()  # second call at t=0.05, should sleep ~0.05s
    assert sleeps and sleeps[0] == pytest.approx(0.05, abs=1e-6)


def test_user_agent_header_sent_on_every_request():
    session = FakeSession({"company_tickers.json": TICKER_MAP})
    client = make_client(session)
    client.cik_for_ticker("AAPL")
    _, headers = session.calls[0]
    assert headers["User-Agent"] == "Squeeze-Screener test@example.com"
