"""Configuration loader: config/swing.toml + environment overrides.

Secrets never live in the TOML file. Only these environment variables are read:
  IMIE_SWING_DB            - override database path
  IMIE_SWING_CONFIG        - override config file path
  IRAN_BOURSE_PROXY        - proxy for iran-bourse-mcp (passed through to provider)
  TSETMC_MCP_PROXY         - proxy for tsetmc-mcp
Nothing is logged with values; secrets are never persisted.
"""
from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


@lru_cache(maxsize=4)
def load_config(path: str | None = None) -> dict[str, Any]:
    cfg_path = Path(path or os.environ.get("IMIE_SWING_CONFIG") or (REPO_ROOT / "config" / "swing.toml"))
    with open(cfg_path, "rb") as fh:
        cfg = tomllib.load(fh)
    if os.environ.get("IMIE_SWING_DB"):
        cfg.setdefault("paths", {})["db"] = os.environ["IMIE_SWING_DB"]
    return cfg


def get(cfg: dict, dotted: str, default: Any = None) -> Any:
    node: Any = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def db_path(cfg: dict | None = None) -> Path:
    cfg = cfg or load_config()
    p = Path(cfg["paths"]["db"])
    if not p.is_absolute():
        p = REPO_ROOT / p
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def rel_to_root(p: str | Path) -> Path:
    p = Path(p)
    return p if p.is_absolute() else REPO_ROOT / p
