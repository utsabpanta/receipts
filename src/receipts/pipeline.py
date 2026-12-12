"""Orchestration: hunt -> prove -> judge -> advocate -> (fix) -> report."""

from __future__ import annotations

import difflib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

from . import agents
from .config import TestSetup, detect
from .gitutil import commit_messages, merge_base, parse_diff, resolve, unified_diff, worktree
from .llm import Model
from .records import Finding, Fix, Review, Status, Suspicion, Usage
from .runner import Sandbox
from .verify import Judge

DEFAULT_LENSES = ["logic", "security", "edge-cases"]


@dataclass
class Options:
    base: str
    head: str = "HEAD"
    lenses: list[str] = field(default_factory=lambda: list(DEFAULT_LENSES))
    max_suspicions: int = 12
    parallel: int = 4
    suggest_fixes: bool = False
    advocate: bool = True
    sandbox: Sandbox = field(default_factory=Sandbox)
    pr_title: str = ""
    pr_body: str = ""
    max_diff_chars: int = 120_000


class Progress:
    """Hooks for live output. The default does nothing."""

    def stage(self, name: str, detail: str = "") -> None: ...
    def suspicion(self, s: Suspicion) -> None: ...
    def tool(self, agent: str, tool: str, args: dict, result: str) -> None: ...
    def verdict(self, f: Finding) -> None: ...
    def fixed(self, f: Finding) -> None: ...


def review(repo: Path, model: Model, opts: Options, progress: Progress | None = None) -> Review:
    progress = progress or Progress()
    started = time.monotonic()
    repo = Path(repo).resolve()
    head = resolve(repo, opts.head)
    base = merge_base(repo, resolve(repo, opts.base), head)
    result = Review(base=base, head=head)

    diff = unified_diff(repo, base, head)
    files = parse_diff(diff)
    if not files:
        progress.stage("nothing to review", "the diff is empty")
        result.duration = time.monotonic() - started
        return result
    if len(diff) > opts.max_diff_chars:
        diff = diff[: opts.max_diff_chars] + "\n[diff truncated]"

    usage = Usage()
    with ExitStack() as stack:
        work = stack.enter_context(worktree(repo, head, "prover"))
        clean = stack.enter_context(worktree(repo, head, "head"))
        base_tree = stack.enter_context(worktree(repo, base, "base"))
        setup = detect(clean)
        result.test_runner = setup.name
        for tree in (work, clean, base_tree):
            _run_setup(setup, opts.sandbox, tree)

        context = _context(opts, repo, base, head, files, setup)

        # 1. Hunt -----------------------------------------------------------------
        progress.stage("hunting", f"{len(opts.lenses)} lenses over {len(files)} changed files")
        with ThreadPoolExecutor(max_workers=max(1, len(opts.lenses))) as pool:
            hunts = list(
                pool.map(
                    lambda lens: agents.hunt(model, lens, work, diff, context, on_event=progress.tool),
                    opts.lenses,
                )
            )
        raw = [s for found, u in hunts for s in found]
        for _, u in hunts:
            usage.add(u)
        suspicions = _triage(raw, files, opts.max_suspicions)
        for s in suspicions:
            progress.suspicion(s)

        # 2. Prove ----------------------------------------------------------------
        progress.stage("proving", f"{len(suspicions)} suspicions, one failing test each or nothing")
        with ThreadPoolExecutor(max_workers=opts.parallel) as pool:
            outcomes = list(
                pool.map(
                    lambda s: agents.prove(
                        model, s, work, head, repo, setup, opts.sandbox, diff, on_event=progress.tool
                    ),
                    suspicions,
                )
            )

        # 3. Judge (deterministic, sequential) -------------------------------------
        progress.stage("judging", "re-running every test on clean checkouts of head and base")
        judge = Judge(setup, opts.sandbox, clean, base_tree)
        findings: list[Finding] = []
        for s, out in zip(suspicions, outcomes, strict=True):
            usage.add(out.usage)
            if out.proof is None:
                f = Finding(s, Status.UNPROVEN, f"prover gave up: {out.gave_up}", head=out.last_run)
            else:
                v = judge.judge(out.proof)
                f = Finding(s, v.status, v.reason, out.proof, v.head, v.base)
            findings.append(f)

        # 4. Advocate: may veto proven findings, never promote others --------------
        if opts.advocate:
            proven = [f for f in findings if f.status.posted]
            if proven:
                progress.stage(
                    "advocating", f"checking {len(proven)} proven findings against the PR's intent"
                )
            with ThreadPoolExecutor(max_workers=opts.parallel) as pool:
                vetoes = list(
                    pool.map(
                        lambda f: agents.advocate(
                            model,
                            f.suspicion,
                            f.proof,
                            f.status is Status.PROVEN_NEW_CODE,
                            f.head.output if f.head else "",
                            context,
                            diff,
                            clean,
                            on_event=progress.tool,
                        ),
                        proven,
                    )
                )
            for f, (veto, u) in zip(proven, vetoes, strict=True):
                usage.add(u)
                if veto:
                    f.status = Status.INTENDED
                    f.advocate = veto
                    f.reason = "proven, but the PR intends this change"
        for f in findings:
            progress.verdict(f)

        # 5. Fix (optional): only kept if the repro test then passes ---------------
        if opts.suggest_fixes:
            posted = [f for f in findings if f.status.posted]
            if posted:
                progress.stage("fixing", f"{len(posted)} proven findings")
            editable = {fd.path for fd in (files.values() if isinstance(files, dict) else files)}
            with ThreadPoolExecutor(max_workers=opts.parallel) as pool:
                fixes = list(
                    pool.map(
                        lambda f: _fix_one(repo, head, model, f, setup, opts, progress, editable), posted
                    )
                )
            for f, (fx, u) in zip(posted, fixes, strict=True):
                usage.add(u)
                f.fix = fx
                if fx:
                    progress.fixed(f)

    result.findings = findings
    result.usage = usage
    result.duration = time.monotonic() - started
    return result


def _fix_one(
    repo: Path,
    head: str,
    model: Model,
    f: Finding,
    setup: TestSetup,
    opts: Options,
    progress: Progress,
    editable: set[str] | None = None,
) -> tuple[Fix | None, Usage]:
    assert f.proof is not None
    with worktree(repo, head, f"fix-{f.suspicion.id}") as tree:
        _run_setup(setup, opts.sandbox, tree)
        diff, usage = agents.fix(
            model, f.suspicion, f.proof, tree, setup, opts.sandbox, on_event=progress.tool, editable=editable
        )
        if not diff:
            return None, usage
        # Verify independently: the repro test must now pass on the fixed tree.
        target = tree / f.proof.test_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f.proof.test_code)
        check = opts.sandbox.run(setup.render(f.proof.test_path), tree, setup.timeout)
        target.unlink(missing_ok=True)
        if not check.passed:
            return None, usage
        sug = suggestion_from_diff(diff)
        files = sorted(set(re.findall(r"^\+\+\+ b/(.+)$", diff, re.M)))
        fx = Fix(diff=diff, files=files, verified=True)
        if sug:
            path, start, end, body = sug
            if path == f.suspicion.file:
                fx.suggestion, fx.suggestion_start, fx.suggestion_end = body, start, end
        return fx, usage


def suggestion_from_diff(diff: str) -> tuple[str, int, int, str] | None:
    """Turn a one-file, one-hunk diff into (path, first_line, last_line, replacement).

    Context lines are trimmed so the suggestion covers only what changed. A pure
    insertion keeps one neighbouring line as its anchor.
    """
    files = re.findall(r"^\+\+\+ b/(.+)$", diff, re.M)
    hunks = re.findall(r"^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@", diff, re.M)
    if len(files) != 1 or len(hunks) != 1:
        return None
    old_line = int(hunks[0])
    rows: list[tuple[str, str]] = []
    for ln in diff.split("\n@@", 1)[1].split("\n")[1:]:
        if ln.startswith("\\"):
            continue
        if ln[:1] in (" ", "+", "-"):
            rows.append((ln[0], ln[1:]))
        elif ln == "":
            rows.append((" ", ""))
    while rows and rows[-1] == (" ", ""):
        rows.pop()
    changed = [i for i, (t, _) in enumerate(rows) if t != " "]
    if not changed:
        return None
    lo, hi = changed[0], changed[-1]
    if not any(t == "-" for t, _ in rows[lo : hi + 1]):  # pure insertion: borrow an anchor line
        if hi + 1 < len(rows):
            hi += 1
        elif lo > 0:
            lo -= 1
        else:
            return None
    first = old_line + sum(1 for t, _ in rows[:lo] if t != "+")
    count = sum(1 for t, _ in rows[lo : hi + 1] if t != "+")
    body = "\n".join(text for t, text in rows[lo : hi + 1] if t != "-")
    return files[0], first, first + count - 1, body


def _run_setup(setup: TestSetup, sandbox: Sandbox, tree: Path) -> None:
    if setup.setup:
        r = sandbox.run(setup.setup, tree, max(setup.timeout, 600))
        if not r.passed:
            raise RuntimeError(f"setup command failed in {tree}:\n{r.output[-2000:]}")


def _context(opts: Options, repo: Path, base: str, head: str, files: dict, setup: TestSetup) -> str:
    msgs = commit_messages(repo, base, head)
    parts = []
    if opts.pr_title:
        parts.append(f"PR title: {opts.pr_title}")
    if opts.pr_body:
        parts.append(f"PR description:\n{opts.pr_body.strip()[:4000]}")
    if msgs:
        parts.append(f"Commit messages:\n{msgs[:3000]}")
    parts.append("Changed files: " + ", ".join(sorted(files)))
    parts.append(f"Tests run with: {setup.name}")
    return "\n\n".join(parts)


def _triage(raw: list[Suspicion], files: dict, cap: int) -> list[Suspicion]:
    """Drop suspicions outside the diff, merge duplicates, keep the most severe."""
    kept: list[Suspicion] = []
    for s in sorted(raw, key=lambda s: s.rank):
        if s.file not in files:
            continue
        dup = next(
            (
                k
                for k in kept
                if k.file == s.file
                and (
                    abs(k.line - s.line) <= 3
                    and difflib.SequenceMatcher(None, k.title.lower(), s.title.lower()).ratio() > 0.55
                )
            ),
            None,
        )
        if dup is None:
            kept.append(s)
    kept = kept[:cap]
    for i, s in enumerate(kept, 1):
        s.id = f"s{i}"
    return kept
