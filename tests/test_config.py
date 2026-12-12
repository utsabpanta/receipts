import json

import pytest

from receipts.config import detect


def test_detects_pytest(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    (tmp_path / "tests").mkdir()
    s = detect(tmp_path)
    assert s.name == "pytest" and s.test_dir == "tests"
    assert s.example_path("s3") == "tests/test_receipts_s3.py"
    assert s.accepts("tests/test_receipts_s3.py")
    assert not s.accepts("tests/receipts_s3.py")
    assert s.render("tests/test_x.py").endswith("-m pytest -q -p no:cacheprovider tests/test_x.py")


@pytest.mark.parametrize(
    "deps,name", [({"vitest": "1"}, "vitest"), ({"jest": "1"}, "jest"), ({}, "node --test")]
)
def test_detects_node_runners(tmp_path, deps, name):
    (tmp_path / "package.json").write_text(json.dumps({"devDependencies": deps}))
    (tmp_path / "test").mkdir()
    s = detect(tmp_path)
    assert s.name == name
    assert s.example_path("s1") == "test/receipts_s1.test.js"


def test_detects_go(tmp_path):
    (tmp_path / "go.mod").write_text("module x\n")
    s = detect(tmp_path)
    assert s.example_path("s2") == "receipts_s2_test.go"
    assert s.render("pkg/receipts_s2_test.go") == "go test -count=1 -run '^TestReceipts' ./pkg"


def test_config_file_wins(tmp_path):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / ".receipts.toml").write_text(
        '[test]\ncommand = "make test FILE={file}"\npatterns = ["spec/*_spec.rb"]\n'
        'dir = "spec"\nsetup = "bundle install"\ntimeout = 30\n'
    )
    s = detect(tmp_path)
    assert (s.name, s.setup, s.timeout, s.test_dir) == ("custom", "bundle install", 30, "spec")
    assert s.render("spec/a_spec.rb") == "make test FILE=spec/a_spec.rb"


def test_unknown_repo_raises(tmp_path):
    with pytest.raises(ValueError, match="receipts.toml"):
        detect(tmp_path)
