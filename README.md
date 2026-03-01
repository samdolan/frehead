# FredHead

Standalone Slack game service for prompt challenges, loot pools, and winner payouts.

## Run

```bash
uv sync --dev
uv run uvicorn app.fredhead.main:app --reload --port 8010
```

## Test

```bash
uv run ruff check app/fredhead tests/test_fredhead.py
uv run pytest -q tests/test_fredhead.py -rs
```

See `docs/fredhead.md` for command details and env vars.

## Brand Assets

Brand files live in `assets/brand/`:

- `assets/brand/fredhead-mark.svg`
- `assets/brand/fredhead-lockup.svg`
- `assets/brand/fredhead-badge.svg`
- `assets/brand/fredhead-mascot.svg`
- `assets/brand/fredsa-founder.svg`
- `assets/brand/brand.css`
