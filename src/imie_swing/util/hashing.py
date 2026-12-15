"""Deterministic canonical JSON + hashing utilities.

Every raw payload, every evidence bundle and every prediction log row is hashed with
SHA-256 over canonical JSON so that tampering or drift is detectable.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(obj: Any) -> str:
    """Stable serialization: sorted keys, no insignificant whitespace, UTF-8 preserved."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def payload_hash(obj: Any) -> str:
    """Hash of a JSON-serializable payload (canonical form)."""
    return sha256_hex(canonical_json(obj))


def chain_hash(prev_hash: str | None, obj: Any) -> str:
    """Hash-chained record hash: H(prev || H(obj)). Used for append-only audit tables."""
    body = payload_hash(obj)
    return sha256_hex(f"{prev_hash or 'GENESIS'}|{body}")


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def to_jsonable(obj):
    """Recursively convert numpy / NaN / inf to strict-JSON-safe Python types.
    NaN and inf become None (never silently zero)."""
    import math
    try:
        import numpy as np
        np_types = (np.integer, np.floating, np.bool_, np.ndarray)
    except Exception:  # noqa: BLE001
        np_types = ()
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(v) for v in obj]
    if np_types and isinstance(obj, np_types):
        if isinstance(obj, np.ndarray):
            return [to_jsonable(v) for v in obj.tolist()]
        obj = obj.item()
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, (int, str, bool)) or obj is None:
        return obj
    return str(obj)


def safe_json(obj) -> str:
    """Strict JSON (no NaN literals)."""
    return json.dumps(to_jsonable(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
