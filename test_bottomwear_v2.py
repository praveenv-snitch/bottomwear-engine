import unittest
from copy import deepcopy
from dataclasses import replace
import json
import tempfile
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import (
    ACTIVE_FIT_VALUES, COLOUR_RULES, DEPTH_FALLBACK, FIT_PATTERNS, FIT_VALUES, SIZE_WINDOWS, RunConfig, apply_authorized_source_overrides, build_controlled_legacy_need, build_priority, build_size_curve,
    calculate_need_v2, enrich_result, freeze_sources, is_plus_size_sku, normalize_colour, normalize_fit,
    run_v2_heuristic, validate_config, validate_result, build_store_totals, LONGTAIL_CATEGORIES, _colour_start,
    CATEGORY_SPECS, CategorySpec, JEANS, build_governed_rules, build_size_ratios,
    calculate_need_v1, get_category_spec, normalize_fit_detail, normalize_token, normalize_sku,
    TROUSERS_FIT_PATTERNS, TROUSERS_FIT_VALUES, TROUSERS_FIT_VOCAB, build_dimensions,
    TROUSERS_COLOUR_ALIASES, TROUSERS_COLOUR_RULES, COLOUR_ALIASES, TROUSERS,
    RULE_VERSION, STATUS_RANK, PLUS_PREFIXES, LONGTAIL_CATEGORIES, SIZE_ORDER,
)
from bottomwear_v1_baseline import run_v1_baseline
from bottomwear_optimizer_shadow import run_global_optimizer_shadow
from bottomwear_v2_io import (SOURCE_QUERIES, V1_COMPARISON_SOURCES, category_source_queries, legacy_dashboard_payload,
                              load_frozen_snapshot, load_snowflake_settings, save_frozen_snapshot,
                              validate_legacy_contracts, write_legacy_outputs)


def synthetic_sources(spec: CategorySpec = JEANS):
    """Minimal end-to-end fixture for one category.

    Only the category token is spec-driven. The FIT strings below ("Baggy Fit",
    "Super Baggy", "Wide Leg") are jeans vocabulary; a trousers fixture needs its own
    fit strings and is built in S2 rather than derived from this one.
    """
    category = spec.category
    size_cols = {f"{s}_UNITS": 0 for s in ("XS", "S", "M", "L", "XL", "XXL")}
    jit_cols = {f"JIT_{'2XL' if s == 'XXL' else s}_UNITS": 0 for s in ("XS", "S", "M", "L", "XL", "XXL")}
    master_rows = []
    for branch, store, zone in (("1", "Alpha", "NORTH"), ("2", "Beta", "SOUTH")):
        master_rows.append({"BRANCH_CODE": branch, "MARKETPLACE_MAPPED": store, "STATE": zone,
                            "SKU_GROUP": "EXIST1", "COLOR": "Blue", "BASE_STOCK": 120, "NEW_CATEGORY": category,
                            "INVENTORY": 0, "JIT_QTY": 0, "SALES_LAST_7_DAYS": 10, "SALES_LAST_15_DAYS": 20,
                            "SALES_LAST_30_DAYS": 30, **size_cols, **jit_cols})
    ideal = pd.DataFrame([
        {"BRANCH_CODE": "1", "STORE": "Alpha", "CAT_MIX": 1.0, "META1": "Baggy Fit", "META_MIX": 1.0, "DEPTH": 12},
        {"BRANCH_CODE": "2", "STORE": "Beta", "CAT_MIX": 1.0, "META1": "Baggy Fit", "META_MIX": 1.0, "DEPTH": 12},
    ])
    metafields = pd.DataFrame([
        {"SKU_GROUP": "EXIST1", "CATEGORY": category, "FIT": "Baggy Fit"},
        {"SKU_GROUP": "SKU-BLUE", "CATEGORY": category, "FIT": "Super Baggy"},
        {"SKU_GROUP": "SKU-GREY", "CATEGORY": category, "FIT": "Wide Leg"},
        {"SKU_GROUP": "4BJE-PLUS", "CATEGORY": category, "FIT": "Baggy"},
    ])
    delta = pd.DataFrame([
        {"BRANCH_CODE": "1", "CATEGORY": category, "ZONE": "NORTH", "CLUSTER": "A", "CLUSTER_POC": "P1", "INVENTORY": 0, "JIT_QTY": 0},
        {"BRANCH_CODE": "2", "CATEGORY": category, "ZONE": "SOUTH", "CLUSTER": "B", "CLUSTER_POC": "P2", "INVENTORY": 0, "JIT_QTY": 0},
    ])
    targets = pd.DataFrame([{"BRANCH": "1", "TARGET": "1000", "DATE": "2026-09-01"}, {"BRANCH": "2", "TARGET": "900", "DATE": "2026-09-01"}])
    wh_rows = []
    for sku, colour, wh in (("SKU-BLUE", "Blue", "NORTH"), ("SKU-GREY", "Grey", "SOUTH"), ("4BJE-PLUS", "Black", "NORTH")):
        wh_rows.append({"SKU_GROUP": sku, "FIT": "Baggy Fit", "ALLOCATION_STATUS": "Fresh", "WAREHOUSE_LOCATION": wh,
                        "LIVE_DATE": "2026-08-01", "COLOR": colour,
                        "XS_UNITS": 4, "S_UNITS": 12, "M_UNITS": 16, "L_UNITS": 16, "XL_UNITS": 8, "XXL_UNITS": 4})
    sales = pd.DataFrame([
        {"BRANCH_CODE": b, "SKU_GROUP": "EXIST1", "SIZE": size, "SHIPPING_QUANTITY": qty}
        for b in ("1", "2") for size, qty in ((28, 2), (30, 6), (32, 8), (34, 8), (36, 4), (38, 2))
    ])
    uni_rows = []
    for sku, colour, facilities in (("SKU-BLUE", "Blue", ("SAPL-NORTH-TAURU",)), ("SKU-GREY", "Grey", ("SAPL-WH2", "SAPL-WH1"))):
        for code in (28, 30, 32, 34, 36, 38):
            for fac in facilities:
                uni_rows.append({"CATEGORY_NAME": category, "FACILITY": fac, "ITEM_SKUCODE": f"{sku}-{code}",
                                 "COLOR": colour, "INVENTORY": 50, "COST_PRICE": 100})
    return {
        "offline_ideal": ideal,
        "offline_ideal_v1": ideal.copy(deep=True),
        "offline_master": pd.DataFrame(master_rows),
        "metafields": metafields,
        "store_category_delta": delta,
        "mtd_target": targets,
        "warehouse_stock": pd.DataFrame(wh_rows),
        "sales_history": sales,
        "south_rulebook": pd.DataFrame([{"STORE_NAME": "Alpha", "FRESH_ORDER_DAY": "Thursday", "RPL_ORDER_DAY": "Friday"}, {"STORE_NAME": "Beta", "FRESH_ORDER_DAY": "Thursday", "RPL_ORDER_DAY": "Friday"}]),
        "north_rulebook": pd.DataFrame([{"STORE_NAME": "Alpha", "FRESH_ORDER_DAY": "Thursday", "RPL_ORDER_DAY": "Friday"}, {"STORE_NAME": "Beta", "FRESH_ORDER_DAY": "Thursday", "RPL_ORDER_DAY": "Friday"}]),
        "unicommerce": pd.DataFrame(uni_rows),
        "uc_import": pd.DataFrame([{"STORE_CODE": "1", "SHORT_NAME": "ALPHA", "STORE_NAME": "Alpha FOFO"}, {"STORE_CODE": "2", "SHORT_NAME": "BETA", "STORE_NAME": "Beta FOCO"}]),
    }


class EngineTests(unittest.TestCase):
    def test_normalizers(self):
        self.assertEqual(normalize_fit("  tappered-fit "), "CARROT")
        self.assertEqual(normalize_fit("mystery"), "OTHERS")
        self.assertEqual(normalize_colour("Greyish Blue"), "Blue")
        self.assertTrue(is_plus_size_sku(" 4bje-001"))
        self.assertEqual(normalize_fit("  tappered-fit ", JEANS), "CARROT")
        self.assertEqual(normalize_colour("Greyish Blue", JEANS), "Blue")
        self.assertEqual(set(JEANS.colour_rules), {"Blue", "Black", "Grey", "White", "Others"})
        self.assertEqual(len(JEANS.fit_values), 11)
        self.assertEqual(len(JEANS.active_fit_values), 10)
        self.assertIn("BARREL", JEANS.fit_values)
        self.assertNotIn("BARREL", JEANS.active_fit_values)
        # The spec must be the same objects as the module constants, not copies: shared
        # identity is what keeps dict iteration order -- and therefore emitted row order --
        # identical between the spec-driven and the legacy paths.
        self.assertIs(JEANS.fit_patterns, FIT_PATTERNS)
        self.assertIs(JEANS.colour_rules, COLOUR_RULES)
        self.assertEqual(JEANS.fit_values, FIT_VALUES)
        self.assertEqual(JEANS.active_fit_values, ACTIVE_FIT_VALUES)

    def test_authorized_branch_overrides_are_exact_and_audited(self):
        raw = synthetic_sources()
        raw["offline_master"] = pd.concat([raw["offline_master"], pd.DataFrame([{
            **raw["offline_master"].iloc[0].to_dict(), "BRANCH_CODE": "", "MARKETPLACE_MAPPED": "Snitch - COCO - Bouleward Walk"
        }])], ignore_index=True)
        overridden, audit = apply_authorized_source_overrides(raw)
        self.assertEqual(overridden["offline_master"].iloc[-1]["BRANCH_CODE"], "150")
        self.assertEqual(int(audit["AFFECTED_ROW_COUNT"].sum()), 1)

    def test_zero_meta_mix_keeps_sales_driven_need_and_barrel_is_held(self):
        raw = synthetic_sources()
        raw["offline_ideal"] = pd.DataFrame([
            {"BRANCH_CODE": "1", "STORE": "Alpha", "CAT_MIX": 1.0, "META1": "Baggy Fit", "META_MIX": 0.0, "DEPTH": 12},
            {"BRANCH_CODE": "1", "STORE": "Alpha", "CAT_MIX": 1.0, "META1": "Barrel Fit", "META_MIX": 1.0, "DEPTH": 12},
        ])
        result = run_v2_heuristic(raw, RunConfig(), "ZERO_META")
        need = result.datasets["need_components"].set_index("NORMALIZED_FIT")
        self.assertGreater(int(need.loc["BAGGY", "NEED"]), 0)
        self.assertEqual(int(need.loc["BARREL", "NEED"]), 0)
        self.assertFalse(bool(need.loc["BARREL", "ELIGIBLE_FIT"]))
        self.assertFalse(result.datasets["allocation_options"].get("FIT", pd.Series(dtype=str)).eq("BARREL").any())

    def test_need_uses_50_50_opp_sales_meta_mix_blend(self):
        """Kanishk's 2026-09-18 change: the outer blend is 50/50, not the old 70/30.
        OPP_SALES_MIX=1.0 (all sales in-fit) and META_MIX=0.2 make the two blends
        diverge (70/30 -> NEED 8, 50/50 -> NEED 6) so this locks the new constant.

        Still 6 under the 2026-09-25 store-level formula: this fixture's CAT_MIX and
        OPP_SALES_MIX_CAT are both 1.0 (one store, one category, no other inventory), so
        every category-share multiplier is the identity here. test_need_uses_store_level_
        target_mix below is the one that discriminates the formula's shape."""
        raw = synthetic_sources()
        raw["offline_ideal"].loc[raw["offline_ideal"]["BRANCH_CODE"].eq("1"), "META_MIX"] = 0.2
        result = run_v2_heuristic(raw, RunConfig(), "MIX_BLEND")
        need = result.datasets["need_components"]
        row = need[(need["BRANCH_CODE"].eq("1")) & (need["NORMALIZED_FIT"].eq("BAGGY"))].iloc[0]
        self.assertAlmostEqual(row["OPP_SALES_MIX"], 1.0)
        self.assertAlmostEqual(row["META_MIX"], 0.2)
        self.assertEqual(int(row["NEED"]), 6)

    def _store_level_fixture(self, other_category: str, other_inventory: int = 288,
                             other_sales: tuple[int, int, int] = (90, 180, 270)):
        """Branch 1 with a second category alongside jeans, so the category-share terms bite.

        Jeans at branch 1: 12 full-size units (2 per size), sales 10/20/30.
        Other category:    `other_inventory` units, sales `other_sales`.
        CAT_MIX 0.4, META_MIX 0.5, DEPTH 12, BASE_STOCK 120.
        """
        raw = synthetic_sources()
        master = raw["offline_master"]
        jeans1 = master["BRANCH_CODE"].eq("1") & master["SKU_GROUP"].eq("EXIST1")
        for s in ("XS", "S", "M", "L", "XL", "XXL"):
            master.loc[jeans1, f"{s}_UNITS"] = 2
        master.loc[jeans1, "INVENTORY"] = 12
        ideal1 = raw["offline_ideal"]["BRANCH_CODE"].eq("1")
        raw["offline_ideal"].loc[ideal1, "CAT_MIX"] = 0.4
        raw["offline_ideal"].loc[ideal1, "META_MIX"] = 0.5
        other = {f"{s}_UNITS": 0 for s in ("XS", "S", "M", "L", "XL", "XXL")}
        other.update({f"JIT_{'2XL' if s == 'XXL' else s}_UNITS": 0 for s in ("XS", "S", "M", "L", "XL", "XXL")})
        other.update({"BRANCH_CODE": "1", "MARKETPLACE_MAPPED": "Alpha", "STATE": "NORTH",
                      "SKU_GROUP": "OTHERCAT1", "COLOR": "Blue", "BASE_STOCK": 120,
                      "NEW_CATEGORY": other_category, "INVENTORY": other_inventory, "JIT_QTY": 0,
                      "SALES_LAST_7_DAYS": other_sales[0], "SALES_LAST_15_DAYS": other_sales[1],
                      "SALES_LAST_30_DAYS": other_sales[2]})
        raw["offline_master"] = pd.concat([master, pd.DataFrame([other])], ignore_index=True)
        return raw

    def test_need_uses_store_level_target_mix(self):
        """Kanishk's 2026-09-25 formula, hand-computed end to end.

            TARGET_MIX = ((META_MIX x CAT_MIX) + (OPP_FIT x OPP_CAT)) / 2 - (INV_FIT x INV_CAT)
            NEED       = ceil(TARGET_MIX x BASE_STOCK / DEPTH)

        With jeans 12 full-size units and sales 10/20/30 against a Shirts row of 288 units and
        sales 90/180/270, so store totals are 300 units and 100/200/300 sales:

            OPP_CAT    = .60x(10/100) + .25x(20/200) + .15x(30/300) = 0.10
            INV_CAT    = 12/300                                     = 0.04
            OPP_FIT    = 1.0   (all jeans sales are BAGGY)
            INV_FIT    = 1.0   (all jeans full-size units are BAGGY)
            TARGET_MIX = ((0.5 x 0.4) + (1.0 x 0.10))/2 - (1.0 x 0.04) = 0.15 - 0.04 = 0.11
            NEED       = ceil(0.11 x 120 / 12) = ceil(1.1) = 2

        The superseded formula -- ((OPP_FIT x .5) + (META_MIX x .5) - INV_FIT) x CAT_MIX x
        BASE_STOCK / DEPTH -- gives (0.5 + 0.25 - 1.0) x 0.4 x 10 = -1.0, i.e. NEED 0 here, so
        this pins the new shape rather than merely re-deriving the old one.
        """
        result = run_v2_heuristic(self._store_level_fixture("Shirts"), RunConfig(), "STORE_LEVEL")
        need = result.datasets["need_components"]
        row = need[need["BRANCH_CODE"].eq("1") & need["NORMALIZED_FIT"].eq("BAGGY")].iloc[0]
        self.assertAlmostEqual(row["OPP_SALES_MIX_CAT"], 0.10)
        self.assertAlmostEqual(row["CAT_FULL_SIZE_INV_MIX"], 0.04)
        self.assertAlmostEqual(row["OPP_SALES_MIX"], 1.0)
        self.assertAlmostEqual(row["FULL_OPTION_INV_MIX"], 1.0)
        self.assertAlmostEqual(row["TARGET_MIX"], 0.11)
        self.assertEqual(int(row["NEED"]), 2)

    def test_cat_mix_is_not_applied_twice(self):
        """CAT_MIX lives inside the meta term only -- it is no longer an outer multiplier.

        Same fixture as above. If the old outer `x CAT_MIX` were still present, NEED_RAW would
        be 0.11 x 0.4 x 10 = 0.44 and NEED would round to 1 instead of 2. Guards against a
        re-merge quietly reintroducing the multiplier on top of the new term-wise shares."""
        result = run_v2_heuristic(self._store_level_fixture("Shirts"), RunConfig(), "NO_DOUBLE_CAT_MIX")
        need = result.datasets["need_components"]
        row = need[need["BRANCH_CODE"].eq("1") & need["NORMALIZED_FIT"].eq("BAGGY")].iloc[0]
        self.assertAlmostEqual(row["NEED_RAW"], 1.1)
        self.assertEqual(int(row["NEED"]), 2)

    def test_longtail_categories_excluded_from_store_totals(self):
        """A long-tail category must not reach any store-total denominator (Kanishk, 2026-09-25).

        Runs the same fixture twice, once with the second category tagged `Shirts` and once
        `Perfumes` -- with 10x the inventory and sales, so a leak could not go unnoticed. Every
        need number must be byte-identical to a jeans-only store, because the whole Perfumes
        row is removed from both the inventory and the sales denominator."""
        shirts = run_v2_heuristic(self._store_level_fixture("Shirts", 0, (0, 0, 0)), RunConfig(), "NO_TAIL")
        tail = run_v2_heuristic(self._store_level_fixture("Perfumes", 2880, (900, 1800, 2700)), RunConfig(), "TAIL")

        def baggy(result):
            n = result.datasets["need_components"]
            return n[n["BRANCH_CODE"].eq("1") & n["NORMALIZED_FIT"].eq("BAGGY")].iloc[0]

        base, with_tail = baggy(shirts), baggy(tail)
        for column in ("OPP_SALES_MIX_CAT", "CAT_FULL_SIZE_INV_MIX", "TARGET_MIX",
                       "STORE_TOTAL_INV_EX_LONGTAIL", "STORE_TOTAL_SALES_7D_EX_LONGTAIL"):
            self.assertAlmostEqual(with_tail[column], base[column], msg=f"long tail leaked into {column}")
        self.assertEqual(int(with_tail["NEED"]), int(base["NEED"]))
        audit = tail.datasets["store_totals_audit"].set_index("BRANCH_CODE").loc["1"]
        self.assertEqual(float(audit["LONGTAIL_INV"]), 2880.0)
        self.assertEqual(float(audit["STORE_TOTAL_INV_ALL"]), 2892.0)
        self.assertEqual(float(audit["STORE_TOTAL_INV_EX_LONGTAIL"]), 12.0)

    def test_longtail_gate_passes_and_catches_a_broken_partition(self):
        """The gate must be present, must pass on a real run, and must actually fail when the
        store totals stop reconciling -- a gate that can only ever pass proves nothing."""
        frozen, _ = freeze_sources(self._store_level_fixture("Perfumes", 2880, (900, 1800, 2700)))
        config = RunConfig()
        result = run_v2_heuristic(frozen, config, "TAIL_GATE")
        result = enrich_result(result, frozen, config, "TAIL_GATE", "2026-09-25T12:00:00+05:30")
        self.assertEqual(self._gate(result, "LONGTAIL_EXCLUDED_FROM_STORE_TOTALS"), ["PASS"])

        # Corrupt the partition: kept + removed no longer reconciles to the untouched total.
        result.datasets["store_totals_audit"].loc[0, "LONGTAIL_INV"] += 1
        rows = validate_result(result, pd.DataFrame(), pd.DataFrame(), config, "TAIL_GATE_BROKEN")
        status = rows.loc[rows["CHECK"].eq("LONGTAIL_EXCLUDED_FROM_STORE_TOTALS"), "STATUS"].tolist()
        self.assertEqual(status, ["FAIL"])

    def test_marketplace_skus_excluded_from_need(self):
        """MP-prefixed SKU_GROUPs must not influence NEED/OPP_SALES_MIX/FULL_OPTION_INV_MIX,
        mirroring the existing plus-size exclusion (2026-09-22 audit found MP was excluded
        from the allocation candidate pool but not from calculate_need_v2 at all). Adding a
        very large MP-tagged row (500 units/day sales, 60 full-size units) at the same
        branch+fit as the existing EXIST1 row must leave every category-scoped numerator
        byte-identical to a run without it -- if one changed, MP leaked into the mix.

        Narrowed 2026-09-25, deliberately: this used to assert NEED itself was unchanged. The
        store-level need formula introduced store totals as denominators, and by the standing
        rule (STATE.md, 2026-09-22) a store-level denominator is a genuine store total that
        includes everything the store holds -- plus-size and MP alike. So an MP row now does
        move NEED, through STORE_TOTAL_*, while remaining excluded from every numerator. That
        is the intended behaviour and is asserted explicitly below, not merely tolerated."""
        raw_baseline = synthetic_sources()
        baseline = run_v2_heuristic(raw_baseline, RunConfig(), "NO_MP")
        need_baseline = baseline.datasets["need_components"]
        row_baseline = need_baseline[need_baseline["BRANCH_CODE"].eq("1") & need_baseline["NORMALIZED_FIT"].eq("BAGGY")].iloc[0]

        raw_with_mp = synthetic_sources()
        size_cols = {f"{s}_UNITS": 10 for s in ("XS", "S", "M", "L", "XL", "XXL")}
        jit_cols = {f"JIT_{'2XL' if s == 'XXL' else s}_UNITS": 0 for s in ("XS", "S", "M", "L", "XL", "XXL")}
        mp_row = {"BRANCH_CODE": "1", "MARKETPLACE_MAPPED": "Alpha", "STATE": "NORTH",
                  "SKU_GROUP": "MP-BAGGY-1", "COLOR": "Black", "BASE_STOCK": 120, "NEW_CATEGORY": "JEANS",
                  "INVENTORY": 200, "JIT_QTY": 0, "SALES_LAST_7_DAYS": 500, "SALES_LAST_15_DAYS": 500,
                  "SALES_LAST_30_DAYS": 500, **size_cols, **jit_cols}
        raw_with_mp["metafields"] = pd.concat([raw_with_mp["metafields"], pd.DataFrame([
            {"SKU_GROUP": "MP-BAGGY-1", "CATEGORY": "JEANS", "FIT": "Baggy Fit"}
        ])], ignore_index=True)
        raw_with_mp["offline_master"] = pd.concat(
            [raw_with_mp["offline_master"], pd.DataFrame([mp_row])], ignore_index=True)

        result = run_v2_heuristic(raw_with_mp, RunConfig(), "WITH_MP")
        need = result.datasets["need_components"]
        row = need[need["BRANCH_CODE"].eq("1") & need["NORMALIZED_FIT"].eq("BAGGY")].iloc[0]

        # Numerators: every category-scoped quantity must be untouched by the MP row.
        for column in ("OPP_SALES_MIX", "FULL_OPTION_INV_MIX", "CAT_SALES_7D", "CAT_SALES_15D",
                       "CAT_SALES_30D", "CAT_FULL_SIZE_INV"):
            self.assertAlmostEqual(row[column], row_baseline[column], msg=f"MP leaked into {column}")
        self.assertFalse(result.datasets["allocation_options"]["SKU_GROUP"].eq("MP-BAGGY-1").any())
        # Denominator: the store total is a genuine store total, so it does see the MP row.
        self.assertGreater(row["STORE_TOTAL_INV_EX_LONGTAIL"], row_baseline["STORE_TOTAL_INV_EX_LONGTAIL"])
        self.assertGreater(row["STORE_TOTAL_SALES_7D_EX_LONGTAIL"], row_baseline["STORE_TOTAL_SALES_7D_EX_LONGTAIL"])

    def test_colour_guardrail_excludes_marketplace_and_plus_size(self):
        master = pd.DataFrame([
            {"BRANCH_CODE": "1", "SKU_GROUP": "REAL1", "COLOR": "Blue",
             "IS_PLUS_SIZE": False, "IS_MP": False, "IS_FULL_OPTION": True, "FULL_OPTION_UNITS": 20},
            {"BRANCH_CODE": "1", "SKU_GROUP": "MP-1", "COLOR": "Blue",
             "IS_PLUS_SIZE": False, "IS_MP": True, "IS_FULL_OPTION": True, "FULL_OPTION_UNITS": 999},
            {"BRANCH_CODE": "1", "SKU_GROUP": "4BJE-1", "COLOR": "Blue",
             "IS_PLUS_SIZE": True, "IS_MP": False, "IS_FULL_OPTION": True, "FULL_OPTION_UNITS": 999},
        ])
        result = _colour_start(master, sku_dim=pd.DataFrame())
        self.assertEqual(result["1"]["Blue"], 20)

    def test_size_curve_core_and_exact_depth(self):
        result = build_size_curve({s: 20 for s in ("XS", "S", "M", "L", "XL", "XXL")},
                                  {"XS": .9, "S": .02, "M": .02, "L": .02, "XL": .02, "XXL": .02}, 12,
                                  [("XS", "S", "M", "L", "XL", "XXL")], historical_units=100)
        self.assertTrue(result.feasible)
        self.assertEqual(sum(result.allocation.values()), 12)
        self.assertTrue(all(result.allocation[s] >= 1 for s in ("S", "M", "L", "XL")))

    def test_engine_reconciliation_and_isolation(self):
        raw = synthetic_sources()
        frozen, digest = freeze_sources(raw)
        before = deepcopy(frozen)
        config = RunConfig()
        result = run_v2_heuristic(frozen, config, "TEST")
        result = enrich_result(result, frozen, config, "TEST", "2026-09-03T12:00:00+05:30")
        self.assertTrue(len(digest) == 64)
        self.assertTrue(result.datasets["validation_results"].query("CHECK != 'WMS_100_PERCENT_FEASIBLE'")["STATUS"].eq("PASS").all())
        self.assertFalse(result.datasets["allocation_options"]["SKU_GROUP"].map(is_plus_size_sku).any())
        self.assertEqual(result.metrics["need_options"], result.metrics["allocated_options"] + result.metrics["unfilled_options"])
        for key in frozen:
            pd.testing.assert_frame_equal(frozen[key], before[key])

    def test_fallback_map_has_depth_floor(self):
        self.assertEqual(DEPTH_FALLBACK, {24: 18, 18: 15, 15: 12})
        self.assertNotIn(12, DEPTH_FALLBACK)

    def test_v1_baseline_uses_independent_state(self):
        frozen, _ = freeze_sources(synthetic_sources())
        before = deepcopy(frozen)
        result = run_v1_baseline(frozen)
        self.assertEqual(result.metrics["need_options"], result.metrics["allocated_options"] + result.metrics["unfilled_options"])
        for key in frozen:
            pd.testing.assert_frame_equal(frozen[key], before[key])

    def test_controlled_comparison_uses_exact_v1_six_fit_demand(self):
        raw = synthetic_sources()
        v1_sources = deepcopy(raw)
        v1_sources["offline_ideal"] = v1_sources["offline_ideal_v1"].copy(deep=True)
        v1_result = run_v1_baseline(v1_sources, config=RunConfig())
        shared_need = build_controlled_legacy_need(v1_result.datasets["need_components"])
        controlled = run_v2_heuristic(raw, RunConfig(), "CONTROLLED", controlled_need=shared_need,
                                      legacy_six_fit_comparison=True)
        self.assertEqual(controlled.metrics["need_options"], v1_result.metrics["need_options"])
        self.assertEqual(set(controlled.datasets["controlled_comparison_demand"]["NORMALIZED_FIT"]),
                         set(shared_need["NORMALIZED_FIT"]))
        self.assertTrue(controlled.datasets["controlled_comparison_demand"]["CONTROLLED_TARGET_RANK"].notna().all())

    def test_optimizer_shadow_is_independent_and_reconciles(self):
        frozen, _ = freeze_sources(synthetic_sources())
        before = deepcopy(frozen)
        result = run_global_optimizer_shadow(frozen, RunConfig(), "OPT", beam_width=8, candidate_cap=4)
        self.assertEqual(result.strategy, "GLOBAL_OPTIMIZER_SHADOW")
        self.assertEqual(result.metrics["need_options"], result.metrics["allocated_options"] + result.metrics["unfilled_options"])
        self.assertFalse(result.metrics["optimality_proven"])
        for key in frozen:
            pd.testing.assert_frame_equal(frozen[key], before[key])

    def test_optimizer_shadow_uses_only_direct_post_full_depth_fallback(self):
        raw = synthetic_sources()
        raw["offline_ideal"]["DEPTH"] = 15
        raw["offline_master"]["BASE_STOCK"] = 15
        raw["warehouse_stock"] = raw["warehouse_stock"][raw["warehouse_stock"]["SKU_GROUP"].eq("SKU-BLUE")].copy()
        raw["warehouse_stock"].loc[:, ["XS_UNITS", "S_UNITS", "M_UNITS", "L_UNITS", "XL_UNITS", "XXL_UNITS"]] = [1, 2, 3, 3, 2, 1]
        frozen, _ = freeze_sources(raw)
        result = run_global_optimizer_shadow(frozen, RunConfig(include={"branch_code": ["1"]}), "OPT-FALLBACK", beam_width=8, candidate_cap=4)
        allocation = result.datasets["allocation_options"].iloc[0]
        self.assertEqual((allocation["ORIGINAL_DEPTH"], allocation["EFFECTIVE_DEPTH"]), (15, 12))
        self.assertTrue(bool(allocation["DEPTH_FALLBACK_USED"]))

    def test_legacy_dashboard_contract(self):
        frozen, _ = freeze_sources(synthetic_sources())
        config = RunConfig()
        result = enrich_result(run_v2_heuristic(frozen, config, "DASH"), frozen, config, "DASH", "2026-09-03T12:00:00+05:30")
        payload = legacy_dashboard_payload(result, "2026-09-03")
        self.assertEqual(set(payload), {"category", "run_date", "summary", "fulfillment_breakdown", "fit_requirements", "stores", "warehouses", "unfulfilled", "mapping", "residual", "eligible_stores"})
        self.assertEqual(set(payload["summary"]), {"total_need", "total_allocated", "total_unfilled", "loop1_total", "loop1_same", "loop1_cross", "loop2_total", "loop2_6size", "loop2_5size", "loop2_4size", "total_stores", "stores_unfilled"})
        self.assertTrue(payload["residual"])
        self.assertTrue(all("warehouse" in row and "total_units" in row for row in payload["residual"]))
        self.assertTrue(all(row["alloc_status"] in ("FRESH", "ONLINE NOOS", "STORE REPEAT") for rows in payload["warehouses"].values() for row in rows))
        self.assertTrue(validate_legacy_contracts(result, "DASH")["STATUS"].eq("PASS").all())

    def test_production_notebook_has_no_baseline_or_optimizer_path(self):
        nb = json.loads(Path("Bottomwear_Allocation_Engine_V2.ipynb").read_text(encoding="utf-8"))
        code_text = "\n".join("".join(c.get("source", [])) for c in nb["cells"] if c["cell_type"] == "code")
        self.assertNotIn("bottomwear_v1_baseline", code_text)
        self.assertNotIn("bottomwear_optimizer_shadow", code_text)
        self.assertNotIn("run_v1_baseline", code_text)
        self.assertNotIn("run_global_optimizer_shadow", code_text)
        self.assertIn('os.getenv("BOTTOMWEAR_INPUT_MODE", "SNAPSHOT")', code_text)

    def test_snowflake_example_supports_external_browser_without_password(self):
        settings = load_snowflake_settings("snowflake_config.example.json")
        self.assertEqual(settings["authenticator"], "externalbrowser")
        self.assertNotIn("password", settings)

    def test_depth_fallback_requires_original_depth_exhaustion(self):
        raw = synthetic_sources()
        raw["offline_ideal"]["DEPTH"] = 15
        raw["offline_master"]["BASE_STOCK"] = 15
        raw["warehouse_stock"] = raw["warehouse_stock"][raw["warehouse_stock"]["SKU_GROUP"].eq("SKU-BLUE")].copy()
        raw["warehouse_stock"].loc[:, ["XS_UNITS", "S_UNITS", "M_UNITS", "L_UNITS", "XL_UNITS", "XXL_UNITS"]] = [1, 2, 3, 3, 2, 1]
        frozen, _ = freeze_sources(raw)
        result = run_v2_heuristic(frozen, RunConfig(include={"branch_code": ["1"]}), "FALLBACK")
        fallback = result.datasets["allocation_options"]
        self.assertTrue(fallback["DEPTH_FALLBACK_USED"].any())
        self.assertTrue(((fallback["ORIGINAL_DEPTH"] == 15) & (fallback["EFFECTIVE_DEPTH"] == 12)).any())

    def test_explicit_south_requires_facility(self):
        checks = validate_config(RunConfig(include={"warehouse": ["SOUTH"]}))
        self.assertTrue(checks["STATUS"].eq("FAIL").any())
        checks = validate_config(RunConfig(include={"warehouse": ["SOUTH"], "facility": ["SAPL-WH2"]}))
        self.assertFalse(checks["STATUS"].eq("FAIL").any())

    def test_priority_method_must_be_recognized(self):
        checks = validate_config(RunConfig(priority_method="NOT_A_METHOD"))
        self.assertTrue(checks.set_index("CHECK").loc["priority_method", "STATUS"] == "FAIL")
        checks = validate_config(RunConfig(priority_method="mtd_target"))
        self.assertEqual(checks.set_index("CHECK").loc["priority_method", "STATUS"], "PASS")
        checks = validate_config(RunConfig())
        self.assertEqual(checks.set_index("CHECK").loc["priority_method", "STATUS"], "PASS")

    def test_unmatched_or_unknown_selector_fails_before_allocation(self):
        frozen, _ = freeze_sources(synthetic_sources())
        with self.assertRaises(ValueError):
            run_v2_heuristic(frozen, RunConfig(include={"branch_code": ["999"]}), "BAD-SELECTOR")
        with self.assertRaises(ValueError):
            run_v2_heuristic(frozen, RunConfig(include={"mystery_dimension": ["X"]}), "BAD-DIMENSION")

    def test_missing_target_gets_fallback_rank_flag(self):
        # The fallback-rank flag is specific to the legacy MTD_TARGET ranking method:
        # under the new TOTAL_NEED default, target validity no longer changes how a
        # store is ranked, so there is nothing to flag as a "fallback".
        frozen, _ = freeze_sources(synthetic_sources())
        frozen["mtd_target"] = frozen["mtd_target"][frozen["mtd_target"]["BRANCH"].astype(str).eq("1")].copy()
        result = run_v2_heuristic(frozen, RunConfig(priority_method="MTD_TARGET"), "TARGET")
        row = result.datasets["priority"].set_index("BRANCH_CODE").loc["2"]
        self.assertIn("TARGET_UNUSABLE_FALLBACK_RANK", row["PROCESS_FLAG_CODES"])
        self.assertIn("TARGET_MISSING", row["PROCESS_FLAG_CODES"])

    def test_total_need_default_has_no_fallback_flag(self):
        frozen, _ = freeze_sources(synthetic_sources())
        frozen["mtd_target"] = frozen["mtd_target"][frozen["mtd_target"]["BRANCH"].astype(str).eq("1")].copy()
        result = run_v2_heuristic(frozen, RunConfig(), "TARGET-DEFAULT")
        row = result.datasets["priority"].set_index("BRANCH_CODE").loc["2"]
        self.assertEqual(row["PROCESS_FLAG_CODES"], "")
        self.assertEqual(row["PRIORITY_METHOD"], "TOTAL_NEED")

    def test_total_need_ranking_overrides_target_order(self):
        """A store with far more total NEED ranks first even with a lower MTD target
        and lower base stock — TOTAL_NEED is the first sort key, not a tiebreak."""
        sources = {
            "mtd_target": pd.DataFrame([{"BRANCH": "1", "TARGET": "1000", "DATE": "2026-09-01"},
                                        {"BRANCH": "2", "TARGET": "900", "DATE": "2026-09-01"}]),
            "offline_ideal": pd.DataFrame([{"BRANCH_CODE": "1", "CAT_MIX": 1.0}, {"BRANCH_CODE": "2", "CAT_MIX": 1.0}]),
            "offline_master": pd.DataFrame([{"BRANCH_CODE": "1", "BASE_STOCK": 100}, {"BRANCH_CODE": "2", "BASE_STOCK": 50}]),
        }
        store_scope = pd.DataFrame([{"BRANCH_CODE": "1", "IN_SCOPE": True}, {"BRANCH_CODE": "2", "IN_SCOPE": True}])
        need = pd.DataFrame([{"BRANCH_CODE": "1", "NEED": 2}, {"BRANCH_CODE": "2", "NEED": 10}])

        default_priority, _ = build_priority(sources, store_scope, need)
        ranked = default_priority.set_index("BRANCH_CODE")["TARGET_RANK"]
        self.assertEqual(ranked["2"], 1)
        self.assertEqual(ranked["1"], 2)

        legacy_priority, _ = build_priority(sources, store_scope, need, priority_method="MTD_TARGET")
        legacy_ranked = legacy_priority.set_index("BRANCH_CODE")["TARGET_RANK"]
        self.assertEqual(legacy_ranked["1"], 1)
        self.assertEqual(legacy_ranked["2"], 2)

    def test_total_need_ranking_tiebreak_chain(self):
        """Equal TOTAL_NEED falls back to CALCULATED_TARGET, then BASE_STOCK, then BRANCH_CODE."""
        sources = {
            "mtd_target": pd.DataFrame([
                {"BRANCH": "1", "TARGET": "500", "DATE": "2026-09-01"},
                {"BRANCH": "2", "TARGET": "500", "DATE": "2026-09-01"},
                {"BRANCH": "3", "TARGET": "500", "DATE": "2026-09-01"},
            ]),
            "offline_ideal": pd.DataFrame([{"BRANCH_CODE": b, "CAT_MIX": 1.0} for b in ("1", "2", "3")]),
            "offline_master": pd.DataFrame([
                {"BRANCH_CODE": "1", "BASE_STOCK": 100},
                {"BRANCH_CODE": "2", "BASE_STOCK": 100},
                {"BRANCH_CODE": "3", "BASE_STOCK": 50},
            ]),
        }
        store_scope = pd.DataFrame([{"BRANCH_CODE": b, "IN_SCOPE": True} for b in ("1", "2", "3")])
        need = pd.DataFrame([{"BRANCH_CODE": b, "NEED": 5} for b in ("1", "2", "3")])

        priority, _ = build_priority(sources, store_scope, need)
        ranked = priority.set_index("BRANCH_CODE")["TARGET_RANK"]
        # Same TOTAL_NEED (5) and CALCULATED_TARGET (500) for 1 and 2: BASE_STOCK
        # (100) beats branch 3's BASE_STOCK (50), so 3 ranks last; between 1 and 2,
        # equal on every key, BRANCH_CODE ascending puts 1 before 2.
        self.assertEqual(ranked["1"], 1)
        self.assertEqual(ranked["2"], 2)
        self.assertEqual(ranked["3"], 3)

    def test_wms_shortfall_blocks_only_affected_rows(self):
        frozen, _ = freeze_sources(synthetic_sources())
        frozen["unicommerce"]["INVENTORY"] = 0
        config = RunConfig()
        result = enrich_result(run_v2_heuristic(frozen, config, "WMS"), frozen, config, "WMS", "2026-09-03T12:00:00+05:30")
        self.assertGreater(result.metrics["wms_blocked_units"], 0)
        self.assertEqual(result.metrics["wms_feasible_units"], 0)
        status = result.datasets["validation_results"].set_index("CHECK").loc["WMS_100_PERCENT_FEASIBLE", "STATUS"]
        self.assertEqual(status, "FAIL")

    def test_canonical_store_universe_retains_incomplete_stores(self):
        raw = synthetic_sources()
        incomplete = raw["offline_master"].iloc[[0]].copy()
        incomplete["BRANCH_CODE"] = "3"
        incomplete["MARKETPLACE_MAPPED"] = "Gamma"
        raw["offline_master"] = pd.concat([raw["offline_master"], incomplete], ignore_index=True)
        frozen, _ = freeze_sources(raw)
        config = RunConfig()
        result = enrich_result(run_v2_heuristic(frozen, config, "UNIVERSE"), frozen, config, "UNIVERSE", "2026-09-04T12:00:00+05:30")
        row = result.datasets["store_reconciliation"].set_index("BRANCH_CODE").loc["3"]
        self.assertTrue(bool(row["HAS_OFFLINE_MASTER"]))
        self.assertIn("STORE_IDEAL_MISSING", row["PROCESS_FLAG_CODES"])
        issues = set(result.datasets["flagged_issues"].loc[result.datasets["flagged_issues"]["ENTITY_KEY"].eq("3"), "ISSUE_CODE"])
        self.assertIn("STORE_IDEAL_MISSING", issues)

    def test_store_sku_inventory_is_size_grain_and_source_audit_has_timing_contract(self):
        frozen, _ = freeze_sources(synthetic_sources())
        config = RunConfig()
        result = enrich_result(run_v2_heuristic(frozen, config, "AUDIT"), frozen, config, "AUDIT", "2026-09-04T12:00:00+05:30")
        inventory = result.datasets["store_sku_inventory"]
        self.assertFalse(inventory.duplicated(["BRANCH_CODE", "SKU_GROUP", "SIZE"]).any())
        self.assertEqual(set(("EXTRACTION_TS_IST", "QUERY_SECONDS", "FRESHNESS_STATUS")) - set(result.datasets["source_audit"].columns), set())

    def test_unmapped_ideal_fit_is_audited_and_flagged(self):
        raw = synthetic_sources()
        raw["offline_ideal"].loc[0, "META1"] = "Mystery Cut"
        frozen, _ = freeze_sources(raw)
        config = RunConfig()
        result = enrich_result(run_v2_heuristic(frozen, config, "FIT"), frozen, config, "FIT", "2026-09-04T12:00:00+05:30")
        corrections = result.datasets["unmapped_fit_corrections"]
        self.assertTrue(((corrections["SOURCE"] == "OFFLINE_IDEAL") & (corrections["RAW_FIT"] == "Mystery Cut")).any())
        self.assertIn("FIT_UNMAPPED_QUARANTINED", set(result.datasets["flagged_issues"]["ISSUE_CODE"]))

    def test_deterministic_outputs_for_same_snapshot_and_config(self):
        frozen, _ = freeze_sources(synthetic_sources())
        first = run_v2_heuristic(deepcopy(frozen), RunConfig(), "DETERMINISTIC")
        second = run_v2_heuristic(deepcopy(frozen), RunConfig(), "DETERMINISTIC")
        for dataset in ("allocation_options", "allocation_units", "unfulfilled_need", "stock_ledger_end"):
            pd.testing.assert_frame_equal(first.datasets[dataset].reset_index(drop=True), second.datasets[dataset].reset_index(drop=True))

    def test_out_of_scope_store_generates_no_need(self):
        """CP2 guard: need is scoped, not merely flagged after the fact."""
        frozen, _ = freeze_sources(synthetic_sources())
        full = run_v2_heuristic(deepcopy(frozen), RunConfig(), "ESTATE")
        scoped = run_v2_heuristic(deepcopy(frozen), RunConfig(include={"branch_code": ["1"]}), "SCOPED")
        need = scoped.datasets["need_components"]
        excluded = need[need["BRANCH_CODE"].eq("2")]
        self.assertTrue(len(excluded))
        self.assertTrue(excluded["NEED"].eq(0).all())
        self.assertTrue(excluded["ESTATE_NEED"].gt(0).any())
        self.assertTrue(excluded["EXCLUSION_REASON"].str.contains("STORE_NOT_INCLUDED").all())
        self.assertLess(scoped.metrics["need_options"], full.metrics["need_options"])
        self.assertFalse(scoped.datasets["work_queue"]["BRANCH_CODE"].eq("2").any())
        self.assertFalse(scoped.datasets["priority"]["BRANCH_CODE"].eq("2").any())
        unfilled = scoped.datasets["unfulfilled_need"]
        if len(unfilled):
            self.assertTrue(unfilled["ELIGIBLE"].all())

    def test_four_size_window_prefers_dropping_xs_over_xl(self):
        """S-M-L-XL must be reached before XS-S-M-L: XL outweighs XS."""
        four_size = [w for w in SIZE_WINDOWS if len(w) == 4]
        self.assertEqual(four_size[0], ("S", "M", "L", "XL"))
        self.assertLess(four_size.index(("S", "M", "L", "XL")), four_size.index(("XS", "S", "M", "L")))
        # Depth 4 cannot cover a five-size window at one unit each, so the first
        # feasible window is a four-size one — and it must be the S-M-L-XL edge.
        available = {s: 5 for s in ("XS", "S", "M", "L", "XL", "XXL")}
        curve = build_size_curve(available, None, 4, SIZE_WINDOWS)
        self.assertTrue(curve.feasible)
        self.assertEqual(curve.window, ("S", "M", "L", "XL"))

    def test_four_size_window_prefers_m_l_xl_xxl_over_xs_s_m_l(self):
        """Kanishk's 2026-09-18 preference: after S-M-L-XL, M-L-XL-XXL is tried
        before XS-S-M-L."""
        four_size = [w for w in SIZE_WINDOWS if len(w) == 4]
        self.assertEqual(four_size, [("S", "M", "L", "XL"), ("M", "L", "XL", "XXL"), ("XS", "S", "M", "L")])
        # No XS or S stock at all: XS-S-M-L is infeasible but M-L-XL-XXL is, so the
        # window that wins proves the try-order, not just feasibility.
        available = {"XS": 0, "S": 0, "M": 5, "L": 5, "XL": 5, "XXL": 5}
        curve = build_size_curve(available, None, 4, SIZE_WINDOWS)
        self.assertTrue(curve.feasible)
        self.assertEqual(curve.window, ("M", "L", "XL", "XXL"))

    def _gate(self, result, check):
        rows = result.datasets["validation_results"]
        return rows.loc[rows["CHECK"].eq(check), "STATUS"].tolist()

    def test_every_unfulfilled_row_is_traceable(self):
        """CP1 gate made real: a bucket code alone must not satisfy coverage."""
        frozen, _ = freeze_sources(synthetic_sources())
        config = RunConfig()
        result = run_v2_heuristic(frozen, config, "TRACE")
        result = enrich_result(result, frozen, config, "TRACE", "2026-09-10T12:00:00+05:30")
        unfilled = result.datasets["unfulfilled_need"]
        self.assertTrue(len(unfilled))
        self.assertTrue(unfilled["PRIMARY_REASON"].astype(str).str.len().gt(0).all())
        self.assertTrue(unfilled["CONTRIBUTING_REASONS"].astype(str).str.len().gt(0).all())
        self.assertNotIn("STORE_OR_FIT_INELIGIBLE", set(unfilled["PRIMARY_REASON"]))
        self.assertEqual(self._gate(result, "TERMINAL_REASON_COVERAGE"), ["PASS"])

    def test_blank_zone_yields_specific_cause_not_bucket(self):
        """A data fault must name itself; ELIGIBLE stays a six-way conjunction."""
        raw = synthetic_sources()
        delta = raw["store_category_delta"]
        delta.loc[delta["BRANCH_CODE"].eq("2"), "ZONE"] = ""
        frozen, _ = freeze_sources(raw)
        result = run_v2_heuristic(frozen, RunConfig(), "ZONE")
        blanked = result.datasets["unfulfilled_need"].query("BRANCH_CODE == '2'")
        self.assertTrue(len(blanked))
        self.assertEqual(set(blanked["PRIMARY_REASON"]), {"STORE_ZONE_MISSING"})
        self.assertTrue(blanked["CONTRIBUTING_REASONS"].str.contains("STORE_ZONE_MISSING").all())
        self.assertFalse(blanked["ELIGIBLE"].any())
        self.assertFalse(result.datasets["allocation_options"]["BRANCH_CODE"].eq("2").any())

    def test_exclude_selectors_are_honoured(self):
        frozen, _ = freeze_sources(synthetic_sources())
        config = RunConfig(exclude={"sku_group": ["SKU-BLUE"], "branch_code": ["2"]})
        result = run_v2_heuristic(frozen, config, "EXCLUDE")
        result = enrich_result(result, frozen, config, "EXCLUDE", "2026-09-10T12:00:00+05:30")
        alloc = result.datasets["allocation_options"]
        self.assertTrue(len(alloc))
        self.assertNotIn("SKU-BLUE", set(alloc["SKU_GROUP"]))
        self.assertNotIn("2", set(alloc["BRANCH_CODE"]))
        self.assertEqual(self._gate(result, "NO_EXCLUDED_ENTITY_ALLOCATION"), ["PASS"])
        audit = result.datasets["filter_audit"]
        self.assertIn("SKU_USER_EXCLUSION", set(audit.loc[audit["VALUE"].eq("SKU-BLUE"), "FILTER_REASON"]))
        # CP2: the excluded branch must not generate need at all.
        need = result.datasets["need_components"]
        self.assertTrue(need.loc[need["BRANCH_CODE"].eq("2"), "NEED"].eq(0).all())

    def test_colour_guardrail_never_blocks_a_sole_feasible_candidate(self):
        """The guardrail is a sort key, not a veto: one off-target candidate still fills."""
        raw = synthetic_sources()
        # Grey only, far from the Blue 0.65 target, and the single feasible SKU.
        raw["warehouse_stock"] = raw["warehouse_stock"].query("SKU_GROUP == 'SKU-GREY'").copy()
        allocated = {}
        for enabled in (True, False):
            frozen, _ = freeze_sources(deepcopy(raw))
            config = RunConfig(enable_colour_guardrail=enabled)
            result = run_v2_heuristic(frozen, config, f"COLOUR-{enabled}")
            result = enrich_result(result, frozen, config, f"COLOUR-{enabled}", "2026-09-10T12:00:00+05:30")
            alloc = result.datasets["allocation_options"]
            self.assertTrue(len(alloc), f"guardrail={enabled} blocked the only candidate")
            self.assertEqual(set(alloc["NORMALIZED_COLOUR"]), {"Grey"})
            reasons = result.datasets["candidate_evaluations"]["REASON_CODE"].astype(str)
            self.assertFalse(reasons.str.startswith("COLOUR_").any())
            self.assertEqual(self._gate(result, "COLOUR_NEVER_HARD_BLOCKS"), ["PASS"])
            allocated[enabled] = result.metrics["allocated_options"]
        self.assertEqual(allocated[True], allocated[False])

    def test_delivery_filter_reads_both_rulebooks(self):
        raw = synthetic_sources()
        raw["north_rulebook"] = pd.DataFrame([{"STORE_NAME": "Alpha", "FRESH_ORDER_DAY": "Thursday", "RPL_ORDER_DAY": "Friday"}])
        raw["south_rulebook"] = pd.DataFrame([{"STORE_NAME": "Beta", "FRESH_ORDER_DAY": "Monday", "RPL_ORDER_DAY": "Friday"}])

        def run(enabled, sources):
            frozen, _ = freeze_sources(deepcopy(sources))
            result = run_v2_heuristic(frozen, RunConfig(run_day="Thursday", delivery_filter_enabled=enabled), "DELIVERY")
            return result, result.datasets["store_dim"].set_index("BRANCH_CODE")

        result_on, on = run(True, raw)
        self.assertTrue(on.loc["1", "IN_SCOPE"])
        self.assertEqual(on.loc["1", "DELIVERY_STATUS"], "SCHEDULE_ELIGIBLE")
        self.assertFalse(on.loc["2", "IN_SCOPE"])
        self.assertEqual(on.loc["2", "FILTER_REASON"], "STORE_DELIVERY_FILTER_EXCLUDED")
        need_on = result_on.datasets["need_components"]
        self.assertTrue(need_on.loc[need_on["BRANCH_CODE"].eq("2"), "NEED"].eq(0).all())

        _, off = run(False, raw)
        self.assertTrue(off["IN_SCOPE"].all())
        self.assertEqual(set(off["DELIVERY_STATUS"]), {"DISABLED"})

        # A store in neither rulebook is named as such, not silently dropped.
        missing = dict(raw)
        missing["south_rulebook"] = pd.DataFrame(columns=["STORE_NAME", "FRESH_ORDER_DAY", "RPL_ORDER_DAY"])
        _, stores = run(True, missing)
        self.assertEqual(stores.loc["2", "DELIVERY_STATUS"], "MISSING_RULEBOOK")
        self.assertEqual(stores.loc["2", "FILTER_REASON"], "STORE_MISSING_DELIVERY_RULE")

    def test_snapshot_round_trip_and_hash_mismatch_is_rejected(self):
        frozen, digest = freeze_sources(synthetic_sources())
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "snap"
            manifest_path = save_frozen_snapshot(frozen, directory)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["snapshot_hash"], digest)
            reloaded, reloaded_manifest = load_frozen_snapshot(directory)
            self.assertEqual(reloaded_manifest["snapshot_hash"], digest)
            self.assertEqual(set(reloaded), set(frozen))
            for key in frozen:
                pd.testing.assert_frame_equal(reloaded[key], frozen[key])
            tampered = reloaded["offline_ideal"].copy()
            tampered.loc[tampered.index[0], "DEPTH"] = 999
            tampered.to_pickle(directory / "offline_ideal.pkl")
            with self.assertRaises(RuntimeError) as caught:
                load_frozen_snapshot(directory)
            self.assertIn("hash mismatch", str(caught.exception).lower())

    def test_continuous_window_allocates_at_exact_depth(self):
        """Locks the 09-09 change: M-L-XL-XXL is reachable and lands on depth."""
        raw = synthetic_sources()
        wh = raw["warehouse_stock"]
        wh["XS_UNITS"] = 0
        wh["S_UNITS"] = 0
        frozen, _ = freeze_sources(raw)
        config = RunConfig()
        result = run_v2_heuristic(frozen, config, "WINDOW")
        result = enrich_result(result, frozen, config, "WINDOW", "2026-09-10T12:00:00+05:30")
        alloc = result.datasets["allocation_options"]
        self.assertTrue(len(alloc))
        self.assertEqual(set(alloc["WINDOW"]), {"M-L-XL-XXL"})
        unit_cols = [f"UNITS_{s}" for s in ("XS", "S", "M", "L", "XL", "XXL")]
        self.assertTrue(alloc[unit_cols].sum(axis=1).eq(alloc["EFFECTIVE_DEPTH"]).all())
        self.assertTrue(alloc[["UNITS_XS", "UNITS_S"]].eq(0).all().all())
        for size in ("UNITS_M", "UNITS_L", "UNITS_XL", "UNITS_XXL"):
            self.assertTrue(alloc[size].ge(1).all())
        self.assertEqual(self._gate(result, "WINDOW_SIZE_COMPLIANCE"), ["PASS"])
        self.assertEqual(self._gate(result, "ALLOCATED_UNITS_EQUAL_EFFECTIVE_DEPTH"), ["PASS"])

    def test_rounding_before_correction_is_surfaced(self):
        frozen, _ = freeze_sources(synthetic_sources())
        result = run_v2_heuristic(frozen, RunConfig(), "ROUNDING")
        for dataset in ("candidate_evaluations", "allocation_options"):
            self.assertIn("ROUNDED_BEFORE_CORRECTION", result.datasets[dataset].columns)
        selected = result.datasets["candidate_evaluations"].query("DECISION == 'SELECTED'")
        self.assertTrue(len(selected))
        self.assertTrue(selected["ROUNDED_BEFORE_CORRECTION"].map(lambda v: bool(json.loads(v))).all())

    def test_production_extraction_skips_v1_comparison_sources(self):
        self.assertIn("offline_ideal_v1", V1_COMPARISON_SOURCES)
        self.assertTrue(V1_COMPARISON_SOURCES.issubset(SOURCE_QUERIES))
        production = json.loads(Path("Bottomwear_Allocation_Engine_V2.ipynb").read_text(encoding="utf-8"))
        source = "".join("".join(cell["source"]) for cell in production["cells"])
        self.assertIn("INCLUDE_V1_COMPARISON_SOURCES = False", source)
        validation = json.loads(Path("Bottomwear_Allocation_V2_Validation.ipynb").read_text(encoding="utf-8"))
        validation_source = "".join("".join(cell["source"]) for cell in validation["cells"])
        self.assertIn("INCLUDE_V1_COMPARISON_SOURCES = True", validation_source)


if __name__ == "__main__":
    unittest.main()


class CategorySpecTests(unittest.TestCase):
    """The spec is the contract that lets a second category exist without forking the engine."""

    def test_jeans_spec_is_registered_and_immutable(self):
        self.assertIs(get_category_spec("JEANS"), JEANS)
        self.assertIs(get_category_spec("  jeans "), JEANS)
        # Registration order is pinned: JEANS first. CATEGORY_SPECS is iterated in
        # server_build.py's two-category loop, and order there is observable.
        self.assertEqual(list(CATEGORY_SPECS), ["JEANS", "TROUSERS"])
        with self.assertRaises(Exception):
            JEANS.__setattr__("category", "SHORTS")

    def test_unknown_category_is_refused_by_name(self):
        """SHORTS, not TROUSERS: trousers is a registered category as of S2.3, so it is no
        longer a valid stand-in for one the engine has never heard of."""
        with self.assertRaises(ValueError) as ctx:
            get_category_spec("SHORTS")
        self.assertIn("SHORTS", str(ctx.exception))
        self.assertIn("TROUSERS", str(ctx.exception), "the message should list what IS known")

    def test_jeans_output_filenames_carry_no_prefix(self):
        """Jeans filenames are the frozen V1 operational contract."""
        self.assertEqual(JEANS.output_prefix, "")
        self.assertEqual(JEANS.dashboard_key, "denims")
        frozen, _ = freeze_sources(synthetic_sources())
        result = enrich_result(run_v2_heuristic(deepcopy(frozen), RunConfig().normalized(), "T"),
                               deepcopy(frozen), RunConfig().normalized(), "T", "2026-09-03T00:00:00+05:30")
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_legacy_outputs(result, tmp, "03-09-26")
            names = {k: p.name for k, p in paths.items()}
        self.assertEqual(names["combined"], "jeans_allocation_loop1_and_loop2.csv")
        self.assertEqual(names["loop1"], "jeans_allocation_loop1_only.csv")
        self.assertEqual(names["residual"], "global_ledger_remaining.csv")
        self.assertEqual(names["fulfilment"], "store_level_fulfillment.csv")
        self.assertEqual(names["unfulfilled"], "unfulfilled_reasons.csv")
        self.assertEqual(names["dashboard"], "allocation_data_denims.js")

    def test_non_jeans_prefix_separates_every_colliding_filename(self):
        """A jeans and a non-jeans run in one directory must not overwrite each other."""
        other = replace(JEANS, key="trousers", category="TROUSERS", output_prefix="Trousers_",
                        dashboard_key="trousers", supports_v1_comparison=False)
        frozen, _ = freeze_sources(synthetic_sources())
        result = enrich_result(run_v2_heuristic(deepcopy(frozen), RunConfig().normalized(), "T"),
                               deepcopy(frozen), RunConfig().normalized(), "T", "2026-09-03T00:00:00+05:30")
        with tempfile.TemporaryDirectory() as tmp:
            jeans_names = {p.name for p in write_legacy_outputs(result, tmp, "03-09-26").values()}
            other_names = {p.name for p in write_legacy_outputs(result, tmp, "03-09-26", spec=other).values()}
        collisions = jeans_names & other_names
        # wms_format / Store wise mapping are keyed by the caller-supplied label, not the spec.
        self.assertEqual(collisions, {n for n in collisions if n.startswith(("wms_format", "Store wise mapping"))})
        self.assertIn("Trousers_global_ledger_remaining.csv", other_names)
        self.assertIn("Trousers_allocation_loop1_and_loop2.csv", other_names)
        self.assertNotIn("Trousers_jeans_allocation_loop1_and_loop2.csv", other_names)

    def test_v1_comparison_paths_raise_when_the_category_has_no_baseline(self):
        """Silence here would let a non-jeans run emit a V1 comparison built from jeans fits."""
        other = replace(JEANS, key="shorts", category="SHORTS", supports_v1_comparison=False)
        frozen, _ = freeze_sources(synthetic_sources())
        with self.assertRaises(NotImplementedError):
            calculate_need_v1(deepcopy(frozen), pd.DataFrame({"SKU_GROUP": [], "RAW_FIT": [], "NORMALIZED_FIT": []}), other)
        with self.assertRaises(NotImplementedError):
            build_size_ratios(deepcopy(frozen), pd.DataFrame(), legacy_six_fit=True, spec=other)
        # An UNREGISTERED category never reaches the guard: the config gate rejects it
        # first, with an auditable FAIL row rather than an exception from deep in the
        # pipeline. SHORTS, not TROUSERS -- trousers is registered as of S2.3, and for it
        # the require_v1_comparison guard fires at the entry point instead, which the
        # registered-category assertion below covers.
        cfg = RunConfig(category="SHORTS").normalized()
        with self.assertRaises(ValueError) as ctx:
            run_v2_heuristic(deepcopy(frozen), cfg, "T", legacy_six_fit_comparison=True)
        self.assertIn("category.JEANS", str(ctx.exception))
        # And for the real registered trousers spec the guard fires first, by name.
        with self.assertRaises(NotImplementedError):
            run_v2_heuristic(deepcopy(frozen), RunConfig(category="TROUSERS").normalized(),
                             "T", legacy_six_fit_comparison=True)
        # Once a category IS registered, the same guard fires at the engine entry point.
        CATEGORY_SPECS[other.category] = other
        try:
            with self.assertRaises(NotImplementedError):
                run_v2_heuristic(deepcopy(frozen), cfg, "T", legacy_six_fit_comparison=True)
            with self.assertRaises(NotImplementedError):
                run_v2_heuristic(deepcopy(frozen), cfg, "T", controlled_need=pd.DataFrame())
        finally:
            CATEGORY_SPECS.pop(other.category, None)

    def test_derived_queries_only_move_the_two_category_filtered_sources(self):
        other = replace(JEANS, key="trousers", category="TROUSERS", warehouse_category="TROUSERS",
                        ideal_table="SNITCH_DB.MAPLEMONK.OFFLINE_IDEAL_TROUSERS_V1",
                        supports_v1_comparison=False)
        jeans_q, other_q = category_source_queries(JEANS), category_source_queries(other)
        self.assertEqual(set(jeans_q), set(SOURCE_QUERIES))
        moved = {k for k in jeans_q if jeans_q[k] != other_q[k]}
        self.assertEqual(moved, {"offline_ideal", "warehouse_stock"})
        unchanged = {k for k in jeans_q if k not in moved}
        self.assertTrue(all(jeans_q[k] == SOURCE_QUERIES[k] for k in unchanged))
        self.assertIn("OFFLINE_IDEAL_TROUSERS_V1", other_q["offline_ideal"])
        self.assertIn("'TROUSERS'", other_q["warehouse_stock"])

    def test_a_non_jeans_category_runs_end_to_end_and_is_not_silently_empty(self):
        """The failure mode S1 exists to prevent.

        A single missed "JEANS" literal in a category filter does not raise -- it filters
        the frame to zero rows, and the run completes with an empty allocation that looks
        like a supply problem. Parity against jeans cannot catch it, because jeans is
        exactly the case that still works. So run a second category through the whole
        pipeline and assert it produced something.
        """
        other = replace(JEANS, key="trousers", category="TROUSERS", warehouse_category="TROUSERS",
                        ideal_table="SNITCH_DB.MAPLEMONK.OFFLINE_IDEAL_TROUSERS_V1",
                        supports_v1_comparison=False, output_prefix="Trousers_", dashboard_key="trousers")
        sentinel = object()
        previous = CATEGORY_SPECS.get(other.category, sentinel)
        CATEGORY_SPECS[other.category] = other
        try:
            frozen, _ = freeze_sources(synthetic_sources(other))
            cfg = RunConfig(category="TROUSERS").normalized()
            result = enrich_result(run_v2_heuristic(deepcopy(frozen), cfg, "T-TROU"),
                                   deepcopy(frozen), cfg, "T-TROU", "2026-09-03T00:00:00+05:30")
        finally:
            # Restore, do not pop: TROUSERS is a registered production spec now, and
            # popping it would leave the rest of the process with a registry missing a
            # real category.
            if previous is sentinel:
                CATEGORY_SPECS.pop(other.category, None)
            else:
                CATEGORY_SPECS[other.category] = previous

        # Every stage that carries a category filter must have survived it.
        self.assertGreater(result.metrics["need_options"], 0, "need is empty: a category filter dropped every row")
        self.assertGreater(result.metrics["allocated_options"], 0, "nothing allocated for a non-jeans category")
        self.assertGreater(result.metrics["allocated_units"], 0)
        ds = result.datasets
        for name in ("store_dim", "sku_dim", "need_components", "priority", "work_queue",
                     "candidate_base", "allocation_options", "allocation_units", "store_sku_inventory"):
            self.assertGreater(len(ds[name]), 0, f"{name} is empty for a non-jeans category")
        # The config gate accepted the category under its own name, not jeans'.
        checks = ds["config_validation"]
        self.assertIn("category.TROUSERS", set(checks["CHECK"]))
        self.assertNotIn("FAIL", set(checks["STATUS"]))
        self.assertIn("OFFLINE_MASTER_TROUSERS_BRANCH_KEYS_NONBLANK", set(ds["source_quality"]["CHECK"]))
        # And no hard gate failed.
        self.assertNotIn("FAIL", set(ds["validation_results"]["STATUS"]))

    def test_governed_rules_priority_numbering_follows_the_fit_table_order(self):
        """PRIORITY comes from enumerate(fit_patterns, 1); governed_rules is an emitted dataset."""
        rules = build_governed_rules(JEANS)
        alias = rules[rules["RULE_TYPE"].eq("FIT_ALIAS")]
        first_priority = {fit: int(grp["PRIORITY"].min()) for fit, grp in alias.groupby("RULE_KEY")}
        self.assertEqual(first_priority, {fit: i for i, fit in enumerate(JEANS.fit_values, 1)})
        self.assertTrue((rules["RULE_VERSION"] == JEANS.rule_version).all())


# The trousers fit table is exercised through a spec, not as a standalone function, so the
# test proves the production code path. Only the fit fields differ from JEANS here; the
# rest of the trousers spec lands in S2.3.
TROUSERS_FIT_SPEC = replace(
    JEANS,
    key="trousers", category="TROUSERS", warehouse_category="TROUSERS",
    fit_patterns=TROUSERS_FIT_PATTERNS,
    inactive_fits=frozenset(),
    fit_vocab=TROUSERS_FIT_VOCAB,
    supports_v1_comparison=False,
    output_prefix="Trousers_",
    dashboard_key="trousers",
)


class TrousersFitNormalizationTests(unittest.TestCase):
    """S2.1 -- trousers fit normalization.

    Every raw value below is a live value measured on 2026-09-28 (findings doc S1.1) or a
    deliberate typo/negative case. An unmapped value must reach OTHERS, never STRAIGHT:
    silently absorbing junk into the largest fit is the failure mode that would be
    invisible in the output.
    """

    # findings 2026-09-28-trousers-v2-data-findings.md S1.1 -- all 17 live raw FIT values
    LIVE_VALUES = {
        "Baggy Fit": "BAGGY",
        "Balloon Fit": "BAGGY",
        "Bellbottom Fit": "BELLBOTTOM",
        "Carrot Fit": "CARROT",
        "Comfort Fit": "STRAIGHT",
        "Custom Fit": "CUSTOM",
        "Custom Regular Fit": "CUSTOM",
        "Custom Relaxed Fit": "CUSTOM",
        "Custom Straight Fit": "CUSTOM",
        "Loose Fit": "LOOSE",
        "Regular Fit": "STRAIGHT",
        "Relaxed Fit": "STRAIGHT",
        "Slim Fit": "SLIM",
        "Straight Fit": "STRAIGHT",
        "Tapered Fit": "CARROT",
        "Wide Fit": "LOOSE",
        "Wide Leg": "LOOSE",
    }

    TYPOS = {
        "BAGY Fit": "BAGGY",
        "BALOON Fit": "BAGGY",
        "BELLBOTOM Fit": "BELLBOTTOM",
        "CAROT Fit": "CARROT",
        "CUSTM Fit": "CUSTOM",
        "LOSSE Fit": "LOOSE",
        "SLIMM Fit": "SLIM",
        "STRAIGT Fit": "STRAIGHT",
        "Strait Fit": "STRAIGHT",
        "RELAXD Fit": "STRAIGHT",
        "REGULER Fit": "STRAIGHT",
        "CONFORT Fit": "STRAIGHT",
        "TAPPERED Fit": "CARROT",
    }

    def test_all_17_live_raw_values_map_as_measured(self):
        self.assertEqual(len(self.LIVE_VALUES), 17)
        for raw, expected in self.LIVE_VALUES.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_fit(raw, TROUSERS_FIT_SPEC), expected)

    def test_live_values_cover_every_fit_and_none_falls_through(self):
        mapped = {normalize_fit(raw, TROUSERS_FIT_SPEC) for raw in self.LIVE_VALUES}
        self.assertEqual(mapped, set(TROUSERS_FIT_VALUES))
        self.assertNotIn("OTHERS", mapped)
        self.assertEqual(len(TROUSERS_FIT_VALUES), 7)

    def test_typos_resolve_and_are_reported_as_inferred_not_exact(self):
        for raw, expected in self.TYPOS.items():
            with self.subTest(raw=raw):
                fit, kind = normalize_fit_detail(raw, TROUSERS_FIT_SPEC)
                self.assertEqual(fit, expected)
                self.assertNotEqual(kind, "UNMAPPED")

    def test_wide_leg_is_LOOSE_for_trousers_and_BAGGY_for_jeans(self):
        """Same raw string, different destination per category -- the reason the fit table
        must live on the spec rather than in one module-level constant."""
        self.assertEqual(normalize_fit("Wide Leg", TROUSERS_FIT_SPEC), "LOOSE")
        self.assertEqual(normalize_fit("Wide Leg", JEANS), "BAGGY")

    def test_bellbottom_wins_over_baggy_and_custom_wins_over_straight(self):
        self.assertEqual(normalize_fit("Bell Bottom Baggy", TROUSERS_FIT_SPEC), "BELLBOTTOM")
        self.assertEqual(normalize_fit("Custom Straight Fit", TROUSERS_FIT_SPEC), "CUSTOM")
        self.assertEqual(normalize_fit("Custom Regular Fit", TROUSERS_FIT_SPEC), "CUSTOM")

    def test_jeans_only_fits_and_junk_become_OTHERS_never_STRAIGHT(self):
        for raw in ("Skinny", "Skinny Fit", "Bootcut", "Barrel", "Barrel Fit", "Flared",
                    "Flared Fit", "", "   ", "N/A", "-", None, "mystery", "XYZZY"):
            with self.subTest(raw=raw):
                fit, kind = normalize_fit_detail(raw, TROUSERS_FIT_SPEC)
                self.assertEqual(fit, "OTHERS", f"{raw!r} must not be absorbed into a real fit")
                self.assertEqual(kind, "UNMAPPED")

    def test_match_kind_distinguishes_exact_pattern_and_fuzzy(self):
        self.assertEqual(normalize_fit_detail("SLIM", TROUSERS_FIT_SPEC), ("SLIM", "EXACT"))
        self.assertEqual(normalize_fit_detail("Slim Fit", TROUSERS_FIT_SPEC)[1], "PATTERN")
        fit, kind = normalize_fit_detail("Strait Fit", TROUSERS_FIT_SPEC)
        self.assertEqual(fit, "STRAIGHT")
        self.assertTrue(kind.startswith("FUZZY:"), kind)

    def test_short_words_are_never_fuzzed(self):
        """At four letters an edit distance of one is a different word, not a typo."""
        for raw in ("SLIP", "CART", "LOSE", "WIDW"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_fit(raw, TROUSERS_FIT_SPEC), "OTHERS")

    def test_noise_words_alone_do_not_produce_a_fit(self):
        for raw in ("Fit", "Trousers", "Mens Trousers", "Pants", "Trouser Fit"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_fit(raw, TROUSERS_FIT_SPEC), "OTHERS")

    def test_normalization_is_deterministic_and_whitespace_case_insensitive(self):
        for raw in ("  straight-FIT ", "STRAIGHT_fit", "Straight   Fit"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_fit(raw, TROUSERS_FIT_SPEC), "STRAIGHT")
        self.assertEqual({normalize_fit("Tapered Fit", TROUSERS_FIT_SPEC) for _ in range(50)},
                         {"CARROT"})


class FitNormalizerContractTests(unittest.TestCase):
    def test_jeans_has_no_fuzzy_vocabulary_so_the_pass_never_runs(self):
        """Jeans' raw FIT values are a closed, clean set; an inferred match there would be
        an unreviewed change to a production taxonomy."""
        self.assertEqual(dict(JEANS.fit_vocab), {})
        for raw in ("STRAIGT FIT", "BAGY FIT", "mystery"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_fit_detail(raw, JEANS), ("OTHERS", "UNMAPPED"))

    def test_normalize_fit_is_the_first_element_of_normalize_fit_detail(self):
        for spec in (JEANS, TROUSERS_FIT_SPEC):
            for raw in ("Straight Fit", "Wide Leg", "mystery", "", "Tapered Fit", "SLIM"):
                with self.subTest(spec=spec.category, raw=raw):
                    self.assertEqual(normalize_fit(raw, spec),
                                     normalize_fit_detail(raw, spec)[0])

    def test_normalize_token_strips_accents_without_shredding_the_word(self):
        self.assertEqual(normalize_token("B\u00c4GGY F\u00cfT"), "BAGGY FIT")
        self.assertEqual(normalize_fit("Str\u00e0ight Fit", TROUSERS_FIT_SPEC), "STRAIGHT")
        # Pure-ASCII input is untouched -- this is the jeans-byte-identity claim in miniature.
        self.assertEqual(normalize_token("  tappered-fit "), "TAPPERED FIT")

    def test_trousers_fit_table_order_is_load_bearing_and_stays_a_tuple(self):
        """build_governed_rules derives PRIORITY from enumerate(fit_patterns, 1)."""
        self.assertIsInstance(TROUSERS_FIT_PATTERNS, tuple)
        self.assertEqual(TROUSERS_FIT_VALUES,
                         ("BELLBOTTOM", "CUSTOM", "BAGGY", "CARROT", "LOOSE", "SLIM", "STRAIGHT"))
        self.assertLess(TROUSERS_FIT_VALUES.index("BELLBOTTOM"), TROUSERS_FIT_VALUES.index("BAGGY"))
        self.assertLess(TROUSERS_FIT_VALUES.index("CUSTOM"), TROUSERS_FIT_VALUES.index("STRAIGHT"))

    def test_every_fuzzy_vocabulary_word_resolves_to_a_real_trousers_fit(self):
        self.assertEqual(set(TROUSERS_FIT_VOCAB.values()) - set(TROUSERS_FIT_VALUES), set())


class FuzzyMatchAuditTests(unittest.TestCase):
    """An inferred match must never be invisible: it allocated under a fit nothing in the
    source literally said."""

    def _corrections(self, spec, raw_fit):
        sources = synthetic_sources(spec)
        mf = sources["metafields"].copy()
        mf.loc[mf.index[0], "FIT"] = raw_fit
        sources["metafields"] = mf
        return build_dimensions(sources, spec)[3]

    def test_a_fuzzy_match_is_written_to_unmapped_fit_corrections(self):
        spec = replace(TROUSERS_FIT_SPEC,
                       ideal_table="SNITCH_DB.MAPLEMONK.OFFLINE_IDEAL_TROUSERS_V1")
        corrections = self._corrections(spec, "Strait Fit")
        rows = corrections[corrections["RAW_FIT"].eq("Strait Fit")]
        self.assertEqual(len(rows), 1, corrections.to_dict("records"))
        row = rows.iloc[0]
        self.assertEqual(row["NORMALIZED_FIT"], "STRAIGHT")
        self.assertTrue(row["OUTCOME"].startswith("INFERRED_BY_FUZZY_MATCH:FUZZY:"), row["OUTCOME"])
        # The quarantine outcome is reserved for values that did NOT map.
        self.assertNotIn("QUARANTINED", row["OUTCOME"])

    def test_jeans_produces_no_fuzzy_audit_rows_at_all(self):
        """Jeans has no fuzzy vocabulary, so the new branch adds zero rows to its frame --
        which is what keeps the emitted dataset byte-identical."""
        corrections = self._corrections(JEANS, "STRAIGT FIT")
        self.assertEqual(list(corrections[corrections["OUTCOME"].str.startswith("INFERRED")]["RAW_FIT"]), [])
        rows = corrections[corrections["RAW_FIT"].eq("STRAIGT FIT")]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows.iloc[0]["OUTCOME"], "QUARANTINED_FROM_NEED_AND_ALLOCATION")


# The trousers colour table, exercised through a spec exactly as the fit table is. The
# remaining spec fields land in S2.3.
TROUSERS_COLOUR_SPEC = replace(
    TROUSERS_FIT_SPEC,
    colour_rules=TROUSERS_COLOUR_RULES,
    colour_aliases=TROUSERS_COLOUR_ALIASES,
)


class TrousersColourTableTests(unittest.TestCase):
    """S2.2 -- trousers colour families and guardrail targets.

    Families and targets are decisions D2 (Option B) and D8, measured against the
    2026-09-28 extracts in 2026-09-28-trousers-v2-data-findings.md 2.1/2.2.
    """

    # findings 2.1 -- every raw COLOR value named in the warehouse and OFFLINE_MASTER extracts
    MEASURED = {
        "Beige": ("Beige", "Cream", "Off White", "Off-White", "White", "Khaki", "Ivory"),
        "Black": ("Black",),
        "Grey": ("Grey", "Charcoal Grey", "Light Grey", "Dark Grey"),
        "Olive": ("Olive", "Green", "Light Green", "Dark Green", "Sage Green", "Mint"),
        "Brown": ("Brown", "Light Brown", "Dark Brown"),
        "Blue": ("Navy", "Blue", "Light Blue", "Dark Blue", "Greyish Blue", "Teal"),
        "Others": ("Maroon", "Lavender", "Mauve", "Pink", "Purple", "Yellow"),
    }

    def test_every_measured_raw_colour_maps_to_its_family(self):
        for family, raws in self.MEASURED.items():
            for raw in raws:
                with self.subTest(raw=raw):
                    self.assertEqual(normalize_colour(raw, TROUSERS_COLOUR_SPEC), family)

    def test_targets_sum_to_one_within_the_gate_tolerance(self):
        """COLOUR_TARGETS_SUM_TO_ONE runs regardless of enable_colour_guardrail, and
        compares with abs(sum - 1.0) < 1e-9."""
        total = sum(rule["target"] for rule in TROUSERS_COLOUR_RULES.values())
        self.assertLess(abs(total - 1.0), 1e-9, total)

    def test_every_target_sits_inside_its_own_band(self):
        for colour, rule in TROUSERS_COLOUR_RULES.items():
            with self.subTest(colour=colour):
                self.assertLessEqual(rule["lower"], rule["target"])
                self.assertLessEqual(rule["target"], rule["upper"])
                self.assertGreaterEqual(rule["lower"], 0.0)
                self.assertLessEqual(rule["upper"], 1.0)

    def test_measured_targets_are_the_locked_D8_values(self):
        """Asserted against the findings doc. If a run disagrees, investigate the run."""
        self.assertEqual({c: r["target"] for c, r in TROUSERS_COLOUR_RULES.items()},
                         {"Beige": 0.30, "Black": 0.17, "Grey": 0.15, "Olive": 0.15,
                          "Brown": 0.12, "Blue": 0.10, "Others": 0.01})

    def test_every_colour_rule_has_an_alias_entry(self):
        """build_governed_rules indexes colour_aliases[colour] for every colour_rules key;
        a rules key with no aliases entry raises KeyError mid-run."""
        self.assertEqual(set(TROUSERS_COLOUR_RULES), set(TROUSERS_COLOUR_ALIASES))
        # The same invariant must hold for jeans, which is why jeans has an explicit
        # "Others" alias set too.
        self.assertEqual(set(JEANS.colour_rules), set(JEANS.colour_aliases))

    def test_no_raw_value_belongs_to_two_families(self):
        seen = {}
        for family, aliases in TROUSERS_COLOUR_ALIASES.items():
            for alias in aliases:
                self.assertNotIn(alias, seen, f"{alias} is in both {seen.get(alias)} and {family}")
                seen[alias] = family

    def test_aliases_are_stored_in_normalised_form(self):
        """Lookup is by normalize_token(value), so an alias that is not already a token can
        never match -- it would fail silently, as a colour that quietly becomes Others."""
        for family, aliases in TROUSERS_COLOUR_ALIASES.items():
            for alias in aliases:
                with self.subTest(alias=alias):
                    self.assertEqual(normalize_token(alias), alias)

    def test_khaki_is_beige_not_olive(self):
        """D2 Option B. Khaki reads as a green in some taxonomies; here it is a Beige."""
        self.assertEqual(normalize_colour("Khaki", TROUSERS_COLOUR_SPEC), "Beige")

    def test_white_family_differs_from_jeans(self):
        """Jeans carries White as its own family; trousers folds it into Beige. Same raw
        value, different family per category -- the colour table belongs on the spec."""
        self.assertEqual(normalize_colour("White", JEANS), "White")
        self.assertEqual(normalize_colour("White", TROUSERS_COLOUR_SPEC), "Beige")
        self.assertNotIn("White", TROUSERS_COLOUR_RULES)

    def test_greyish_blue_value_is_blue_and_grey_stays_grey(self):
        """Open item O1. The three SKUs NAMED "Greyish Blue" carry COLOR='Grey' and stay
        Grey; only rows whose COLOR value literally is 'Greyish Blue' (177 rows) go to
        Blue. Default if unanswered: leave as Grey and record in the colour audit."""
        self.assertEqual(normalize_colour("Greyish Blue", TROUSERS_COLOUR_SPEC), "Blue")
        self.assertEqual(normalize_colour("Grey", TROUSERS_COLOUR_SPEC), "Grey")

    def test_unknown_and_blank_colours_fall_to_Others(self):
        for raw in ("", "   ", None, "Chartreuse", "N/A", "-"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_colour(raw, TROUSERS_COLOUR_SPEC), "Others")

    def test_governed_rules_emits_a_target_and_aliases_for_every_trousers_colour(self):
        rules = build_governed_rules(TROUSERS_COLOUR_SPEC)
        targets = rules[rules["RULE_TYPE"].eq("COLOUR_TARGET")]
        self.assertEqual(list(targets["RULE_KEY"]), list(TROUSERS_COLOUR_RULES))
        alias_rows = rules[rules["RULE_TYPE"].eq("COLOUR_ALIAS")]
        emitted = {k: set(g["RULE_VALUE"]) for k, g in alias_rows.groupby("RULE_KEY")}
        self.assertEqual(emitted, {k: set(v) for k, v in TROUSERS_COLOUR_ALIASES.items()})

    def test_colour_rules_order_sets_scorecard_row_order(self):
        """Dict iteration order of colour_rules sets colour_scorecard row order and the key
        order of _colour_start / colour_state. Pin it."""
        self.assertEqual(list(TROUSERS_COLOUR_RULES),
                         ["Beige", "Black", "Grey", "Olive", "Brown", "Blue", "Others"])

    def test_jeans_colour_table_is_untouched(self):
        self.assertIs(JEANS.colour_aliases, COLOUR_ALIASES)
        self.assertEqual(set(JEANS.colour_rules), {"Blue", "Black", "Grey", "White", "Others"})


class TrousersSpecTests(unittest.TestCase):
    """S2.3 -- the assembled TROUSERS spec.

    Field values are the table in TROUSERS_V2_BUILD_INSTRUCTIONS.md S2.3 plus decisions
    D4 and D14. The fit and colour tables themselves are covered by the S2.1/S2.2 suites.
    """

    def test_trousers_is_registered_and_resolvable(self):
        self.assertIs(CATEGORY_SPECS["TROUSERS"], TROUSERS)
        self.assertIs(get_category_spec("TROUSERS"), TROUSERS)
        self.assertIs(get_category_spec("Trousers"), TROUSERS)
        self.assertIs(get_category_spec(" trousers "), TROUSERS)

    def test_identity_fields(self):
        self.assertEqual(TROUSERS.key, "trousers")
        self.assertEqual(TROUSERS.dashboard_key, "trousers")
        self.assertEqual(TROUSERS.category, "TROUSERS")
        self.assertEqual(TROUSERS.warehouse_category, "TROUSERS")
        self.assertEqual(TROUSERS.ideal_table, "SNITCH_DB.MAPLEMONK.OFFLINE_IDEAL_TROUSERS_V1")
        self.assertEqual(TROUSERS.rule_version, RULE_VERSION)

    def test_all_seven_fits_are_active(self):
        """D14. Jeans holds BARREL; trousers holds nothing."""
        self.assertEqual(TROUSERS.inactive_fits, frozenset())
        self.assertEqual(TROUSERS.active_fit_values, TROUSERS.fit_values)
        self.assertEqual(len(TROUSERS.fit_values), 7)
        self.assertEqual(TROUSERS.unmapped_fit_fallback, "OTHERS")

    def test_collection_is_an_approved_status(self):
        """D4 -- COLLECTION does not occur in jeans."""
        self.assertIn("COLLECTION", TROUSERS.approved_statuses)
        self.assertNotIn("COLLECTION", JEANS.approved_statuses)
        self.assertEqual(TROUSERS.excluded_wh_statuses, JEANS.excluded_wh_statuses)

    def test_collection_has_no_rank_of_its_own_and_is_evaluated_as_FRESH(self):
        """Documents real behaviour, not an aspiration. The allocation loop derives status
        from holdings and raw_status into exactly STORE REPEAT / ONLINE NOOS / FRESH, so a
        COLLECTION warehouse row ranks as FRESH. Giving it a distinct rank is a commercial
        priority decision and would need a STATUS_RANK entry."""
        self.assertNotIn("COLLECTION", STATUS_RANK)
        self.assertEqual(set(STATUS_RANK), {"FRESH", "ONLINE NOOS", "STORE REPEAT"})

    def test_v1_comparison_paths_raise_rather_than_silently_pass(self):
        self.assertFalse(TROUSERS.supports_v1_comparison)
        with self.assertRaises(NotImplementedError):
            TROUSERS.require_v1_comparison("anything")
        with self.assertRaises(NotImplementedError):
            calculate_need_v1(synthetic_sources(TROUSERS), pd.DataFrame(), TROUSERS)
        with self.assertRaises(NotImplementedError):
            build_controlled_legacy_need(
                pd.DataFrame(columns=["BRANCH_CODE", "FIT", "NEED", "DEPTH"]), TROUSERS)

    def test_output_prefix_cannot_collide_with_a_jeans_run(self):
        """global_ledger_remaining.csv, store_level_fulfillment.csv and
        unfulfilled_reasons.csv were unprefixed and would have overwritten each other."""
        self.assertEqual(TROUSERS.output_prefix, "Trousers_")
        self.assertEqual(JEANS.output_prefix, "")
        self.assertNotEqual(TROUSERS.output_prefix, JEANS.output_prefix)

    def test_family_policy_is_off_until_S3(self):
        self.assertEqual(TROUSERS.family_policy, "OFF")

    def test_spec_carries_the_S2_1_and_S2_2_tables_by_reference(self):
        """Shared identity, not copies -- dict iteration order sets emitted row order."""
        self.assertIs(TROUSERS.fit_patterns, TROUSERS_FIT_PATTERNS)
        self.assertIs(TROUSERS.fit_vocab, TROUSERS_FIT_VOCAB)
        self.assertIs(TROUSERS.colour_rules, TROUSERS_COLOUR_RULES)
        self.assertIs(TROUSERS.colour_aliases, TROUSERS_COLOUR_ALIASES)

    def test_source_queries_point_at_the_trousers_tables(self):
        q = category_source_queries(TROUSERS)
        self.assertIn("OFFLINE_IDEAL_TROUSERS_V1", q["offline_ideal"])
        self.assertNotIn("IDEAL_JEANS", q["offline_ideal"])
        self.assertIn("UPPER(CATEGORY) = 'TROUSERS'", q["warehouse_stock"])
        # The other six sources are category-neutral and must be untouched.
        for name in ("offline_master", "metafields", "store_category_delta", "mtd_target",
                     "sales_history", "unicommerce"):
            self.assertEqual(q[name], SOURCE_QUERIES[name])

    def test_jeans_queries_are_unchanged_by_the_trousers_spec_existing(self):
        self.assertEqual(category_source_queries(JEANS), SOURCE_QUERIES)

    def test_cross_category_constants_stay_shared(self):
        """S1.3's do-not-parameterise list. These are properties of the size/stock model,
        not of a category, and forking them is how two categories drift apart."""
        self.assertEqual(SIZE_ORDER, ("XS", "S", "M", "L", "XL", "XXL"))
        self.assertIn("SUNGLASSES", LONGTAIL_CATEGORIES)
        self.assertIn("4MBG", PLUS_PREFIXES)
        for name in ("fit_patterns", "colour_rules", "colour_aliases", "fit_vocab"):
            with self.subTest(field=name):
                self.assertIsNot(getattr(TROUSERS, name), getattr(JEANS, name))

    def test_registering_trousers_did_not_disturb_jeans(self):
        self.assertIs(CATEGORY_SPECS["JEANS"], JEANS)
        self.assertIs(get_category_spec("JEANS"), JEANS)
        self.assertEqual(JEANS.inactive_fits, frozenset({"BARREL"}))
        self.assertTrue(JEANS.supports_v1_comparison)

    def test_an_unregistered_category_raises_with_a_useful_message(self):
        with self.assertRaises(ValueError) as ctx:
            get_category_spec("SHORTS")
        self.assertIn("TROUSERS", str(ctx.exception))


class TrousersEndToEndTests(unittest.TestCase):
    def test_the_real_registered_trousers_spec_runs_and_is_not_silently_empty(self):
        """The S1 test built a stand-in with replace(JEANS, ...), which reuses the jeans
        fit and colour tables -- so it could not see a missed spec argument in a
        normaliser. This runs the real spec, with the real 7-fit and 6-colour tables."""
        frozen, _ = freeze_sources(synthetic_sources(TROUSERS))
        cfg = RunConfig(category="TROUSERS").normalized()
        result = enrich_result(run_v2_heuristic(deepcopy(frozen), cfg, "T-REAL"),
                               deepcopy(frozen), cfg, "T-REAL", "2026-09-03T00:00:00+05:30")

        self.assertGreater(result.metrics["need_options"], 0, "need is empty: a category filter dropped every row")
        self.assertGreater(result.metrics["allocated_options"], 0)
        self.assertGreater(result.metrics["allocated_units"], 0)
        ds = result.datasets
        for name in ("store_dim", "sku_dim", "need_components", "priority", "work_queue",
                     "candidate_base", "allocation_options", "allocation_units",
                     "store_sku_inventory", "governed_rules", "colour_scorecard"):
            self.assertGreater(len(ds[name]), 0, f"{name} is empty for the real trousers spec")
        self.assertNotIn("FAIL", set(ds["validation_results"]["STATUS"]))
        self.assertNotIn("FAIL", set(ds["config_validation"]["STATUS"]))

    def test_the_trousers_run_uses_trousers_fits_and_colours_not_jeans_ones(self):
        """The failure this catches: a missed spec argument leaves a normaliser on the
        jeans tables, which does not raise -- it quietly emits the wrong taxonomy."""
        frozen, _ = freeze_sources(synthetic_sources(TROUSERS))
        cfg = RunConfig(category="TROUSERS").normalized()
        result = run_v2_heuristic(deepcopy(frozen), cfg, "T-TAX")
        rules = result.datasets["governed_rules"]

        fits = set(rules[rules["RULE_TYPE"].eq("FIT_ALLOCATION_STATUS")]["RULE_KEY"])
        self.assertEqual(fits, set(TROUSERS.fit_values))
        for jeans_only in ("SKINNY", "BOOTCUT", "FLARED", "BARREL", "REGULAR"):
            self.assertNotIn(jeans_only, fits, f"{jeans_only} is a jeans fit; the spec did not reach this frame")

        colours = set(rules[rules["RULE_TYPE"].eq("COLOUR_TARGET")]["RULE_KEY"])
        self.assertEqual(colours, set(TROUSERS.colour_rules))
        self.assertIn("Beige", colours)
        self.assertNotIn("White", colours, "White is a jeans colour family; trousers folds it into Beige")

        # Nothing allocated under a fit that is not in the trousers taxonomy.
        alloc = result.datasets["allocation_options"]
        self.assertTrue(set(alloc["FIT"]).issubset(set(TROUSERS.fit_values)),
                        sorted(set(alloc["FIT"]) - set(TROUSERS.fit_values)))
        self.assertTrue(set(alloc["NORMALIZED_COLOUR"]).issubset(set(TROUSERS.colour_rules)),
                        sorted(set(alloc["NORMALIZED_COLOUR"]) - set(TROUSERS.colour_rules)))

class ColourSourceTests(unittest.TestCase):
    """S2.4b -- METAFIELDS_DATA.COLOR is the governed colour source.

    UNICOMMERCE.COLOR, the only source before this, holds a numeric colourway index for
    44% of jeans and 60% of trousers item rows; all of it normalised to "Others". Measured
    per SKU group it left 772/1,384 jeans (55.8%) and 1,248/1,797 trousers (69.4%)
    colourless.
    """

    def _sku_dim(self, spec, *, metafields_colour=None, uni_colour=None):
        sources = synthetic_sources(spec)
        mf = sources["metafields"].copy()
        if metafields_colour is None:
            mf = mf.drop(columns=[c for c in ("COLOR",) if c in mf])
        else:
            mf["COLOR"] = metafields_colour
        sources["metafields"] = mf
        if uni_colour is not None:
            uni = sources["unicommerce"].copy()
            uni["COLOR"] = uni_colour
            sources["unicommerce"] = uni
        return build_dimensions(sources, spec)[1]

    def test_metafields_colour_is_used_when_present(self):
        sd = self._sku_dim(TROUSERS, metafields_colour="Olive", uni_colour="01")
        wh_skus = set(sd[sd["NORMALIZED_COLOUR"].ne("Others")]["SKU_GROUP"])
        self.assertTrue(wh_skus, "no SKU took its colour from metafields")
        self.assertEqual(set(sd.loc[sd["SKU_GROUP"].isin(wh_skus), "NORMALIZED_COLOUR"]), {"Olive"})
        self.assertEqual(set(sd.loc[sd["SKU_GROUP"].isin(wh_skus), "RAW_COLOUR"]), {"Olive"})

    def test_a_numeric_colourway_index_no_longer_becomes_Others(self):
        """The defect, stated as a test. Unicommerce says "01"; metafields says Beige."""
        broken = self._sku_dim(TROUSERS, metafields_colour=None, uni_colour="01")
        self.assertEqual(set(broken["NORMALIZED_COLOUR"]), {"Others"},
                         "precondition: the old source really does collapse to Others")
        fixed = self._sku_dim(TROUSERS, metafields_colour="Beige", uni_colour="01")
        self.assertIn("Beige", set(fixed["NORMALIZED_COLOUR"]))

    def test_unicommerce_is_still_the_fallback_for_older_snapshots(self):
        """A snapshot frozen before S2.4b has no COLOR in its metafields frame and must
        still reproduce its original numbers -- that is what keeps the parity baseline
        meaningful. This is a supported path, not dead code."""
        sd = self._sku_dim(TROUSERS, metafields_colour=None, uni_colour="Navy")
        self.assertIn("Blue", set(sd["NORMALIZED_COLOUR"]))

    def test_blank_metafields_colour_falls_back_rather_than_going_to_Others(self):
        sd = self._sku_dim(TROUSERS, metafields_colour="", uni_colour="Olive")
        self.assertIn("Olive", set(sd["NORMALIZED_COLOUR"]))

    def test_a_sku_group_with_two_colours_in_metafields_is_reported_not_resolved(self):
        """Measured grain is one row per SKU_GROUP, but do not assume it: resolving a
        conflict by row order would be silent and non-deterministic."""
        sources = synthetic_sources(TROUSERS)
        mf = sources["metafields"].copy()
        mf["COLOR"] = "Beige"
        # The colour loop only covers warehouse SKUs, so the clash must be on one of those.
        wh_skus = {normalize_sku(x) for x in sources["warehouse_stock"]["SKU_GROUP"]}
        target = next(x for x in mf["SKU_GROUP"] if normalize_sku(x) in wh_skus)
        clash = mf[mf["SKU_GROUP"].eq(target)].head(1).copy()
        clash["COLOR"] = "Olive"
        sources["metafields"] = pd.concat([mf, clash], ignore_index=True)
        sd = build_dimensions(sources, TROUSERS)[1]
        row = sd[sd["SKU_GROUP"].eq(normalize_sku(target))]
        self.assertEqual(len(row), 1)
        self.assertEqual(row.iloc[0]["NORMALIZED_COLOUR"], "Others")
        self.assertEqual(row.iloc[0]["COLOUR_ISSUE_CODE"], "SKU_COLOR_FAMILY_CONFLICT")
        self.assertTrue(bool(row.iloc[0]["COLOUR_CONFLICT"]))

    def test_the_metafields_query_selects_COLOR(self):
        self.assertIn("COLOR", SOURCE_QUERIES["metafields"])
        for spec in (JEANS, TROUSERS):
            with self.subTest(spec=spec.category):
                self.assertIn("COLOR", category_source_queries(spec)["metafields"])

    def test_sku_dim_schema_is_unchanged_by_the_new_source(self):
        """No new column and no new emitted dataset: the jeans parity baseline stays
        meaningful, so the regression signal survives this change."""
        with_mf = self._sku_dim(TROUSERS, metafields_colour="Olive")
        without = self._sku_dim(TROUSERS, metafields_colour=None)
        self.assertEqual(list(with_mf.columns), list(without.columns))
        for col in ("RAW_COLOUR", "NORMALIZED_COLOUR", "COLOUR_CONFLICT", "COLOUR_ISSUE_CODE"):
            self.assertIn(col, with_mf.columns)


class TrousersColourGateTests(unittest.TestCase):
    def test_colour_targets_gate_passes_for_the_real_spec(self):
        """COLOUR_TARGETS_SUM_TO_ONE runs regardless of enable_colour_guardrail."""
        frozen, _ = freeze_sources(synthetic_sources(TROUSERS))
        cfg = RunConfig(category="TROUSERS").normalized()
        result = enrich_result(run_v2_heuristic(deepcopy(frozen), cfg, "T-GATE"),
                               deepcopy(frozen), cfg, "T-GATE", "2026-09-03T00:00:00+05:30")
        checks = result.datasets["validation_results"]
        row = checks[checks["CHECK"].eq("COLOUR_TARGETS_SUM_TO_ONE")]
        self.assertEqual(len(row), 1)
        self.assertEqual(row.iloc[0]["STATUS"], "PASS")
