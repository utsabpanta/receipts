"""Model backends.

Agents talk to a `Session`: send user content or tool results, get back a `Turn`
with text and tool calls. Two backends ship:

* `ClaudeModel` calls the Claude API through the official Anthropic SDK.
* `ScriptedModel` replays tool calls from a JSON script. It powers the offline
  demo and the test suite; the tools it calls still run for real.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .records import Usage

DEFAULT_MODEL = "claude-sonnet-5-5"


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class Turn:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"


@dataclass
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


class Session(Protocol):
    usage: Usage

    def send(self, content: str | list[ToolResult]) -> Turn: ...


class Model(Protocol):
    name: str

    def session(self, key: str, system: str, tools: list[dict[str, Any]]) -> Session: ...


class ModelRefused(RuntimeError):
    pass


# --------------------------------------------------------------------------- Claude


class ClaudeModel:
    """Claude through the Anthropic SDK, with prompt caching and refusal fallbacks."""

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "medium", max_tokens: int = 16000):
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("pip install anthropic") from exc
        self.name = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.client = anthropic.Anthropic(max_retries=4)

    def session(self, key: str, system: str, tools: list[dict[str, Any]]) -> ClaudeSession:
        return ClaudeSession(self, system, tools)


class ClaudeSession:
    def __init__(self, model: ClaudeModel, system: str, tools: list[dict[str, Any]]):
        self.model = model
        # The system prompt and tool list are identical for every agent of a kind,
        # so cache them: hunters and provers share one prefix across the run.
        self.system = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        self.tools = [dict(t) for t in tools]
        if self.tools:
            self.tools[-1] = {**self.tools[-1], "cache_control": {"type": "ephemeral"}}
        self.messages: list[dict[str, Any]] = []
        self.usage = Usage()

    def send(self, content: str | list[ToolResult]) -> Turn:
        if isinstance(content, str):
            blocks: Any = content
        else:
            blocks = [
                {
                    "type": "tool_result",
                    "tool_use_id": r.call_id,
                    "content": r.content,
                    "is_error": r.is_error,
                }
                for r in content
            ]
        self.messages.append({"role": "user", "content": blocks})

        resp = self.model.client.beta.messages.create(
            model=self.model.name,
            max_tokens=self.model.max_tokens,
            system=self.system,
            tools=self.tools,
            tool_choice={"type": "auto"},
            messages=self.messages,
            output_config={"effort": self.model.effort},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        # Append the content exactly as returned (thinking blocks included):
        # the history must stay append-only for multi-turn tool use.
        self.messages.append({"role": "assistant", "content": resp.content})

        u = resp.usage
        self.usage.add(
            Usage(
                input_tokens=(u.input_tokens or 0) + (u.cache_creation_input_tokens or 0),
                output_tokens=u.output_tokens or 0,
                cache_read_tokens=u.cache_read_input_tokens or 0,
                calls=1,
            )
        )

        if resp.stop_reason == "refusal":
            raise ModelRefused("the model declined this request")

        text = "".join(getattr(b, "text", "") for b in resp.content if b.type == "text")
        calls = [
            ToolCall(id=b.id, name=b.name, input=b.input if isinstance(b.input, dict) else {})
            for b in resp.content
            if b.type == "tool_use"
        ]
        return Turn(text=text, tool_calls=calls, stop_reason=resp.stop_reason or "end_turn")


# --------------------------------------------------------------------------- Scripted


class ScriptedModel:
    """Replays a script of tool calls, keyed by agent (e.g. `hunter:logic`, `prover:s2`).

    Missing keys produce an empty turn, which ends that agent with no output.
    """

    name = "scripted"

    def __init__(self, script: dict[str, list[dict[str, Any]]]):
        self.script = script
        self._lock = threading.Lock()
        self.transcript: list[tuple[str, str, Any]] = []

    @classmethod
    def from_file(cls, path: str | Path) -> ScriptedModel:
        return cls(json.loads(Path(path).read_text()))

    def session(self, key: str, system: str, tools: list[dict[str, Any]]) -> ScriptedSession:
        return ScriptedSession(self, key, list(self.script.get(key, [])))


class ScriptedSession:
    def __init__(self, model: ScriptedModel, key: str, turns: list[dict[str, Any]]):
        self.model = model
        self.key = key
        self.turns = turns
        self.usage = Usage()
        self._n = 0

    def send(self, content: str | list[ToolResult]) -> Turn:
        with self.model._lock:
            self.model.transcript.append((self.key, "in", content))
        if not self.turns:
            return Turn(stop_reason="end_turn")
        spec = self.turns.pop(0)
        calls = []
        for c in spec.get("tool_calls", []):
            self._n += 1
            calls.append(ToolCall(id=f"{self.key}-{self._n}", name=c["name"], input=c.get("input", {})))
        turn = Turn(
            text=spec.get("text", ""), tool_calls=calls, stop_reason="tool_use" if calls else "end_turn"
        )
        with self.model._lock:
            self.model.transcript.append((self.key, "out", spec))
        return turn
