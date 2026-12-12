"""Small, dependency-free git helpers: diffs, hunks and throwaway worktrees."""

from __future__ import annotations

import contextlib
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path


class GitError(RuntimeError):
    pass


def git(repo: Path | str, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def resolve(repo: Path | str, ref: str) -> str:
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()


def merge_base(repo: Path | str, base: str, head: str) -> str:
    out = git(repo, "merge-base", base, head, check=False).strip()
    return out or resolve(repo, base)


def unified_diff(repo: Path | str, base: str, head: str, context: int = 3) -> str:
    return git(repo, "diff", "--no-color", "--no-ext-diff", f"-U{context}", "-M", base, head)


def commit_messages(repo: Path | str, base: str, head: str) -> str:
    return git(repo, "log", "--format=%s%n%n%b", f"{base}..{head}", check=False).strip()


def file_exists_at(repo: Path | str, sha: str, path: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{sha}:{path}"],
        capture_output=True,
    )
    return proc.returncode == 0


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class FileDiff:
    path: str
    old_path: str | None
    added: set[int] = field(default_factory=set)
    """New-side line numbers that were added."""
    commentable: set[int] = field(default_factory=set)
    """New-side line numbers GitHub accepts a review comment on (added + context)."""
    is_new: bool = False
    is_deleted: bool = False
    patch: str = ""


def parse_diff(diff: str) -> dict[str, FileDiff]:
    """Parse a unified diff into per-file line maps on the new side."""
    files: dict[str, FileDiff] = {}
    current: FileDiff | None = None
    new_line = 0
    buf: list[str] = []

    def flush() -> None:
        if current is not None:
            current.patch = "\n".join(buf)

    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            flush()
            buf = [raw]
            m = re.match(r"diff --git a/(.+?) b/(.+)$", raw)
            path = m.group(2) if m else raw.split()[-1]
            current = FileDiff(path=path, old_path=m.group(1) if m else None)
            files[path] = current
            continue
        if current is None:
            continue
        buf.append(raw)
        if raw.startswith("new file mode"):
            current.is_new = True
        elif raw.startswith("deleted file mode"):
            current.is_deleted = True
        elif raw.startswith("+++ "):
            target = raw[4:].strip()
            if target != "/dev/null" and target.startswith("b/"):
                path = target[2:]
                if path != current.path:
                    files.pop(current.path, None)
                    current.path = path
                    files[path] = current
        elif raw.startswith("--- "):
            continue
        elif raw.startswith("@@"):
            m = _HUNK.match(raw)
            if m:
                new_line = int(m.group(3))
        elif raw.startswith("+"):
            current.added.add(new_line)
            current.commentable.add(new_line)
            new_line += 1
        elif raw.startswith("-"):
            continue
        elif raw.startswith(" ") or raw == "":
            current.commentable.add(new_line)
            new_line += 1
    flush()
    return {p: f for p, f in files.items() if not f.is_deleted}


@contextlib.contextmanager
def worktree(repo: Path | str, sha: str, label: str = "wt") -> Iterator[Path]:
    """Check `sha` out into a temporary detached worktree and clean it up after."""
    tmp = Path(tempfile.mkdtemp(prefix=f"receipts-{label}-"))
    target = tmp / "repo"
    git(repo, "worktree", "add", "--detach", "--quiet", str(target), sha)
    try:
        _share_dependency_dirs(Path(repo), target)
        yield target
    finally:
        git(repo, "worktree", "remove", "--force", str(target), check=False)
        shutil.rmtree(tmp, ignore_errors=True)
        git(repo, "worktree", "prune", check=False)


_DEP_DIRS = ("node_modules", "vendor")


def _share_dependency_dirs(repo: Path, target: Path) -> None:
    """Reuse installed dependencies from the main checkout instead of reinstalling.

    Untracked dependency folders (node_modules, vendor) are symlinked into the
    worktree so tests can run without a fresh `npm ci` per checkout.
    """
    for name in _DEP_DIRS:
        src = repo / name
        dst = target / name
        if src.is_dir() and not dst.exists():
            with contextlib.suppress(OSError):
                dst.symlink_to(src, target_is_directory=True)
