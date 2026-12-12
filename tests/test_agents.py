from receipts.agents import hunt, prove
from receipts.config import detect
from receipts.gitutil import parse_diff, unified_diff, worktree
from receipts.llm import ScriptedModel
from receipts.pipeline import _triage
from receipts.records import Suspicion
from receipts.runner import Sandbox

BASE = {
    "pyproject.toml": "[project]\nname='m'\n",
    "m/__init__.py": "",
    "m/core.py": "def inc(x):\n    return x + 1\n",
    "tests/test_core.py": "def test_ok():\n    pass\n",
}
HEAD = {"m/core.py": "def inc(x):\n    return x + 2\n"}


def call(name, **kw):
    return {"name": name, "input": kw}


def run_prover(make_repo, turns):
    repo, base, head = make_repo(BASE, HEAD)
    s = Suspicion("logic", "inc adds two", "m/core.py", 2, "adds 2", "inc(1)", "high", id="s1")
    model = ScriptedModel({"prover:s1": turns})
    with worktree(repo, head) as tree:
        out = prove(model, s, tree, head, repo, detect(tree), Sandbox(), "diff")
    return out, model


def tool_results(model, key="prover:s1"):
    return [c for k, d, c in model.transcript if k == key and d == "in" and isinstance(c, list)]


def test_prover_happy_path(make_repo):
    test = "from m.core import inc\n\ndef test_inc():\n    assert inc(1) == 2\n"
    out, model = run_prover(
        make_repo,
        [
            {"tool_calls": [call("write_test", path="tests/test_receipts_s1.py", content=test)]},
            {"tool_calls": [call("run_test")]},
            {"tool_calls": [call("submit_proof", expectation="inc(1) == 2", expectation_source="name")]},
        ],
    )
    assert out.proof is not None and out.proof.test_code == test and out.proof.test_runs == 1
    assert "FAILED" in tool_results(model)[1][0].content


def test_prover_guards(make_repo):
    out, model = run_prover(
        make_repo,
        [
            {
                "tool_calls": [
                    call("write_test", path="tests/test_other.py", content="x"),  # no marker
                    call("write_test", path="tests/receipts_s1.py", content="x"),  # not collected
                    call("write_test", path="../test_receipts_s1.py", content="x"),  # outside repo
                    call("write_test", path="tests/test_core.py", content="x"),  # existing file
                    call("run_test"),  # nothing written
                ]
            },
            {"tool_calls": [call("give_up", reason="nope")]},
        ],
    )
    results = tool_results(model)[0]
    assert [r.is_error for r in results] == [True] * 5
    assert "must contain 'receipts_s1'" in results[0].content
    assert out.proof is None and out.gave_up == "nope"


def test_prover_run_budget(make_repo):
    test = "def test_x():\n    assert True\n"
    turns = [{"tool_calls": [call("write_test", path="tests/test_receipts_s1.py", content=test)]}]
    turns += [{"tool_calls": [call("run_test")]} for _ in range(6)]
    out, model = run_prover(make_repo, turns)
    last = tool_results(model)[-1][0]
    assert last.is_error and "budget" in last.content
    assert out.proof is None and "turns" in out.gave_up


def test_hunter_records_and_validates(make_repo):
    repo, base, head = make_repo(BASE, HEAD)
    model = ScriptedModel(
        {
            "hunter:logic": [
                {
                    "tool_calls": [
                        call(
                            "report_suspicion",
                            title="t",
                            file="m/core.py",
                            line=2,
                            claim="c",
                            trigger="x",
                            severity="high",
                        ),
                        call(
                            "report_suspicion",
                            title="t",
                            file="/etc/passwd",
                            line=1,
                            claim="c",
                            trigger="x",
                            severity="low",
                        ),
                        call(
                            "report_suspicion",
                            title="t",
                            file="m/core.py",
                            line="two",
                            claim="c",
                            trigger="x",
                            severity="low",
                        ),
                    ]
                },
                {"tool_calls": [call("finish")]},
            ]
        }
    )
    with worktree(repo, head) as tree:
        found, _ = hunt(model, "logic", tree, "diff", "ctx")
    assert len(found) == 1 and found[0].lens == "logic"


def test_triage_filters_dedupes_and_caps(make_repo):
    repo, base, head = make_repo(BASE, HEAD)
    files = parse_diff(unified_diff(repo, base, head))
    raw = [
        Suspicion("logic", "inc adds two instead of one", "m/core.py", 2, "", "", "medium"),
        Suspicion("edge-cases", "inc adds 2 instead of 1", "m/core.py", 2, "", "", "high"),
        Suspicion("logic", "unrelated file", "m/other.py", 1, "", "", "critical"),
        Suspicion("security", "overflow on huge ints", "m/core.py", 1, "", "", "low"),
    ]
    kept = _triage(raw, files, cap=5)
    assert [(s.id, s.severity, s.title) for s in kept] == [
        ("s1", "high", "inc adds 2 instead of 1"),
        ("s2", "low", "overflow on huge ints"),
    ]
    assert len(_triage(raw, files, cap=1)) == 1


def test_fixer_cannot_edit_files_outside_the_pr(make_repo):
    from receipts import agents
    from receipts.records import Proof

    repo, base, head = make_repo({**BASE, "m/other.py": "Y = 1\n"}, HEAD)
    s = Suspicion("logic", "inc adds two", "m/core.py", 2, "adds 2", "inc(1)", "high", id="s1")
    proof = Proof("s1", "tests/test_receipts_s1.py", "def test_x():\n    assert True\n", "e", "src")
    model = ScriptedModel(
        {
            "fixer:s1": [
                {"tool_calls": [call("propose_edit", path="m/other.py", old="Y = 1", new="Y = 2")]},
                {"tool_calls": [call("submit_fix", explanation="e")]},
            ]
        }
    )
    with worktree(repo, head) as tree:
        diff, _ = agents.fix(model, s, proof, tree, detect(tree), Sandbox(), editable={"m/core.py"})
        assert (tree / "m/other.py").read_text() == "Y = 1\n"
    assert not diff or "m/other.py" not in diff
    results = tool_results(model, "fixer:s1")
    assert "only files changed by this PR" in str(results[0])
