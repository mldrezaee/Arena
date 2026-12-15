"""Provider diagnostics and tool-registry persistence (Phase 0 / Step 2).

Records, for each provider, what was actually installed and what tools it really
exposes. Never assumes advertised capabilities: the tool registry is read from the
running MCP server via tools/list (or, if the server cannot start, the CLI
`tools --json` equivalent in the same package).
"""
from __future__ import annotations

import json
import subprocess
from typing import Any

import sqlalchemy as sa

from ..db.schema import mcp_providers, mcp_tool_registry
from ..util.config import REPO_ROOT, rel_to_root
from ..util.timeutil import utc_now_iso

PROVIDERS = {
    "iran_bourse": {
        "name": "iran-bourse-mcp",
        "package_name": "iran-bourse-mcp",
        "repository_url": "https://github.com/msmahdinejad/iran-bourse-mcp",
        "role": "PRIMARY",
        "license": "MIT",
        "install_command": "uv pip install iran-bourse-mcp",
    },
    "tsetmc_mcp": {
        "name": "tsetmc-mcp",
        "package_name": "tsetmc-mcp",
        "repository_url": "https://github.com/sepehr071/tsetmc-mcp",
        "role": "SECONDARY_COMPARISON",
        "license": "NOASSERTION (see repo LICENSE)",
        "install_command": "uv pip install tsetmc-mcp",
    },
    "quantio": {
        "name": "quantio",
        "package_name": None,
        "repository_url": "https://mcp.quantio.ir/",
        "role": "OPTIONAL_COMPLEMENTARY",
        "license": "unknown",
        "install_command": "n/a - hosted service; access method undocumented from sandbox",
    },
}


def _run(cmd: list[str], timeout: int = 60, cwd: str | None = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError as exc:
        return 127, "", f"FileNotFoundError: {exc}"
    except subprocess.TimeoutExpired:
        return 124, "", f"TIMEOUT after {timeout}s"
    except Exception as exc:  # noqa: BLE001
        return 1, "", f"{type(exc).__name__}: {exc}"


def _pip_show(python: str, pkg: str) -> dict | None:
    rc, out, _ = _run([python, "-m", "pip", "show", pkg], timeout=30)
    if rc != 0 or not out.strip():
        return None
    meta = {}
    for line in out.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            meta[k.strip()] = v.strip()
    return meta


def diagnose_iran_bourse(engine: sa.Engine, cfg: dict) -> dict:
    """Install check + tool discovery + doctor, persisted to mcp_providers/mcp_tool_registry."""
    import sqlalchemy as sa
    from ..db.schema import mcp_providers as mp, mcp_tool_registry as tr

    pconf = cfg["providers"]["iran_bourse"]
    command = str(rel_to_root(pconf["command"]))
    version = None
    tools: list[dict] = []
    detail: dict[str, Any] = {}

    # 1. package metadata from the same interpreter/venv
    venv_python = str(rel_to_root(pconf["command"])).replace("/iran-bourse-mcp", "/python")
    meta = _pip_show(venv_python, pconf["package"])
    if meta:
        version = meta.get("Version")
    detail["pip_show"] = meta or "NOT_INSTALLED"

    # 2. CLI doctor (network reachability of TSETMC/Codal) - truth captured verbatim
    rc, out, err = _run([command, "doctor"], timeout=90)
    detail["doctor_exit_code"] = rc
    detail["doctor_output"] = (out or err or "").strip()

    # 3. tool discovery via real MCP protocol (tools/list through stdio server)
    server_status = "TOOLS_ENUMERATED"
    try:
        from .mcp_client import McpClient

        client = McpClient(command=command, args=pconf.get("args", ["serve"]), cwd=str(REPO_ROOT))
        client.start(timeout=30)
        try:
            tools = client.list_tools(timeout=20)
            detail["mcp_init"] = {"server_name": client.server_name, "server_version": client.server_version,
                                  "tools_count": len(tools)}
        finally:
            client.close()
    except Exception as exc:  # noqa: BLE001
        server_status = "MCP_SERVER_START_FAILED"
        detail["mcp_start_error"] = f"{type(exc).__name__}: {exc}"
        # fallback: package ships a CLI that prints the same registry offline
        rc2, out2, err2 = _run([command, "tools", "--json"], timeout=30)
        if rc2 == 0 and out2.strip():
            try:
                raw = json.loads(out2)
                tools = [{"name": t["name"], "description": t.get("description", ""),
                          "input_schema": {"type": "object", "properties": t.get("parameters", {}),
                                           "required": t.get("required", [])},
                          "required": t.get("required", [])} for t in raw]
                server_status = "TOOLS_ENUMERATED_VIA_CLI_JSON"
            except Exception as exc2:  # noqa: BLE001
                detail["cli_tools_error"] = f"{type(exc2).__name__}: {exc2}"

    # 4. network classification of the doctor output
    doc = detail.get("doctor_output", "")
    if "FAIL" in doc and "TLS/SSL" in doc:
        detail["network_classification"] = (
            "EGRESS_BLOCKED_BY_SOURCE: TCP connects, TLS handshake reset (Iranian-IP restriction of TSETMC/Codal). "
            "DNS resolves; not a DNS or package problem."
        )
    elif "FAIL" in doc:
        detail["network_classification"] = "PARTIAL_FAILURE: see doctor_output"
    elif doc:
        detail["network_classification"] = "DOCTOR_ALL_PASS"
    else:
        detail["network_classification"] = "DOCTOR_UNAVAILABLE"

    now = utc_now_iso()
    spec = PROVIDERS["iran_bourse"]
    with engine.begin() as conn:
        existing = conn.execute(sa.select(mp.c.id).where(mp.c.name == spec["name"])).first()
        row = {
            "package_name": spec["package_name"], "version": version, "repository_url": spec["repository_url"],
            "role": spec["role"], "license": spec["license"], "server_name": "iran-bourse",
            "status": server_status if meta else "INSTALLATION_FAILED",
            "status_detail": detail.get("network_classification"),
            "diagnostics_json": json.dumps(detail, ensure_ascii=False),
            "install_command": spec["install_command"], "last_checked_at": now,
        }
        if existing:
            conn.execute(mp.update().where(mp.c.id == existing[0]).values(**row))
        else:
            conn.execute(mp.insert().values(name=spec["name"], first_seen_at=now, **row))
        for t in tools:
            ex = conn.execute(sa.select(tr.c.id).where(
                tr.c.provider_name == spec["name"], tr.c.provider_version == (version or "?"),
                tr.c.tool_name == t["name"])).first()
            vals = {
                "provider_version": version or "?", "description": t.get("description"),
                "input_schema_json": json.dumps(t.get("input_schema", {}), ensure_ascii=False),
                "required_params_json": json.dumps(t.get("required", [])),
                "available": True, "discovered_at": now,
            }
            if ex:
                conn.execute(tr.update().where(tr.c.id == ex[0]).values(**vals))
            else:
                conn.execute(tr.insert().values(provider_name=spec["name"], tool_name=t["name"], **vals))
    return {"provider": spec["name"], "installed": bool(meta), "version": version, "status": server_status,
            "tools_count": len(tools), "tools": tools, "detail": detail}


def diagnose_tsetmc_mcp(engine: sa.Engine, cfg: dict, python_bin: str | None = None) -> dict:
    """Install check + tool discovery for the secondary provider (separate venv)."""
    from ..db.schema import mcp_providers as mp, mcp_tool_registry as tr

    pconf = cfg["providers"]["tsetmc_mcp"]
    command = str(rel_to_root(pconf["command"]))
    python = python_bin or command.replace("/tsetmc-mcp", "/python")
    spec = PROVIDERS["tsetmc_mcp"]
    detail: dict[str, Any] = {}
    tools: list[dict] = []
    version = None
    meta = _pip_show(python, pconf["package"])
    if meta:
        version = meta.get("Version")
    detail["pip_show"] = meta or "NOT_INSTALLED"

    # discover tools by importing the server module in its own venv (no network needed)
    if meta:
        code = (
            "import asyncio, json\n"
            "from tsetmc_mcp import server\n"
            "async def m():\n"
            "    ts = await server.mcp.list_tools()\n"
            "    out=[]\n"
            "    for t in ts:\n"
            "        d=t.model_dump()\n"
            "        out.append({'name': d.get('name'), 'description': d.get('description',''),"
            " 'input_schema': d.get('inputSchema') or d.get('input_schema') or {}})\n"
            "    print(json.dumps(out))\n"
            "asyncio.run(m())\n"
        )
        rc, out, err = _run([python, "-c", code], timeout=30)
        if rc == 0 and out.strip():
            try:
                tools = json.loads(out.strip().splitlines()[-1])
                for t in tools:
                    sch = t.get("input_schema") or {}
                    t["required"] = list(sch.get("required", []) or [])
            except Exception as exc:  # noqa: BLE001
                detail["tool_enum_error"] = f"{type(exc).__name__}: {exc}"
        else:
            detail["tool_enum_error"] = (err or out or "unknown error")[-500:]

    # Live connectivity probe: one ts_get_quote call (expected 403/tls failure from this sandbox)
    if meta:
        code = (
            "import json, asyncio\nfrom tsetmc_mcp import markets\n"
            "async def m():\n"
            "    try:\n"
            "        r = await markets.ts_get_quote('فولاد')\n"
            "        print(json.dumps({'ok': True, 'result': str(r)[:300]}, ensure_ascii=False))\n"
            "    except Exception as e:\n"
            "        print(json.dumps({'ok': False, 'error': type(e).__name__ + ': ' + str(e)[:300]}, ensure_ascii=False))\n"
            "asyncio.run(m())\n"
        )
        rc, out, err = _run([python, "-c", code], timeout=45)
        detail["live_probe"] = (out or err or "").strip()[-500:]

    now = utc_now_iso()
    status = "TOOLS_ENUMERATED" if tools else ("INSTALLED_NO_TOOLS" if meta else "INSTALLATION_FAILED")
    with engine.begin() as conn:
        existing = conn.execute(sa.select(mp.c.id).where(mp.c.name == spec["name"])).first()
        row = {
            "package_name": spec["package_name"], "version": version, "repository_url": spec["repository_url"],
            "role": spec["role"], "license": spec["license"], "server_name": "tsetmc-mcp",
            "status": status,
            "status_detail": "read-only provider; no order-book history, no Codal, unadjusted prices only",
            "diagnostics_json": json.dumps(detail, ensure_ascii=False),
            "install_command": spec["install_command"], "last_checked_at": now,
        }
        if existing:
            conn.execute(mp.update().where(mp.c.id == existing[0]).values(**row))
        else:
            conn.execute(mp.insert().values(name=spec["name"], first_seen_at=now, **row))
        for t in tools:
            ex = conn.execute(sa.select(tr.c.id).where(
                tr.c.provider_name == spec["name"], tr.c.provider_version == (version or "?"),
                tr.c.tool_name == t["name"])).first()
            vals = {
                "provider_version": version or "?", "description": t.get("description"),
                "input_schema_json": json.dumps(t.get("input_schema", {}), ensure_ascii=False),
                "required_params_json": json.dumps(t.get("required", [])),
                "available": True, "discovered_at": now,
            }
            if ex:
                conn.execute(tr.update().where(tr.c.id == ex[0]).values(**vals))
            else:
                conn.execute(tr.insert().values(provider_name=spec["name"], tool_name=t["name"], **vals))
    return {"provider": spec["name"], "installed": bool(meta), "version": version, "status": status,
            "tools_count": len(tools), "tools": tools, "detail": detail}


def record_quantio_unreachable(engine: sa.Engine) -> dict:
    from ..db.schema import mcp_providers as mp

    spec = PROVIDERS["quantio"]
    now = utc_now_iso()
    detail = {"probe": "https://mcp.quantio.ir/ -> OpenSSL SSL_connect: SSL_ERROR_SYSCALL (TLS handshake reset from this sandbox)",
              "conclusion": "Access method and documentation not obtainable from sandbox; vendor claims unverified."}
    with engine.begin() as conn:
        existing = conn.execute(sa.select(mp.c.id).where(mp.c.name == spec["name"])).first()
        row = {
            "package_name": None, "version": None, "repository_url": spec["repository_url"],
            "role": spec["role"], "license": "unknown", "server_name": None,
            "status": "UNREACHABLE_FROM_SANDBOX",
            "status_detail": "TLS handshake reset; not evaluated; treated as unavailable (never assumed working)",
            "diagnostics_json": json.dumps(detail, ensure_ascii=False),
            "install_command": None, "last_checked_at": now,
        }
        if existing:
            conn.execute(mp.update().where(mp.c.id == existing[0]).values(**row))
        else:
            conn.execute(mp.insert().values(name=spec["name"], first_seen_at=now, **row))
    return {"provider": spec["name"], "status": "UNREACHABLE_FROM_SANDBOX", "detail": detail}
