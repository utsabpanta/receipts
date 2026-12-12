# Architecture

receipts is a small pipeline of LLM agents wrapped around one piece of plain code, the judge. The agents propose; the judge decides.

## The pipeline

| Stage | Who | Can do | Output |
|---|---|---|---|
| Hunt | one agent per lens (`logic`, `security`, `edge-cases`) | read files, grep, list files | suspicions: file, changed line, trigger, expected behaviour |
| Triage | code | merge duplicates (same file, within 3 lines, similar title), rank by severity, cap at `--max-suspicions` | ids `s1`, `s2`, ... |
| Prove | one agent per suspicion, in parallel | read, write **one new test file**, run it (5 runs max), submit or give up | a `Proof`: test path, test code, expected behaviour and where it comes from |
| Judge | code, no LLM | run the test on a clean head twice and on the base once | a `Status` |
| Advocate | one agent per proven finding | read the PR title, description, commits and code; **veto only** | `INTENDED`, or nothing |
| Fix | one agent per posted finding (optional) | edit files the PR changed, run the receipt test, submit | a diff, kept only if the receipt test passes on a fresh tree |
| Report | code | terminal, markdown, JSON, SARIF, GitHub review | |

## The judge

```
head run 1  ── passes ──────────────────────────────→ UNPROVEN
            ── broken (syntax, fixture, collection) ─→ INVALID
            ── fails ─→ head run 2 ── not failing ───→ FLAKY
                                   ── fails ─→ base run ── passes ─────────────→ PROVEN
                                                        ── import-level error ─→ PROVEN_NEW_CODE
                                                        ── fails ──────────────→ PRE_EXISTING
```

"Broken" and "import-level error" are recognised from the runner's output (`verify.py`): pytest collection errors, `SyntaxError`, missing fixtures, `ModuleNotFoundError`, `cannot import name`, Go `undefined:` and their JavaScript equivalents. The receipt test is copied into fresh worktrees for these runs, so anything the prover did to its own tree does not count.

## Guards on the agents

The prover's tools refuse to:

- write a file whose name does not contain `receipts_<id>` or does not match the runner's test patterns,
- write over a file that exists at head,
- write more than one file, or run the test more than five times.

The fixer's tools refuse to edit tests, or any file the PR did not change.

## Running tests safely

`runner.py` runs every test command in its own process group with a timeout, and with an environment scrubbed of anything that looks like a secret. `PYTHONPATH` is prefixed with the worktree's `src/` and root, so an editable install of the PR's code cannot leak into the base run. With `--sandbox docker`, each run happens in a container with the worktree mounted and `--network none`.

Worktrees are created with `git worktree add --detach` under a temporary directory and removed afterwards. Large dependency folders (`node_modules`, `vendor`) are symlinked from your checkout so JavaScript and Go projects do not reinstall for every run; use `setup` in `.receipts.toml` when a fresh install is needed.

## Model calls

`llm.py` wraps the Anthropic Messages API with tool use, prompt caching on the system prompt and tools, an `effort` setting and server-side refusal fallbacks. `ScriptedModel` replays a JSON script of tool calls instead, which is how the test suite and `receipts demo` run the full pipeline without an API key. `--script file.json` does the same from the CLI, which makes a bug report reproducible.

## Posting to GitHub

`github.py` posts one review with an inline comment per proven finding, on the suspicion's line when GitHub accepts a comment there, and keeps one summary comment up to date (it is found again by a hidden `<!-- receipts:summary -->` marker). Each finding carries a fingerprint, so re-runs skip what is already posted. A verified fix becomes a GitHub suggestion when it is a single hunk on lines the PR touched, and a collapsed diff otherwise.
