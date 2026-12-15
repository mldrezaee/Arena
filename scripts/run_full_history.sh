#!/usr/bin/env bash
# Reproducible full-history build + Historical Test A (not committed; regenerates in var/full_history).
# Usage: bash scripts/run_full_history.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PY:-.venv/bin/python}"
export PYTHONPATH=src
DB="var/full_history/full.sqlite"
mkdir -p var/full_history
rm -f "$DB" "$DB-wal" "$DB-shm"
"$PY" - <<'PYEOF'
import time
from imie_swing.db import init_db, seed_sources, make_engine
from imie_swing.util.config import load_config
from imie_swing.providers.fixture_provider import SyntheticMarket, FixtureClient
from imie_swing.providers.adapters import Adapter
from imie_swing.providers import collection
from imie_swing.validate import engine as val
from imie_swing.analytics.panel import build_panel
from imie_swing.backtest.test_a import run_test_a

DB = "var/full_history/full.sqlite"
eng = init_db(path=DB); seed_sources(eng)
cfg = load_config()
m = SyntheticMarket(seed=42, n_symbols=180)
ad = Adapter(eng, FixtureClient(market=m), "synthetic_mcp", provider_version="fixture-1.0")
syms = collection.symbols_from_market_watch(ad)
st = collection.collect_symbol_history(ad, syms, history_limit=5000, real_legal_days=0, with_ticks_last_day=True)
qs = collection.collect_queue_history(ad, m.dates)
print(f"ingested {st['symbols']} symbols / {st['price_rows']} price rows / {qs['buy_queue_rows']} buy-queue rows")
panel = build_panel(eng, provider_name="synthetic_mcp")
for split in ("development", "validation", "holdout"):
    s = run_test_a(eng, panel, cfg, split=split)
    print(f"\n=== Test A [{split}] periods={s['n_periods']} ===")
    for name, x in s["statistics"].items():
        print(f"  {name:10s} excess={x['mean_excess_vs_ew']:+.5f} CI[{x['ci_low']:+.5f},{x['ci_high']:+.5f}] p={x['p_one_sided']:.4f} -> {x['decision']['status']}")
    print("  IUT:", {k: v["beats_all_benchmarks_at_ci_level"] for k, v in s["iut"].items()})
PYEOF
