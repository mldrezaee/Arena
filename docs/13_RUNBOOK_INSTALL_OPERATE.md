# 13 — Installation, Operation, Backup & Recovery Runbook

## 0. Prerequisites
- Python 3.11+ (tested on 3.11.2).
- No secrets in the repo. Optional env vars (never committed): `IRAN_BOURSE_PROXY`, `TSETMC_MCP_PROXY`, `IMIE_SWING_DB`, `IMIE_SWING_CONFIG`.

## 1. Install
```bash
python3 -m venv .venv && . .venv/bin/activate
pip install uv
uv pip install uv iran-bourse-mcp tsetmc-mcp flask sqlalchemy numpy pytest
# (or: uv pip install -r requirements.txt  — see requirements.txt)
```

## 2. Configure
Edit `config/swing.toml` (non-secret). All thresholds are labelled PROVISIONAL. Do **not** put tokens here.

## 3. Provider diagnostics (records mcp_providers / mcp_tool_registry)
```bash
PYTHONPATH=src .venv/bin/python -m imie_swing.cli init-db
PYTHONPATH=src .venv/bin/python -m imie_swing.cli diagnose
```
Expected offline: providers installed/enumerated; `doctor` shows TLS reset (Iranian-IP restriction).

## 4. Build demo data (SYNTHETIC) and run the pipeline
```bash
PYTHONPATH=src .venv/bin/python scripts/build_demo.py      # builds var/imie_swing.sqlite (~35 MB)
PYTHONPATH=src .venv/bin/python -m imie_swing.cli validate --label demo --dataset SYNTHETIC
PYTHONPATH=src .venv/bin/python -m imie_swing.cli screen
PYTHONPATH=src .venv/bin/python scripts/generate_reports.py
```

## 5. Run Historical Test A (full history, reproducible)
```bash
bash scripts/run_full_history.sh     # builds var/full_history/full.sqlite, runs dev/validation/holdout
```
(Not committed — regenerates; keep out of git.)

## 6. Run the dashboard (read-only, local)
```bash
PYTHONPATH=src .venv/bin/python -m imie_swing.cli dashboard --host 0.0.0.0 --port 8080
```

## 7. Live data (when an Iranian IP or proxy is available)
```bash
.venv/bin/iran-bourse-mcp doctor                 # must be all PASS
IRAN_BOURSE_PROXY=http://HOST:PORT .venv/bin/iran-bourse-mcp doctor   # with proxy
# then implement the live adapter calls (same Adapter methods) and run T01–T10 live:
PYTHONPATH=src .venv/bin/python -m imie_swing.cli validate --label live --dataset LIVE
```
No live collection has been run or fabricated here.

## 8. Backup
```bash
sqlite3 var/imie_swing.sqlite ".backup var/backup_$(date +%F).sqlite"
# verify raw-store chain integrity:
PYTHONPATH=src .venv/bin/python -c "from imie_swing.db import make_engine; from imie_swing.providers.rawstore import RawStore; print(RawStore(make_engine('var/imie_swing.sqlite')).verify_chain())"
```

## 9. Recovery
- **Rebuild demo DB from scratch:** re-run `scripts/build_demo.py` (deterministic, seed 42).
- **Rebuild full history:** `scripts/run_full_history.sh`.
- **Raw-store tamper detected** (`verify_chain().ok == False`): stop, investigate the reported `first_break_id`; do not overwrite — restore from the last backup and record a `model_change_log`/`system_events` entry.
- **Do not DROP existing databases. Schema changes use migrations** (create_all is idempotent; for production use Alembic).

## 10. Tests
```bash
PYTHONPATH=src .venv/bin/python -m pytest -q
```
Expect 33 passed.

## 11. Safety
- Trading automation is **disabled** and no order-placement code path exists (enforced by test).
- Outputs are research labels only; the dashboard shows a non-advisory banner.
