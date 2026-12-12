"""Post a Review to a GitHub pull request.

One sticky summary comment (edited in place on every run) plus one inline review
comment per proven bug, on the line that causes it. Re-runs never repost a finding
that is already on the PR.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .gitutil import FileDiff
from .records import Finding, Review
from .report import finding_markdown, summary_markdown

MARKER = "<!-- receipts:summary -->"


@dataclass
class PullRequest:
    repo: str
    number: int
    title: str = ""
    body: str = ""
    base_sha: str = ""
    head_sha: str = ""
    base_ref: str = "base"


def from_event(path: str | None = None) -> PullRequest | None:
    path = path or os.environ.get("GITHUB_EVENT_PATH")
    if not path or not os.path.exists(path):
        return None
    with open(path) as fh:
        event = json.load(fh)
    pr = event.get("pull_request")
    if not pr:
        return None
    return PullRequest(
        repo=os.environ.get("GITHUB_REPOSITORY") or event["repository"]["full_name"],
        number=int(pr["number"]),
        title=pr.get("title") or "",
        body=pr.get("body") or "",
        base_sha=pr["base"]["sha"],
        head_sha=pr["head"]["sha"],
        base_ref=pr["base"].get("ref", "base"),
    )


class GitHub:
    def __init__(self, token: str, api: str | None = None):
        self.token = token
        self.api = (api or os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")

    def request(self, method: str, path: str, body: Any = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"{self.api}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "receipts-review",
                **({"Content-Type": "application/json"} if data else {}),
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
        return json.loads(raw) if raw else None

    def paged(self, path: str) -> list[Any]:
        items: list[Any] = []
        for page in range(1, 11):
            sep = "&" if "?" in path else "?"
            batch = self.request("GET", f"{path}{sep}per_page=100&page={page}") or []
            items.extend(batch)
            if len(batch) < 100:
                break
        return items


def fingerprint(f: Finding) -> str:
    key = f"{f.suspicion.file}:{f.suspicion.lens}:{f.suspicion.line // 5}"
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def inline_comments(
    review: Review, files: dict[str, FileDiff], known: set[str], base_label: str
) -> tuple[list[dict[str, Any]], list[Finding]]:
    """Build review comments for findings on commentable lines; return the rest separately."""
    comments, leftover = [], []
    for f in review.posted:
        fp = fingerprint(f)
        if fp in known:
            continue
        fd = files.get(f.suspicion.file)
        if fd is None or f.suspicion.line not in fd.commentable:
            leftover.append(f)
            continue
        fx = f.fix
        lines_ok = bool(
            fx
            and fx.suggestion is not None
            and fx.suggestion_start
            and fx.suggestion_end
            and all(n in fd.commentable for n in range(fx.suggestion_start, fx.suggestion_end + 1))
        )
        body = finding_markdown(f, base_label, inline=True, suggestion=lines_ok)
        c: dict[str, Any] = {
            "path": f.suspicion.file,
            "side": "RIGHT",
            "body": f"{body}\n<!-- receipts:fp:{fp} -->",
        }
        if lines_ok:
            assert fx and fx.suggestion_start and fx.suggestion_end
            if fx.suggestion_start != fx.suggestion_end:
                c["start_line"], c["start_side"] = fx.suggestion_start, "RIGHT"
            c["line"] = fx.suggestion_end
        else:
            c["line"] = f.suspicion.line
        comments.append(c)
    return comments, leftover


def post(review: Review, pr: PullRequest, files: dict[str, FileDiff], token: str) -> str:
    gh = GitHub(token)
    base = f"/repos/{pr.repo}"
    known: set[str] = set()
    for c in gh.paged(f"{base}/pulls/{pr.number}/comments"):
        b = c.get("body") or ""
        if "<!-- receipts:fp:" in b:
            known.add(b.split("<!-- receipts:fp:")[1][:12])

    comments, leftover = inline_comments(review, files, known, pr.base_ref)
    if comments:
        try:
            gh.request(
                "POST",
                f"{base}/pulls/{pr.number}/reviews",
                {
                    "commit_id": review.head,
                    "event": "COMMENT",
                    "body": "",
                    "comments": comments,
                },
            )
        except urllib.error.HTTPError as exc:
            if exc.code != 422:
                raise
            leftover = review.posted  # GitHub rejected a line; fall back to the summary

    summary = summary_markdown(review, pr.base_ref, details=leftover)
    if comments and not leftover:
        summary += "\n\n<sub>Each proven bug is a review comment on the line that causes it.</sub>"

    existing = next(
        (c for c in gh.paged(f"{base}/issues/{pr.number}/comments") if MARKER in (c.get("body") or "")), None
    )
    if existing:
        gh.request("PATCH", f"{base}/issues/comments/{existing['id']}", {"body": summary})
        return existing.get("html_url", "")
    made = gh.request("POST", f"{base}/issues/{pr.number}/comments", {"body": summary})
    return (made or {}).get("html_url", "")
