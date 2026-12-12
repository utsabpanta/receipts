<div align="center">

# 🧾 receipts

### Agentic code review that only comments when a failing test proves the bug.

[![CI](https://github.com/utsabpanta/receipts/actions/workflows/ci.yml/badge.svg)](https://github.com/utsabpanta/receipts/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%E2%80%933.13-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![GitHub Action](https://img.shields.io/badge/GitHub-Action-black?logo=github)](action.yml)

<img src="docs/demo.gif" alt="receipts reviewing a pull request: four suspicions, two proven with failing tests, one vetoed as intended, one discarded" width="880">

</div>

AI review bots are noisy. In CodeRabbit's own study of 31,073 bot comments, **56% were rejected** by the developers who read them, and the functional "this is a bug" comments were the ones most likely to be wrong ([The Revision](https://therevision.co/articles/ai-code-review-bots-get-a-report-card)). The best tools on the Martian Code Review Bench still land around **50% F1** ([Martian bench write-up](https://github.com/Quriosity-agent/articles/blob/main/2026-02-27/martian-code-review-benchmark-en.md)). Half the comments being wrong teaches a team to ignore all of them.

**receipts flips the default.** Agents are allowed to *suspect* anything, but nothing reaches your PR unless an agent writes a test that **fails on the PR and passes on the base branch**. The test is the receipt. It ships in the comment, together with the failure output from both branches and, optionally, a fix that is only offered if the receipt test passes with it applied.

```console
$ pipx install git+https://github.com/utsabpanta/receipts
$ receipts demo        # offline, no API key: a scripted model reviews a real repo with real tests
```

## How it works

```mermaid
flowchart LR
    D[PR diff] --> H1[🔎 hunter: logic]
    D --> H2[🔎 hunter: security]
    D --> H3[🔎 hunter: edge cases]
    H1 & H2 & H3 --> T[triage + dedupe]
    T --> P[🧪 prover per suspicion<br/>writes ONE new test file]
    P --> J{⚖️ judge<br/>deterministic, no LLM}
    J -- fails on head, passes on base --> A[🤝 advocate<br/>can only veto]
    J -- passes on head / flaky / broken --> X[🗑️ discarded]
    A -- unintended --> F[🔧 fixer<br/>kept only if receipt passes]
    A -- intended by the PR --> I[noted, not posted]
    F --> R[🧾 inline review + receipt test + verified fix]
```

1. **Hunters** read the diff through one lens each (logic, security, edge cases) and file *suspicions*: a changed line, a concrete trigger, the expected behaviour. They are told plainly that anything unprovable will be thrown away, so they stop writing style nits.
2. **Provers** get one suspicion each, plus read-only tools and a `run_test` tool. They may create exactly **one new test file** (named `test_receipts_<id>`, matching your runner's patterns) and nothing else. They cannot touch existing code or tests.
3. **The judge has no LLM in it.** It copies the proposed test into fresh worktrees and runs it: twice on a clean head, once on the base. Only *fails on head, twice, for an assertion reason* and *passes on base* is a proven regression. Import errors on base mean the code is new in this PR and are labelled as such. Syntax errors, missing fixtures and flaky results are discarded.
4. **The advocate** reads the PR title, description and commits and may only **veto** a proven finding ("the PR says it bumps the page size to 20"). It can never promote anything.
5. **The fixer** (optional) proposes a patch. It is kept only if the receipt test then passes on a fresh checkout, and it is posted as a one-click GitHub suggestion.

Every verdict is reported in a ledger, so you can see what was thrown away and why:

```
4 suspicions → 3 reproduced → 2 proven bugs posted
```

## What you get on a pull request

One sticky summary, plus an inline comment per proven bug with the receipt. A rendered example from the demo is in [docs/example-pr-comment.md](docs/example-pr-comment.md); this is its first finding:

> ### 🧾 page_count() adds a page when the total divides evenly
> `shop/pagination.py:8` · logic · high · proven regression
>
> **Receipt:** this test fails on this PR and passes on `main`.
>
> ```python
> def test_exact_multiple_needs_no_extra_page():
>     # 20 items at 10 per page fill exactly two pages.
>     assert page_count(20, per_page=10) == 2
> ```
> ```
> E       assert 3 == 2
> ```
> **Suggested fix** (verified: the receipt test passes with it applied)

| Verdict | Meaning | Posted? |
|---|---|---|
| 🧾 **proven regression** | fails on the PR, passes on the base branch | yes |
| 🧾 **proven bug in new code** | fails on the PR; the code it exercises does not exist on base | yes |
| 🤝 **intended** | proven, but the PR says it meant to change this | listed in the summary |
| 🕰️ **pre-existing** | fails on base too, so this PR did not cause it | listed in the summary |
| 🎲 **flaky** | different results on two clean runs | no |
| 🗑️ **not reproducible** | the prover could not write a failing test | no |
| 🚫 **invalid** | the test itself is broken (syntax error, missing fixture) | no |

## Quick start

### 1. See it work, offline

```bash
pipx install git+https://github.com/utsabpanta/receipts   # or: pip install git+...
receipts demo                                # terminal output
receipts demo --format markdown              # the PR comment it would post
```

The demo builds a small shop repository with a real pull request, then runs the real pipeline (git worktrees, pytest, the judge) with a scripted model in place of Claude. It takes about five seconds and makes no API calls.

### 2. Review your own branch

```bash
export ANTHROPIC_API_KEY=...
cd your-repo
receipts doctor                               # what it detected: test runner, command, diff
receipts review --base origin/main --suggest-fixes
```

Other formats: `--format markdown | json | sarif` and `-o report.md`. `--fail-on-findings` exits 1 when a bug is proven, for CI gates.

### 3. Run it on every pull request

```yaml
# .github/workflows/receipts.yml
on:
  pull_request:            # never pull_request_target: receipts runs the PR's code
permissions:
  contents: read
  pull-requests: write
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      # ...install your project so its tests run...
      - uses: utsabpanta/receipts@main
        with:
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
```

Full example: [examples/receipts.yml](examples/receipts.yml). Action inputs: `model`, `effort`, `suggest-fixes`, `fail-on-findings`, `sandbox`, `extra-args` ([action.yml](action.yml)). Re-runs update the same summary comment and never post the same finding twice.

## Test runners

| Detected from | Runner | Receipt test path |
|---|---|---|
| `pyproject.toml`, `setup.py`, `pytest.ini`... | pytest | `tests/test_receipts_s1.py` |
| `package.json` with vitest | vitest | `tests/receipts_s1.test.js` (any `*.test.*`) |
| `package.json` with jest | jest | `tests/receipts_s1.test.js` (any `*.test.*`) |
| `package.json` otherwise | `node --test` | `tests/receipts_s1.test.js` |
| `go.mod` | `go test` | `receipts_s1_test.go` next to the code, `func TestReceipts...` |

Anything else, or a custom setup, goes in `.receipts.toml`:

```toml
[test]
command  = "bundle exec rspec {file}"   # {file} is the receipt test, {dir} its folder
patterns = ["*_spec.rb"]
dir      = "spec"
setup    = "bundle install --quiet"     # run once in each fresh worktree
timeout  = 180
```

## Safety model

receipts runs code from the pull request, because that is the only way to prove anything. It is built for that:

- **Secrets are scrubbed** from every test process: anything named like a token, key, password or credential, plus `ANTHROPIC_API_KEY` and `GITHUB_TOKEN`, is removed from the environment before a test runs.
- **Agents write one file.** Provers can only create one new test file matching the receipt pattern; fixers can only edit source files the PR changed. Existing tests are never modified.
- **Tests run in throwaway git worktrees**, never in your checkout, with a timeout that kills the whole process group.
- **`--sandbox docker`** runs every test in a container with `--network none`.
- **Use `pull_request`, never `pull_request_target`.** On `pull_request`, GitHub withholds secrets from fork PRs, so untrusted forks never see your API key.
- **Nothing an LLM says decides a verdict.** The judge is plain code: exit codes on two branches.

## How this compares

| | Comments only when | Proves claims by running code | Base vs head check | Open source |
|---|---|---|---|---|
| CodeRabbit, Greptile, Copilot review | the model thinks so | no | no | no |
| PR-Agent, Kodus and similar | the model thinks so | no | no | yes |
| Claude Code security review | the model thinks so (with a false-positive filter) | no | no | yes |
| "every bug gets a failing test" prompts and skills | a test is written | sometimes | no | mostly not |
| **receipts** | **a test fails on the PR and passes on base** | **yes, deterministically** | **yes** | **yes** |

Numbers behind the "noisy" claim, all from the vendors' or third parties' own studies:

- Martian Code Review Bench (643k PRs): CodeRabbit F1 51.3%, Greptile 50.6%, Claude 47.1%, Copilot 43.5% ([write-up](https://github.com/Quriosity-agent/articles/blob/main/2026-02-27/martian-code-review-benchmark-en.md)).
- CodePulse precision study: 41.6% to 59.7% of comments were nitpicks or wrong across three popular bots; vendor-run, so read with care ([CodePulse](https://codepulsehq.com/research/ai-code-review-precision)).
- CodeRabbit's study of 31,073 comments on 10,191 PRs: 36.4% accepted, 56.3% rejected ([The Revision](https://therevision.co/articles/ai-code-review-bots-get-a-report-card)).

## Limits

Honest ones, because a tool about receipts should have them:

- **It finds fewer things.** Anything a test cannot show (naming, architecture, missing docs, performance without a benchmark) is out of scope by design. Pair it with a human or a style linter.
- **It needs a test suite that runs.** If your tests need a database or a service, put that in `setup` or the workflow. No runnable tests, no receipts.
- **A passing base is not proof of intent.** The advocate catches changes the PR explains; a behaviour change nobody wrote down will be reported, which is usually what you want.
- **It costs more per PR than a single-pass bot**, because it runs agents and tests. Tune with `--lenses`, `--max-suspicions`, `--effort` and `--model`.
- **No public benchmark numbers yet.** The plan is a reproducible run on a seeded-bug set; until then the claim is the mechanism, not a score.

## Architecture

```
src/receipts/
  pipeline.py   orchestration: hunt → triage → prove → judge → advocate → fix
  agents.py     the four agents and their tool guards
  verify.py     the deterministic judge
  runner.py     scrubbed, killable test runs (local or docker)
  gitutil.py    diffs, merge bases and throwaway worktrees
  config.py     test-runner detection and .receipts.toml
  llm.py        Claude client (and a scripted model for tests and the demo)
  report.py     terminal, markdown, JSON and SARIF output
  github.py     inline review comments, suggestions and the sticky summary
```

More detail in [docs/architecture.md](docs/architecture.md). The test suite (`pytest -q`) runs the whole pipeline end to end against real git repositories with the scripted model, so it needs no API key.

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). New test runners and new hunter lenses are the easiest places to start.

## License

[MIT](LICENSE) © Utsab Pant
