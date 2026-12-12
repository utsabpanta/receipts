"""Command line: `receipts review`, `receipts demo`, `receipts doctor`."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import __version__, report
from .config import detect
from .gitutil import merge_base, parse_diff, resolve, unified_diff
from .llm import DEFAULT_MODEL, ClaudeModel, ScriptedModel
from .pipeline import DEFAULT_LENSES, Options, Progress, review
from .records import Finding, Status, Suspicion
from .runner import Sandbox

QUIET_TOOLS = {"read_file", "grep", "list_files", "finish", "report_suspicion", "verdict"}


class TerminalProgress(Progress):
    """Live, line-by-line progress on stderr."""

    def __init__(self, color: bool, pace: float = 0.0, verbose: bool = False):
        self.c = report.Ansi(color)
        self.pace = pace
        self.verbose = verbose
        self.t0 = time.monotonic()
        self.lock = threading.Lock()

    def _p(self, text: str) -> None:
        with self.lock:
            stamp = self.c("2", f"{time.monotonic() - self.t0:5.1f}s ")
            print(stamp + text, file=sys.stderr, flush=True)
            if self.pace:
                time.sleep(self.pace)

    def stage(self, name: str, detail: str = "") -> None:
        self._p(self.c("1;35", f"▸ {name:<11}") + self.c("2", detail))

    def suspicion(self, s: Suspicion) -> None:
        sev = {"critical": "1;31", "high": "31", "medium": "33", "low": "2"}.get(s.severity, "2")
        self._p(
            f"  🔎 {self.c('1', s.id)} {self.c(sev, f'{s.severity:<6}')} {s.title}  "
            + self.c("2", f"{s.file}:{s.line}")
        )

    def tool(self, agent: str, tool: str, args: dict, result: str) -> None:
        if tool in QUIET_TOOLS and not self.verbose:
            return
        who = agent.split(":", 1)[-1]
        if tool == "write_test":
            self._p(f"     {self.c('1', who)} writes {self.c('36', args.get('path', ''))}")
        elif tool == "run_test":
            failed = "FAILED" in result.splitlines()[0] if result else False
            word = self.c("31", "fails on PR") if failed else self.c("32", "passes on PR")
            self._p(f"     {self.c('1', who)} runs it: {word}")
        elif tool == "submit_proof":
            self._p(f"     {self.c('1', who)} submits the test for judging")
        elif tool == "give_up":
            self._p(f"     {self.c('1', who)} gives up: " + self.c("2", args.get("reason", "")))
        elif tool == "propose_edit":
            self._p(f"     {self.c('1', who)} edits {args.get('path', '')}")
        elif tool == "submit_fix":
            self._p(f"     {self.c('1', who)} submits a fix")
        else:
            self._p(self.c("2", f"     {who} {tool}"))

    def verdict(self, f: Finding) -> None:
        colors = {
            Status.PROVEN: "1;31",
            Status.PROVEN_NEW_CODE: "1;31",
            Status.INTENDED: "33",
            Status.PRE_EXISTING: "33",
        }
        col = colors.get(f.status, "2")
        why = f.advocate if f.status is Status.INTENDED and f.advocate else f.reason
        self._p(
            f"  {report.ICON[f.status]} {self.c('1', f.suspicion.id)} "
            + self.c(col, report.LABEL[f.status])
            + self.c("2", f"  {why}")
        )

    def fixed(self, f: Finding) -> None:
        self._p(
            f"  🔧 {self.c('1', f.suspicion.id)} " + self.c("32", "fix verified: the receipt test now passes")
        )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="receipts",
        description="Agentic code review that only comments when a failing test proves the bug.",
    )
    p.add_argument("--version", action="version", version=f"receipts {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("review", help="review the changes between two git refs")
    r.add_argument(
        "--base",
        default=os.environ.get("RECEIPTS_BASE", "origin/main"),
        help="base ref to compare against (default: origin/main)",
    )
    r.add_argument("--head", default="HEAD")
    r.add_argument("--repo", default=".")
    r.add_argument(
        "--format", choices=["terminal", "markdown", "json", "sarif", "github"], default="terminal"
    )
    r.add_argument("--output", "-o", help="write the report to a file instead of stdout")
    r.add_argument("--model", default=os.environ.get("RECEIPTS_MODEL", DEFAULT_MODEL))
    r.add_argument(
        "--effort",
        default=os.environ.get("RECEIPTS_EFFORT", "medium"),
        choices=["low", "medium", "high", "xhigh", "max"],
    )
    r.add_argument(
        "--lenses",
        default=",".join(DEFAULT_LENSES),
        help="comma-separated hunter lenses (default: %(default)s)",
    )
    r.add_argument("--max-suspicions", type=int, default=12)
    r.add_argument("--parallel", type=int, default=4)
    r.add_argument(
        "--suggest-fixes",
        action="store_true",
        help="propose a fix for each proven bug, kept only if the receipt test then passes",
    )
    r.add_argument("--no-advocate", action="store_true", help="skip the check for intended behaviour changes")
    r.add_argument("--sandbox", choices=["local", "docker"], default="local")
    r.add_argument("--image", default="python:3.12-slim", help="image for --sandbox docker")
    r.add_argument("--pr-title", default="")
    r.add_argument("--pr-body", default="")
    r.add_argument("--script", help="replay a scripted model from JSON instead of calling Claude")
    r.add_argument("--fail-on-findings", action="store_true", help="exit 1 if a bug is proven")
    r.add_argument("--verbose", "-v", action="store_true")

    d = sub.add_parser("demo", help="run an offline demo on a built-in repo (no API key needed)")
    d.add_argument("--no-fixes", action="store_true")
    d.add_argument("--pace", type=float, default=0.0, help="pause between progress lines (for recordings)")
    d.add_argument("--keep", action="store_true", help="keep the demo repository and print its path")
    d.add_argument("--format", choices=["terminal", "markdown", "json", "sarif"], default="terminal")

    doc = sub.add_parser("doctor", help="show what receipts would detect in a repository")
    doc.add_argument("--repo", default=".")
    doc.add_argument("--base", default="origin/main")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "demo":
        return _demo(args)
    if args.cmd == "doctor":
        return _doctor(args)
    return _review(args)


def _emit(text: str, output: str | None) -> None:
    if output:
        Path(output).write_text(text)
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _render(rev, fmt: str, base_label: str) -> str:
    if fmt == "markdown":
        return report.summary_markdown(rev, base_label)
    if fmt == "json":
        return report.to_json(rev)
    if fmt == "sarif":
        return report.to_sarif(rev)
    return report.terminal(rev)


def _review(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    color = report.use_color(sys.stderr)
    pr = None
    if args.format == "github":
        from . import github

        pr = github.from_event()
        if pr is None:
            print("receipts: --format github needs a pull_request event (GITHUB_EVENT_PATH)", file=sys.stderr)
            return 2
        args.base, args.head = pr.base_sha, pr.head_sha
        args.pr_title = args.pr_title or pr.title
        args.pr_body = args.pr_body or pr.body

    if args.script:
        model = ScriptedModel.from_file(args.script)
    else:
        model = ClaudeModel(args.model, effort=args.effort)

    opts = Options(
        base=args.base,
        head=args.head,
        lenses=[x.strip() for x in args.lenses.split(",") if x.strip()],
        max_suspicions=args.max_suspicions,
        parallel=args.parallel,
        suggest_fixes=args.suggest_fixes,
        advocate=not args.no_advocate,
        sandbox=Sandbox(args.sandbox, args.image),
        pr_title=args.pr_title,
        pr_body=args.pr_body,
    )
    rev = review(repo, model, opts, TerminalProgress(color, verbose=args.verbose))

    if args.format == "github":
        from . import github

        assert pr is not None
        token = os.environ.get("GITHUB_TOKEN", "")
        files = parse_diff(unified_diff(repo, rev.base, rev.head))
        url = github.post(rev, pr, files, token) if token else ""
        md = report.summary_markdown(rev, pr.base_ref)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
                fh.write(md + "\n")
        print(report.terminal(rev, color=False))
        if url:
            print(f"posted: {url}")
    else:
        _emit(_render(rev, args.format, args.base), args.output)
    return 1 if args.fail_on_findings and rev.posted else 0


def _demo(args: argparse.Namespace) -> int:
    from . import demo

    color = report.use_color(sys.stderr)
    tmp = Path(tempfile.mkdtemp(prefix="receipts-demo-"))
    repo = tmp / "shop"
    base, head = demo.build_repo(repo)
    c = report.Ansi(color)
    print(
        c("1", "receipts demo") + c("2", f"  a scripted model reviews a real PR in {repo}"), file=sys.stderr
    )
    print(c("2", f'PR: "{demo.PR_TITLE}"\n'), file=sys.stderr)
    opts = Options(
        base=base,
        head=head,
        suggest_fixes=not args.no_fixes,
        parallel=1,
        pr_title=demo.PR_TITLE,
        pr_body=demo.PR_BODY,
    )
    rev = review(repo, ScriptedModel(demo.SCRIPT), opts, TerminalProgress(color, pace=args.pace))
    out = _render(rev, args.format, base) if args.format != "terminal" else report.terminal(rev, color)
    sys.stdout.write(out if out.endswith("\n") else out + "\n")
    if args.keep:
        print(f"demo repo kept at {repo}", file=sys.stderr)
    else:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
    return 0


def _doctor(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    setup = detect(repo)
    print(f"repository   {repo}")
    print(f"test runner  {setup.name}")
    print(f"command      {setup.command}")
    print(f"repro tests  {setup.example_path('s1')}  (must match {', '.join(setup.patterns)})")
    if setup.setup:
        print(f"setup        {setup.setup}")
    try:
        head = resolve(repo, "HEAD")
        base = merge_base(repo, resolve(repo, args.base), head)
        files = parse_diff(unified_diff(repo, base, head))
        print(f"diff         {len(files)} changed files vs {args.base}")
    except Exception as exc:  # noqa: BLE001
        print(f"diff         unavailable ({exc})")
    key = "set" if os.environ.get("ANTHROPIC_API_KEY") else "not set (needed for `receipts review`)"
    print(f"api key      {key}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
