<!-- receipts:summary -->
## 🧾 receipts
**2 proven bugs.** Each one comes with a test that fails on this PR.

`4 suspicions → 3 reproduced → 2 proven bugs posted` · nothing is posted without a failing test

| | Suspicion | Verdict |
|---|---|---|
| 🧾 | page_count() adds a page when the total divides evenly `shop/pagination.py:8` | **proven regression**. fails on the PR, passes on the base branch |
| 🧾 | Negative coupon codes raise the price instead of failing `shop/coupons.py:9` | **proven bug in new code**. fails on the PR; the code it exercises is new in this PR |
| 🤝 | Default page size changed from 10 to 20 `shop/pagination.py:3` | **proven, but intended**. The PR description bumps the default page size to 20, and tests/test_pagination.py was updated to expect 20 items. |
| 🗑️ | checkout_total() may fail on an empty cart `shop/pricing.py:13` | **discarded: not reproducible**. prover gave up: sum([]) is 0 and apply_discount(0, 10) is 0; an empty cart works |

---

### 🧾 page_count() adds a page when the total divides evenly
`shop/pagination.py:8` · logic · high · proven regression

total // per_page + 1 over-counts whenever total is a multiple of per_page, and returns 1 for zero items although the docstring promises 0.

**Receipt:** this test fails on this PR and passes on `main`.
Expected behaviour comes from: page_count's docstring and its previous implementation.

<details open><summary><code>tests/test_receipts_s1.py</code></summary>

```python
from shop.pagination import page_count


def test_exact_multiple_needs_no_extra_page():
    # 20 items at 10 per page fill exactly two pages.
    assert page_count(20, per_page=10) == 2


def test_zero_items_means_zero_pages():
    # The docstring promises: "Zero items means zero pages."
    assert page_count(0, per_page=10) == 0
```
</details>

<details><summary>Output on this PR (fails)</summary>

```
___________________ test_exact_multiple_needs_no_extra_page ____________________
    def test_exact_multiple_needs_no_extra_page():
        # 20 items at 10 per page fill exactly two pages.
>       assert page_count(20, per_page=10) == 2
E       assert 3 == 2
E        +  where 3 = page_count(20, per_page=10)
tests/test_receipts_s1.py:6: AssertionError
_______________________ test_zero_items_means_zero_pages _______________________
    def test_zero_items_means_zero_pages():
        # The docstring promises: "Zero items means zero pages."
>       assert page_count(0, per_page=10) == 0
E       assert 1 == 0
E        +  where 1 = page_count(0, per_page=10)
tests/test_receipts_s1.py:11: AssertionError
=========================== short test summary info ============================
FAILED tests/test_receipts_s1.py::test_exact_multiple_needs_no_extra_page - assert 3 == 2
 +  where 3 = page_count(20, per_page=10)
FAILED tests/test_receipts_s1.py::test_zero_items_means_zero_pages - assert 1 == 0
 +  where 1 = page_count(0, per_page=10)
2 failed in 0.01s
```
</details>

<details><summary>Output on main (passes)</summary>

```
..                                                                       [100%]
2 passed in 0.01s
```
</details>

**Suggested fix** (verified: the receipt test passes with it applied)

```diff
diff --git a/shop/pagination.py b/shop/pagination.py
index aced9ce..09ed908 100644
--- a/shop/pagination.py
+++ b/shop/pagination.py
@@ -5,7 +5,7 @@ DEFAULT_PER_PAGE = 20
 
 def page_count(total: int, per_page: int = DEFAULT_PER_PAGE) -> int:
     """Number of pages needed to show `total` items. Zero items means zero pages."""
-    return total // per_page + 1
+    return (total + per_page - 1) // per_page
 
 
 def paginate(items: list, page: int, per_page: int = DEFAULT_PER_PAGE) -> list:
```

<sub>Reproduce: save the test above on this branch and run `python -m pytest -q -p no:cacheprovider tests/test_receipts_s1.py`.</sub>

---

### 🧾 Negative coupon codes raise the price instead of failing
`shop/coupons.py:9` · security · high · proven bug in new code

int(code[4:]) accepts a minus sign, so SAVE-50 becomes a -50% discount. Only the upper bound is checked.

**Receipt:** this test fails on this PR. The code it exercises is new here.
Expected behaviour comes from: the coupons module docstring: n is a whole percent from 1 to 90.

<details open><summary><code>tests/test_receipts_s2.py</code></summary>

```python
import pytest

from shop.coupons import parse_coupon


def test_negative_coupon_is_rejected():
    # The module promises n is a whole percent from 1 to 90.
    # Today "SAVE-50" parses as -50, so checkout_total([1000], "SAVE-50") returns 1500.
    with pytest.raises(ValueError):
        parse_coupon("SAVE-50")
```
</details>

<details><summary>Output on this PR (fails)</summary>

```
    def test_negative_coupon_is_rejected():
        # The module promises n is a whole percent from 1 to 90.
        # Today "SAVE-50" parses as -50, so checkout_total([1000], "SAVE-50") returns 1500.
>       with pytest.raises(ValueError):
             ^^^^^^^^^^^^^^^^^^^^^^^^^
E       Failed: DID NOT RAISE ValueError
tests/test_receipts_s2.py:9: Failed
=========================== short test summary info ============================
FAILED tests/test_receipts_s2.py::test_negative_coupon_is_rejected - Failed: DID NOT RAISE ValueError
1 failed in 0.01s
```
</details>

**Suggested fix** (verified: the receipt test passes with it applied)

```diff
diff --git a/shop/coupons.py b/shop/coupons.py
index 775ee43..135504b 100644
--- a/shop/coupons.py
+++ b/shop/coupons.py
@@ -7,6 +7,8 @@ def parse_coupon(code: str) -> int:
     if not code.startswith("SAVE"):
         raise ValueError(f"unknown coupon: {code}")
     percent = int(code[4:])
+    if percent < 1:
+        raise ValueError("coupon percent must be at least 1")
     if percent > 90:
         raise ValueError("discounts above 90% need approval")
     return percent
```

<sub>Reproduce: save the test above on this branch and run `python -m pytest -q -p no:cacheprovider tests/test_receipts_s2.py`.</sub>

<sub>pytest · scripted model, no API calls · 5s · <a href="https://github.com/utsabpanta/receipts">receipts</a></sub>
