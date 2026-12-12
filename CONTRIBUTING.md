# Contributing

Thanks for helping. receipts is small on purpose, so most changes are easy to review.

## Setup

```bash
git clone https://github.com/utsabpanta/receipts && cd receipts
python -m venv .venv && . .venv/bin/activate
pip install -e . pytest ruff
pytest -q          # the full pipeline, end to end, with a scripted model: no API key
receipts demo
```

## Before you open a pull request

```bash
ruff check . && ruff format --check . && pytest -q
```

Every behaviour change needs a test. Most tests build a tiny git repository with the `make_repo` fixture and drive the agents with `ScriptedModel`, so they are fast and deterministic. See `tests/test_end_to_end.py` and `tests/test_agents.py`.

## Good first contributions

- **A test runner.** Add detection in `config.py`, the broken and import-error patterns for its output in `verify.py`, and a test in `tests/test_config.py` and `tests/test_verify.py`.
- **A hunter lens.** Add it to `LENSES` in `prompts.py`. Keep it to behaviour a test can show.
- **An output format.** Add a renderer in `report.py` and wire it into `cli.py`.

## Ground rules

- The judge stays deterministic. No model call may decide whether a finding is posted, only veto one.
- Agents get the smallest set of tools that does the job, and every tool checks its own inputs.
- Nothing that runs the user's code may see their secrets.
