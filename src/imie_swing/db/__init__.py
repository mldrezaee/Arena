"""Database access layer."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

import sqlalchemy as sa

from ..util.config import db_path, load_config
from ..util.timeutil import utc_now_iso
from .schema import ALL_TABLES, data_sources, metadata


def make_engine(path: str | None = None) -> sa.Engine:
    p = path or str(db_path(load_config()))
    engine = sa.create_engine(f"sqlite:///{p}", future=True)
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.commit()
    return engine


def init_db(engine: sa.Engine | None = None, path: str | None = None) -> sa.Engine:
    engine = engine or make_engine(path)
    metadata.create_all(engine)
    return engine


@contextmanager
def session(engine: sa.Engine) -> Iterator[sa.Connection]:
    with engine.begin() as conn:
        yield conn


DEFAULT_SOURCES = [
    ("tsetmc_cdn", "exchange_api", "https://cdn.tsetmc.com", "Unofficial TSETMC web API; served to Iranian IPs",
     "Internal research use; raw payloads retained for audit"),
    ("codal_search", "regulator_portal", "https://search.codal.ir", "Codal disclosure search portal",
     "Public regulatory disclosures; retained for audit"),
    ("tse_gateway", "exchange_api", "https://webgw.tse.ir", "TSE market-watch gateway",
     "Internal research use; raw payloads retained for audit"),
    ("demo_synthetic", "synthetic_fixture", "", "Synthetic fixture data for pipeline tests only - NOT market data",
     "Generated; labeled SYNTHETIC; never used for economic claims"),
]


def seed_sources(engine: sa.Engine) -> None:
    from .schema import data_sources as ds
    with engine.begin() as conn:
        existing = {r[0] for r in conn.execute(sa.select(ds.c.name)).all()}
        for name, kind, url, lic, ret in DEFAULT_SOURCES:
            if name not in existing:
                conn.execute(ds.insert().values(
                    name=name, kind=kind, base_url=url, license_note=lic, retention_note=ret,
                    active=True, created_at=utc_now_iso(),
                ))


def source_id(conn: sa.Connection, name: str) -> int:
    row = conn.execute(sa.select(data_sources.c.id).where(data_sources.c.name == name)).first()
    if row is None:
        raise KeyError(f"unknown data source: {name}")
    return int(row[0])


def source_name(conn: sa.Connection, sid: int) -> str:
    row = conn.execute(sa.select(data_sources.c.name).where(data_sources.c.id == sid)).first()
    return row[0] if row else f"unknown:{sid}"


def table_count(conn: sa.Connection, table) -> int:
    return int(conn.execute(sa.select(sa.func.count()).select_from(table)).scalar() or 0)


__all__ = ["make_engine", "init_db", "session", "seed_sources", "source_id", "source_name", "ALL_TABLES", "metadata"]
