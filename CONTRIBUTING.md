# Contributing

## Setup

```bash
git clone https://github.com/phungmanhcuong/mysql-simulator
cd mysql-simulator
python -m venv .venv && . .venv/bin/activate
pip install -e ".[test]" ruff
pytest -q && ruff check .
```

The tests need no server: the answers of real MySQL are fixtures in `tests/fixtures/real`.

## Rules

- **Real MySQL decides.** A behaviour goes in with a scenario in `tests/fixtures/scenarios` and its recording from
  MySQL 8.0 in `tests/fixtures/real`. Do not write an answer from the documentation or from memory.
- **Held-out files stay held out.** `holdout_*.json` was scored once; do not change the engine to make it pass and
  call the result the same measurement. A fix for something it found goes in with a new scenario file.
- **Say what is not covered.** New gaps go into `docs/limits.md`; unsupported input raises `NotSimulated`.
- `docs/comparison.md` and the score block of the README are generated: `python tools/gen_docs.py`.
- One commit per change, in the imperative, no generated noise.
- **Tests are stories.** Each test tells what a user can rely on, with mockkit's `story` fixture: a one-line
  docstring, `story.given(...)`, `story.when(...)`, `story.then(...)` and plain asserts. After changing tests,
  write the document again: `pytest --mockkit-stories=docs/stories.md`.
