"""Test-runner detection and the optional `.receipts.toml` override."""

from __future__ import annotations

import fnmatch
import json
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib


@dataclass
class TestSetup:
    """How to run one repro test file in this repository."""

    name: str
    command: str
    """Shell template. `{file}` is the test path, `{dir}` its directory, both repo-relative."""
    patterns: list[str]
    """Globs a repro test's path must match, so it is collected by the runner."""
    test_dir: str
    language: str
    setup: str | None = None
    """Optional command run once in every fresh worktree (e.g. `npm ci`)."""
    timeout: int = 120
    notes: list[str] = field(default_factory=list)

    def render(self, test_path: str) -> str:
        directory = str(Path(test_path).parent) or "."
        return self.command.format(file=test_path, dir=directory)

    def accepts(self, test_path: str) -> bool:
        name = Path(test_path).name
        return any(fnmatch.fnmatch(test_path, p) or fnmatch.fnmatch(name, p) for p in self.patterns)

    def example_path(self, sid: str) -> str:
        stem = f"receipts_{sid}"
        if self.language == "python":
            name = f"test_{stem}.py"
        elif self.language == "go":
            name = f"{stem}_test.go"
        else:
            name = f"{stem}.test.js"
        return f"{self.test_dir}/{name}" if self.test_dir not in ("", ".") else name


def _python() -> str:
    return shutil.which("python") or shutil.which("python3") or sys.executable


def detect(repo: Path) -> TestSetup:
    """Pick a test runner from config, then from the repository's own files."""
    configured = _from_config(repo)
    if configured:
        return configured

    if (repo / "go.mod").exists():
        return TestSetup(
            name="go test",
            command="go test -count=1 -run '^TestReceipts' ./{dir}",
            patterns=["*_test.go"],
            test_dir=".",
            language="go",
            notes=["Repro test functions must be named TestReceipts*."],
        )

    pkg = repo / "package.json"
    if pkg.exists():
        try:
            data = json.loads(pkg.read_text())
        except json.JSONDecodeError:
            data = {}
        deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
        test_dir = next((d for d in ("test", "tests", "__tests__") if (repo / d).is_dir()), ".")
        if "vitest" in deps:
            return TestSetup(
                "vitest", "npx vitest run {file}", ["*.test.*", "*.spec.*"], test_dir, "javascript"
            )
        if "jest" in deps:
            return TestSetup(
                "jest", "npx jest --runTestsByPath {file}", ["*.test.*", "*.spec.*"], test_dir, "javascript"
            )
        return TestSetup(
            "node --test", "node --test {file}", ["*.test.*", "*.spec.*"], test_dir, "javascript"
        )

    python_markers = ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", "tox.ini")
    if any((repo / m).exists() for m in python_markers) or any(repo.rglob("test_*.py")):
        test_dir = "tests" if (repo / "tests").is_dir() else ("test" if (repo / "test").is_dir() else ".")
        return TestSetup(
            name="pytest",
            command=f"{_python()} -m pytest -q -p no:cacheprovider {{file}}",
            patterns=["test_*.py", "*_test.py"],
            test_dir=test_dir,
            language="python",
        )

    raise ValueError(
        "Could not detect a test runner. Add a .receipts.toml with a [test] command; see the README."
    )


def _from_config(repo: Path) -> TestSetup | None:
    path = repo / ".receipts.toml"
    if not path.exists():
        return None
    data = tomllib.loads(path.read_text()).get("test", {})
    if "command" not in data:
        return None
    language = data.get("language", "python")
    return TestSetup(
        name="custom",
        command=data["command"],
        patterns=list(data.get("patterns", ["test_*.py", "*_test.py", "*.test.*", "*_test.go"])),
        test_dir=data.get("dir", "tests"),
        language=language,
        setup=data.get("setup"),
        timeout=int(data.get("timeout", 120)),
    )
