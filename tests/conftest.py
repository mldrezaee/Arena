import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import numpy as np  # noqa: E402
import pytest  # noqa: E402


@pytest.fixture(scope="session")
def cfg():
    from imie_swing.util.config import load_config
    return load_config(str(ROOT / "config" / "swing.toml"))


@pytest.fixture()
def tiny_db(tmp_path):
    """Fresh SQLite DB with schema + seeded sources."""
    from imie_swing.db import init_db, seed_sources
    db = tmp_path / "t.sqlite"
    eng = init_db(path=str(db))
    seed_sources(eng)
    return eng


@pytest.fixture(scope="session")
def synthetic_market():
    """Deterministic small synthetic market (60 symbols x 90 sessions) built once per test session."""
    from imie_swing.providers.fixture_provider import SyntheticMarket
    return SyntheticMarket(seed=7, n_symbols=60, sessions=90)


@pytest.fixture(scope="session")
def ingested_db(tmp_path_factory, synthetic_market):
    """Session DB with the synthetic market ingested through the real adapter path."""
    from imie_swing.db import init_db, seed_sources
    from imie_swing.providers.adapters import Adapter
    from imie_swing.providers.fixture_provider import FixtureClient
    from imie_swing.providers import collection
    d = tmp_path_factory.mktemp("ing")
    db = d / "syn.sqlite"
    eng = init_db(path=str(db))
    seed_sources(eng)
    m = synthetic_market
    ad = Adapter(eng, FixtureClient(market=m), "synthetic_mcp", provider_version="fixture-1.0")
    syms = collection.symbols_from_market_watch(ad)
    collection.collect_symbol_history(ad, syms, history_limit=1000, real_legal_days=0, with_ticks_last_day=True)
    collection.collect_queue_history(ad, m.dates)
    for s in syms[:10]:
        ad.ingest_quote(s)
        ad.ingest_order_book(s)
        ad.ingest_order_book_history(s)
    ad.ingest_codal_filings(None, limit=10)
    return {"engine": eng, "market": m, "symbols": syms}


@pytest.fixture(scope="session")
def small_panel():
    """Hand-built dense Panel for pure function tests (deterministic, no DB)."""
    from imie_swing.analytics.panel import Panel
    rng = np.random.default_rng(3)
    n_d, n_s = 80, 12
    dates = [f"2026-01-{i+1:02d}" for i in range(n_d)]  # synthetic labels only
    close = 1000 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, size=(n_d, n_s)), axis=0))
    high = close * (1 + rng.uniform(0, 0.03, size=(n_d, n_s)))
    low = close * (1 - rng.uniform(0, 0.03, size=(n_d, n_s)))
    open_ = close * (1 + rng.normal(0, 0.005, size=(n_d, n_s)))
    volume = rng.uniform(1e5, 1e6, size=(n_d, n_s))
    value = volume * close
    panel = Panel(
        dates=dates, date_index={d: i for i, d in enumerate(dates)},
        symbols=[f"INS{j:03d}" for j in range(n_s)],
        symbol_index={f"INS{j:03d}": j for j in range(n_s)},
        close=close, open_=open_, high=high, low=low, last=close.copy(),
        volume=volume, value=value, trades=np.round(rng.uniform(10, 500, size=(n_d, n_s))),
        ncf=rng.uniform(-0.3, 0.3, size=(n_d, n_s)),
        queue_state=np.full((n_d, n_s), "", dtype=object),
        status=np.full((n_d, n_s), "TRADING", dtype=object),
    )
    panel.meta = {
        "symbol": [f"SYN{j:03d}" for j in range(n_s)],
        "name": [f"Co {j}" for j in range(n_s)],
        "market": ["TSE"] * n_s,
        "industry": ["IND_A" if j % 2 == 0 else "IND_B" for j in range(n_s)],
        "board": ["main"] * n_s,
    }
    return panel
