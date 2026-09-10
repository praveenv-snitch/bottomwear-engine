import unittest
from copy import deepcopy
import json
import tempfile
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import (
    ACTIVE_FIT_VALUES, COLOUR_RULES, DEPTH_FALLBACK, FIT_VALUES, SIZE_WINDOWS, RunConfig, apply_authorized_source_overrides, build_controlled_legacy_need, build_size_curve,
    enrich_result, freeze_sources, is_plus_size_sku, normalize_colour, normalize_fit,
    run_v2_heuristic, validate_config,
)
from bottomwear_v1_baseline import run_v1_baseline
from bottomwear_optimizer_shadow import run_global_optimizer_shadow
from bottomwear_v2_io import (SOURCE_QUERIES, V1_COMPARISON_SOURCES, legacy_dashboard_payload, load_frozen_snapshot,
                              load_snowflake_settings, save_frozen_snapshot, validate_legacy_contracts)


def synthetic_sources():
    size_cols = {f"{s}_UNITS": 0 for s in ("XS", "S", "M", "L", "XL", "XXL")}
    jit_cols = {f"JIT_{'2XL' if s == 'XXL' else s}_UNITS": 0 for s in ("XS", "S", "M", "L", "XL", "XXL")}
    master_rows = []
    for branch, store, zone in (("1", "Alpha", "NORTH"), ("2", "Beta", "SOUTH")):
        master_rows.append({"BRANCH_CODE": branch, "MARKETPLACE_MAPPED": store, "STATE": zone,
                            "SKU_GROUP": "EXIST1", "COLOR": "Blue", "BASE_STOCK": 120, "NEW_CATEGORY": "JEANS",
                            "INVENTORY": 0, "JIT_QTY": 0, "SALES_LAST_7_DAYS": 10, "SALES_LAST_15_DAYS": 20,
                            "SALES_LAST_30_DAYS": 30, **size_cols, **jit_cols})
    ideal = pd.DataFrame([
        {"BRANCH_CODE": "1", "STORE": "Alpha", "CAT_MIX": 1.0, "META1": "Baggy Fit", "META_MIX": 1.0, "DEPTH": 12},
        {"BRANCH_CODE": "2", "STORE": "Beta", "CAT_MIX": 1.0, "META1": "Baggy Fit", "META_MIX": 1.0, "DEPTH": 12},
    ])
    metafields = pd.DataFrame([
        {"SKU_GROUP": "EXIST1", "CATEGORY": "JEANS", "FIT": "Baggy Fit"},
        {"SKU_GROUP": "SKU-BLUE", "CATEGORY": "JEANS", "FIT": "Super Baggy"},
        {"SKU_GROUP": "SKU-GREY", "CATEGORY": "JEANS", "FIT": "Wide Leg"},
        {"SKU_GROUP": "4BJE-PLUS", "CATEGORY": "JEANS", "FIT": "Baggy"},
    ])
    delta = pd.DataFrame([
        {"BRANCH_CODE": "1", "CATEGORY": "JEANS", "ZONE": "NORTH", "CLUSTER": "A", "CLUSTER_POC": "P1", "INVENTORY": 0, "JIT_QTY": 0},
        {"BRANCH_CODE": "2", "CATEGORY": "JEANS", "ZONE": "SOUTH", "CLUSTER": "B", "CLUSTER_POC": "P2", "INVENTORY": 0, "JIT_QTY": 0},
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
                uni_rows.append({"CATEGORY_NAME": "JEANS", "FACILITY": fac, "ITEM_SKUCODE": f"{sku}-{code}",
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
        self.assertEqual(set(COLOUR_RULES), {"Blue", "Black", "Grey", "White", "Others"})
        self.assertEqual(len(FIT_VALUES), 11)
        self.assertEqual(len(ACTIVE_FIT_VALUES), 10)
        self.assertIn("BARREL", FIT_VALUES)
        self.assertNotIn("BARREL", ACTIVE_FIT_VALUES)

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

    def test_unmatched_or_unknown_selector_fails_before_allocation(self):
        frozen, _ = freeze_sources(synthetic_sources())
        with self.assertRaises(ValueError):
            run_v2_heuristic(frozen, RunConfig(include={"branch_code": ["999"]}), "BAD-SELECTOR")
        with self.assertRaises(ValueError):
            run_v2_heuristic(frozen, RunConfig(include={"mystery_dimension": ["X"]}), "BAD-DIMENSION")

    def test_missing_target_gets_fallback_rank_flag(self):
        frozen, _ = freeze_sources(synthetic_sources())
        frozen["mtd_target"] = frozen["mtd_target"][frozen["mtd_target"]["BRANCH"].astype(str).eq("1")].copy()
        result = run_v2_heuristic(frozen, RunConfig(), "TARGET")
        row = result.datasets["priority"].set_index("BRANCH_CODE").loc["2"]
        self.assertIn("TARGET_UNUSABLE_FALLBACK_RANK", row["PROCESS_FLAG_CODES"])
        self.assertIn("TARGET_MISSING", row["PROCESS_FLAG_CODES"])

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
