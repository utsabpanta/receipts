from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def write(repo: Path, files: dict[str, str | None]) -> None:
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            p.unlink(missing_ok=True)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


@pytest.fixture
def make_repo(tmp_path: Path):
    """make_repo(base_files, head_files) -> (repo, base_sha, head_sha)."""

    def _make(base: dict[str, str], head: dict[str, str | None], message: str = "change"):
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@example.invalid")
        _git(repo, "config", "user.name", "t")
        write(repo, base)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        base_sha = _git(repo, "rev-parse", "HEAD").strip()
        write(repo, head)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", message)
        head_sha = _git(repo, "rev-parse", "HEAD").strip()
        return repo, base_sha, head_sha

    return _make
