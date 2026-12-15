# 03 — MCP Provider Evaluation (Phase 0/1, Step 2)

Generated: 2026-12-15 · Environment: Debian 12, Python 3.11.2, `uv 0.13.15` installed via pip into `.venv/`

## 1. Environment & feasibility facts (observed, not assumed)

| Check | Result |
|---|---|
| Python | 3.11.2 ✔ (both providers require ≥3.10) |
| `uv` / `uvx` | not pre-installed; `uv 0.13.15` installed via pip — ✔ |
| Internet egress allowed | pypi.org, github.com, registry.npmjs.org, codeload.github.com ✔ |
| `cdn.tsetmc.com` DNS | resolves (46.102.143.218 / 212.16.75.245 / 94.182.113.115) |
| `cdn.tsetmc.com` HTTPS | **TCP connects, TLS handshake reset** (`SSL_ERROR_SYSCALL`) — source serves Iranian IPs only |
| `old.tsetmc.com`, `codal.ir`, `search.codal.ir`, `webgw.tse.ir` | same class of failure |
| `mcp.quantio.ir` | TCP connects, TLS handshake reset |
| Git (github.com) | reachable ✔ |

**Conclusion:** the block is at the **source** (Iran-IP restriction), not DNS/package/permission. `iran-bourse-mcp doctor` confirms verbatim:
*"TSETMC search / market data / TSE gateway / Codal search FAIL — TLS/SSL connection has been closed (EOF). TSETMC and Codal mostly serve Iranian IP addresses. Run this server on a machine in Iran … or set IRAN_BOURSE_PROXY to an in-Iran proxy."*

## 2. Provider A — iran-bourse-mcp (PRIMARY candidate)

| Item | Value |
|---|---|
| Repository | https://github.com/msmahdinejad/iran-bourse-mcp |
| PyPI package | `iran-bourse-mcp` **0.6.0** (requires-python ≥3.10; deps `mcp>=1.2.0`, `httpx>=0.27`) |
| License | MIT |
| Installation | `uv pip install iran-bourse-mcp` → **installed successfully** in `.venv/` |
| Last upstream push | 2026-12-12 (active) |
| Doctor | runs; 4/4 network checks FAIL from this sandbox (expected) |
| Tool registry | **47 tools discovered via live MCP `tools/list`** and via `iran-bourse-mcp tools --json` |

### Tool inventory (47, real names from the installed 0.6.0)

Market: `market_status`, `market_overview`, `indices`, `market_watch`, `top_movers`, `industry_summary`, `index_contributors`, `market_snapshot`, `market_holder_moves`, `supervisor_messages`.
Screener: `screen_stocks`, `screener_reference`.
Indices/funds: `index_history`, `index_constituents`, `fund_ranking`.
Derivatives: `option_chain`, `option_strategy`, `option_arbitrage`, `futures_market`.
Commodity/energy: `commodity_market`, `energy_market`.
Lists/calendar/status: `top_lists`, `capital_calendar`, `trading_status`.
Symbol: `search_symbol`, `symbol_overview`, `quote`, `order_book`, `order_book_history`, `trades`, `trade_summary`, `price_history`, `technical_indicators`, `real_legal_flow`, `shareholders`, `shareholder_history`, `shareholder_portfolio`, `corporate_actions`, `symbol_statistics`, `etf_nav`.
Fundamentals: `fundamentals`, `financial_statements`, `monthly_activity`.
Codal: `codal_filings`, `codal_letter`, `codal_company`.
Help: `glossary`.

**Coverage assessment vs the specification (from source inspection, not vendor claims):**
- ≥ Good: quotes, order book (5-level + queue detection), order-book history reconstructed from the delta feed (`BestLimits/{ins}/{date}`), tick trades, real/legal flow with history, price history (raw & back-adjusted), Codal filings, market watch (~3,700 instruments), corporate actions, trading status/supervision.
- Limits to respect: README warns about rate limits being unknown; heavy endpoints (order-book history ~2.5 MB per symbol-day, `top_movers` queue confirmation ~10–40 s). Treat as **large-payload, rate-sensitive**.
- Data caveats observed in source: order-book history is the provider's **reconstruction** from delta events ("carry unchanged levels forward"); queue detection depends on price limits; tick fields can be missing (`_clean_ticks` drops malformed ticks and counts cancellations).

## 3. Provider B — tsetmc-mcp (SECONDARY_COMPARISON)

| Item | Value |
|---|---|
| Repository | https://github.com/sepehr071/tsetmc-mcp |
| PyPI package | `tsetmc-mcp` **0.2.3** (deps `curl-cffi`, `httpx-curl-cffi`, `mcp>=2.2`) |
| License | "Other / NOASSERTION" (see repo LICENSE) — **licensing review required (D03)** |
| Installation | `uv pip install tsetmc-mcp` into separate venv → **installed successfully** |
| Tools | **8** discovered: `ts_search_symbols`, `ts_get_quote`, `ts_market_movers`, `ts_order_book`, `ts_price_history`, `ts_real_legal`, `ts_indices`, `ts_index_history` |
| Live probe | `ts_get_quote('فولاد')` → `ApiError: Could not reach cdn.tsetmc.com (ConnectError)` (expected) |
| Declared limits | price history ≤ 50 days, real/legal ≤ 10 days, **unadjusted prices only**, **no Codal**, no options/futures, no order-book history |

**Role:** independent comparison source for core quote/order-book/real-legal/price data where both providers overlap. Not a replacement for the primary provider's wider coverage.

## 4. Provider C — Quantio (OPTIONAL)

- Website `https://mcp.quantio.ir/` — **TLS handshake reset from this sandbox**; no package, no documented access method, no tool registry obtainable.
- **Status: UNREACHABLE_FROM_SANDBOX.** All vendor claims (symbol count, latency, coverage) treated as **unverified**.
- Not selected for live order-book/execution use (spec §4.2).

## 5. Selection decision (D02 — provisional)

| Criterion (spec §4.3) | iran-bourse-mcp | tsetmc-mcp | Quantio |
|---|---|---|---|
| Data completeness | High (quotes, book, ticks, flow, Codal, actions) | Medium (quotes/book/history/flow/indices) | Unknown |
| Historical coverage | Full history since listing; order-book history per day | ≤ 50 days prices; ≤ 10 days flow | Unknown |
| Order-book reconstruction | Yes (delta-fed) | Snapshot only | Unknown |
| Tick data | Yes (`trades`, `trade_summary`) | No | Unknown |
| Codal | Yes | No | Advertised, unverified |
| Maintenance | Active (push 2026-12-12) | Active (push 2026-12-14) | n/a |
| Licensing | MIT ✔ | NOASSERTION ⚠ (D03) | unknown |
| Stability from sandbox | Installed, tools enumerated; network blocked (environmental) | Installed, tools enumerated; network blocked | Unreachable |

**Decision (provisional):** Provider A = **PRIMARY**; Provider B = **SECONDARY comparison** (subject to license review); Provider C = **not used**. This is recorded as **D02 = PROVISIONAL** — the final decision requires live data comparison once an Iranian-IP environment or proxy is available (see blocker below).

## 6. Exact commands for the user's environment (Iranian IP or in-Iran proxy)

```bash
# 1. install (already done here, repeat on the target machine)
python3 -m venv .venv && . .venv/bin/activate
pip install uv
uv pip install iran-bourse-mcp tsetmc-mcp

# 2. verify reachability (run on a machine with an Iranian IP, or set a proxy)
.venv/bin/iran-bourse-mcp doctor
# with a proxy:
IRAN_BOURSE_PROXY=http://HOST:PORT .venv/bin/iran-bourse-mcp doctor

# 3. enumerate tools
.venv/bin/iran-bourse-mcp tools | head

# 4. single-shot tool call (JSON), e.g. quote for فولاد
.venv/bin/iran-bourse-mcp call quote symbol=فولاد --compact

# 5. run the Swing module diagnostics (writes mcp_providers / mcp_tool_registry)
PYTHONPATH=src .venv/bin/python -m imie_swing.cli diagnose

# 6. if tsetmc-mcp is in a separate venv
/tmp/venv_tsetmc/bin/python -c "from tsetmc_mcp import server; import asyncio; print(asyncio.run(server.mcp.list_tools())[0])"
TSETMC_MCP_PROXY=http://HOST:PORT ... # tsetmc-mcp reads this env var
```

**Secrets:** never stored in the repo or config file. Proxy/API credentials are read only from environment variables (`IRAN_BOURSE_PROXY`, `TSETMC_MCP_PROXY`). No credentials are requested in chat.

## 7. Honest status

- **Installation:** IMPLEMENTED_AND_TESTED (both providers installed, tool registries discovered).
- **Live data retrieval:** **BLOCKED** — environmental (no Iranian IP). No live market data was retrieved or fabricated.
- **What is verified:** tool names, schemas (from `tools/list`), doctor behaviour, error classification.
- **What is NOT verified:** actual returned values, timestamp quality, tick quality, order-book reconstruction quality — all require live access and are exactly what T02–T07 + reconciliation are built to test once access exists.
