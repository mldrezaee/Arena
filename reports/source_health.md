# Source-Health Report

Generated: 2026-12-15T15:23:40+00:00

## MCP providers

| Provider | Role | Version | Status | Tools discovered | Detail |
|---|---|---|---|---|---|
| iran-bourse-mcp | PRIMARY | 0.6.0 | TOOLS_ENUMERATED | 47 | EGRESS_BLOCKED_BY_SOURCE: TCP connects, TLS handshake reset (Iranian-IP restriction of TSETMC/Codal). DNS resolves; not a DNS or package problem. |
| tsetmc-mcp | SECONDARY_COMPARISON | 0.2.3 | TOOLS_ENUMERATED | 8 | read-only provider; no order-book history, no Codal, unadjusted prices only |
| quantio | OPTIONAL_COMPLEMENTARY | - | UNREACHABLE_FROM_SANDBOX | 0 | TLS handshake reset; not evaluated; treated as unavailable (never assumed working) |

## Recorded provider calls in runtime DB

| Tool | Success | Count | Avg latency (ms) |
|---|---|---|---|
| codal_filings | True | 1 | 1.0 |
| market_watch | True | 1 | 1.0 |
| order_book | True | 25 | 1.0 |
| order_book_history | True | 25 | 1.0 |
| price_history | True | 180 | 1.0 |
| quote | True | 60 | 1.0 |
| real_legal_flow | True | 180 | 1.0 |
| top_movers | True | 260 | 1.0 |
| trades | True | 180 | 1.0 |

## Data-quality event counts

| Event type | Count |
|---|---|

## Environment reachability probe (recorded at build time)

| Endpoint | Result |
|---|---|
| cdn.tsetmc.com (HTTPS) | TCP connect OK, **TLS handshake reset** — not reachable from this sandbox (Iranian-IP restriction) |
| old.tsetmc.com / codal.ir / search.codal.ir | same class of failure |
| webgw.tse.ir | TLS handshake reset |
| mcp.quantio.ir | TLS handshake reset — access method undetermined |
| pypi.org / github.com | reachable (packages installed) |

