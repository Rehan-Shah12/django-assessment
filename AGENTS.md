# Agent notes

- Virtualenv: `.venv` (Windows: `.venv/Scripts/python`).
- Tests: `.venv/Scripts/python -m pytest -q` (uses `config.settings.test`, ORS mocked, no network).
- Lint/format: `.venv/Scripts/ruff check . && .venv/Scripts/ruff format --check .`
- Deploy check: `DJANGO_SECRET_KEY=<50+ chars> python manage.py check --deploy --settings=config.settings.production --fail-level WARNING`
- Data load: `python manage.py import_fuel_stations` (offline; `--geocode-missing` needs `ORS_API_KEY`).
- Pin dependencies to releases at least 7 days old.
