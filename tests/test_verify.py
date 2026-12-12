from receipts.config import detect
from receipts.gitutil import worktree
from receipts.records import Proof, RunResult, Status
from receipts.runner import Sandbox
from receipts.verify import Judge, failure_kind

BASE = {
    "pyproject.toml": "[project]\nname='m'\n",
    "m/__init__.py": "",
    "m/core.py": "def double(x):\n    return x * 2\n",
    "tests/test_core.py": "from m.core import double\n\ndef test_double():\n    assert double(2) == 4\n",
}


def judge_of(make_repo, head_files, test_code, path="tests/test_receipts_s1.py"):
    repo, base, head = make_repo(BASE, head_files)
    proof = Proof("s1", path, test_code, "", "")
    with worktree(repo, head) as h, worktree(repo, base) as b:
        return Judge(detect(h), Sandbox(), h, b).judge(proof)


def test_regression_fails_on_head_and_passes_on_base(make_repo):
    v = judge_of(
        make_repo,
        {"m/core.py": "def double(x):\n    return x + 2\n"},
        "from m.core import double\n\ndef test_three():\n    assert double(3) == 6\n",
    )
    assert v.status is Status.PROVEN
    assert v.base is not None and v.base.passed


def test_trivially_false_test_is_not_a_regression(make_repo):
    # `assert False` fails everywhere: it can never count as a regression.
    v = judge_of(
        make_repo,
        {"m/core.py": "def double(x):\n    return x * 2  # same\n"},
        "def test_nonsense():\n    assert False\n",
    )
    assert v.status is Status.PRE_EXISTING


def test_bug_in_new_code(make_repo):
    v = judge_of(
        make_repo,
        {"m/extra.py": "def half(x):\n    return x // 3\n"},
        "from m.extra import half\n\ndef test_half():\n    assert half(10) == 5\n",
    )
    assert v.status is Status.PROVEN_NEW_CODE
    assert "ModuleNotFoundError" in v.base.output


def test_passing_test_is_unproven(make_repo):
    v = judge_of(
        make_repo,
        {"m/core.py": "def double(x):\n    return 2 * x\n"},
        "from m.core import double\n\ndef test_ok():\n    assert double(3) == 6\n",
    )
    assert v.status is Status.UNPROVEN


def test_broken_test_is_invalid(make_repo):
    v = judge_of(
        make_repo, {"m/core.py": "def double(x):\n    return x + 2\n"}, "def test_broken(:\n    pass\n"
    )
    assert v.status is Status.INVALID


def test_flaky_test_is_discarded(make_repo, tmp_path):
    counter = tmp_path / "count"
    code = (
        "import pathlib\n\n"
        f"P = pathlib.Path({str(counter)!r})\n\n"
        "def test_flaky():\n"
        "    n = int(P.read_text()) if P.exists() else 0\n"
        "    P.write_text(str(n + 1))\n"
        "    assert n % 2 == 1\n"
    )
    v = judge_of(make_repo, {"m/core.py": "def double(x):\n    return x + x\n"}, code)
    assert v.status is Status.FLAKY


def test_judge_leaves_checkouts_clean(make_repo):
    repo, base, head = make_repo(BASE, {"m/core.py": "def double(x):\n    return x + 2\n"})
    proof = Proof("s1", "tests/deep/test_receipts_s1.py", "def test_x():\n    assert 1\n", "", "")
    with worktree(repo, head) as h, worktree(repo, base) as b:
        Judge(detect(h), Sandbox(), h, b).judge(proof)
        assert not (h / "tests/deep").exists() and not (b / "tests/deep").exists()


def test_failure_kinds():
    def r(out, code=1, cmd="python -m pytest x"):
        return RunResult(cmd, code, out, 0.1)

    assert failure_kind(r("", 0)) == "passed"
    assert failure_kind(r("E   assert 3 == 2")) == "failed"
    assert failure_kind(r("ModuleNotFoundError: No module named 'x'", 2)) == "missing"
    assert failure_kind(r("AttributeError: 'NoneType' object has no attribute 'id'")) == "failed"
    assert failure_kind(r("ERROR collecting tests/test_x.py\nSyntaxError", 2)) == "broken"
    assert failure_kind(RunResult("x", 124, "", 1.0, timed_out=True)) == "broken"
