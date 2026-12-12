"""Plain data types shared by every stage of the pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Status(str, Enum):
    """What the deterministic judge concluded about one suspicion."""

    PROVEN = "proven"
    """The repro test fails on the PR head and passes on the base: a regression."""

    PROVEN_NEW_CODE = "proven_new_code"
    """The repro test fails on head; on base the code under test does not exist yet."""

    PRE_EXISTING = "pre_existing"
    """The repro test fails on base too. Real, but not introduced by this PR."""

    INTENDED = "intended"
    """Proven behaviour change, but the PR clearly meant to make it."""

    UNPROVEN = "unproven"
    """The prover could not write a test that fails on head. Never posted."""

    FLAKY = "flaky"
    """The test failed once and passed once on the same code. Never posted."""

    INVALID = "invalid"
    """The test itself is broken (syntax, collection, fixture error). Never posted."""

    @property
    def posted(self) -> bool:
        return self in (Status.PROVEN, Status.PROVEN_NEW_CODE)


SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


@dataclass
class Suspicion:
    """A hypothesis from a hunter. Cheap, and usually wrong: that is fine."""

    lens: str
    title: str
    file: str
    line: int
    claim: str
    trigger: str
    severity: str = "medium"
    id: str = ""

    @property
    def rank(self) -> int:
        return SEVERITY_RANK.get(self.severity, 2)


@dataclass
class RunResult:
    command: str
    exit_code: int
    output: str
    duration: float
    timed_out: bool = False

    @property
    def passed(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


@dataclass
class Proof:
    """What a prover hands to the judge."""

    suspicion_id: str
    test_path: str
    test_code: str
    expectation: str
    expectation_source: str
    test_runs: int = 0


@dataclass
class Fix:
    diff: str
    files: list[str]
    verified: bool
    suggestion: str | None = None
    """A GitHub ```suggestion block body, when the fix is one contiguous hunk."""
    suggestion_start: int | None = None
    suggestion_end: int | None = None


@dataclass
class Finding:
    suspicion: Suspicion
    status: Status
    reason: str
    proof: Proof | None = None
    head: RunResult | None = None
    base: RunResult | None = None
    fix: Fix | None = None
    advocate: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    calls: int = 0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.calls += other.calls


@dataclass
class Review:
    base: str
    head: str
    findings: list[Finding] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    duration: float = 0.0
    test_runner: str = ""

    @property
    def posted(self) -> list[Finding]:
        return sorted(
            (f for f in self.findings if f.status.posted),
            key=lambda f: (
                f.suspicion.rank,
                int(f.suspicion.id[1:] or 0) if f.suspicion.id[1:].isdigit() else 0,
            ),
        )

    def count(self, *statuses: Status) -> int:
        return sum(1 for f in self.findings if f.status in statuses)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base": self.base,
            "head": self.head,
            "test_runner": self.test_runner,
            "duration_seconds": round(self.duration, 2),
            "usage": asdict(self.usage),
            "ledger": {
                "suspicions": len(self.findings),
                "reproduced": self.count(
                    Status.PROVEN, Status.PROVEN_NEW_CODE, Status.PRE_EXISTING, Status.INTENDED
                ),
                "posted": len(self.posted),
                "intended": self.count(Status.INTENDED),
                "pre_existing": self.count(Status.PRE_EXISTING),
                "discarded": self.count(Status.UNPROVEN, Status.FLAKY, Status.INVALID),
            },
            "findings": [f.to_dict() for f in self.findings],
        }
