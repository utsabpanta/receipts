"""Tools the agents can call, and the loop that drives them.

Every tool is scoped to one checkout. Read tools can see the whole tree; the only
write a prover gets is "create a new test file that the runner will collect".
Nothing an agent does can touch the base checkout the judge uses.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .llm import Model, ModelRefused, ToolResult


class ToolError(Exception):
    """Raised by a handler; the message goes back to the model as an error result."""


@dataclass
class Tool:
    name: str
    description: str
    schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], str]
    terminal: bool = False

    @property
    def spec(self) -> dict[str, Any]:
        return {"name": self.name, "description": self.description, "input_schema": self.schema}


def obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": required if required is not None else list(props),
        "additionalProperties": False,
    }


S = {"type": "string"}
I = {"type": "integer"}  # noqa: E741


def safe_path(root: Path, rel: str) -> Path:
    if not isinstance(rel, str) or not rel.strip():
        raise ToolError("path must be a non-empty string")
    p = (root / rel).resolve()
    if p != root.resolve() and root.resolve() not in p.parents:
        raise ToolError(f"{rel} is outside the repository")
    return p


def read_tools(root: Path) -> list[Tool]:
    def read_file(args: dict[str, Any]) -> str:
        p = safe_path(root, args.get("path", ""))
        if not p.is_file():
            raise ToolError(f"no such file: {args.get('path')}")
        lines = p.read_text(errors="replace").splitlines()
        start = max(1, int(args.get("start_line") or 1))
        end = int(args.get("end_line") or 0) or min(len(lines), start + 399)
        end = min(end, len(lines), start + 399)
        body = "\n".join(f"{i:>5}  {lines[i - 1]}" for i in range(start, end + 1))
        more = f"\n[{len(lines) - end} more lines]" if end < len(lines) else ""
        return f"{args['path']} (lines {start}-{end} of {len(lines)})\n{body}{more}"

    def grep(args: dict[str, Any]) -> str:
        pattern = args.get("pattern", "")
        if not pattern:
            raise ToolError("pattern is required")
        cmd = ["git", "-C", str(root), "grep", "-n", "-I", "-E", "--", pattern]
        if args.get("path_glob"):
            cmd.append(args["path_glob"])
        out = subprocess.run(cmd, capture_output=True, text=True).stdout.splitlines()
        if not out:
            return "no matches"
        shown = out[:80]
        extra = f"\n[{len(out) - 80} more matches]" if len(out) > 80 else ""
        return "\n".join(shown) + extra

    def list_files(args: dict[str, Any]) -> str:
        directory = args.get("directory") or "."
        safe_path(root, directory)
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--", directory],
            capture_output=True,
            text=True,
        ).stdout.splitlines()
        shown = out[:300]
        extra = f"\n[{len(out) - 300} more files]" if len(out) > 300 else ""
        return "\n".join(shown) + extra or "no files"

    return [
        Tool(
            "read_file",
            "Read a file from the PR head, with line numbers. Reads up to 400 lines.",
            obj({"path": S, "start_line": I, "end_line": I}, ["path"]),
            read_file,
        ),
        Tool(
            "grep",
            "Search the PR head with an extended regex (git grep). Use it to find callers, "
            "definitions and existing tests.",
            obj({"pattern": S, "path_glob": S}, ["pattern"]),
            grep,
        ),
        Tool("list_files", "List tracked files under a directory.", obj({"directory": S}, []), list_files),
    ]


@dataclass
class AgentRun:
    turns: int = 0
    finished: bool = False
    refused: bool = False
    last_text: str = ""


def run_agent(
    model: Model,
    key: str,
    system: str,
    user: str,
    tools: list[Tool],
    max_turns: int,
    on_event: Callable[[str, str, dict[str, Any], str], None] | None = None,
) -> tuple[AgentRun, Any]:
    """Drive one agent until it calls a terminal tool, stops calling tools, or runs out of turns."""
    by_name = {t.name: t for t in tools}
    session = model.session(key, system, [t.spec for t in tools])
    run = AgentRun()
    content: str | list[ToolResult] = user
    nudged = False
    while run.turns < max_turns:
        run.turns += 1
        try:
            turn = session.send(content)
        except ModelRefused:
            run.refused = True
            break
        run.last_text = turn.text or run.last_text
        if not turn.tool_calls:
            if nudged:
                break
            nudged = True
            content = "Continue by calling one of your tools. Call a finishing tool when you are done."
            continue
        results: list[ToolResult] = []
        for call in turn.tool_calls:
            tool = by_name.get(call.name)
            if tool is None:
                results.append(ToolResult(call.id, f"unknown tool {call.name}", True))
                continue
            try:
                out = tool.handler(call.input)
                results.append(ToolResult(call.id, out))
                if on_event:
                    on_event(key, call.name, call.input, out)
                if tool.terminal:
                    run.finished = True
            except ToolError as exc:
                results.append(ToolResult(call.id, str(exc), True))
            except Exception as exc:  # a broken tool must not kill the review
                results.append(ToolResult(call.id, f"tool failed: {exc}", True))
        if run.finished:
            break
        content = results
    return run, session.usage
