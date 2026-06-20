# Squeeze-Screener

A low-float squeeze **research/screening tool**. It ranks tickers by float,
short interest, days-to-cover, relative volume, recent price "coil"
tightness, and SEC catalyst filings, with a falling-knife penalty for names
that have already run.

**This is not a predictor.** The score is a relative ranking of how closely a
ticker's characteristics match a commonly-discussed "coiled, low-float"
pattern. It is not a buy/sell signal and not a forecast of future price
action. Treat it as a screening aid for further research, not a trading
instruction.

## How it works

1. **`build-universe`** pulls a daily candidate list from a pluggable
   provider (Finviz export, Polygon.io grouped-daily + movers), filters it to
   small/micro-caps using the bounds in `config.yaml`, and writes
   `universe.txt`.
2. **`screen`** takes a ticker list (e.g. `universe.txt`), pulls per-ticker
   market data, short interest, and recent SEC filings, scores each ticker,
   and writes a ranked CSV.
3. **`run`** does both in sequence.

```
squeeze/
├── cli.py                    # build-universe / screen / run subcommands
├── config.py, config.yaml    # ScreenConfig dataclasses + defaults
├── cache.py                  # disk cache with TTL, keyed by provider+date
├── scoring.py                # coil / relvol / days-to-cover / falling-knife scoring
├── data/
│   ├── base.py                # provider ABCs + pluggable registries
│   ├── market_data.py         # OHLCV/float/market-cap puller (yfinance) + synthetic fixtures
│   ├── short_interest.py      # Ortex / Fintel / yfinance-fallback short interest
│   ├── sec_filings.py         # SEC EDGAR catalyst filings (rate-limited)
│   ├── universe_providers.py  # Finviz CSV/URL + Polygon.io providers
│   └── fixtures/              # bundled offline sample data for --dry-run
└── universe/builder.py       # provider -> cache -> filter -> universe.txt
tests/                         # pytest, fully mocked, no live network
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"        # or: pip install -r requirements.txt

cp .env.example .env           # then fill in the keys you actually have
```

Run the tests (no network, no keys required):

```bash
pytest
```

## Quick start without any API keys

Every subcommand supports `--dry-run`, which swaps every network call for
deterministic synthetic/bundled fixture data (`squeeze/data/fixtures/`).
This is the documented zero-key path to exercise the full pipeline:

```bash
python -m squeeze run --universe-provider finviz --top 15 --out results.csv --dry-run
```

This writes `universe.txt` (the filtered candidate list) and `results.csv`
(the ranked scores), with no network access. Running the same command
**without** `--dry-run` and without `FINVIZ_EXPORT_URL`/`SEC_USER_AGENT` set
will fail fast with a clear error telling you what's missing — it does not
silently fall back to fake data.

## Environment variables

All of these come from the environment or a `.env` file (loaded automatically
on startup via `python-dotenv`). **Never commit real values** — `.env` is
git-ignored; `.env.example` documents the shape.

| Variable | Used by | Required? |
|---|---|---|
| `SEC_USER_AGENT` | SEC EDGAR catalyst filings | Yes, for any non-dry-run `screen`/`run`. EDGAR rejects requests without a descriptive User-Agent containing contact info, e.g. `"Squeeze-Screener you@example.com"`. |
| `FINVIZ_EXPORT_URL` | `universe_provider.provider: finviz` | Only if you want a live pull instead of a local CSV (`--finviz-csv`). Generate it from a saved Finviz screener view → Export (requires Finviz Elite). |
| `POLYGON_API_KEY` | `universe_provider.provider: polygon` | Only if using the Polygon provider. |
| `ORTEX_API_KEY` | `short_interest.provider: ortex` | Only if using Ortex. |
| `FINTEL_API_KEY` | `short_interest.provider: fintel` | Only if using Fintel. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | `screen --email` | Only if you want results emailed. Without these set, `--email` prints a warning and skips sending — it never crashes the run. |

## CLI

```bash
python -m squeeze build-universe [--universe-provider finviz|polygon] [--out universe.txt] [--date YYYY-MM-DD] [--finviz-csv PATH] [--dry-run]
python -m squeeze screen [--universe universe.txt] [--top 20] [--out results.csv] [--email you@example.com] [--short-interest-provider yfinance|ortex|fintel] [--dry-run]
python -m squeeze run [build-universe and screen flags combined]
```

`--config path/to/config.yaml` (top-level, before the subcommand) overrides
the bundled `squeeze/config.yaml` defaults.

## Swapping data providers

### Universe providers (`universe_provider.provider` in config, or `--universe-provider`)

- **`finviz`** (default) — reads a Finviz screener export. Either:
  - a local CSV via `--finviz-csv path/to/export.csv` (save it from
    Finviz's web exporter), or
  - a live URL via `FINVIZ_EXPORT_URL` (the URL Finviz Elite generates when
    you click Export on a saved screener view).
- **`polygon`** — pulls Polygon.io's grouped-daily bars for every US stock
  for the day, intersects with the gainers/losers snapshot endpoints to flag
  unusual-volume/top-mover names, then fetches market cap / shares
  outstanding from the reference-tickers endpoint **only for the shortlist**
  that survives the initial price/volume pass (keeps request counts
  reasonable on lower API tiers). Requires `POLYGON_API_KEY`.

To add a new universe provider: subclass `squeeze.data.base.UniverseProvider`,
implement `fetch(self, as_of: date) -> pd.DataFrame` returning at least
`ticker, price, volume, market_cap, float_shares`, and decorate the class
with `@register_universe_provider("your_name")`. That's the whole interface
— it becomes selectable via `--universe-provider your_name` immediately.

### Short-interest providers (`short_interest.provider` in config, or `--short-interest-provider`)

- **`yfinance`** (fallback/default) — see data-quality caveat below.
- **`ortex`** — requires `ORTEX_API_KEY`. Recommended for anything beyond
  casual/offline use.
- **`fintel`** — requires `FINTEL_API_KEY`. Alternative to Ortex.

If `short_interest.fallback_to_yfinance: true` (the default) and the
configured provider fails (missing key, network error, rate limit),
`fetch_short_data()` automatically falls back to yfinance and tags the
result's `source` field so you can see in the output that a fallback
happened.

To add a new short-interest provider: subclass
`squeeze.data.base.ShortInterestProvider`, implement
`fetch(self, ticker: str) -> ShortInterestRecord`, and decorate with
`@register_short_interest_provider("your_name")`.

## Data-quality caveats

- **yfinance short interest is stale.** Its `shortPercentOfFloat` /
  `sharesShort` / `shortRatio` fields come from FINRA's twice-monthly
  settlement report and are commonly **2-4 weeks old**, sometimes missing
  entirely for thinly-covered small caps, and never updated intraday. It is
  kept only as a documented, no-key fallback — **Ortex or Fintel are
  recommended** for anything where short-interest freshness matters.
- **Ortex/Fintel endpoint shapes are illustrative.** Both are paid,
  subscription-gated APIs without a single stable public spec; the request
  paths and response parsing in `squeeze/data/short_interest.py` follow
  each vendor's documented API as of this writing. If your subscription
  tier or their API version differs, adjust `_parse_response` in the
  relevant provider class — the auth/caching/fallback plumbing around it
  does not need to change.
- **Universe market cap / float can be missing.** Polygon's grouped-daily
  endpoint doesn't include float/market-cap directly (those come from a
  separate reference-data lookup, done only for the shortlist). Finviz
  exports sometimes omit `Shs Float` depending on which columns are in your
  saved screener view. Missing float/market-cap is treated as *unknown*, not
  *zero* — see below.
- **Missing fields don't get silently zero-filled.** Both the universe
  filter and `scoring.py` distinguish "no data" from "data says zero."
  Scoring drops any component it can't compute from the weighted average and
  renormalizes the rest (see `ScoredTicker.data_completeness` in the output
  CSV), rather than crashing or punishing a ticker for a provider gap.
- **The "coil" and "falling-knife" metrics are heuristics**, not technical
  indicators with an established academic definition: coil tightness is the
  recent high/low range as a percentage of price, and the falling-knife
  penalty triggers on a percentage gain over a lookback window. Both are
  fully configurable (window length, thresholds) in `config.yaml`.

## Config knobs (`config.yaml`)

`squeeze/config.py`'s dataclasses are both the schema and the defaults — a
`config.yaml` only needs to list the values it wants to override; everything
else falls back to the dataclass default. Pass a custom file with
`--config path/to/config.yaml`.

| Key | Meaning |
|---|---|
| `universe.min_price` / `max_price` | Hard price gate — tickers outside this range are excluded, not penalized. |
| `universe.max_market_cap` | Hard market-cap gate. |
| `universe.max_float_shares` | Hard float gate. |
| `universe.min_avg_volume` | Liquidity floor applied at universe-build time. |
| `scoring.weights.*` | Relative weight (must sum to ~1.0) of each of the six scoring components: `float`, `short_interest`, `days_to_cover`, `relvol`, `coil`, `catalyst`. |
| `scoring.float_cap_shares` | Float size at which the float component's score bottoms out at 0. |
| `scoring.short_interest_saturation_pct` | Short interest (as % of float) at which that component's score saturates at 1.0. |
| `scoring.days_to_cover_saturation_days` | Days-to-cover at which that component saturates at 1.0. |
| `scoring.relvol.cap` | Relative-volume multiple at which that component saturates at 1.0. |
| `scoring.coil.window_days` / `max_range_pct` | Lookback window for the tightness measurement, and the high/low range (as % of price) at which the coil score bottoms out at 0. |
| `scoring.falling_knife.lookback_days` | Window used to detect an already-extended move. |
| `scoring.falling_knife.threshold_pct` | Gains below this incur no penalty at all. |
| `scoring.falling_knife.max_pct` | Gains at/above this saturate the penalty. |
| `scoring.falling_knife.penalty_weight` | Maximum penalty subtracted from the composite score. |
| `scoring.catalyst.forms` | SEC form types counted as a "catalyst" (8-K, S-1, S-3, 424B5, 13D, 13G, 4 by default). |
| `scoring.catalyst.lookback_days` | Filing lookback window. |
| `scoring.catalyst.score_per_filing` | Score added per matching filing (capped at 1.0 total). |
| `data.cache_dir` / `cache_ttl_hours` | Disk cache location and TTL for universe pulls (and any other cached network calls). |
| `data.sec_user_agent` | Default SEC User-Agent if `SEC_USER_AGENT` env var isn't set. |
| `data.sec_requests_per_second` | Self-imposed rate limit against SEC EDGAR (their limit is ~10 req/s; default here is 4). |
| `short_interest.provider` / `fallback_to_yfinance` | Which short-interest provider to use, and whether to fall back to yfinance on failure. |
| `universe_provider.provider` | Which universe provider to use by default. |

## Caching and resilience

- Every provider's daily pull is cached to disk under `data.cache_dir`,
  keyed by provider name + date, so re-running `build-universe` (or `run`)
  multiple times in one day reuses the cached pull instead of re-hitting the
  API.
- SEC EDGAR requests carry the configured User-Agent and are throttled to
  `data.sec_requests_per_second` (well under SEC's ~10 req/s limit).
- Per-ticker market data, short-interest, and SEC lookups are wrapped in a
  try/except in `cli.build_snapshots` — one bad symbol (delisted, rate
  limited, unexpected response shape) is skipped with a printed warning and
  never aborts the rest of the run.

## Testing

```bash
pytest
```

All 80+ tests run against synthetic OHLCV fixtures and mocked HTTP
sessions/`yfinance` calls — no live network access is required or used.
Coverage includes:

- coil-vs-falling-knife discrimination (a tight-range name must outscore an
  already-ran name with identical float/short-interest/catalyst data),
- the hard price/float/market-cap gates,
- relvol and coil feature math against hand-computed expected values,
- graceful handling of missing float/short-interest fields (`None`/`NaN`),
- every provider (Finviz, Polygon, Ortex, Fintel, yfinance, SEC EDGAR) against
  mocked HTTP responses,
- the CLI's `--dry-run` path end-to-end (`build-universe`, `screen`, `run`),
- email reporting (`--email`) including the no-SMTP-configured skip path.
