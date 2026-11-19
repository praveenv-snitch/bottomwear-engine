"""Unit and contract tests for the IST engine. No Snowflake required."""
from __future__ import annotations

import unittest

import pandas as pd

from bottomwear_ist_engine import (
    IST_CITY_OVERRIDES,
    SHEET_ELIGIBLE,
    SHEET_NEAR,
    SHEET_NOT_POSSIBLE,
    build_universe,
    canonical_city,
    is_physically_full_size,
    run_ist,
    sizes_short_of_full,
)
from bottomwear_v2_engine import SIZE_ORDER

BASE = {
    "NEW_CATEGORY": "JEANS", "FIT": "Slim Fit", "CITY": "Bangalore", "STATE": "Karnataka",
    "MARKETPLACE_MAPPED": "SNITCH - COCO - TEST", "JIT_QTY": 0,
    "TOTAL_SALES": 100, "SALES_LAST_30_DAYS": 10,
}


def row(branch, sku, sizes, **kw):
    r = dict(BASE)
    r.update({"BRANCH_CODE": branch, "SKU_GROUP": sku})
    for s in SIZE_ORDER:
        r[f"{s}_UNITS"] = sizes.get(s, 0)
        r[f"JIT_{'2XL' if s == 'XXL' else s}_UNITS"] = 0
    r["INVENTORY"] = sum(sizes.values())
    r.update(kw)
    return r


def frame(rows):
    return pd.DataFrame(rows)


def filler(branch, sales, fit="Slim Fit", sku=None, city="Bangalore"):
    """A full-size row, so it is never a donor. Gives the store a realistic assortment
    so the fit-mix and fit-strength denominators are not degenerate."""
    return row(branch, sku or f"4FILL{branch}-01", {"S": 1, "M": 1, "L": 1, "XL": 1},
               FIT=fit, TOTAL_SALES=sales, SALES_LAST_30_DAYS=sales // 10, CITY=city)


class TestSizeRules(unittest.TestCase):
    def test_full_size_needs_three_core_and_four_total(self):
        self.assertTrue(is_physically_full_size({"S": 1, "M": 1, "L": 1, "XL": 1}))
        self.assertTrue(is_physically_full_size({"XS": 1, "S": 1, "M": 1, "L": 1}))
        self.assertFalse(is_physically_full_size({"S": 1, "M": 1, "L": 1}))
        self.assertFalse(is_physically_full_size({"XS": 1, "S": 1, "M": 1, "XXL": 1}))

    def test_sizes_short(self):
        self.assertEqual(sizes_short_of_full({"S": 1, "M": 1, "L": 1, "XL": 1}), 0)
        self.assertEqual(sizes_short_of_full({"S": 1, "M": 1, "L": 1}), 1)
        self.assertEqual(sizes_short_of_full({"S": 1, "M": 1}), 2)
        self.assertEqual(sizes_short_of_full({}), 4)

    def test_city_alias_collapses_spellings(self):
        self.assertEqual(canonical_city("Bengaluru"), canonical_city("Bangalore"))
        self.assertEqual(canonical_city("New Delhi"), "DELHI")


class TestMerge(unittest.TestCase):
    def test_two_fragments_merge_and_ship_to_higher_mix(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 3}, TOTAL_SALES=20, SALES_LAST_30_DAYS=2),
            filler("10", 180),   # store 10 mix = 20/200 = .10
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, TOTAL_SALES=80, SALES_LAST_30_DAYS=8),
            filler("11", 20),    # store 11 mix = 80/100 = .80
        ])
        res = run_ist(df)
        self.assertFalse(res.blocked, res.gates[res.gates["STATUS"] == "FAIL"].to_dict("records"))
        self.assertEqual(len(res.eligible), 2)
        self.assertEqual(set(res.ist_lines["Branch Code To"]), {"11"})
        self.assertEqual(set(res.ist_lines["Branch Code From"]), {"10"})
        self.assertEqual(res.ist_lines["Quantity"].sum(), 5)
        self.assertEqual(set(res.ist_lines["SKU"]), {"4MSR1-01-30", "4MSR1-01-32"})
        self.assertEqual(res.eligible["TARGET_FINAL_QTY"].iloc[0], 10)

    def test_template_columns_exact(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 3}, TOTAL_SALES=20),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, TOTAL_SALES=80),
        ])
        res = run_ist(df)
        self.assertEqual(list(res.ist_lines.columns),
                         ["SKU", "Quantity", "Branch Code From", "Branch Code To",
                          "Movement Type", "is_quick_com"])
        self.assertEqual(set(res.ist_lines["Movement Type"]), {"TRANSFER"})
        self.assertEqual(set(res.ist_lines["is_quick_com"]), {"false"})

    def test_jit_row_is_never_a_donor(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 3}, JIT_QTY=5, TOTAL_SALES=20),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, TOTAL_SALES=80),
        ])
        res = run_ist(df)
        self.assertTrue(res.ist_lines.empty)
        self.assertNotIn("10", set(res.not_possible["BRANCH_CODE"]))

    def test_full_size_store_receives_but_never_donates(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 3}, TOTAL_SALES=10, SALES_LAST_30_DAYS=1),
            filler("10", 190),
            row("11", "4MSR1-01", {"S": 1, "M": 1, "L": 1, "XL": 1}, TOTAL_SALES=90, SALES_LAST_30_DAYS=9),
            filler("11", 10),
        ])
        res = run_ist(df)
        self.assertEqual(set(res.ist_lines["Branch Code From"]), {"10"})
        self.assertEqual(set(res.ist_lines["Branch Code To"]), {"11"})
        self.assertTrue(res.eligible["TARGET_WAS_ALREADY_FULL_SIZE"].all())

    def test_different_cities_never_merge(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 3}, CITY="Bangalore"),
            row("20", "4MSR1-01", {"L": 4, "XL": 1}, CITY="Mumbai", STATE="Maharashtra"),
        ])
        res = run_ist(df)
        self.assertTrue(res.ist_lines.empty)
        self.assertTrue((res.not_possible["OUTCOME_REASON"] == "SINGLE_STORE_NO_MERGE").all())

    def test_bengaluru_and_bangalore_pool_together(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 3}, CITY="Bengaluru", TOTAL_SALES=20),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, CITY="Bangalore", TOTAL_SALES=80),
        ])
        res = run_ist(df)
        self.assertEqual(len(res.ist_lines), 2)
        self.assertEqual(set(res.eligible["CITY"]), {"BANGALORE"})

    def test_near_and_not_possible_routing(self):
        # merged curve is S+M+L: 3 core, 3 total -> one size short of the rule
        near = frame([
            row("10", "4MSR1-01", {"S": 2}, TOTAL_SALES=20),
            row("11", "4MSR1-01", {"M": 1, "L": 1}, TOTAL_SALES=80),
        ])
        res = run_ist(near)
        self.assertTrue(res.ist_lines.empty)
        self.assertEqual(set(res.near["SIZES_SHORT"]), {1})

        # merged curve is S only -> 2 core and 1 total short
        far = frame([
            row("10", "4MSR1-01", {"S": 2}, TOTAL_SALES=20),
            row("11", "4MSR1-01", {"S": 1}, TOTAL_SALES=80),
        ])
        res = run_ist(far)
        self.assertEqual(set(res.not_possible["OUTCOME_REASON"]), {"SIZE_GAP_UNRECOVERABLE"})
        self.assertEqual(set(res.not_possible["SIZES_SHORT"]), {3})


def all_health(res):
    return pd.concat([res.eligible, res.near, res.not_possible], ignore_index=True)


class TestSalesMetrics(unittest.TestCase):
    def test_blend_is_sixty_forty_on_shares(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 1, "M": 1}, TOTAL_SALES=30, SALES_LAST_30_DAYS=0),
            row("10", "4MSR2-01", {"L": 1, "XL": 1}, TOTAL_SALES=70, SALES_LAST_30_DAYS=10),
            row("11", "4MSR1-01", {"L": 1, "XL": 1}, TOTAL_SALES=1, SALES_LAST_30_DAYS=0),
        ])
        res = run_ist(df)
        got = all_health(res)
        got = got[got["BRANCH_CODE"].eq("10") & got["SKU_GROUP"].eq("4MSR1-01")]
        # lifetime share of fit 30/100 = .30, recent 0/10 = 0 -> .6*.30 + .4*0 = .18
        self.assertAlmostEqual(float(got["STORE_SALES_MIX_REPORTED_ONLY"].iloc[0]), 0.18, places=6)

    def test_city_share_is_the_primary_rank_not_fit_mix(self):
        """A narrow-assortment store must not win on a 100% fit mix alone."""
        rows = [
            row("10", "4MSR1-01", {"S": 2, "M": 3}, TOTAL_SALES=50, SALES_LAST_30_DAYS=5),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, TOTAL_SALES=200, SALES_LAST_30_DAYS=20),
        ]
        rows += [filler("11", 95, sku=f"4FILL11{i}-01") for i in range(19)]
        res = run_ist(frame(rows))
        got = all_health(res)
        got = got[got["SKU_GROUP"].eq("4MSR1-01")].set_index("BRANCH_CODE")
        self.assertAlmostEqual(float(got.loc["10", "STORE_SALES_MIX_REPORTED_ONLY"]), 1.0, places=6)
        self.assertLess(float(got.loc["11", "STORE_SALES_MIX_REPORTED_ONLY"]), 0.2)
        # 11 sells 200 of the SKU against 10's 50, so 11 must win
        self.assertEqual(set(res.ist_lines["Branch Code To"]), {"11"})

    def test_fit_strength_breaks_a_city_share_tie(self):
        rows = [
            row("10", "4MSR1-01", {"S": 2, "M": 3}, TOTAL_SALES=100, SALES_LAST_30_DAYS=10),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, TOTAL_SALES=100, SALES_LAST_30_DAYS=10),
            # store 10 also trades a lot of a different fit, diluting its Slim strength
            filler("10", 900, fit="Baggy Fit", sku="4FILL10B-01"),
        ]
        res = run_ist(frame(rows))
        got = all_health(res)
        got = got[got["SKU_GROUP"].eq("4MSR1-01")].set_index("BRANCH_CODE")
        self.assertAlmostEqual(float(got.loc["10", "STORE_CITY_SHARE_RANKING"]),
                               float(got.loc["11", "STORE_CITY_SHARE_RANKING"]), places=6)
        self.assertGreater(float(got.loc["11", "STORE_FIT_STRENGTH_INDEX"]),
                           float(got.loc["10", "STORE_FIT_STRENGTH_INDEX"]))
        self.assertEqual(set(res.ist_lines["Branch Code To"]), {"11"})

    def test_low_confidence_flag_set_below_threshold(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 1}, TOTAL_SALES=3),
            row("11", "4MSR1-01", {"L": 1, "XL": 1}, TOTAL_SALES=2),
        ])
        res = run_ist(df)
        self.assertTrue(all_health(res)["LOW_CONFIDENCE_MIX"].all())

    def test_full_tie_falls_to_pool_inventory_then_branch(self):
        df = frame([
            row("11", "4MSR1-01", {"S": 1, "M": 1}, TOTAL_SALES=50, SALES_LAST_30_DAYS=5),
            row("10", "4MSR1-01", {"L": 5, "XL": 5}, TOTAL_SALES=50, SALES_LAST_30_DAYS=5),
        ])
        res = run_ist(df)
        self.assertEqual(set(res.ist_lines["Branch Code To"]), {"10"})


class TestExclusions(unittest.TestCase):
    def test_plus_mp_barrel_and_excluded_branches_never_appear(self):
        df = frame([
            row("10", "4BJE1-01", {"S": 2, "M": 3}),                     # plus-size prefix
            row("11", "4BJE1-01", {"L": 4, "XL": 1}),
            row("12", "MP4MSR1-01", {"S": 2, "M": 3}),                   # marketplace
            row("13", "MP4MSR1-01", {"L": 4, "XL": 1}),
            row("14", "4MSR9-01", {"S": 2, "M": 3}, FIT="Barrel Fit"),   # business hold
            row("15", "4MSR9-01", {"L": 4, "XL": 1}, FIT="Barrel Fit"),
            row("98", "4MSR8-01", {"S": 2, "M": 3}),                     # excluded branch
            row("16", "4MSR8-01", {"L": 4, "XL": 1}),
        ])
        res = run_ist(df)
        self.assertTrue(res.ist_lines.empty)
        everything = pd.concat([res.eligible, res.near, res.not_possible])
        self.assertTrue(everything.empty or not everything["BRANCH_CODE"].isin(["98"]).any())

    def test_blank_branch_dropped_and_counted(self):
        df = frame([
            row("", "4MSR1-01", {"S": 2, "M": 3}),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}),
        ])
        _, audit, _ = build_universe(df)
        dropped = audit.loc[audit["FILTER_REASON"].eq("BLANK_BRANCH_CODE_DROPPED"), "ROWS_DROPPED"].iloc[0]
        self.assertEqual(int(dropped), 1)
        res = run_ist(df)
        self.assertTrue(res.ist_lines.empty)

    def test_trousers_rows_are_dropped(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 3}, NEW_CATEGORY="TROUSERS"),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, NEW_CATEGORY="TROUSERS"),
        ])
        res = run_ist(df)
        self.assertTrue(res.ist_lines.empty)


class TestGeography(unittest.TestCase):
    def test_branch_85_overridden_to_noida_with_audit(self):
        df = frame([
            row("85", "4MSR1-01", {"S": 2, "M": 3}, CITY="Gurugram", STATE="Haryana"),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, CITY="Gurugram", STATE="Haryana"),
        ])
        res = run_ist(df)
        self.assertTrue(res.ist_lines.empty, "85 must not pool with Gurugram")
        audit = res.city_override_audit
        self.assertIn("85", set(audit["BRANCH_CODE"]))
        row85 = audit[audit["BRANCH_CODE"].eq("85")].iloc[0]
        self.assertEqual(row85["CITY_BEFORE"], "GURGAON")
        self.assertEqual(row85["CITY_AFTER"], "NOIDA")

    def test_all_overrides_are_audited(self):
        df = frame([row("10", "4MSR1-01", {"S": 1})])
        res = run_ist(df)
        self.assertEqual(set(IST_CITY_OVERRIDES), set(res.city_override_audit["BRANCH_CODE"]))


class TestGates(unittest.TestCase):
    def test_clean_run_passes_every_gate(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 3}, TOTAL_SALES=20),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, TOTAL_SALES=80),
        ])
        res = run_ist(df)
        self.assertFalse((res.gates["STATUS"] == "FAIL").any(), res.gates.to_dict("records"))

    def test_write_is_blocked_when_a_gate_fails(self):
        import tempfile
        from bottomwear_ist_io import write_workbook
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 3}, TOTAL_SALES=20),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, TOTAL_SALES=80),
        ])
        res = run_ist(df)
        res.gates.loc[len(res.gates)] = {"CHECK": "SYNTHETIC", "STATUS": "FAIL", "DETAIL": "forced"}
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                write_workbook(res, tmp)

    def test_no_self_transfer_ever(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 2, "M": 3}, TOTAL_SALES=20),
            row("11", "4MSR1-01", {"L": 4, "XL": 1}, TOTAL_SALES=80),
            row("12", "4MSR1-01", {"XS": 1}, TOTAL_SALES=5),
        ])
        res = run_ist(df)
        self.assertTrue((res.ist_lines["Branch Code From"] != res.ist_lines["Branch Code To"]).all())


class TestCoverage(unittest.TestCase):
    def test_coverage_flags_single_store_cities(self):
        df = frame([
            row("10", "4MSR1-01", {"S": 1}, CITY="Bangalore"),
            row("11", "4MSR1-01", {"M": 1}, CITY="Bangalore"),
            row("20", "4MSR1-01", {"L": 1}, CITY="Patna", STATE="Bihar"),
        ])
        res = run_ist(df)
        cov = res.coverage
        blr = cov[cov["LEVEL"].eq("CITY") & cov["CITY"].eq("BANGALORE")].iloc[0]
        patna = cov[cov["LEVEL"].eq("CITY") & cov["CITY"].eq("PATNA")].iloc[0]
        self.assertTrue(bool(blr["IST_CAPABLE"]))
        self.assertFalse(bool(patna["IST_CAPABLE"]))
        self.assertEqual(int(cov[cov["LEVEL"].eq("TOTAL")]["STORES"].iloc[0]), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
