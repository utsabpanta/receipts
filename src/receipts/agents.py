"""The four agents: hunters suspect, provers prove, the advocate vetoes, fixers repair.

Models only ever narrow the result. A hunter's suspicion is worth nothing until a
prover's test convinces the deterministic judge (see `verify.py`), and the advocate
can veto a proven finding but never promote an unproven one.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import prompts
from .config import TestSetup
from .gitutil import file_exists_at
from .llm import Model
from .records import Proof, RunResult, Suspicion, Usage
from .runner import Sandbox
from .tools import S, Tool, ToolError, obj, read_tools, run_agent, safe_path

EventFn = Callable[[str, str, dict[str, Any], str], None]


# ----------------------------------------------------------------------------- hunters


def hunt(
    model: Model,
    lens: str,
    head_tree: Path,
    diff: str,
    context: str,
    max_turns: int = 20,
    on_event: EventFn | None = None,
) -> tuple[list[Suspicion], Usage]:
    found: list[Suspicion] = []

    def report(args: dict[str, Any]) -> str:
        try:
            s = Suspicion(
                lens=lens,
                title=str(args["title"]).strip()[:140],
                file=str(args["file"]).strip(),
                line=int(args["line"]),
                claim=str(args["claim"]).strip(),
                trigger=str(args["trigger"]).strip(),
                severity=str(args.get("severity", "medium")).lower(),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolError(f"invalid suspicion: {exc}") from exc
        safe_path(head_tree, s.file)
        found.append(s)
        return f"recorded suspicion #{len(found)}"

    tools = [
        *read_tools(head_tree),
        Tool(
            "report_suspicion",
            "Record one suspected bug that a test could demonstrate.",
            obj(
                {
                    "title": S,
                    "file": S,
                    "line": {"type": "integer"},
                    "claim": {
                        "type": "string",
                        "description": "What goes wrong, and what should happen instead.",
                    },
                    "trigger": {"type": "string", "description": "The exact input or steps that expose it."},
                    "severity": {"type": "string", "enum": ["critical", "high", "medium", "low"]},
                }
            ),
            report,
        ),
        Tool(
            "finish",
            "Call when you have reported every suspicion worth proving.",
            obj({"summary": S}, []),
            lambda a: "done",
            terminal=True,
        ),
    ]
    system = prompts.HUNTER.format(lens_description=prompts.LENSES.get(lens, lens))
    user = f"{context}\n\n<diff>\n{diff}\n</diff>"
    _, usage = run_agent(model, f"hunter:{lens}", system, user, tools, max_turns, on_event)
    return found, usage


# ----------------------------------------------------------------------------- prover


@dataclass
class ProverOutcome:
    proof: Proof | None
    gave_up: str | None
    usage: Usage
    last_run: RunResult | None


def prove(
    model: Model,
    suspicion: Suspicion,
    head_tree: Path,
    head_sha: str,
    repo: Path,
    setup: TestSetup,
    sandbox: Sandbox,
    diff: str,
    max_turns: int = 16,
    max_runs: int = 5,
    on_event: EventFn | None = None,
) -> ProverOutcome:
    marker = f"receipts_{suspicion.id}"
    state: dict[str, Any] = {"path": None, "runs": 0, "proof": None, "gave_up": None, "last": None}

    def write_test(args: dict[str, Any]) -> str:
        rel = str(args.get("path", "")).strip()
        if rel.startswith("./"):
            rel = rel[2:]
        code = args.get("content", "")
        if marker not in Path(rel).name:
            raise ToolError(f"the file name must contain '{marker}', e.g. {setup.example_path(suspicion.id)}")
        if not setup.accepts(rel):
            raise ToolError(f"{rel} would not be collected; match one of {setup.patterns}")
        if file_exists_at(repo, head_sha, rel):
            raise ToolError("that file already exists in the PR; write a new file")
        if state["path"] and state["path"] != rel:
            raise ToolError(f"you already started {state['path']}; keep editing that file")
        target = safe_path(head_tree, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(code)
        state["path"] = rel
        return f"wrote {rel} ({len(code.splitlines())} lines)"

    def run_test(args: dict[str, Any]) -> str:
        if not state["path"]:
            raise ToolError("write_test first")
        if state["runs"] >= max_runs:
            raise ToolError("test run budget used up; submit_proof or give_up now")
        state["runs"] += 1
        result = sandbox.run(setup.render(state["path"]), head_tree, setup.timeout)
        state["last"] = result
        verdict = "PASSED (the bug did not show up)" if result.passed else "FAILED"
        return f"exit code {result.exit_code}: {verdict}\n{result.output}"

    def submit(args: dict[str, Any]) -> str:
        if not state["path"]:
            raise ToolError("write_test first")
        state["proof"] = Proof(
            suspicion_id=suspicion.id,
            test_path=state["path"],
            test_code=(head_tree / state["path"]).read_text(),
            expectation=str(args.get("expectation", "")),
            expectation_source=str(args.get("expectation_source", "")),
            test_runs=state["runs"],
        )
        return "submitted for judging"

    def give_up(args: dict[str, Any]) -> str:
        state["gave_up"] = str(args.get("reason", "")) or "could not reproduce"
        return "noted"

    tools = [
        *read_tools(head_tree),
        Tool(
            "write_test",
            "Create (or overwrite) your one repro test file.",
            obj({"path": S, "content": S}),
            write_test,
        ),
        Tool("run_test", "Run your test file against the PR head and see the output.", obj({}, []), run_test),
        Tool(
            "submit_proof",
            "Submit the test once it fails on the PR head for the claimed reason.",
            obj(
                {
                    "expectation": {"type": "string", "description": "What correct code would do."},
                    "expectation_source": {
                        "type": "string",
                        "description": "Where that expectation comes from.",
                    },
                }
            ),
            submit,
            terminal=True,
        ),
        Tool(
            "give_up",
            "Stop: the suspicion could not be reproduced.",
            obj({"reason": S}),
            give_up,
            terminal=True,
        ),
    ]
    system = prompts.PROVER.format(
        patterns=", ".join(setup.patterns),
        marker=marker,
        example=setup.example_path(suspicion.id),
        runner_notes=" ".join(setup.notes),
    )
    user = (
        f"Suspected bug ({suspicion.lens}, {suspicion.severity}): {suspicion.title}\n"
        f"Location: {suspicion.file}:{suspicion.line}\n"
        f"Claim: {suspicion.claim}\nTrigger: {suspicion.trigger}\n\n"
        f"Test runner: {setup.name} (`{setup.command}`)\n\n<diff>\n{diff}\n</diff>"
    )
    run, usage = run_agent(model, f"prover:{suspicion.id}", system, user, tools, max_turns, on_event)
    gave_up = state["gave_up"]
    if state["proof"] is None and gave_up is None:
        gave_up = "refused" if run.refused else "ran out of turns without a failing test"
    return ProverOutcome(state["proof"], gave_up, usage, state["last"])


# ----------------------------------------------------------------------------- advocate


def advocate(
    model: Model,
    suspicion: Suspicion,
    proof: Proof,
    new_code: bool,
    head_out: str,
    pr_context: str,
    diff: str,
    head_tree: Path,
    on_event: EventFn | None = None,
) -> tuple[str | None, Usage]:
    """Return a reason if the change looks intended (a veto), else None."""
    decision: dict[str, Any] = {}

    def verdict(args: dict[str, Any]) -> str:
        decision["intended"] = bool(args.get("intended"))
        decision["reason"] = str(args.get("reason", ""))
        return "recorded"

    tools = [
        *read_tools(head_tree),
        Tool(
            "verdict",
            "Record whether the proven change was clearly intended by the author.",
            obj({"intended": {"type": "boolean"}, "reason": S}),
            verdict,
            terminal=True,
        ),
    ]
    kind = (
        "code that is new in this PR" if new_code else "a behaviour change (passes on base, fails on the PR)"
    )
    user = (
        f"{pr_context}\n\nProven: {kind}\nClaim: {suspicion.claim}\n"
        f"Expectation: {proof.expectation} (source: {proof.expectation_source})\n\n"
        f'<test path="{proof.test_path}">\n{proof.test_code}\n</test>\n\n'
        f"<failure_on_pr>\n{head_out[-3000:]}\n</failure_on_pr>\n\n<diff>\n{diff}\n</diff>"
    )
    _, usage = run_agent(model, f"advocate:{suspicion.id}", prompts.ADVOCATE, user, tools, 8, on_event)
    if decision.get("intended"):
        return decision.get("reason") or "the author appears to have intended this change", usage
    return None, usage


# ----------------------------------------------------------------------------- fixer


def fix(
    model: Model,
    suspicion: Suspicion,
    proof: Proof,
    fix_tree: Path,
    setup: TestSetup,
    sandbox: Sandbox,
    on_event: EventFn | None = None,
    editable: set[str] | None = None,
) -> tuple[str | None, Usage]:
    """Try to make the repro test pass. Returns the git diff of the fix, or None.

    `editable` limits edits to these paths (the files the PR changed).
    """
    (fix_tree / proof.test_path).parent.mkdir(parents=True, exist_ok=True)
    (fix_tree / proof.test_path).write_text(proof.test_code)
    state: dict[str, Any] = {"submitted": False, "runs": 0}

    def propose_edit(args: dict[str, Any]) -> str:
        rel = str(args.get("path", ""))
        if rel == proof.test_path or setup.accepts(rel):
            raise ToolError("edit the source code, not tests")
        if editable is not None and rel not in editable:
            raise ToolError("only files changed by this PR can be edited: " + ", ".join(sorted(editable)))
        p = safe_path(fix_tree, rel)
        if not p.is_file():
            raise ToolError(f"no such file: {rel}")
        text = p.read_text()
        old, new = args.get("old", ""), args.get("new", "")
        if not old or text.count(old) != 1:
            raise ToolError("`old` must appear exactly once in the file")
        p.write_text(text.replace(old, new, 1))
        return "edited"

    def run_test(args: dict[str, Any]) -> str:
        state["runs"] += 1
        if state["runs"] > 6:
            raise ToolError("run budget used up")
        r = sandbox.run(setup.render(proof.test_path), fix_tree, setup.timeout)
        return f"exit code {r.exit_code}: {'PASSED' if r.passed else 'FAILED'}\n{r.output}"

    def submit(args: dict[str, Any]) -> str:
        state["submitted"] = True
        return "submitted"

    tools = [
        *read_tools(fix_tree),
        Tool(
            "propose_edit",
            "Replace one exact snippet in a source file.",
            obj({"path": S, "old": S, "new": S}),
            propose_edit,
        ),
        Tool("run_test", "Run the repro test against your edited code.", obj({}, []), run_test),
        Tool("submit_fix", "Submit once the repro test passes.", obj({}, []), submit, terminal=True),
        Tool("give_up", "Stop without a fix.", obj({"reason": S}), lambda a: "noted", terminal=True),
    ]
    user = (
        f"Bug: {suspicion.title}\nClaim: {suspicion.claim}\nExpected: {proof.expectation}\n\n"
        f'<test path="{proof.test_path}">\n{proof.test_code}\n</test>'
    )
    _, usage = run_agent(model, f"fixer:{suspicion.id}", prompts.FIXER, user, tools, 12, on_event)
    if not state["submitted"]:
        return None, usage
    (fix_tree / proof.test_path).unlink(missing_ok=True)
    diff = subprocess.run(
        ["git", "-C", str(fix_tree), "diff", "--no-color"], capture_output=True, text=True
    ).stdout
    return (diff or None), usage
