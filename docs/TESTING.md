# Verification
Run from the repository root in a clean checkout with integrations disabled.

```sh
uv sync --locked --python 3.12
uv run --locked ruff check src tests scripts
uv run --locked ruff format --check src tests scripts
uv run --locked mypy src
uv run --locked pytest -q --cov=src.applications --cov=src.pipeline --cov=src.matching --cov-fail-under=80
uv run --locked bash scripts/smoke.sh
docker compose config -q
```

The coverage gate is for the three named modules only. Mypy checks untyped function bodies and accepts libraries without stubs. tests/test_workflow.py uses temporary SQLite databases, mocked providers and an injected test connector. Tests include duplicate delivery, two workers, double Apply, uncertain results, cancellation during submission, expired authorization, screening, limits, edits, owner checks, alert parsing, HH fixtures and source isolation. Legacy parser fixtures stay offline. The smoke script launches the worker twice with a temporary local mail file and checks health, a single draft and SIGTERM. Do not use real credentials in CI.

After dependency changes run `uv lock` and `uv export --no-dev --frozen --no-emit-project -o requirements.txt`. Validate Docker with [DEPLOYMENT](DEPLOYMENT.md). Live service checks are separate and require the owner's authorized accounts. Never send a real application during verification.
