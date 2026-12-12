from receipts.runner import Sandbox, scrubbed_env, tail


def test_secrets_never_reach_tests(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws")
    monkeypatch.setenv("MY_SERVICE_PASSWORD", "pw")
    monkeypatch.setenv("HARMLESS", "ok")
    env = scrubbed_env(tmp_path)
    assert "HARMLESS" in env
    for k in ("ANTHROPIC_API_KEY", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "MY_SERVICE_PASSWORD"):
        assert k not in env
    assert env["PYTHONPATH"].split(":")[:2] == [str(tmp_path / "src"), str(tmp_path)]

    out = Sandbox().run("env", tmp_path, 10).output
    assert "sk-secret" not in out and "ghp_secret" not in out


def test_timeout_kills_the_process_group(tmp_path):
    r = Sandbox().run("sleep 30 & sleep 30", tmp_path, 1)
    assert r.timed_out and not r.passed and r.exit_code == 124
    assert r.duration < 10


def test_tail_keeps_the_end():
    assert tail("abcdef", 3).endswith("def")
    assert "cut" in tail("x" * 100, 10)
