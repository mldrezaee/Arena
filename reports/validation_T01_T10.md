# T01–T10 Data Validation Report

Generated: 2026-12-15T15:23:40+00:00
Dataset: **SYNTHETIC fixture** (demo_synthetic) — NOT market data. Live TSETMC/Codal endpoints are unreachable from this environment (see 03_MCP_PROVIDER_EVALUATION.md).

| Test | Status | Checked | Failed | Summary |
|---|---|---|---|---|
| T01 | **PASS** | 180 | 0 | 180 instruments checked, 0 problems |
| T02 | **PASS** | 60 | 0 | 60 quotes checked, 0 with issues |
| T03 | **PASS** | 180 | 0 | 180 instruments, 23400 rows, 0 problems |
| T04 | **PASS** | 23400 | 0 | 23400 investor rows checked, 0 inconsistent |
| T05 | **PASS** | 25 | 0 | 25 non-empty books checked, 0 structural problems |
| T06 | **PASS** | 175 | 0 | 175 instrument-days reconciled, 0 mismatched |
| T07 | **NOT_TESTABLE** | 0 | 0 | no raw delta event stream captured; provider reconstruction stored but independent reconstruction cannot be verified without the event feed (order_book_history samples only) |
| T08 | **PASS** | 50 | 0 | 50 filings checked, 0 incomplete |
| T09 | **PASS** | 912 | 0 | 912 calls recorded, 912 ok, 0 failed (all with error messages: True) |
| T10 | **PASS** | 60 | 0 | 60 quote rows unit-checked, 0 anomalies |

## Notes

- **T07 is NOT_TESTABLE** in this build: an independent order-book reconstruction cross-check requires the raw delta event feed (`orderbook_events`), which is only available from the live TSETMC endpoint. The provider-side reconstruction is stored, but is not counted as verified.
- **T06 PASS on synthetic data** verifies the reconciliation machinery, not live tick quality. On live data T06 must pass before the Live Execution Quality Pilot can be unblocked (spec Part 6).
- T02 on synthetic data is an internal-consistency check; cross-source reconciliation (two providers) is implemented in `validate/reconciliation.py` and is exercised by unit tests with synthetic A/B rows.
- All results are persisted in the `validation_tests` table with evidence JSON.
