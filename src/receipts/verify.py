"""The judge. Deterministic code that no model can reach or argue with.

Given a repro test, it runs it on a clean checkout of the PR head (twice) and on a
clean checkout of the base, then classifies the outcome:

    head fails twice, base passes            -> PROVEN (regression)
    head fails twice, base lacks the code    -> PROVEN_NEW_CODE
    head fails twice, base fails the same    -> PRE_EXISTING
    head passes                              -> UNPROVEN
    head fails once, passes once             -> FLAKY
    the test itself is broken on head        -> INVALID

The base-passes requirement is what makes a regression trustworthy: a test that
fails for a silly reason (`assert False`, a wrong import) fails on base too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import TestSetup
from .records import Proof, RunResult, Status
from .runner import Sandbox

# The test could not even run: these are the test's fault, not the code's.
_BROKEN = re.compile(
    r"(SyntaxError|IndentationError|ERROR collecting|fixture '.+' not found|"
    r"no tests ran|collected 0 items|No test files found|"
    r"SyntaxError: Unexpected token|Cannot use import statement outside a module|"
    r"\[setup failed\]|syntax error: )",
    re.I,
)

# The code under test does not exist at this revision.
_MISSING = re.compile(
    r"(ModuleNotFoundError|ImportError|cannot import name|module '[^']+' has no attribute|"
    r"is not exported|does not provide an export named|"
    r"Cannot find module|ERR_MODULE_NOT_FOUND|undefined: \w+|no required module provides)",
    re.I,
)


def failure_kind(result: RunResult) -> str:
    """One of: passed, missing, broken, failed."""
    if result.passed:
        return "passed"
    if result.timed_out:
        return "broken"
    out = result.output
    if _MISSING.search(out):
        return "missing"
    if _BROKEN.search(out):
        return "broken"
    # pytest: exit 2 = interrupted / collection error, 4 = usage, 5 = nothing collected
    if "pytest" in result.command and result.exit_code in (2, 3, 4, 5):
        return "broken"
    return "failed"


@dataclass
class Verdict:
    status: Status
    reason: str
    head: RunResult | None
    base: RunResult | None


class Judge:
    def __init__(self, setup: TestSetup, sandbox: Sandbox, clean_head: Path, base: Path):
        self.setup = setup
        self.sandbox = sandbox
        self.clean_head = clean_head
        self.base = base

    def _run(self, tree: Path, proof: Proof) -> RunResult:
        target = tree / proof.test_path
        target.parent.mkdir(parents=True, exist_ok=True)
        created_dirs = [p for p in [target.parent] if not any(p.iterdir())]
        target.write_text(proof.test_code)
        try:
            return self.sandbox.run(self.setup.render(proof.test_path), tree, self.setup.timeout)
        finally:
            target.unlink(missing_ok=True)
            for d in created_dirs:
                if d.exists() and not any(d.iterdir()):
                    d.rmdir()

    def judge(self, proof: Proof) -> Verdict:
        h1 = self._run(self.clean_head, proof)
        k1 = failure_kind(h1)
        if k1 == "passed":
            return Verdict(Status.UNPROVEN, "the test passes on a clean checkout of the PR", h1, None)
        if k1 in ("broken", "missing"):
            return Verdict(Status.INVALID, "the test does not run cleanly on the PR head", h1, None)

        h2 = self._run(self.clean_head, proof)
        if failure_kind(h2) != "failed":
            return Verdict(Status.FLAKY, "the test failed once and not the second time", h1, None)

        b = self._run(self.base, proof)
        kb = failure_kind(b)
        if kb == "passed":
            return Verdict(Status.PROVEN, "fails on the PR, passes on the base branch", h1, b)
        if kb == "missing":
            return Verdict(
                Status.PROVEN_NEW_CODE, "fails on the PR; the code it exercises is new in this PR", h1, b
            )
        if kb == "failed":
            return Verdict(Status.PRE_EXISTING, "fails on the base branch too", h1, b)
        return Verdict(Status.PROVEN_NEW_CODE, "fails on the PR; it cannot run on the base branch", h1, b)
