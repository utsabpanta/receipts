"""Render a Review as terminal text, Markdown, JSON or SARIF."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .records import Finding, Review, Status

ICON = {
    Status.PROVEN: "🧾",
    Status.PROVEN_NEW_CODE: "🧾",
    Status.PRE_EXISTING: "🕰️",
    Status.INTENDED: "🤝",
    Status.UNPROVEN: "🗑️",
    Status.FLAKY: "🎲",
    Status.INVALID: "🚫",
}
LABEL = {
    Status.PROVEN: "proven regression",
    Status.PROVEN_NEW_CODE: "proven bug in new code",
    Status.PRE_EXISTING: "real, but already on base",
    Status.INTENDED: "proven, but intended",
    Status.UNPROVEN: "discarded: not reproducible",
    Status.FLAKY: "discarded: flaky",
    Status.INVALID: "discarded: broken test",
}


def lang_of(path: str) -> str:
    ext = Path(path).suffix.lstrip(".")
    return {
        "py": "python",
        "js": "javascript",
        "mjs": "javascript",
        "ts": "typescript",
        "go": "go",
        "rb": "ruby",
        "rs": "rust",
    }.get(ext, ext)


def failure_excerpt(output: str, lines: int = 25) -> str:
    rows = [r for r in output.strip().splitlines() if r.strip()]
    # Prefer the part of the output that explains the failure.
    for i, r in enumerate(rows):
        if r.lstrip().startswith(("E ", ">", "AssertionError", "assert", "FAIL", "Error:", "--- FAIL")):
            return "\n".join(rows[max(0, i - 3) : i - 3 + lines])
    return "\n".join(rows[-lines:])


def usage_line(review: Review) -> str:
    u = review.usage
    if not u.calls:
        return "scripted model, no API calls"
    return (
        f"{u.calls} model calls · {u.input_tokens + u.cache_read_tokens:,} input "
        f"({u.cache_read_tokens:,} cached) / {u.output_tokens:,} output tokens"
    )


def ledger_line(review: Review) -> str:
    d = review.to_dict()["ledger"]
    return (
        f"{d['suspicions']} suspicions → {d['reproduced']} reproduced → "
        f"{d['posted']} proven bug{'s' if d['posted'] != 1 else ''} posted"
    )


# ----------------------------------------------------------------------------- markdown


def finding_markdown(f: Finding, base_label: str, inline: bool = False, suggestion: bool = True) -> str:
    s, p = f.suspicion, f.proof
    assert p is not None
    head_word = "Proven bug in new code" if f.status is Status.PROVEN_NEW_CODE else "Proven regression"
    out = []
    title = f"**🧾 {head_word}: {s.title}**" if inline else f"### 🧾 {s.title}"
    out.append(title)
    meta = f"`{s.file}:{s.line}` · {s.lens} · {s.severity}"
    out.append(meta if inline else f"{meta} · {LABEL[f.status]}")
    out.append("")
    out.append(s.claim)
    out.append("")
    if f.status is Status.PROVEN:
        out.append(f"**Receipt:** this test fails on this PR and passes on `{base_label}`.")
    else:
        out.append("**Receipt:** this test fails on this PR. The code it exercises is new here.")
    if p.expectation_source:
        out.append(f"Expected behaviour comes from: {p.expectation_source}.")
    out.append("")
    out.append(f"<details open><summary><code>{p.test_path}</code></summary>\n")
    out.append(f"```{lang_of(p.test_path)}\n{p.test_code.rstrip()}\n```\n</details>\n")
    if f.head:
        out.append("<details><summary>Output on this PR (fails)</summary>\n")
        out.append(f"```\n{failure_excerpt(f.head.output)}\n```\n</details>\n")
    if f.base and f.status is Status.PROVEN:
        out.append(f"<details><summary>Output on {base_label} (passes)</summary>\n")
        out.append(f"```\n{failure_excerpt(f.base.output, 8)}\n```\n</details>\n")
    if f.fix and f.fix.verified:
        out.append("**Suggested fix** (verified: the receipt test passes with it applied)\n")
        if inline and suggestion and f.fix.suggestion is not None:
            out.append(f"```suggestion\n{f.fix.suggestion}\n```")
        else:
            out.append(f"```diff\n{f.fix.diff.rstrip()}\n```")
    if f.head:
        out.append(
            f"\n<sub>Reproduce: save the test above on this branch and run "
            f"`{pretty_cmd(f.head.command)}`.</sub>"
        )
    return "\n".join(out)


def pretty_cmd(command: str) -> str:
    """Hide the absolute interpreter path: `/opt/x/bin/python -m pytest` -> `python -m pytest`."""
    first, _, rest = command.partition(" ")
    if "/" in first and Path(first).name.startswith("python"):
        first = "python"
    return f"{first} {rest}".strip()


def summary_markdown(review: Review, base_label: str = "base", details: list[Finding] | None = None) -> str:
    """`details`: findings to write out in full (default: every posted one)."""
    posted = review.posted
    details = posted if details is None else details
    out = ["<!-- receipts:summary -->", "## 🧾 receipts"]
    if posted:
        out.append(
            f"**{len(posted)} proven bug{'s' if len(posted) != 1 else ''}.** "
            "Each one comes with a test that fails on this PR."
        )
    else:
        out.append("**No proven bugs.** Every suspicion was tested, and none could be reproduced.")
    out.append("")
    out.append(f"`{ledger_line(review)}` · nothing is posted without a failing test")
    out.append("")
    rows = sorted(review.findings, key=lambda f: (not f.status.posted, f.suspicion.id))
    if rows:
        out.append("| | Suspicion | Verdict |")
        out.append("|---|---|---|")
        for f in rows:
            loc = f"`{f.suspicion.file}:{f.suspicion.line}`"
            why = f.advocate if f.status is Status.INTENDED and f.advocate else f.reason
            out.append(
                f"| {ICON[f.status]} | {_cell(f.suspicion.title)} {loc} | "
                f"**{LABEL[f.status]}**. {_cell(why)} |"
            )
    for f in details:
        out.append("\n---\n")
        out.append(finding_markdown(f, base_label))
    pre = [f for f in review.findings if f.status is Status.PRE_EXISTING]
    if pre:
        out.append(
            f"\n<details><summary>🕰️ Real bugs that were already on the base branch ({len(pre)})</summary>\n"
        )
        for f in pre:
            out.append(
                f"- **{f.suspicion.title}** `{f.suspicion.file}:{f.suspicion.line}`: {f.suspicion.claim}"
            )
        out.append("\n</details>")
    out.append(
        f"\n<sub>{review.test_runner} · {usage_line(review)} · {review.duration:.0f}s · "
        f'<a href="https://github.com/utsabpanta/receipts">receipts</a></sub>'
    )
    return "\n".join(out)


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


# ----------------------------------------------------------------------------- terminal


class Ansi:
    def __init__(self, enabled: bool):
        self.on = enabled

    def __call__(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.on else text


def use_color(stream=sys.stdout) -> bool:
    return stream.isatty() and "NO_COLOR" not in os.environ or os.environ.get("FORCE_COLOR") == "1"


def terminal(review: Review, color: bool | None = None) -> str:
    c = Ansi(use_color() if color is None else color)
    out = [
        "",
        c("1", "🧾 receipts") + c("2", f"  {review.base[:7]}..{review.head[:7]}  ({review.test_runner})"),
        "",
    ]
    for f in review.posted:
        s, p = f.suspicion, f.proof
        assert p is not None
        tag = "PROVEN REGRESSION" if f.status is Status.PROVEN else "PROVEN BUG (new code)"
        out.append(c("1;31", f"  ✗ {tag}") + c("1", f"  {s.title}"))
        out.append(c("2", f"    {s.file}:{s.line} · {s.lens} · {s.severity}"))
        out.append(f"    {s.claim}")
        out.append(c("2", f"    receipt: {p.test_path}"))
        for line in p.test_code.rstrip().splitlines():
            out.append(c("36", f"      │ {line}"))
        if f.head:
            out.append(c("2", "    on this PR:"))
            for line in failure_excerpt(f.head.output, 6).splitlines():
                out.append(c("31", f"      │ {line}"))
        if f.status is Status.PROVEN:
            out.append(c("32", "    on base: passes"))
        if f.fix:
            out.append(c("32", "    verified fix:"))
            for line in f.fix.diff.splitlines():
                if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
                    out.append(c("32" if line.startswith("+") else "31", f"      │ {line}"))
        out.append("")
    others = [f for f in review.findings if not f.status.posted]
    if others:
        out.append(c("2", "  not posted:"))
        for f in others:
            why = f.advocate if f.status is Status.INTENDED and f.advocate else f.reason
            out.append(c("2", f"    {ICON[f.status]} {f.suspicion.title}  →  {LABEL[f.status]} ({why})"))
        out.append("")
    out.append(c("1", f"  {ledger_line(review)}"))
    out.append(c("2", f"  {usage_line(review)} · {review.duration:.1f}s"))
    out.append("")
    return "\n".join(out)


# ----------------------------------------------------------------------------- machine formats


def to_json(review: Review) -> str:
    return json.dumps(review.to_dict(), indent=2)


def to_sarif(review: Review) -> str:
    rules = sorted({f.suspicion.lens for f in review.posted})
    results = []
    for f in review.posted:
        s = f.suspicion
        results.append(
            {
                "ruleId": s.lens,
                "level": "error" if s.severity in ("critical", "high") else "warning",
                "message": {
                    "text": f"{s.title}. {s.claim} (receipt: {f.proof.test_path if f.proof else ''})"
                },
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": s.file},
                            "region": {"startLine": max(1, s.line)},
                        }
                    }
                ],
                "properties": {"status": f.status.value, "receipt": f.proof.test_code if f.proof else None},
            }
        )
    return json.dumps(
        {
            "version": "2.1.0",
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "receipts",
                            "informationUri": "https://github.com/utsabpanta/receipts",
                            "rules": [{"id": r, "name": r} for r in rules],
                        }
                    },
                    "results": results,
                }
            ],
        },
        indent=2,
    )
