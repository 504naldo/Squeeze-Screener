"""Command-line interface: build-universe, screen, run.

This is a research/screening tool. Output is a relative ranking, not a
buy/sell signal or a price forecast -- the CSV header and printed summary
both say so.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from squeeze.config import ScreenConfig, load_config
from squeeze.data.base import get_universe_provider_class
from squeeze.data.market_data import fetch_market_data, make_synthetic_ohlcv
from squeeze.data.sec_filings import EdgarClient, count_catalyst_filings
from squeeze.data.short_interest import fetch_short_data
from squeeze.data.universe_providers import FIXTURES_DIR, FinvizUniverseProvider
from squeeze.scoring import ScoredTicker, TickerSnapshot, score_tickers
from squeeze.universe.builder import build_universe, read_universe_file, write_universe_file

DISCLAIMER = (
    "Squeeze-Screener is a research/screening tool. Scores rank tickers by "
    "float, short interest, volume, and price-action characteristics -- "
    "they are NOT a buy/sell signal or a forecast of future price action."
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="squeeze",
        description=f"Low-float squeeze screener. {DISCLAIMER}",
    )
    parser.add_argument("--config", default=None, help="Path to a config.yaml (default: bundled config.yaml)")
    sub = parser.add_subparsers(dest="command", required=True)

    bu = sub.add_parser("build-universe", help="Build today's candidate universe and write it to a ticker file.")
    bu.add_argument("--universe-provider", default=None, help="finviz | polygon (default: from config.yaml)")
    bu.add_argument("--out", default="universe.txt", help="Where to write the ticker list.")
    bu.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    bu.add_argument("--finviz-csv", default=None, help="Local Finviz export CSV path (finviz provider only).")
    bu.add_argument("--dry-run", action="store_true", help="Use bundled fixture data; no network or API keys needed.")

    sc = sub.add_parser("screen", help="Score a universe of tickers.")
    sc.add_argument("--universe", default="universe.txt", help="Ticker list to score, one ticker per line.")
    sc.add_argument("--top", type=int, default=20, help="How many top-ranked tickers to keep.")
    sc.add_argument("--out", default=None, help="CSV path to write the ranked results.")
    sc.add_argument("--email", default=None, help="Email address to send the results CSV to (needs SMTP_* env vars).")
    sc.add_argument("--short-interest-provider", default=None, help="yfinance | ortex | fintel (default: from config.yaml)")
    sc.add_argument("--dry-run", action="store_true", help="Use synthetic fixture data; no network or API keys needed.")

    rn = sub.add_parser("run", help="build-universe then screen, end to end.")
    rn.add_argument("--universe-provider", default=None)
    rn.add_argument("--short-interest-provider", default=None)
    rn.add_argument("--top", type=int, default=20)
    rn.add_argument("--out", default=None)
    rn.add_argument("--email", default=None)
    rn.add_argument("--date", default=None)
    rn.add_argument("--finviz-csv", default=None)
    rn.add_argument("--dry-run", action="store_true")

    return parser


def _parse_date(value: Optional[str]) -> dt.date:
    if not value:
        return dt.date.today()
    return dt.date.fromisoformat(value)


def _universe_provider_kwargs(provider_name: str, args: argparse.Namespace) -> dict:
    if provider_name == "finviz" and getattr(args, "finviz_csv", None):
        return {"csv_path": args.finviz_csv}
    return {}


def _get_provider(provider_name: str, args: argparse.Namespace, dry_run: bool):
    if dry_run:
        return FinvizUniverseProvider(csv_path=str(FIXTURES_DIR / "finviz_sample.csv"))
    provider_cls = get_universe_provider_class(provider_name)
    return provider_cls(**_universe_provider_kwargs(provider_name, args))


def _dry_run_pattern(index: int) -> str:
    return ("coil", "already_ran", "random")[index % 3]


def _build_dry_run_snapshot(
    ticker: str, index: int, float_shares: Optional[float], market_cap: Optional[float], base_price: Optional[float]
) -> TickerSnapshot:
    pattern = _dry_run_pattern(index)
    ohlcv = make_synthetic_ohlcv(
        ticker, base_price=base_price or 5.0, days=30, pattern=pattern, seed=index
    )
    rng = np.random.default_rng(abs(hash(ticker)) % (2**32))
    short_pct = float(rng.uniform(0.05, 0.35))
    float_shares = float_shares if float_shares is not None else 10_000_000
    return TickerSnapshot(
        ticker=ticker,
        price=float(ohlcv["Close"].iloc[-1]),
        avg_volume=float(ohlcv["Volume"].iloc[:-1].tail(20).mean()),
        volume_today=float(ohlcv["Volume"].iloc[-1]),
        float_shares=float_shares,
        shares_short=float_shares * short_pct,
        market_cap=market_cap,
        ohlcv=ohlcv,
        catalyst_count=int(rng.integers(0, 3)),
    )


def _build_live_snapshot(
    ticker: str,
    config: ScreenConfig,
    edgar_client: EdgarClient,
    short_interest_provider: str,
    float_hint: Optional[float],
    market_cap_hint: Optional[float],
) -> TickerSnapshot:
    market = fetch_market_data(ticker)
    short_record = fetch_short_data(
        ticker,
        provider_name=short_interest_provider,
        fallback_to_yfinance=config.short_interest.fallback_to_yfinance,
    )
    catalyst_count = count_catalyst_filings(
        edgar_client,
        ticker,
        forms=tuple(config.scoring.catalyst.forms),
        lookback_days=config.scoring.catalyst.lookback_days,
    )
    return TickerSnapshot(
        ticker=ticker,
        price=market.price,
        avg_volume=market.avg_volume,
        volume_today=market.volume_today,
        float_shares=market.float_shares if market.float_shares is not None else float_hint,
        shares_short=short_record.shares_short,
        market_cap=market.market_cap if market.market_cap is not None else market_cap_hint,
        ohlcv=market.ohlcv,
        catalyst_count=catalyst_count,
    )


def build_snapshots(
    tickers: list[str],
    config: ScreenConfig,
    *,
    dry_run: bool = False,
    short_interest_provider: Optional[str] = None,
    universe_hints: Optional[pd.DataFrame] = None,
) -> list[TickerSnapshot]:
    """Gather a TickerSnapshot per ticker. Each ticker is isolated in its own
    try/except so one bad symbol (delisted, rate-limited, bad data shape)
    never aborts the whole run -- it's just skipped with a printed warning.
    """
    si_provider = short_interest_provider or config.short_interest.provider

    float_hints: dict[str, Optional[float]] = {}
    cap_hints: dict[str, Optional[float]] = {}
    price_hints: dict[str, Optional[float]] = {}
    if universe_hints is not None and not universe_hints.empty:
        float_hints = dict(zip(universe_hints["ticker"], universe_hints["float_shares"]))
        cap_hints = dict(zip(universe_hints["ticker"], universe_hints["market_cap"]))
        price_hints = dict(zip(universe_hints["ticker"], universe_hints["price"]))

    edgar_client = None
    if not dry_run:
        user_agent = os.environ.get("SEC_USER_AGENT", config.data.sec_user_agent)
        edgar_client = EdgarClient(
            user_agent=user_agent, requests_per_second=config.data.sec_requests_per_second
        )

    snapshots = []
    for idx, ticker in enumerate(tickers):
        try:
            if dry_run:
                snapshot = _build_dry_run_snapshot(
                    ticker, idx, float_hints.get(ticker), cap_hints.get(ticker), price_hints.get(ticker)
                )
            else:
                snapshot = _build_live_snapshot(
                    ticker, config, edgar_client, si_provider, float_hints.get(ticker), cap_hints.get(ticker)
                )
            snapshots.append(snapshot)
        except Exception as exc:  # noqa: BLE001 - per-ticker isolation is the point
            print(f"[squeeze] skipping {ticker}: {exc}")
    return snapshots


def _results_to_dataframe(results: list[ScoredTicker]) -> pd.DataFrame:
    return pd.DataFrame([r.to_row() for r in results])


def write_results_csv(results: list[ScoredTicker], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    df = _results_to_dataframe(results)
    with open(path, "w") as fh:
        fh.write(f"# {DISCLAIMER}\n")
        df.to_csv(fh, index=False)
    return path


def send_email_report(csv_path: Path, to_addr: str) -> None:
    host = os.environ.get("SMTP_HOST")
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")
    from_addr = os.environ.get("SMTP_FROM", user)
    port = int(os.environ.get("SMTP_PORT", "587"))

    if not all([host, user, password, from_addr]):
        print(
            f"[squeeze] --email was requested but SMTP_HOST/SMTP_USER/SMTP_PASSWORD "
            f"are not fully set; leaving the report at {csv_path} and skipping email."
        )
        return

    msg = EmailMessage()
    msg["Subject"] = "Squeeze-Screener results (research tool, not investment advice)"
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(DISCLAIMER)
    msg.add_attachment(
        csv_path.read_bytes(), maintype="text", subtype="csv", filename=csv_path.name
    )

    with smtplib.SMTP(host, port) as server:
        server.starttls()
        server.login(user, password)
        server.send_message(msg)
    print(f"[squeeze] emailed results to {to_addr}")


def _print_summary(results: list[ScoredTicker]) -> None:
    print(f"[squeeze] {DISCLAIMER}")
    for r in results:
        print(f"  {r.ticker:<8} score={r.score:>6.2f}  price={r.price:>8.2f}  "
              f"relvol={r.relvol or float('nan'):>5.2f}  catalysts={r.catalyst_count}")


def cmd_build_universe(args: argparse.Namespace, config: ScreenConfig) -> pd.DataFrame:
    provider_name = args.universe_provider or config.universe_provider.provider
    provider = _get_provider(provider_name, args, args.dry_run)
    as_of = _parse_date(args.date)
    universe_df = build_universe(provider, config, as_of=as_of)
    write_universe_file(universe_df, args.out)
    print(f"[squeeze] universe: {len(universe_df)} candidates -> {args.out}")
    return universe_df


def cmd_screen(
    args: argparse.Namespace, config: ScreenConfig, universe_hints: Optional[pd.DataFrame] = None
) -> list[ScoredTicker]:
    tickers = read_universe_file(args.universe)
    snapshots = build_snapshots(
        tickers,
        config,
        dry_run=args.dry_run,
        short_interest_provider=args.short_interest_provider,
        universe_hints=universe_hints,
    )
    results = score_tickers(snapshots, config)
    ranked = [r for r in results if not r.excluded]
    top = ranked[: args.top]

    _print_summary(top)
    print(f"[squeeze] scored {len(ranked)}/{len(results)} tickers (rest excluded by hard gates or errors)")

    if args.out:
        out_path = write_results_csv(top, args.out)
        print(f"[squeeze] wrote {len(top)} ranked rows to {out_path}")
        if args.email:
            send_email_report(out_path, args.email)

    return results


def cmd_run(args: argparse.Namespace, config: ScreenConfig) -> list[ScoredTicker]:
    provider_name = args.universe_provider or config.universe_provider.provider
    provider = _get_provider(provider_name, args, args.dry_run)
    as_of = _parse_date(args.date)
    universe_df = build_universe(provider, config, as_of=as_of)
    universe_path = write_universe_file(universe_df, "universe.txt")
    print(f"[squeeze] universe: {len(universe_df)} candidates -> {universe_path}")

    screen_args = argparse.Namespace(
        universe=str(universe_path),
        top=args.top,
        out=args.out,
        email=args.email,
        short_interest_provider=args.short_interest_provider,
        dry_run=args.dry_run,
    )
    return cmd_screen(screen_args, config, universe_hints=universe_df)


def main(argv: Optional[list[str]] = None) -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:  # pragma: no cover - python-dotenv is a declared dependency
        pass

    args = build_parser().parse_args(argv)
    config = load_config(args.config)

    if args.command == "build-universe":
        cmd_build_universe(args, config)
    elif args.command == "screen":
        cmd_screen(args, config)
    elif args.command == "run":
        cmd_run(args, config)


if __name__ == "__main__":
    main()
