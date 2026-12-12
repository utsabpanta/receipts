import json

from receipts import demo, report
from receipts.llm import ScriptedModel
from receipts.pipeline import Options, review
from receipts.records import Status


def run_demo(tmp_path, fixes=True):
    repo = tmp_path / "shop"
    base, head = demo.build_repo(repo)
    opts = Options(
        base=base, head=head, suggest_fixes=fixes, parallel=2, pr_title=demo.PR_TITLE, pr_body=demo.PR_BODY
    )
    return review(repo, ScriptedModel(demo.SCRIPT), opts), repo


def test_demo_review_end_to_end(tmp_path):
    rev, repo = run_demo(tmp_path)
    by_id = {f.suspicion.id: f for f in rev.findings}
    assert by_id["s1"].status is Status.PROVEN
    assert by_id["s2"].status is Status.PROVEN_NEW_CODE
    assert by_id["s3"].status is Status.INTENDED and "20" in by_id["s3"].advocate
    assert by_id["s4"].status is Status.UNPROVEN
    assert [f.suspicion.id for f in rev.posted] == ["s1", "s2"]

    # Fixes are only kept when the receipt test passes with them applied.
    assert all(f.fix and f.fix.verified for f in rev.posted)
    assert by_id["s1"].fix.suggestion == "    return (total + per_page - 1) // per_page"
    assert by_id["s1"].fix.suggestion_start == by_id["s1"].fix.suggestion_end == 8

    # Nothing leaks into the user's checkout.
    assert not list(repo.rglob("test_receipts_*"))

    md = report.summary_markdown(rev, "main")
    assert "2 proven bugs" in md and "4 suspicions → 3 reproduced → 2 proven bugs posted" in md
    assert "assert 3 == 2" in md
    data = json.loads(report.to_json(rev))
    assert data["ledger"] == {
        "suspicions": 4,
        "reproduced": 3,
        "posted": 2,
        "intended": 1,
        "pre_existing": 0,
        "discarded": 1,
    }
    sarif = json.loads(report.to_sarif(rev))
    assert len(sarif["runs"][0]["results"]) == 2
    assert "PROVEN REGRESSION" in report.terminal(rev, color=False)


def test_without_advocate_intended_changes_are_posted(tmp_path):
    repo = tmp_path / "shop"
    base, head = demo.build_repo(repo)
    rev = review(repo, ScriptedModel(demo.SCRIPT), Options(base=base, head=head, advocate=False))
    assert len(rev.posted) == 3


def test_empty_diff(tmp_path):
    repo = tmp_path / "shop"
    base, _ = demo.build_repo(repo)
    rev = review(repo, ScriptedModel({}), Options(base=base, head=base))
    assert rev.findings == [] and "No proven bugs" in report.summary_markdown(rev)


def test_cli_demo(capsys):
    from receipts.cli import main

    assert main(["demo", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ledger"]["posted"] == 2
