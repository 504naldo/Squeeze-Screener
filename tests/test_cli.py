from __future__ import annotations

import pandas as pd

from squeeze import cli
from squeeze.config import ScreenConfig


def test_parser_keeps_existing_flags_for_screen_and_run():
    parser = cli.build_parser()

    screen_args = parser.parse_args(["screen", "--top", "15", "--out", "results.csv", "--email", "a@b.com"])
    assert screen_args.top == 15
    assert screen_args.out == "results.csv"
    assert screen_args.email == "a@b.com"

    run_args = parser.parse_args(
        ["run", "--universe-provider", "finviz", "--top", "15", "--out", "results.csv"]
    )
    assert run_args.universe_provider == "finviz"
    assert run_args.top == 15
    assert run_args.out == "results.csv"


def test_build_universe_dry_run_writes_filtered_universe(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # keep the disk cache out of the repo's cwd
    out_path = tmp_path / "universe.txt"
    args = cli.build_parser().parse_args(
        ["build-universe", "--dry-run", "--out", str(out_path), "--date", "2026-06-20"]
    )
    config = ScreenConfig()
    df = cli.cmd_build_universe(args, config)

    assert out_path.exists()
    tickers = out_path.read_text().split()
    assert "DRYA" in tickers
    # DRYN (float 55M) and DRYO (price $0.45) violate the default hard gates.
    assert "DRYN" not in tickers
    assert "DRYO" not in tickers
    assert set(df["ticker"]) == set(tickers)


def test_screen_dry_run_produces_ranked_csv(tmp_path):
    config = ScreenConfig()
    universe_path = tmp_path / "universe.txt"
    universe_path.write_text("DRYA\nDRYB\nDRYC\n")
    out_path = tmp_path / "results.csv"

    args = cli.build_parser().parse_args(
        ["screen", "--dry-run", "--universe", str(universe_path), "--top", "2", "--out", str(out_path)]
    )
    cli.cmd_screen(args, config)

    assert out_path.exists()
    text = out_path.read_text()
    assert text.startswith("#")  # disclaimer comment line
    df = pd.read_csv(out_path, comment="#")
    assert len(df) == 2
    assert df["score"].is_monotonic_decreasing


def test_run_dry_run_end_to_end(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = ScreenConfig()
    args = cli.build_parser().parse_args(
        ["run", "--universe-provider", "finviz", "--dry-run", "--top", "5", "--out", "results.csv"]
    )
    cli.cmd_run(args, config)

    assert (tmp_path / "universe.txt").exists()
    assert (tmp_path / "results.csv").exists()
    df = pd.read_csv(tmp_path / "results.csv", comment="#")
    assert 0 < len(df) <= 5


def test_email_skipped_gracefully_when_smtp_env_missing(tmp_path, monkeypatch, capsys):
    for var in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM"):
        monkeypatch.delenv(var, raising=False)
    csv_path = tmp_path / "results.csv"
    csv_path.write_text("ticker,score\nAAA,90\n")

    cli.send_email_report(csv_path, "someone@example.com")
    captured = capsys.readouterr()
    assert "skipping email" in captured.out


def test_email_sends_with_mocked_smtp(tmp_path, monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_USER", "bot@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")

    csv_path = tmp_path / "results.csv"
    csv_path.write_text("ticker,score\nAAA,90\n")

    sent = {}

    class FakeSMTP:
        def __init__(self, host, port):
            sent["host"] = host
            sent["port"] = port

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            sent["starttls"] = True

        def login(self, user, password):
            sent["login"] = (user, password)

        def send_message(self, msg):
            sent["msg"] = msg

    monkeypatch.setattr(cli.smtplib, "SMTP", FakeSMTP)
    cli.send_email_report(csv_path, "someone@example.com")

    assert sent["host"] == "smtp.example.com"
    assert sent["login"] == ("bot@example.com", "secret")
    assert sent["msg"]["To"] == "someone@example.com"


def test_build_snapshots_skips_bad_ticker_without_crashing(monkeypatch):
    config = ScreenConfig()

    def fake_fetch_market_data(ticker):
        if ticker == "BAD":
            raise RuntimeError("delisted")
        return type(
            "M",
            (),
            {
                "price": 5.0,
                "avg_volume": 400_000.0,
                "volume_today": 600_000.0,
                "float_shares": 8_000_000.0,
                "market_cap": 40_000_000.0,
                "ohlcv": None,
            },
        )()

    def fake_fetch_short_data(ticker, **kwargs):
        from squeeze.data.short_interest import ShortInterestRecord

        return ShortInterestRecord(
            ticker=ticker, shares_short=1_000_000, short_pct_float=0.1, days_to_cover=2.0,
            as_of="2026-06-19", source="yfinance",
        )

    monkeypatch.setattr(cli, "fetch_market_data", fake_fetch_market_data)
    monkeypatch.setattr(cli, "fetch_short_data", fake_fetch_short_data)
    monkeypatch.setattr(cli, "count_catalyst_filings", lambda *a, **k: 0)
    monkeypatch.setattr(cli, "EdgarClient", lambda *a, **k: object())

    snapshots = cli.build_snapshots(["GOOD", "BAD"], config, dry_run=False)
    assert [s.ticker for s in snapshots] == ["GOOD"]
