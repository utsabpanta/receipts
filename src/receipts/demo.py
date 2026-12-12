"""An offline demo: a tiny shop repo, a pull request with real bugs, and a scripted model.

The model's tool calls are scripted so the demo needs no API key, but everything
after that is real: git worktrees, pytest runs on head and base, the judge's
verdicts and the fix verification.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

BASE_FILES = {
    "pyproject.toml": '[project]\nname = "shop"\nversion = "0.1.0"\n',
    "shop/__init__.py": "",
    "shop/pagination.py": '''"""Pagination helpers for list endpoints."""

DEFAULT_PER_PAGE = 10


def page_count(total: int, per_page: int = DEFAULT_PER_PAGE) -> int:
    """Number of pages needed to show `total` items. Zero items means zero pages."""
    return (total + per_page - 1) // per_page


def paginate(items: list, page: int, per_page: int = DEFAULT_PER_PAGE) -> list:
    """Return the items on a 1-indexed page."""
    if page < 1:
        raise ValueError("pages start at 1")
    start = (page - 1) * per_page
    return items[start:start + per_page]
''',
    "shop/pricing.py": '''"""Prices are integer cents."""


def apply_discount(price_cents: int, percent: int) -> int:
    """Price after a percentage discount, rounded down to a whole cent."""
    return price_cents * (100 - percent) // 100
''',
    "tests/test_pagination.py": """from shop.pagination import page_count, paginate


def test_page_count():
    assert page_count(25) == 3


def test_first_page():
    assert paginate(list(range(25)), 1) == list(range(10))
""",
}

PR_FILES = {
    "shop/pagination.py": '''"""Pagination helpers for list endpoints."""

DEFAULT_PER_PAGE = 20


def page_count(total: int, per_page: int = DEFAULT_PER_PAGE) -> int:
    """Number of pages needed to show `total` items. Zero items means zero pages."""
    return total // per_page + 1


def paginate(items: list, page: int, per_page: int = DEFAULT_PER_PAGE) -> list:
    """Return the items on a 1-indexed page."""
    if page < 1:
        raise ValueError("pages start at 1")
    start = (page - 1) * per_page
    return items[start:start + per_page]
''',
    "shop/coupons.py": '''"""Coupon codes look like SAVE<n>, where n is a whole percent from 1 to 90."""


def parse_coupon(code: str) -> int:
    """Return the discount percent for a coupon code. Raises ValueError for invalid codes."""
    code = code.strip().upper()
    if not code.startswith("SAVE"):
        raise ValueError(f"unknown coupon: {code}")
    percent = int(code[4:])
    if percent > 90:
        raise ValueError("discounts above 90% need approval")
    return percent
''',
    "shop/pricing.py": '''"""Prices are integer cents."""

from shop.coupons import parse_coupon


def apply_discount(price_cents: int, percent: int) -> int:
    """Price after a percentage discount, rounded down to a whole cent."""
    return price_cents * (100 - percent) // 100


def checkout_total(prices: list[int], coupon: str | None = None) -> int:
    """Sum a cart in cents and apply an optional coupon code."""
    subtotal = sum(prices)
    if coupon:
        return apply_discount(subtotal, parse_coupon(coupon))
    return subtotal
''',
    "tests/test_pagination.py": """from shop.pagination import page_count, paginate


def test_page_count():
    assert page_count(45) == 3


def test_first_page():
    assert paginate(list(range(45)), 1) == list(range(20))
""",
}

PR_TITLE = "Simplify pagination, longer pages, coupon codes at checkout"
PR_BODY = (
    "Simplifies page_count, bumps the default page size from 10 to 20 (the mobile app "
    "asked for longer pages) and adds SAVE<n> coupon codes to checkout."
)


def _call(name: str, **kw) -> dict:
    return {"name": name, "input": kw}


TEST_S1 = """from shop.pagination import page_count


def test_exact_multiple_needs_no_extra_page():
    # 20 items at 10 per page fill exactly two pages.
    assert page_count(20, per_page=10) == 2


def test_zero_items_means_zero_pages():
    # The docstring promises: "Zero items means zero pages."
    assert page_count(0, per_page=10) == 0
"""

TEST_S2 = """import pytest

from shop.coupons import parse_coupon


def test_negative_coupon_is_rejected():
    # The module promises n is a whole percent from 1 to 90.
    # Today "SAVE-50" parses as -50, so checkout_total([1000], "SAVE-50") returns 1500.
    with pytest.raises(ValueError):
        parse_coupon("SAVE-50")
"""

TEST_S3 = """from shop.pagination import paginate


def test_default_page_holds_ten_items():
    assert len(paginate(list(range(50)), 1)) == 10
"""

TEST_S4 = """from shop.pricing import checkout_total


def test_empty_cart_totals_zero():
    assert checkout_total([]) == 0
    assert checkout_total([], "SAVE10") == 0
"""

SCRIPT: dict[str, list[dict]] = {
    "hunter:logic": [
        {
            "tool_calls": [
                _call("read_file", path="shop/pagination.py"),
                _call("grep", pattern="page_count|DEFAULT_PER_PAGE"),
            ]
        },
        {
            "tool_calls": [
                _call(
                    "report_suspicion",
                    title="page_count() adds a page when the total divides evenly",
                    file="shop/pagination.py",
                    line=8,
                    severity="high",
                    claim="total // per_page + 1 over-counts whenever total is a multiple of per_page, "
                    "and returns 1 for zero items although the docstring promises 0.",
                    trigger="page_count(20, per_page=10) returns 3 instead of 2; page_count(0) returns 1.",
                ),
                _call(
                    "report_suspicion",
                    title="Default page size changed from 10 to 20",
                    file="shop/pagination.py",
                    line=3,
                    severity="medium",
                    claim="Every caller of paginate() that relies on the default now gets 20 items per page.",
                    trigger="paginate(list(range(50)), 1) returns 20 items instead of 10.",
                ),
            ]
        },
        {"tool_calls": [_call("finish", summary="two suspicions")]},
    ],
    "hunter:security": [
        {
            "tool_calls": [
                _call("read_file", path="shop/coupons.py"),
                _call("read_file", path="shop/pricing.py"),
            ]
        },
        {
            "tool_calls": [
                _call(
                    "report_suspicion",
                    title="Negative coupon codes raise the price instead of failing",
                    file="shop/coupons.py",
                    line=9,
                    severity="high",
                    claim="int(code[4:]) accepts a minus sign, so SAVE-50 becomes a -50% discount. "
                    "Only the upper bound is checked.",
                    trigger='parse_coupon("SAVE-50") returns -50 and checkout_total([1000], "SAVE-50") returns 1500.',
                ),
            ]
        },
        {"tool_calls": [_call("finish", summary="one suspicion")]},
    ],
    "hunter:edge-cases": [
        {"tool_calls": [_call("read_file", path="shop/pricing.py")]},
        {
            "tool_calls": [
                _call(
                    "report_suspicion",
                    title="checkout_total() may fail on an empty cart",
                    file="shop/pricing.py",
                    line=13,
                    severity="low",
                    claim="An empty cart with a coupon might divide by zero or raise.",
                    trigger='checkout_total([], "SAVE10")',
                ),
            ]
        },
        {"tool_calls": [_call("finish", summary="one suspicion")]},
    ],
    "prover:s1": [
        {"tool_calls": [_call("read_file", path="shop/pagination.py")]},
        {"tool_calls": [_call("write_test", path="tests/test_receipts_s1.py", content=TEST_S1)]},
        {"tool_calls": [_call("run_test")]},
        {
            "tool_calls": [
                _call(
                    "submit_proof",
                    expectation="page_count(20, per_page=10) == 2 and page_count(0) == 0",
                    expectation_source="page_count's docstring and its previous implementation",
                )
            ]
        },
    ],
    "prover:s2": [
        {"tool_calls": [_call("read_file", path="shop/coupons.py")]},
        {"tool_calls": [_call("write_test", path="tests/test_receipts_s2.py", content=TEST_S2)]},
        {"tool_calls": [_call("run_test")]},
        {
            "tool_calls": [
                _call(
                    "submit_proof",
                    expectation='parse_coupon("SAVE-50") raises ValueError',
                    expectation_source="the coupons module docstring: n is a whole percent from 1 to 90",
                )
            ]
        },
    ],
    "prover:s3": [
        {"tool_calls": [_call("write_test", path="tests/test_receipts_s3.py", content=TEST_S3)]},
        {"tool_calls": [_call("run_test")]},
        {
            "tool_calls": [
                _call(
                    "submit_proof",
                    expectation="the first page holds 10 items by default",
                    expectation_source="the previous default, DEFAULT_PER_PAGE = 10",
                )
            ]
        },
    ],
    "prover:s4": [
        {"tool_calls": [_call("write_test", path="tests/test_receipts_s4.py", content=TEST_S4)]},
        {"tool_calls": [_call("run_test")]},
        {
            "tool_calls": [
                _call("give_up", reason="sum([]) is 0 and apply_discount(0, 10) is 0; an empty cart works")
            ]
        },
    ],
    "advocate:s1": [
        {
            "tool_calls": [
                _call(
                    "verdict",
                    intended=False,
                    reason="Nothing in the PR says page counts should change, and the "
                    "docstring still promises zero pages for zero items.",
                )
            ]
        },
    ],
    "advocate:s2": [
        {
            "tool_calls": [
                _call(
                    "verdict",
                    intended=False,
                    reason="The module docstring limits n to 1-90; negative codes are not mentioned.",
                )
            ]
        },
    ],
    "advocate:s3": [
        {
            "tool_calls": [
                _call(
                    "verdict",
                    intended=True,
                    reason="The PR description bumps the default page size to 20, and "
                    "tests/test_pagination.py was updated to expect 20 items.",
                )
            ]
        },
    ],
    "fixer:s1": [
        {
            "tool_calls": [
                _call(
                    "propose_edit",
                    path="shop/pagination.py",
                    old="    return total // per_page + 1",
                    new="    return (total + per_page - 1) // per_page",
                )
            ]
        },
        {"tool_calls": [_call("run_test")]},
        {"tool_calls": [_call("submit_fix")]},
    ],
    "fixer:s2": [
        {
            "tool_calls": [
                _call(
                    "propose_edit",
                    path="shop/coupons.py",
                    old="    if percent > 90:",
                    new='    if percent < 1:\n        raise ValueError("coupon percent must be at least 1")\n'
                    "    if percent > 90:",
                )
            ]
        },
        {"tool_calls": [_call("run_test")]},
        {"tool_calls": [_call("submit_fix")]},
    ],
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def build_repo(path: Path) -> tuple[str, str]:
    """Create the demo repository. Returns (base_ref, head_ref)."""
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "demo@receipts.invalid")
    _git(path, "config", "user.name", "receipts demo")
    _write(path, BASE_FILES)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "Initial shop")
    _git(path, "checkout", "-q", "-b", "feature/coupons")
    _write(path, PR_FILES)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", PR_TITLE, "-m", PR_BODY)
    return "main", "feature/coupons"
