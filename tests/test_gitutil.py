from receipts.gitutil import parse_diff, unified_diff, worktree

DIFF = """diff --git a/app.py b/app.py
index 1..2 100644
--- a/app.py
+++ b/app.py
@@ -1,4 +1,5 @@
 import os
-x = 1
+x = 2
+y = 3
 
 def f():
diff --git a/new.py b/new.py
new file mode 100644
--- /dev/null
+++ b/new.py
@@ -0,0 +1,2 @@
+a = 1
+b = 2
diff --git a/gone.py b/gone.py
deleted file mode 100644
--- a/gone.py
+++ /dev/null
@@ -1 +0,0 @@
-z = 1
"""


def test_parse_diff_tracks_added_and_context_lines():
    files = parse_diff(DIFF)
    assert set(files) == {"app.py", "new.py"}  # deleted files are dropped
    app = files["app.py"]
    assert app.added == {2, 3}
    assert app.commentable == {1, 2, 3, 4, 5}
    assert files["new.py"].is_new and files["new.py"].added == {1, 2}


def test_parse_diff_handles_renames(make_repo):
    repo, base, head = make_repo(
        {"old_name.py": "a = 1\nb = 2\nc = 3\n"},
        {"old_name.py": None, "new_name.py": "a = 1\nb = 2\nc = 4\n"},
    )
    files = parse_diff(unified_diff(repo, base, head))
    assert list(files) == ["new_name.py"]
    assert files["new_name.py"].added == {3}


def test_worktree_is_isolated_and_cleaned_up(make_repo):
    repo, base, head = make_repo({"f.txt": "base\n"}, {"f.txt": "head\n"})
    with worktree(repo, base) as tree:
        assert (tree / "f.txt").read_text() == "base\n"
        (tree / "scratch.txt").write_text("x")
        path = tree
    assert not path.exists()
    assert (repo / "f.txt").read_text() == "head\n"
    assert not (repo / "scratch.txt").exists()
