import json

from receipts import github
from receipts.gitutil import FileDiff
from receipts.pipeline import suggestion_from_diff
from receipts.records import Finding, Fix, Proof, Review, RunResult, Status, Suspicion
from receipts.report import pretty_cmd


def finding(line=8, fix=None, sid="s1"):
    s = Suspicion("logic", "Off by one", "a.py", line, "claim", "trigger", "high", id=sid)
    p = Proof(sid, "tests/test_receipts_s1.py", "def test_x():\n    assert 0\n", "x", "docstring")
    head = RunResult("/usr/bin/python3 -m pytest -q tests/test_receipts_s1.py", 1, "E  assert 0", 0.1)
    return Finding(
        s,
        Status.PROVEN,
        "fails on the PR, passes on the base branch",
        p,
        head,
        RunResult("x", 0, "1 passed", 0.1),
        fix,
    )


def files(lines):
    return {"a.py": FileDiff("a.py", "a.py", commentable=set(lines))}


def test_inline_comment_on_the_line():
    rev = Review("b", "h", [finding()])
    comments, leftover = github.inline_comments(rev, files(range(1, 20)), set(), "main")
    assert leftover == [] and comments[0]["line"] == 8 and comments[0]["side"] == "RIGHT"
    assert "receipts:fp:" in comments[0]["body"]


def test_line_outside_diff_goes_to_summary():
    rev = Review("b", "h", [finding(line=50)])
    comments, leftover = github.inline_comments(rev, files(range(1, 20)), set(), "main")
    assert comments == [] and len(leftover) == 1


def test_known_fingerprints_are_not_reposted():
    f = finding()
    rev = Review("b", "h", [f])
    comments, leftover = github.inline_comments(rev, files(range(1, 20)), {github.fingerprint(f)}, "main")
    assert comments == [] and leftover == []


def test_multiline_suggestion():
    fx = Fix("diff", ["a.py"], True, suggestion="x = 1\ny = 2", suggestion_start=7, suggestion_end=8)
    rev = Review("b", "h", [finding(fix=fx)])
    c = github.inline_comments(rev, files(range(1, 20)), set(), "main")[0][0]
    assert (c["start_line"], c["line"]) == (7, 8)
    assert "```suggestion\nx = 1\ny = 2\n```" in c["body"]


def test_suggestion_off_diff_falls_back_to_diff_block():
    fx = Fix("--- a\n+++ b\n-x\n+y", ["a.py"], True, suggestion="y", suggestion_start=30, suggestion_end=30)
    rev = Review("b", "h", [finding(fix=fx)])
    c = github.inline_comments(rev, files(range(1, 20)), set(), "main")[0][0]
    assert c["line"] == 8 and "```suggestion" not in c["body"] and "```diff" in c["body"]


def test_post_updates_sticky_summary(monkeypatch):
    calls = []

    def fake(self, method, path, body=None):
        calls.append((method, path, body))
        if method == "GET" and path.startswith("/repos/o/r/issues/1/comments"):
            return [{"id": 99, "body": f"old {github.MARKER}", "html_url": "u"}]
        if method == "GET":
            return []
        return {"html_url": "u"}

    monkeypatch.setattr(github.GitHub, "request", fake)
    pr = github.PullRequest("o/r", 1, base_ref="main")
    url = github.post(Review("b", "h", [finding()]), pr, files(range(1, 20)), "tok")
    methods = [(m, p.split("?")[0]) for m, p, _ in calls]
    assert ("POST", "/repos/o/r/pulls/1/reviews") in methods
    assert ("PATCH", "/repos/o/r/issues/comments/99") in methods
    assert url == "u"


def test_from_event(tmp_path, monkeypatch):
    event = {
        "repository": {"full_name": "o/r"},
        "pull_request": {
            "number": 7,
            "title": "T",
            "body": None,
            "base": {"sha": "b1", "ref": "main"},
            "head": {"sha": "h1"},
        },
    }
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event))
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    pr = github.from_event(str(path))
    assert (pr.repo, pr.number, pr.base_sha, pr.head_sha, pr.body) == ("o/r", 7, "b1", "h1", "")


def test_suggestion_from_diff():
    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -3,3 +3,3 @@ def f():\n"
        "     a = 1\n-    return a\n+    return a + 1\n     # end\n"
    )
    assert suggestion_from_diff(diff) == ("a.py", 4, 4, "    return a + 1")
    two = diff + "@@ -9 +9 @@\n-x\n+y\n"
    assert suggestion_from_diff(two) is None


def test_pretty_cmd():
    assert pretty_cmd("/opt/venv/bin/python3 -m pytest -q t.py") == "python -m pytest -q t.py"
    assert pretty_cmd("npx vitest run t.test.ts") == "npx vitest run t.test.ts"


def test_suggestion_from_diff_pure_insertion_anchors_next_line():
    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,3 +1,4 @@\n"
        " def f(x):\n+    if x < 0:\n+        raise ValueError(x)\n     return x\n"
    )
    assert suggestion_from_diff(diff) == (
        "a.py",
        2,
        2,
        "    if x < 0:\n        raise ValueError(x)\n    return x",
    )
