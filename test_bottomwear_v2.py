import unittest
from copy import deepcopy
from dataclasses import replace
import json
import tempfile
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import (
    rpl_pack_count,
    ACTIVE_FIT_VALUES, COLOUR_RULES, DEPTH_FALLBACK, FIT_PATTERNS, FIT_VALUES, SIZE_WINDOWS, RunConfig, apply_authorized_source_overrides, build_controlled_legacy_need, build_priority, build_size_curve,
    calculate_need_v2, enrich_result, freeze_sources, is_plus_size_sku, normalize_colour, normalize_fit,
    run_v2_heuristic, validate_config, validate_result, build_store_totals, LONGTAIL_CATEGORIES, _colour_start,
    CATEGORY_SPECS, CategorySpec, JEANS, build_governed_rules, build_size_ratios,
    calculate_need_v1, get_category_spec, normalize_fit_detail, normalize_token, normalize_sku,
    TROUSERS_FIT_PATTERNS, TROUSERS_FIT_VALUES, TROUSERS_FIT_VOCAB, build_dimensions,
    TROUSERS_COLOUR_ALIASES, TROUSERS_COLOUR_RULES, COLOUR_ALIASES, TROUSERS,
    RULE_VERSION, STATUS_RANK, PLUS_PREFIXES, LONGTAIL_CATEGORIES, SIZE_ORDER,
    derive_style_family, build_family_colour_dedupe, build_family_dim, build_family_fit_audit,
    _live_date_sort_key, FAMILY_POLICIES, TROUSERS_MULTI_FIT_FAMILIES,
    FamilyIndex, effective_family_view, build_family_effective_summary,
    GENUINELY_MULTI_FIT, PENDING_SOURCE_RETAG, UNREVIEWED_MULTI_FIT,
    select_family, evaluation_sort_key, _held_family_colours, FAMILY_REASONS,
    STORE_REPEAT_COMPLETION, TROUSERS_STATUS_RANK, DEPTH_ONLY_FAILURE_CODES, _bool_full_option,
    build_candidate_stock,
    apply_facility_minimum_order, _window_survives, FACILITY_MINIMUM_TRIM_REASON,
    resolve_allowed_windows, APPROVED_WINDOW_KEYS, apply_prepack_swap, PREPACK_RATIO,
    PREPACK_UNITS_PER_PACK, PREPACK_CORE, _prepack_pack_count, CORE_SIZES,
)
from bottomwear_v1_baseline import run_v1_baseline
from bottomwear_optimizer_shadow import run_global_optimizer_shadow
from bottomwear_v2_io import (SOURCE_QUERIES, V1_COMPARISON_SOURCES, category_source_queries, legacy_dashboard_payload,
                              load_frozen_snapshot, load_snowflake_settings, save_frozen_snapshot,
                              validate_legacy_contracts, write_legacy_outputs, export_dataset_bundle,
                              PUBLISH_EXCLUDE, PUBLISH_BUNDLE_FILENAME, WORKBOOK_BUNDLE_FILENAME,
                              build_run_metadata, prepare_output_directory, legacy_file_date,
                              canonical_run_date)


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
                            "SKU_GROUP": "EXIST1-01", "COLOR": "Blue", "BASE_STOCK": 120, "NEW_CATEGORY": category,
                            "INVENTORY": 0, "JIT_QTY": 0, "SALES_LAST_7_DAYS": 10, "SALES_LAST_15_DAYS": 20,
                            "SALES_LAST_30_DAYS": 30, **size_cols, **jit_cols})
    ideal = pd.DataFrame([
        {"BRANCH_CODE": "1", "STORE": "Alpha", "CAT_MIX": 1.0, "META1": "Baggy Fit", "META_MIX": 1.0, "DEPTH": 12},
        {"BRANCH_CODE": "2", "STORE": "Beta", "CAT_MIX": 1.0, "META1": "Baggy Fit", "META_MIX": 1.0, "DEPTH": 12},
    ])
    metafields = pd.DataFrame([
        {"SKU_GROUP": "EXIST1-01", "CATEGORY": category, "FIT": "Baggy Fit"},
        {"SKU_GROUP": "SKU-BLUE-01", "CATEGORY": category, "FIT": "Super Baggy"},
        {"SKU_GROUP": "SKU-GREY-01", "CATEGORY": category, "FIT": "Wide Leg"},
        {"SKU_GROUP": "4BJE-PLUS-01", "CATEGORY": category, "FIT": "Baggy"},
    ])
    delta = pd.DataFrame([
        {"BRANCH_CODE": "1", "CATEGORY": category, "ZONE": "NORTH", "CLUSTER": "A", "CLUSTER_POC": "P1", "INVENTORY": 0, "JIT_QTY": 0},
        {"BRANCH_CODE": "2", "CATEGORY": category, "ZONE": "SOUTH", "CLUSTER": "B", "CLUSTER_POC": "P2", "INVENTORY": 0, "JIT_QTY": 0},
    ])
    targets = pd.DataFrame([{"BRANCH": "1", "TARGET": "1000", "DATE": "2026-09-01"}, {"BRANCH": "2", "TARGET": "900", "DATE": "2026-09-01"}])
    wh_rows = []
    for sku, colour, wh in (("SKU-BLUE-01", "Blue", "NORTH"), ("SKU-GREY-01", "Grey", "SOUTH"), ("4BJE-PLUS-01", "Black", "NORTH")):
        wh_rows.append({"SKU_GROUP": sku, "FIT": "Baggy Fit", "ALLOCATION_STATUS": "Fresh", "WAREHOUSE_LOCATION": wh,
                        "LIVE_DATE": "2026-08-01", "COLOR": colour,
                        "XS_UNITS": 4, "S_UNITS": 12, "M_UNITS": 16, "L_UNITS": 16, "XL_UNITS": 8, "XXL_UNITS": 4})
    sales = pd.DataFrame([
        {"BRANCH_CODE": b, "SKU_GROUP": "EXIST1-01", "SIZE": size, "SHIPPING_QUANTITY": qty}
        for b in ("1", "2") for size, qty in ((28, 2), (30, 6), (32, 8), (34, 8), (36, 4), (38, 2))
    ])
    uni_rows = []
    for sku, colour, facilities in (("SKU-BLUE-01", "Blue", ("SAPL-NORTH-TAURU",)), ("SKU-GREY-01", "Grey", ("SAPL-WH2", "SAPL-WH1"))):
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
        jeans1 = master["BRANCH_CODE"].eq("1") & master["SKU_GROUP"].eq("EXIST1-01")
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

    def test_fk_and_mp_skus_are_never_allocated(self):
        """2026-12-15: FK- jeans groups (13 in AV_MASTER_HTMBASE, 8,997 units) were being
        allocated -- only MP had a rule. Both are now excluded from the catalogue, so a
        well-stocked FK/MP copy of an allocatable SKU must never reach allocation_options."""
        raw = synthetic_sources()
        extra_wh, extra_meta = [], []
        for code in ("FK-SKU-BLUE-01", "MP-SKU-BLUE-01", " fk-SKU-GREY-01"):
            extra_wh.append({"SKU_GROUP": code, "FIT": "Baggy Fit", "ALLOCATION_STATUS": "Fresh",
                             "WAREHOUSE_LOCATION": "NORTH", "LIVE_DATE": "2026-08-01", "COLOR": "Blue",
                             "XS_UNITS": 40, "S_UNITS": 120, "M_UNITS": 160, "L_UNITS": 160, "XL_UNITS": 80, "XXL_UNITS": 40})
            extra_meta.append({"SKU_GROUP": code, "CATEGORY": "JEANS", "FIT": "Baggy Fit"})
        raw["warehouse_stock"] = pd.concat([raw["warehouse_stock"], pd.DataFrame(extra_wh)], ignore_index=True)
        raw["metafields"] = pd.concat([raw["metafields"], pd.DataFrame(extra_meta)], ignore_index=True)
        result = run_v2_heuristic(raw, RunConfig(), "FK_MP")
        allocated = set(result.datasets["allocation_options"]["SKU_GROUP"].astype(str).str.strip().str.upper())
        self.assertFalse({s for s in allocated if s.startswith(("FK", "MP"))}, allocated)
        self.assertTrue(allocated, "the ordinary SKUs must still allocate")
        scope = result.datasets["sku_scope"] if "sku_scope" in result.datasets else None
        if scope is not None and len(scope):
            fk = scope[scope["SKU_GROUP"].astype(str).str.strip().str.upper().str.startswith("FK")]
            self.assertTrue(len(fk) and not fk["IN_SCOPE"].any())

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
        raw["warehouse_stock"] = raw["warehouse_stock"][raw["warehouse_stock"]["SKU_GROUP"].eq("SKU-BLUE-01")].copy()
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

    def test_production_notebook_is_category_parameterised(self):
        """S4.2/S4.3. One notebook serves both categories; every category-specific call
        must reach the spec. Each assertion below guards a defect the notebook actually
        had before S4.2: extract_sources without a spec pulls the JEANS ideal table and
        the JEANS warehouse filter whatever BOTTOMWEAR_CATEGORY says, and
        write_legacy_outputs without one writes trousers results over jeans' frozen
        operational filenames. Both are silently wrong answers, not errors, because the
        frames have the right shape either way."""
        nb = json.loads(Path("Bottomwear_Allocation_Engine_V2.ipynb").read_text(encoding="utf-8"))
        code_text = "\n".join("".join(c.get("source", [])) for c in nb["cells"] if c["cell_type"] == "code")
        # The spec is resolved once, and from the config -- not hardcoded per call site.
        self.assertIn("SPEC = get_category_spec(RUN_CONFIG.category)", code_text)
        # Every category-sensitive entry point receives it.
        self.assertIn("extract_sources(conn, INCLUDE_V1_COMPARISON_SOURCES, spec=SPEC)", code_text)
        self.assertIn("run_v2_heuristic(engine_sources, RUN_CONFIG, RUN_ID, spec=SPEC)", code_text)
        self.assertIn("label=LEGACY_LABEL, spec=SPEC", code_text)
        self.assertIn("extraction_audit, spec=SPEC", code_text)
        # Jeans' operational filenames are the frozen V1 contract.
        self.assertIn('"Denims_" if SPEC.key == "jeans" else SPEC.output_prefix', code_text)
        # A snapshot extracted for one category must not be run under another.
        self.assertIn("Snapshots are category-specific", code_text)
        # A fit active in the spec but absent from the ideal table generates zero need.
        self.assertIn("active_fits_with_no_ideal_row", code_text)
        # The WMS order moves real stock; its units must equal the engine's.
        self.assertIn("WMS reconciliation failed", code_text)
        # No category literal may decide behaviour below section 1. Comments are
        # stripped first: they name both categories deliberately, to explain the rule.
        # The one permitted literal is the LEGACY_LABEL ternary, which exists precisely
        # to pin jeans' frozen filenames, so that line is removed before scanning.
        below = code_text.split("SPEC = get_category_spec(RUN_CONFIG.category)", 1)[1]
        statements = "\n".join(line for line in below.splitlines()
                               if not line.lstrip().startswith("#")
                               and "LEGACY_LABEL = os.getenv" not in line)
        for literal in ("TROUSERS", "JEANS", "Denims_"):
            self.assertNotIn(literal, statements,
                             f"{literal} decides behaviour after the spec is resolved")

    def _bundle_result(self):
        frozen, _ = freeze_sources(synthetic_sources())
        config = RunConfig()
        return enrich_result(run_v2_heuristic(frozen, config, "BUNDLE"), frozen, config,
                             "BUNDLE", "2026-09-03T12:00:00+05:30")

    def test_the_publish_bundle_drops_the_decision_traces_and_keeps_everything_else(self):
        """A full bundle measures 315-473 MB on a production run, almost all of it
        candidate_evaluations at ~1.3M rows. No browser can read that, so the published
        bundle drops the per-candidate traces -- and nothing else, because every other
        dataset is something a dashboard or an auditor actually reads."""
        result = self._bundle_result()
        with tempfile.TemporaryDirectory() as tmp:
            full = json.loads(export_dataset_bundle(result, tmp).read_text(encoding="utf-8"))
            slim_path = export_dataset_bundle(result, tmp, exclude=PUBLISH_EXCLUDE,
                                              filename=PUBLISH_BUNDLE_FILENAME)
            slim = json.loads(slim_path.read_text(encoding="utf-8"))
        self.assertEqual(slim_path.name, PUBLISH_BUNDLE_FILENAME)
        # The traces are present in the full bundle, so the exclusion is doing real work.
        self.assertIn("candidate_evaluations", full)
        for name in PUBLISH_EXCLUDE:
            self.assertNotIn(name, slim, f"{name} must never reach a published bundle")
        self.assertEqual(set(full) - set(slim), set(PUBLISH_EXCLUDE))
        # The datasets the dashboard is built on all survive.
        for name in ("allocation_options", "allocation_units", "unfulfilled_need", "need_components",
                     "store_reconciliation", "colour_scorecard", "validation_results", "legacy_wms_order"):
            self.assertIn(name, slim)

    def test_the_default_bundle_call_is_unchanged(self):
        """Back-compat: the workbook builder is a frozen contract and still gets
        everything, under the same filename, from a call with no new arguments."""
        result = self._bundle_result()
        with tempfile.TemporaryDirectory() as tmp:
            path = export_dataset_bundle(result, tmp)
            bundle = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(path.name, WORKBOOK_BUNDLE_FILENAME)
        self.assertIn("candidate_evaluations", bundle)

    def test_excluding_a_dataset_that_is_not_there_is_not_an_error(self):
        """The family_* datasets exist only under a non-OFF family policy, so one call
        has to serve a category that has them and one that does not."""
        result = self._bundle_result()
        with tempfile.TemporaryDirectory() as tmp:
            bundle = json.loads(export_dataset_bundle(
                result, tmp, exclude=("no_such_dataset", "candidate_evaluations"),
                filename="probe.json").read_text(encoding="utf-8"))
        self.assertNotIn("candidate_evaluations", bundle)
        self.assertIn("allocation_options", bundle)

    def test_production_notebook_writes_a_publish_bundle_without_node(self):
        """BOTTOMWEAR_BUILD_WORKBOOK=false is the normal setting for an operational run,
        and it used to write no engine datasets at all -- so a production run emitted
        nothing any downstream reader could consume. The publish bundle must therefore sit
        OUTSIDE the workbook branch, which is the only part that needs Node."""
        nb = json.loads(Path("Bottomwear_Allocation_Engine_V2.ipynb").read_text(encoding="utf-8"))
        code_text = "\n".join("".join(c.get("source", [])) for c in nb["cells"] if c["cell_type"] == "code")
        self.assertIn('os.getenv("BOTTOMWEAR_EXPORT_BUNDLE", "true")', code_text)
        self.assertIn("exclude=PUBLISH_EXCLUDE", code_text)
        self.assertIn("filename=PUBLISH_BUNDLE_FILENAME", code_text)
        # The publish call must not be nested under the workbook branch. Everything from
        # `if build_workbook:` to the publish call is checked for the else that closes it.
        tail = code_text.split("exclude=PUBLISH_EXCLUDE", 1)[0]
        branch = tail.split("if build_workbook:", 1)[1]
        self.assertIn("\nelse:", branch, "the publish bundle is nested inside the workbook branch")
        self.assertNotIn("build_v2_workbooks.mjs", branch.split("\nelse:", 1)[1])

    def test_a_wms_reconciliation_failure_publishes_its_evidence_before_it_raises(self):
        """This failure used to raise in section 5, which skipped section 6 entirely --
        no run_metadata, no bundle. The most dangerous outcome the notebook can reach was
        the only one that left nothing to diagnose from, contradicting section 6's own
        stated contract. It must still fail the run, just not before the evidence exists."""
        nb = json.loads(Path("Bottomwear_Allocation_Engine_V2.ipynb").read_text(encoding="utf-8"))
        code_text = "\n".join("".join(c.get("source", [])) for c in nb["cells"] if c["cell_type"] == "code")
        marker = 'run_status = "BLOCKED_BY_WMS_RECONCILIATION"'
        self.assertIn(marker, code_text)
        # It is recorded as a gate like every other gate, so it reaches validation_results.
        self.assertIn('"CHECK": "WMS_UNIT_RECONCILIATION"', code_text)
        # Between setting the status and the end of that cell there is no raise.
        after = code_text.split(marker, 1)[1]
        section5_remainder = after.split("Reconciled:", 1)[0]
        self.assertNotIn("raise", section5_remainder,
                         "section 5 still raises before the evidence is written")
        # The bundle is written after the status is set, and the raise comes after that.
        publish_at = after.find("exclude=PUBLISH_EXCLUDE")
        raise_at = after.find('if run_status == "BLOCKED_BY_WMS_RECONCILIATION":')
        self.assertGreater(publish_at, -1, "no publish bundle after a WMS block")
        self.assertGreater(raise_at, publish_at, "the run raises before its evidence is durable")
        # A validation block must still NOT raise -- it writes no operational files.
        self.assertNotIn('if run_status != "PASS":\n    raise', code_text)

    def test_both_entry_points_build_run_metadata_the_same_way(self):
        """run_metadata was a dict literal in the notebook generator and absent entirely
        from the trousers CLI. That is how two entry points of one engine drift: a column
        added for one simply would not exist on the other, and nothing would say so. The
        column list is the contract; assert it here rather than discovering a gap when
        something downstream reads a CLI run."""
        nb = json.loads(Path("Bottomwear_Allocation_Engine_V2.ipynb").read_text(encoding="utf-8"))
        nb_text = "\n".join("".join(c.get("source", [])) for c in nb["cells"] if c["cell_type"] == "code")
        cli_text = Path("run_trousers_live.py").read_text(encoding="utf-8")
        for text, who in ((nb_text, "notebook"), (cli_text, "trousers CLI")):
            self.assertIn("build_run_metadata(", text, f"{who} does not build run_metadata")
            self.assertNotIn('"RUN_ID":RUN_ID,"RUN_AS_OF_TS"', text,
                             f"{who} still builds run_metadata from an inline literal")
        frame = build_run_metadata(run_id="R", run_as_of_ts="2026-10-07T12:00:00+05:30",
                                   run_status="PASS", input_mode="SNAPSHOT", spec=TROUSERS,
                                   config=RunConfig(), snapshot_hash="abc", legacy_label="Trousers_",
                                   entry_point="cli")
        self.assertEqual(len(frame), 1)
        for column in ("RUN_ID", "RUN_AS_OF_TS", "RUN_DATE", "RULE_VERSION", "RUN_STATUS",
                       "INPUT_MODE", "ENTRY_POINT", "CATEGORY", "SPEC_KEY", "IDEAL_TABLE",
                       "FAMILY_POLICY", "LEGACY_LABEL", "SNAPSHOT_HASH", "CONFIG_JSON",
                       "MANUAL_FRESHNESS_VERIFIED", "AUTH_METHOD", "ENGINE_GIT_SHA",
                       "TRIGGER_SOURCE", "CLIENT_RUN_TOKEN", "DURATION_SECONDS"):
            self.assertIn(column, frame.columns)
        # RUN_DATE is ISO wherever it appears in data, whatever the filenames do.
        self.assertEqual(frame.iloc[0]["RUN_DATE"], "2026-10-07")
        # The whole run config round-trips, so a run is reproducible from its metadata.
        self.assertEqual(json.loads(frame.iloc[0]["CONFIG_JSON"])["priority_method"], "FIT_NEED")

    def test_filenames_keep_their_format_and_data_dates_are_iso(self):
        """`%d-%m-%y` is the frozen operational filename contract and must not move.
        The same string was also landing in the dashboard payload's run_date, where it is
        a field something sorts -- which is why one pipeline emitted "25-09-26" and the
        other "2026-09-24" for the same concept."""
        self.assertEqual(legacy_file_date(pd.Timestamp("2026-10-07")), "07-10-26")
        self.assertEqual(canonical_run_date(pd.Timestamp("2026-10-07")), "2026-10-07")
        result = self._bundle_result()
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_legacy_outputs(result, tmp, pd.Timestamp("2026-10-07"))
            self.assertEqual(paths["wms_order"].name, "wms_format - Denims_ - 07-10-26.csv")
            self.assertEqual(paths["mapping_csv"].name, "Store wise mapping - Denims_ - 07-10-26.csv")
            # The file opens with `window.ALLOCATION_DATA = window.ALLOCATION_DATA || {};`,
            # so the payload starts after the keyed assignment, not at the first brace.
            text = paths["dashboard"].read_text(encoding="utf-8")
            payload = json.loads(text.split("] = ", 1)[1].rstrip().rstrip(";"))
        self.assertEqual(payload["run_date"], "2026-10-07")

    def test_a_preformatted_date_is_refused_rather_than_guessed(self):
        """"03-09-26" could be 3 September or 9 March. Both entry points used to pass a
        string and they disagreed on which format it was, so accepting one silently is the
        defect, not the convenience."""
        result = self._bundle_result()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(TypeError):
                write_legacy_outputs(result, tmp, "03-09-26")

    def test_an_output_directory_is_not_silently_overwritten(self):
        result = self._bundle_result()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "run"
            prepare_output_directory(target)                      # fresh: fine
            (target / "allocation_options.csv").write_text("x", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                prepare_output_directory(target)                  # dirty: refused
            self.assertEqual(prepare_output_directory(target, allow_overwrite=True), target)

    def test_snowflake_example_supports_external_browser_without_password(self):
        settings = load_snowflake_settings("snowflake_config.example.json")
        self.assertEqual(settings["authenticator"], "externalbrowser")
        self.assertNotIn("password", settings)

    def test_depth_fallback_requires_original_depth_exhaustion(self):
        raw = synthetic_sources()
        raw["offline_ideal"]["DEPTH"] = 15
        raw["offline_master"]["BASE_STOCK"] = 15
        raw["warehouse_stock"] = raw["warehouse_stock"][raw["warehouse_stock"]["SKU_GROUP"].eq("SKU-BLUE-01")].copy()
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

    def test_fit_need_is_the_default_and_is_accepted(self):
        self.assertEqual(RunConfig().normalized().priority_method, "FIT_NEED")
        self.assertEqual(RunConfig(priority_method="fit need").normalized().priority_method, "FIT_NEED")
        checks = validate_config(RunConfig(priority_method="FIT_NEED"))
        self.assertEqual(checks.set_index("CHECK").loc["priority_method", "STATUS"], "PASS")

    def test_fit_need_ranks_stores_within_each_fit_independently(self):
        """The point of FIT_NEED: a store short of ONE fit leads that fit's queue even
        when its total need puts it mid-table. Measured on the 2026-09-30 trousers run,
        the four stores with the highest CARROT need in the country each received zero
        because their rank was set by STRAIGHT. Store 1 here is the small-total/high-B
        store that the old ranking buried."""
        need = pd.DataFrame([
            # store 1: tiny total need (3) but owns all of fit B
            {"BRANCH_CODE": "1", "NORMALIZED_FIT": "B", "NEED": 3, "DEPTH": 4, "BASE_STOCK": 100},
            # store 2: large total need (12) but only one B
            {"BRANCH_CODE": "2", "NORMALIZED_FIT": "A", "NEED": 11, "DEPTH": 4, "BASE_STOCK": 100},
            {"BRANCH_CODE": "2", "NORMALIZED_FIT": "B", "NEED": 1, "DEPTH": 4, "BASE_STOCK": 100},
        ])
        sources = {
            "mtd_target": pd.DataFrame([{"BRANCH": "1", "TARGET": "100", "DATE": "2026-10-01"},
                                        {"BRANCH": "2", "TARGET": "100", "DATE": "2026-10-01"}]),
            "offline_ideal": pd.DataFrame([{"BRANCH_CODE": "1", "CAT_MIX": 0.5},
                                           {"BRANCH_CODE": "2", "CAT_MIX": 0.5}]),
            "offline_master": pd.DataFrame([{"BRANCH_CODE": "1", "BASE_STOCK": 100},
                                            {"BRANCH_CODE": "2", "BASE_STOCK": 100}]),
        }
        scope = pd.DataFrame([{"BRANCH_CODE": "1", "IN_SCOPE": True}, {"BRANCH_CODE": "2", "IN_SCOPE": True}])

        priority, work = build_priority(sources, scope, need, priority_method="FIT_NEED")
        # TARGET_RANK is untouched: still one per store, still ranked on TOTAL_NEED.
        rank = priority.set_index("BRANCH_CODE")["TARGET_RANK"]
        self.assertEqual(rank["2"], 1, "store 2 has the larger total need")
        self.assertEqual(rank["1"], 2)
        # Fit groups run in descending estate-wide need: A totals 11, B totals 4.
        order = work.drop_duplicates("NORMALIZED_FIT").set_index("NORMALIZED_FIT")["FIT_ORDER"]
        self.assertEqual(order["A"], 1)
        self.assertEqual(order["B"], 2)
        # Within fit B, store 1 (need 3) now leads store 2 (need 1) -- the inversion.
        b = work[work["NORMALIZED_FIT"].eq("B")].set_index("BRANCH_CODE")["FIT_TARGET_RANK"]
        self.assertEqual(b["1"], 1)
        self.assertEqual(b["2"], 2)
        # ...and under the old method store 2 would have been reached first.
        _, old_work = build_priority(sources, scope, need, priority_method="TOTAL_NEED")
        old_b = old_work[old_work["NORMALIZED_FIT"].eq("B")].sort_values("TARGET_RANK")
        self.assertEqual(old_b.iloc[0]["BRANCH_CODE"], "2")

    def test_fit_need_tiebreak_chain_is_total_then_target_then_stock_then_branch(self):
        """Equal fit need falls through TOTAL_NEED, then MTD target, then BASE_STOCK,
        then branch code. The last two are determinism, not merchandising: without a
        total order the same snapshot would not reproduce the same allocation."""
        need = pd.DataFrame([
            {"BRANCH_CODE": b, "NORMALIZED_FIT": "A", "NEED": 2, "DEPTH": 4, "BASE_STOCK": s}
            for b, s in (("1", 50), ("2", 50), ("3", 70), ("4", 50))
        ] + [{"BRANCH_CODE": "4", "NORMALIZED_FIT": "Z", "NEED": 9, "DEPTH": 4, "BASE_STOCK": 50}])
        sources = {
            # branch 3 and 4 share a target; 1 and 2 are split by it
            "mtd_target": pd.DataFrame([{"BRANCH": b, "TARGET": t, "DATE": "2026-10-01"} for b, t in
                                        (("1", "100"), ("2", "200"), ("3", "100"), ("4", "100"))]),
            "offline_ideal": pd.DataFrame([{"BRANCH_CODE": b, "CAT_MIX": 1.0} for b in "1234"]),
            "offline_master": pd.DataFrame([{"BRANCH_CODE": b, "BASE_STOCK": s}
                                            for b, s in (("1", 50), ("2", 50), ("3", 70), ("4", 50))]),
        }
        scope = pd.DataFrame([{"BRANCH_CODE": b, "IN_SCOPE": True} for b in "1234"])
        _, work = build_priority(sources, scope, need, priority_method="FIT_NEED")
        a = work[work["NORMALIZED_FIT"].eq("A")].sort_values("FIT_TARGET_RANK")["BRANCH_CODE"].tolist()
        # 4 first: same fit need (2) but TOTAL_NEED 11 beats everyone else's 2.
        # then 2: equal fit need and total need to 1 and 3, but double the MTD target.
        # then 3: equal target to 1, higher BASE_STOCK (70 vs 50).
        # then 1: loses every tiebreak, so branch code never has to decide.
        self.assertEqual(a, ["4", "2", "3", "1"])

    def test_total_need_still_available_and_unchanged(self):
        """FIT_NEED must not silently become the only option. TOTAL_NEED is what the
        frozen jeans parity baseline was captured under, so it has to stay runnable and
        has to keep emitting exactly the columns it always did."""
        frozen, _ = freeze_sources(synthetic_sources())
        old = run_v2_heuristic(frozen, RunConfig(priority_method="TOTAL_NEED"), "OLD")
        new = run_v2_heuristic(frozen, RunConfig(), "NEW")
        self.assertEqual(old.datasets["priority"]["PRIORITY_METHOD"].iloc[0], "TOTAL_NEED")
        self.assertEqual(new.datasets["priority"]["PRIORITY_METHOD"].iloc[0], "FIT_NEED")
        # The two ordering columns exist ONLY under FIT_NEED, so a TOTAL_NEED run still
        # emits the pre-change frames byte for byte.
        for col in ("FIT_ORDER", "FIT_TARGET_RANK"):
            self.assertNotIn(col, old.datasets["work_queue"].columns)
            self.assertIn(col, new.datasets["work_queue"].columns)
        # Need is an input to ranking, never an output of it: reordering must not
        # change how short any store-fit is.
        key = ["BRANCH_CODE", "NORMALIZED_FIT"]
        a = old.datasets["need_components"].set_index(key)["NEED"].sort_index()
        b = new.datasets["need_components"].set_index(key)["NEED"].sort_index()
        pd.testing.assert_series_equal(a, b)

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
        # FIT_NEED is the default since 2026-10-05 and computes TARGET_RANK exactly as
        # TOTAL_NEED does -- it only adds the per-fit order on top -- so the
        # no-fallback-flag property it is asserting here is unchanged.
        self.assertEqual(row["PRIORITY_METHOD"], "FIT_NEED")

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
        # 2026-12-14: short options are DROPPED (wms_dropped + WMS_LIVE_STOCK_SHORTFALL
        # need) instead of blocking the whole run.
        self.assertEqual(result.metrics["wms_blocked_units"], 0)
        self.assertGreater(result.metrics["wms_dropped_units"], 0)
        self.assertEqual(result.metrics["wms_feasible_units"], 0)
        self.assertEqual(len(result.datasets["allocation_options"]), 0)
        self.assertIn("WMS_LIVE_STOCK_SHORTFALL", set(result.datasets["unfulfilled_need"]["PRIMARY_REASON"]))
        gates = result.datasets["validation_results"].set_index("CHECK")["STATUS"]
        self.assertEqual(gates["WMS_100_PERCENT_FEASIBLE"], "PASS")
        self.assertEqual(gates["WMS_PLANNED_RECONCILIATION"], "PASS")

    def test_cross_zone_is_off_by_default_and_opt_in(self):
        frozen, _ = freeze_sources(synthetic_sources())
        off = run_v2_heuristic(frozen, RunConfig(), "XZ_OFF")
        on = run_v2_heuristic(frozen, RunConfig(allow_cross_zone=True), "XZ_ON")
        self.assertFalse(RunConfig().allow_cross_zone)
        self.assertTrue(RunConfig(allow_cross_zone=True).normalized().allow_cross_zone)
        def cross(res):
            a, sd = res.datasets["allocation_units"], res.datasets["store_dim"].set_index("BRANCH_CODE")["ZONE"]
            return int((a["WAREHOUSE_LOCATION"] != a["BRANCH_CODE"].map(sd)).sum()) if len(a) else 0
        self.assertEqual(cross(off), 0)
        self.assertGreaterEqual(len(on.datasets["allocation_options"]), len(off.datasets["allocation_options"]))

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
        config = RunConfig(exclude={"sku_group": ["SKU-BLUE-01"], "branch_code": ["2"]}, allow_cross_zone=True)
        result = run_v2_heuristic(frozen, config, "EXCLUDE")
        result = enrich_result(result, frozen, config, "EXCLUDE", "2026-09-10T12:00:00+05:30")
        alloc = result.datasets["allocation_options"]
        self.assertTrue(len(alloc))
        self.assertNotIn("SKU-BLUE-01", set(alloc["SKU_GROUP"]))
        self.assertNotIn("2", set(alloc["BRANCH_CODE"]))
        self.assertEqual(self._gate(result, "NO_EXCLUDED_ENTITY_ALLOCATION"), ["PASS"])
        audit = result.datasets["filter_audit"]
        self.assertIn("SKU_USER_EXCLUSION", set(audit.loc[audit["VALUE"].eq("SKU-BLUE-01"), "FILTER_REASON"]))
        # CP2: the excluded branch must not generate need at all.
        need = result.datasets["need_components"]
        self.assertTrue(need.loc[need["BRANCH_CODE"].eq("2"), "NEED"].eq(0).all())

    def test_colour_guardrail_never_blocks_a_sole_feasible_candidate(self):
        """The guardrail is a sort key, not a veto: one off-target candidate still fills."""
        raw = synthetic_sources()
        # Grey only, far from the Blue 0.65 target, and the single feasible SKU.
        raw["warehouse_stock"] = raw["warehouse_stock"].query("SKU_GROUP == 'SKU-GREY-01'").copy()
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


class LegacyDepthRemarkTests(unittest.TestCase):
    """EFFECTIVE_DEPTH is post-trim, so the remark must show the ladder step and the trim apart."""

    def row(self, **kw):
        base = {"DEPTH_FALLBACK_USED": True, "ORIGINAL_DEPTH": 18, "EFFECTIVE_DEPTH": 15,
                "FACILITY_MINIMUM_DEPTH_DELTA": 0}
        base.update(kw)
        return pd.Series(base)

    def test_trimmed_fallback_shows_ladder_step_then_trim(self):
        from bottomwear_v2_io import _depth_remark
        self.assertEqual(_depth_remark(self.row(EFFECTIVE_DEPTH=11, FACILITY_MINIMUM_DEPTH_DELTA=-4), "x"),
                         "V2 direct depth fallback 18->15, then facility-minimum trim -4 = 11")
        self.assertEqual(_depth_remark(self.row(EFFECTIVE_DEPTH=14, FACILITY_MINIMUM_DEPTH_DELTA=-1), "x"),
                         "V2 direct depth fallback 18->15, then facility-minimum trim -1 = 14")
        self.assertEqual(_depth_remark(self.row(ORIGINAL_DEPTH=15, EFFECTIVE_DEPTH=9, FACILITY_MINIMUM_DEPTH_DELTA=-3), "x"),
                         "V2 direct depth fallback 15->12, then facility-minimum trim -3 = 9")

    def test_untrimmed_fallback_keeps_the_original_text(self):
        from bottomwear_v2_io import _depth_remark
        self.assertEqual(_depth_remark(self.row(), "x"), "V2 direct depth fallback 18->15")
        row = self.row(); row["FACILITY_MINIMUM_DEPTH_DELTA"] = float("nan")
        self.assertEqual(_depth_remark(row, "x"), "V2 direct depth fallback 18->15")
        row = self.row(); del row["FACILITY_MINIMUM_DEPTH_DELTA"]
        self.assertEqual(_depth_remark(row, "x"), "V2 direct depth fallback 18->15")

    def test_untrimmed_non_fallback_row_gets_the_default(self):
        from bottomwear_v2_io import _depth_remark
        self.assertEqual(_depth_remark(self.row(DEPTH_FALLBACK_USED=False), "default"), "default")
        row = self.row(DEPTH_FALLBACK_USED=False); row["FACILITY_MINIMUM_DEPTH_DELTA"] = float("nan")
        self.assertEqual(_depth_remark(row, "default"), "default")
        row = self.row(DEPTH_FALLBACK_USED=False); del row["FACILITY_MINIMUM_DEPTH_DELTA"]
        self.assertEqual(_depth_remark(row, "default"), "default")

    def test_trimmed_non_fallback_row_shows_the_trim(self):
        from bottomwear_v2_io import _depth_remark
        self.assertEqual(_depth_remark(self.row(DEPTH_FALLBACK_USED=False, FACILITY_MINIMUM_DEPTH_DELTA=-3), "default"),
                         "default, then facility-minimum trim -3 (18->15)")
        self.assertEqual(_depth_remark(self.row(DEPTH_FALLBACK_USED=False, EFFECTIVE_DEPTH=17, FACILITY_MINIMUM_DEPTH_DELTA=-1),
                                       "default"), "default, then facility-minimum trim -1 (18->17)")

    def test_a_top_up_is_called_a_top_up_not_a_trim(self):
        from bottomwear_v2_io import _depth_remark
        self.assertEqual(_depth_remark(self.row(DEPTH_FALLBACK_USED=False, EFFECTIVE_DEPTH=17, FACILITY_MINIMUM_DEPTH_DELTA=2),
                                       "default"), "default, then facility-minimum top-up +2 (15->17)")
        self.assertEqual(_depth_remark(self.row(EFFECTIVE_DEPTH=17, FACILITY_MINIMUM_DEPTH_DELTA=2), "x"),
                         "V2 direct depth fallback 18->15, then facility-minimum top-up +2 = 17")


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
            paths = write_legacy_outputs(result, tmp, pd.Timestamp("2026-09-03"))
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
            jeans_names = {p.name for p in write_legacy_outputs(result, tmp, pd.Timestamp("2026-09-03")).values()}
            other_names = {p.name for p in write_legacy_outputs(result, tmp, pd.Timestamp("2026-09-03"), spec=other).values()}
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

    def test_both_categories_run_the_family_rule(self):
        """Trousers PREFER since 2026-09-30 (S3.6); jeans since 2026-10-07, once it was
        re-extracted onto a COLOR-bearing snapshot -- the rule dedupes by
        (family, fit, colour), so on the old snapshot where 55.8% of jeans fell back to
        "Others" it would have been measuring noise."""
        for spec in (TROUSERS, JEANS):
            self.assertEqual(spec.family_policy, "PREFER", spec.category)
            self.assertTrue(spec.family_audit_enabled, spec.category)
            self.assertTrue(spec.family_rule_enabled, spec.category)

    def test_chinos_are_held_out_of_allocation_for_trousers_only(self):
        """Trousers by category, never allocated (Kanishk 2026-09-30). A per-category
        commercial hold, not a size-universe rule like PLUS_PREFIXES."""
        self.assertEqual(TROUSERS.excluded_sku_prefixes, ("4LCH", "4CH"))
        self.assertEqual(JEANS.excluded_sku_prefixes, ())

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


# --------------------------------------------------------------------------- S3.1


class StyleFamilyKeyTests(unittest.TestCase):
    def test_sequence_is_stripped_from_the_final_hyphen_only(self):
        self.assertEqual(derive_style_family("4MSR5411-03"), ("4MSR5411", "03", True))
        self.assertEqual(derive_style_family("4MBGSR1005-10"), ("4MBGSR1005", "10", True))
        # A style code that itself contains a hyphen must keep it: only the trailing
        # numeric sequence is the colourway.
        self.assertEqual(derive_style_family("MP-4MSR5411-07"), ("MP-4MSR5411", "07", True))

    def test_an_unparsed_sku_group_is_returned_whole_and_flagged(self):
        """Never guess. A wrong family key merges two styles into one, and the rule
        would then treat unrelated products as colourways of each other."""
        self.assertEqual(derive_style_family("4MSR5411"), ("4MSR5411", "", False))
        self.assertEqual(derive_style_family("4MSR5411-BLUE"), ("4MSR5411-BLUE", "", False))

    def test_the_key_is_family_and_fit_not_family_alone(self):
        """D10. 4MSR5188 / 4MSR5246 / 4MSR5290 genuinely carry two fits, so a SLIM
        colourway must not complete a STRAIGHT need slot."""
        for sku in ("4MSR5188-01", "4MSR5246-02", "4MSR5290-03"):
            self.assertIn(derive_style_family(sku)[0], TROUSERS.multi_fit_families)

    def test_a_bad_policy_value_is_rejected_at_construction(self):
        with self.assertRaises(ValueError):
            replace(TROUSERS, family_policy="PREFERR")


class FamilyColourDedupeTests(unittest.TestCase):
    @staticmethod
    def _candidates(rows):
        return pd.DataFrame(rows, columns=["SKU_GROUP", "NORMALIZED_FIT", "NORMALIZED_COLOUR",
                                           "TOTAL_UNITS", "LIVE_DATE", "WAREHOUSE_LOCATION"])

    def test_duplicate_colourways_collapse_to_one_slot(self):
        """4MSR5411 is 9 SKU groups but 5 colours (findings 3.2). Counting Navy three
        times would let one family claim three need slots with one colour."""
        out = build_family_colour_dedupe(self._candidates([
            ("4MSR5411-01", "STRAIGHT", "Blue", 90, "2026-01-01", "NORTH"),
            ("4MSR5411-02", "STRAIGHT", "Blue", 50, "2026-02-01", "NORTH"),
            ("4MSR5411-03", "STRAIGHT", "Black", 40, "2026-01-01", "NORTH"),
        ]), "T", TROUSERS)
        self.assertEqual(len(out), 2)
        blue = out[out["NORMALIZED_COLOUR"].eq("Blue")].iloc[0]
        self.assertEqual(blue["CHOSEN_SKU_GROUP"], "4MSR5411-01")
        self.assertEqual(blue["DROPPED_SKU_GROUPS"], "4MSR5411-02")
        self.assertEqual(blue["TIE_BREAK"], "RESIDUAL_UNITS")

    def test_tie_break_falls_through_residual_then_live_date_then_sku(self):
        out = build_family_colour_dedupe(self._candidates([
            ("4MSR5411-01", "STRAIGHT", "Blue", 60, "2026-01-01", "NORTH"),
            ("4MSR5411-02", "STRAIGHT", "Blue", 60, "2026-05-01", "NORTH"),
        ]), "T", TROUSERS)
        self.assertEqual(out.iloc[0]["CHOSEN_SKU_GROUP"], "4MSR5411-02", "newest LIVE_DATE wins")
        self.assertEqual(out.iloc[0]["TIE_BREAK"], "LIVE_DATE")

        out = build_family_colour_dedupe(self._candidates([
            ("4MSR5411-02", "STRAIGHT", "Blue", 60, "2026-01-01", "NORTH"),
            ("4MSR5411-01", "STRAIGHT", "Blue", 60, "2026-01-01", "NORTH"),
        ]), "T", TROUSERS)
        self.assertEqual(out.iloc[0]["CHOSEN_SKU_GROUP"], "4MSR5411-01", "SKU_GROUP makes it total")
        self.assertEqual(out.iloc[0]["TIE_BREAK"], "SKU_GROUP")

    def test_the_dedupe_breaks_ties_the_way_the_allocation_loop_does(self):
        """If the two orders diverge, the rule prefers one SKU and the loop picks
        another, and the family never actually completes."""
        self.assertLess(_live_date_sort_key("2026-05-01"), _live_date_sort_key("2026-01-01"))
        self.assertLess(_live_date_sort_key("2026-01-01"), _live_date_sort_key(""))

    def test_the_same_fit_is_required_for_two_skus_to_be_siblings(self):
        out = build_family_colour_dedupe(self._candidates([
            ("4MSR5188-01", "SLIM", "Blue", 90, "2026-01-01", "NORTH"),
            ("4MSR5188-02", "STRAIGHT", "Blue", 50, "2026-01-01", "NORTH"),
        ]), "T", TROUSERS)
        self.assertEqual(len(out), 2, "one family, two fits, two independent need pools")
        self.assertEqual(set(out["TIE_BREAK"]), {"SINGLE_CANDIDATE"})

    def test_a_colour_outside_the_rule_table_buckets_as_Others_like_the_loop_does(self):
        out = build_family_colour_dedupe(self._candidates([
            ("4MSR5411-01", "STRAIGHT", "Maroon", 90, "2026-01-01", "NORTH"),
            ("4MSR5411-02", "STRAIGHT", "Lavender", 50, "2026-01-01", "NORTH"),
        ]), "T", TROUSERS)
        self.assertEqual(list(out["NORMALIZED_COLOUR"]), ["Others"])
        self.assertEqual(out.iloc[0]["DROPPED_SKU_COUNT"], 1)

    def test_residual_is_summed_across_warehouses(self):
        out = build_family_colour_dedupe(self._candidates([
            ("4MSR5411-01", "STRAIGHT", "Blue", 30, "2026-01-01", "NORTH"),
            ("4MSR5411-01", "STRAIGHT", "Blue", 30, "2026-01-01", "SOUTH"),
            ("4MSR5411-02", "STRAIGHT", "Blue", 50, "2026-01-01", "NORTH"),
        ]), "T", TROUSERS)
        self.assertEqual(out.iloc[0]["CHOSEN_SKU_GROUP"], "4MSR5411-01")
        self.assertEqual(out.iloc[0]["CHOSEN_RESIDUAL_UNITS"], 60)


class FamilyAuditDatasetTests(unittest.TestCase):
    def _result(self, spec=TROUSERS):
        frozen, _ = freeze_sources(synthetic_sources(spec))
        cfg = RunConfig(category=spec.category).normalized()
        return enrich_result(run_v2_heuristic(deepcopy(frozen), cfg, "T-FAM", spec=spec),
                             deepcopy(frozen), cfg, "T-FAM", "2026-09-03T00:00:00+05:30", spec=spec)

    def test_jeans_now_emits_the_family_artefacts_too(self):
        """Jeans moved OFF -> PREFER on 2026-10-07, once it was re-extracted onto a
        COLOR-bearing snapshot. The ladder still exists and OFF still emits nothing --
        see test_off_emits_nothing_at_all -- but jeans is no longer the category that
        exercises it."""
        ds = self._result(JEANS).datasets
        for name in ("family_dim", "family_colour_dedupe", "family_fit_audit"):
            self.assertIn(name, ds)
        self.assertIn("STYLE_FAMILY", ds["sku_dim"].columns)
        checks = set(ds["validation_results"]["CHECK"])
        self.assertTrue({c for c in checks if c.startswith("FAMILY_")})

    def test_off_emits_nothing_at_all(self):
        """The property jeans used to prove. OFF is what keeps a frozen baseline
        reproducible, so it has to stay provable by SOME category."""
        ds = self._result(replace(JEANS, family_policy="OFF", multi_fit_families={})).datasets
        for name in ("family_dim", "family_colour_dedupe", "family_fit_audit"):
            self.assertNotIn(name, ds)
        self.assertNotIn("STYLE_FAMILY", ds["sku_dim"].columns)
        checks = set(ds["validation_results"]["CHECK"])
        self.assertFalse({c for c in checks if c.startswith("FAMILY_")})

    def test_trousers_emits_all_three_family_datasets_and_all_four_gates(self):
        ds = self._result().datasets
        for name in ("family_dim", "family_colour_dedupe", "family_fit_audit"):
            self.assertIn(name, ds)
        self.assertIn("STYLE_FAMILY", ds["sku_dim"].columns)
        checks = set(ds["validation_results"]["CHECK"])
        self.assertEqual(
            {c for c in checks if c.startswith("FAMILY_")},
            {"FAMILY_KEY_DERIVATION_COVERAGE", "FAMILY_FIT_CONSISTENCY",
             "FAMILY_COLOUR_DEDUPE_APPLIED", "FAMILY_NO_OVER_ALLOCATION"})
        failures = ds["validation_results"]
        self.assertNotIn("FAIL", set(failures["STATUS"]))

    def test_family_dim_grain_is_one_row_per_family_and_fit(self):
        fam = self._result().datasets["family_dim"]
        self.assertGreater(len(fam), 0)
        self.assertEqual(int(fam.duplicated(["STYLE_FAMILY", "NORMALIZED_FIT"], keep=False).sum()), 0)
        self.assertTrue((fam["DEDUPED_SKUS"] == fam["POOL_COLOURS"]).all())

    def test_an_unparsed_sku_group_fails_the_coverage_gate(self):
        """The gate is what makes 'all 1,796 parse' a per-run fact rather than a
        measurement someone took once."""
        raw = synthetic_sources(TROUSERS)
        for name in ("offline_master", "metafields", "warehouse_stock"):
            raw[name] = raw[name].replace({"SKU_GROUP": {"SKU-BLUE-01": "SKU-BLUE"}})
        frozen, _ = freeze_sources(raw)
        cfg = RunConfig(category="TROUSERS").normalized()
        result = enrich_result(run_v2_heuristic(deepcopy(frozen), cfg, "T-BAD"),
                               deepcopy(frozen), cfg, "T-BAD", "2026-09-03T00:00:00+05:30")
        checks = result.datasets["validation_results"]
        row = checks[checks["CHECK"].eq("FAMILY_KEY_DERIVATION_COVERAGE")].iloc[0]
        self.assertEqual(row["STATUS"], "FAIL")

    def test_an_undocumented_multi_fit_family_fails_the_consistency_gate(self):
        """A new multi-fit family is either a source tagging error or a real product
        decision. Either way it must stop the run, not be absorbed silently."""
        raw = synthetic_sources(TROUSERS)
        mf = raw["metafields"]
        extra = mf[mf["SKU_GROUP"].eq("SKU-BLUE-01")].copy()
        extra["SKU_GROUP"] = "SKU-BLUE-02"
        extra["FIT"] = "Slim Fit"
        raw["metafields"] = pd.concat([mf, extra], ignore_index=True)
        wh = raw["warehouse_stock"]
        extra_wh = wh[wh["SKU_GROUP"].eq("SKU-BLUE-01")].copy()
        extra_wh["SKU_GROUP"] = "SKU-BLUE-02"
        raw["warehouse_stock"] = pd.concat([wh, extra_wh], ignore_index=True)
        frozen, _ = freeze_sources(raw)
        cfg = RunConfig(category="TROUSERS").normalized()
        result = run_v2_heuristic(deepcopy(frozen), cfg, "T-MF")
        audit = result.datasets["family_fit_audit"]
        self.assertIn("SKU-BLUE", set(audit["STYLE_FAMILY"]))
        self.assertFalse(audit.loc[audit["STYLE_FAMILY"].eq("SKU-BLUE"), "DOCUMENTED"].iloc[0])

        # And the same family, once classified on the spec, passes. Full round trip,
        # including the RESOLUTION value, lives in MultiFitResolutionTests.
        spec = replace(TROUSERS, multi_fit_families={**TROUSERS.multi_fit_families,
                                                     "SKU-BLUE": GENUINELY_MULTI_FIT})
        documented = run_v2_heuristic(deepcopy(frozen), cfg, "T-MF2", spec=spec)
        audit2 = documented.datasets["family_fit_audit"]
        self.assertTrue(audit2.loc[audit2["STYLE_FAMILY"].eq("SKU-BLUE"), "DOCUMENTED"].iloc[0])

    def test_audit_policy_does_not_change_the_allocation(self):
        """S3.1 is keys and audits only. If AUDIT moves a single allocated option, the
        S3.6 OFF-vs-PREFER comparison would be measuring the wrong thing."""
        off = self._result(replace(TROUSERS, family_policy="OFF"))
        audit = self._result(TROUSERS)
        for metric in ("need_options", "allocated_options", "allocated_units", "unfilled_options"):
            self.assertEqual(off.metrics[metric], audit.metrics[metric], metric)
        pd.testing.assert_frame_equal(off.datasets["allocation_options"],
                                      audit.datasets["allocation_options"])


# --------------------------------------------------------------------------- S3.2


class EffectiveFamilySizeTests(unittest.TestCase):
    """EFFECTIVE_FAMILY is the operative number, not catalogue size: at depth 24 mean
    catalogue 2.99 collapses to mean effective 1.23 and 49% of families have zero
    feasible siblings (findings 3.4)."""

    @staticmethod
    def _evaluation(sku, colour, rank=1):
        # Mirrors the loop's tuple: (status_rank, status, colour_score, residual,
        # live_date, sku, colour, curve, selected_wh, avail).
        return (rank, "FRESH", (0, 0), 10, "2026-01-01", sku, colour, None, [], {})

    def _index(self, family_rows, dedupe_rows=()):
        family_dim = pd.DataFrame(family_rows, columns=["STYLE_FAMILY", "NORMALIZED_FIT",
                                                        "CATALOGUE_COLOURS", "POOL_COLOURS"])
        dedupe = pd.DataFrame(dedupe_rows, columns=["STYLE_FAMILY", "NORMALIZED_FIT",
                                                    "NORMALIZED_COLOUR", "CHOSEN_SKU_GROUP"])
        skus = sorted({r[0] + "-0%d" % (i + 1) for r in family_rows for i in range(4)})
        sku_dim = pd.DataFrame({"SKU_GROUP": skus,
                                "STYLE_FAMILY": [derive_style_family(s)[0] for s in skus]})
        return FamilyIndex(family_dim, dedupe, sku_dim)

    def test_effective_size_counts_colours_not_siblings(self):
        """D6 allocates one need slot per colour, so a second feasible sibling in a
        colour already represented adds nothing."""
        index = self._index([("4MSR5411", "STRAIGHT", 5, 3)])
        view = effective_family_view([
            self._evaluation("4MSR5411-01", "Blue"),
            self._evaluation("4MSR5411-02", "Blue"),
            self._evaluation("4MSR5411-03", "Black"),
        ], index, "STRAIGHT")
        self.assertEqual(len(view["4MSR5411"]), 2, "Blue twice is one colour, one slot")
        self.assertEqual(set(view["4MSR5411"]), {"Blue", "Black"})

    def test_the_representative_for_a_colour_is_the_loop_s_own_first_choice(self):
        """The view is built from an already-sorted evaluations list, so the SKU it
        names for a colour is the one the loop would have taken."""
        index = self._index([("4MSR5411", "STRAIGHT", 5, 3)])
        view = effective_family_view([
            self._evaluation("4MSR5411-02", "Blue"),
            self._evaluation("4MSR5411-01", "Blue"),
        ], index, "STRAIGHT")
        self.assertEqual(view["4MSR5411"]["Blue"][5], "4MSR5411-02")

    def test_a_colour_counts_when_any_sibling_is_feasible_not_only_the_dedupe_winner(self):
        """findings 3.4 counts a colour once >=1 sibling is feasible. Insisting on the
        dedupe winner would discard shippable stock whenever the highest-residual
        sibling happens to fail its size curve."""
        index = self._index([("4MSR5411", "STRAIGHT", 5, 3)],
                            [("4MSR5411", "STRAIGHT", "Blue", "4MSR5411-09")])
        view = effective_family_view([self._evaluation("4MSR5411-01", "Blue")], index, "STRAIGHT")
        self.assertEqual(len(view["4MSR5411"]), 1)

    def test_retention_is_effective_over_catalogue(self):
        """findings 3.7: among effective=1 families mean retention is 0.50 and 37% have
        catalogue >= 4 -- the remnant signal S3.4's tiebreak needs."""
        index = self._index([("4MSR5411", "STRAIGHT", 4, 2)])
        self.assertAlmostEqual(index.retention("4MSR5411", "STRAIGHT", 1), 0.25)
        self.assertAlmostEqual(index.retention("4MSR5411", "STRAIGHT", 4), 1.0)
        self.assertTrue(pd.isna(index.retention("NOT_A_FAMILY", "STRAIGHT", 1)))

    def test_an_unknown_sku_is_skipped_rather_than_keyed_under_a_blank_family(self):
        index = self._index([("4MSR5411", "STRAIGHT", 5, 3)])
        view = effective_family_view([self._evaluation("NOT_IN_SKU_DIM-01", "Blue")], index, "STRAIGHT")
        self.assertEqual(view, {})


class FamilyEffectiveAuditTests(unittest.TestCase):
    def _result(self, spec=TROUSERS):
        frozen, _ = freeze_sources(synthetic_sources(spec))
        cfg = RunConfig(category=spec.category).normalized()
        return enrich_result(run_v2_heuristic(deepcopy(frozen), cfg, "T-EFF", spec=spec),
                             deepcopy(frozen), cfg, "T-EFF", "2026-09-03T00:00:00+05:30", spec=spec)

    def test_the_audit_and_summary_are_emitted_for_trousers_only(self):
        ds = self._result().datasets
        self.assertIn("family_effective_audit", ds)
        self.assertIn("family_effective_summary", ds)
        self.assertGreater(len(ds["family_effective_audit"]), 0)
        # Jeans is PREFER since 2026-10-07, so it emits these too; OFF is what does not.
        self.assertIn("family_effective_audit", self._result(JEANS).datasets)
        self.assertNotIn("family_effective_audit",
                         self._result(replace(JEANS, family_policy="OFF",
                                              multi_fit_families={})).datasets)

    def test_a_slot_with_nothing_feasible_is_still_recorded(self):
        """FAMILY_NONE_FEASIBLE is the case S3.6 must report on, and it is invisible if
        only slots that allocated something are logged."""
        audit = self._result().datasets["family_effective_audit"]
        self.assertGreater(int(audit["FAMILIES_WITH_A_FEASIBLE_SIBLING"].eq(0).sum()), 0)
        self.assertTrue(audit.loc[audit["FAMILIES_WITH_A_FEASIBLE_SIBLING"].eq(0), "SELECTED_FAMILY"].eq("").all())

    def test_the_selected_family_is_stamped_on_the_slot_that_allocated(self):
        audit = self._result().datasets["family_effective_audit"]
        selected = audit[audit["SELECTED_FAMILY"].ne("")]
        self.assertGreater(len(selected), 0)
        self.assertTrue((selected["SELECTED_FAMILY_EFFECTIVE"] >= 1).all())
        self.assertTrue(selected["SELECTED_SKU_GROUP"].str.len().gt(0).all())

    def test_the_summary_is_a_distribution_that_sums_to_one_per_pass(self):
        """Reported as a distribution, never a mean: a mean of 1.23 hides that half the
        families have zero feasible siblings while the live ones average 2.41."""
        summary = self._result().datasets["family_effective_summary"]
        self.assertGreater(len(summary), 0)
        for pass_name, grp in summary.groupby("PASS"):
            self.assertAlmostEqual(float(grp["SHARE_OF_PASS"].sum()), 1.0, places=9, msg=pass_name)

    def test_effective_size_never_exceeds_the_family_s_catalogue_colours(self):
        audit = self._result().datasets["family_effective_audit"]
        live = audit[audit["SELECTED_FAMILY"].ne("")]
        self.assertTrue((live["SELECTED_FAMILY_EFFECTIVE"] <= live["SELECTED_FAMILY_CATALOGUE_COLOURS"]).all())

    def test_s3_2_still_does_not_change_the_allocation(self):
        """Everything through S3.4 is measurement. If the audit moves an allocated
        option, the S3.6 OFF-vs-PREFER comparison measures the wrong thing."""
        off = self._result(replace(TROUSERS, family_policy="OFF"))
        audit = self._result(TROUSERS)
        for metric in ("need_options", "allocated_options", "allocated_units", "unfilled_options"):
            self.assertEqual(off.metrics[metric], audit.metrics[metric], metric)
        pd.testing.assert_frame_equal(off.datasets["allocation_options"],
                                      audit.datasets["allocation_options"])


class MultiFitResolutionTests(unittest.TestCase):
    def test_every_multi_fit_family_carries_a_resolution(self):
        """Naming a family says it has been seen and classified, never that it is
        acceptable. The resolution is what keeps the retag backlog reportable."""
        self.assertEqual(len(TROUSERS.multi_fit_families), 14)
        counts = {}
        for resolution in TROUSERS.multi_fit_families.values():
            counts[resolution] = counts.get(resolution, 0) + 1
        self.assertEqual(counts[GENUINELY_MULTI_FIT], 3)
        self.assertEqual(counts[PENDING_SOURCE_RETAG], 6)
        self.assertEqual(counts[UNREVIEWED_MULTI_FIT], 5)
        # Measured 2026-10-07 on BWV2-20261007-174533-00864b10: 8 of 463 allocatable
        # jeans families span two fits. Every 4JE* one is live and genuine; every 4MSD*
        # one is an end-of-life remnant recorded as a retag.
        self.assertEqual(len(JEANS.multi_fit_families), 10)
        jeans_counts = {}
        for resolution in JEANS.multi_fit_families.values():
            jeans_counts[resolution] = jeans_counts.get(resolution, 0) + 1
        self.assertEqual(jeans_counts[GENUINELY_MULTI_FIT], 3)
        self.assertEqual(jeans_counts[PENDING_SOURCE_RETAG], 5)
        # 4JE106 / 4JE136 added 2026-12-14 as unreviewed (surfaced by the 14 Dec run).
        self.assertEqual(jeans_counts[UNREVIEWED_MULTI_FIT], 2)

    def test_the_five_S3_1_findings_are_marked_unreviewed_not_agreed(self):
        """Folding them into the reviewed set would present an unreviewed guess as a
        settled decision of Kanishk's."""
        for family in ("4MSR5046", "4MSR5080", "4MSR5092", "4MSR5093", "4MTP0024"):
            self.assertEqual(TROUSERS.multi_fit_families[family], UNREVIEWED_MULTI_FIT)

    def test_an_unclassified_family_fails_the_gate_and_a_classified_one_does_not(self):
        raw = synthetic_sources(TROUSERS)
        mf = raw["metafields"]
        extra = mf[mf["SKU_GROUP"].eq("SKU-BLUE-01")].copy()
        extra["SKU_GROUP"], extra["FIT"] = "SKU-BLUE-02", "Slim Fit"
        raw["metafields"] = pd.concat([mf, extra], ignore_index=True)
        # sku_dim is OFFLINE_MASTER union warehouse_stock, so a metafields row alone never
        # reaches it -- the SKU group has to exist in one of those two.
        wh = raw["warehouse_stock"]
        extra_wh = wh[wh["SKU_GROUP"].eq("SKU-BLUE-01")].copy()
        extra_wh["SKU_GROUP"] = "SKU-BLUE-02"
        raw["warehouse_stock"] = pd.concat([wh, extra_wh], ignore_index=True)
        frozen, _ = freeze_sources(raw)
        cfg = RunConfig(category="TROUSERS").normalized()

        audit = run_v2_heuristic(deepcopy(frozen), cfg, "T-U").datasets["family_fit_audit"]
        row = audit[audit["STYLE_FAMILY"].eq("SKU-BLUE")].iloc[0]
        self.assertFalse(row["DOCUMENTED"])
        self.assertEqual(row["RESOLUTION"], "UNCLASSIFIED")

        spec = replace(TROUSERS, multi_fit_families={**TROUSERS.multi_fit_families,
                                                     "SKU-BLUE": GENUINELY_MULTI_FIT})
        audit2 = run_v2_heuristic(deepcopy(frozen), cfg, "T-C", spec=spec).datasets["family_fit_audit"]
        row2 = audit2[audit2["STYLE_FAMILY"].eq("SKU-BLUE")].iloc[0]
        self.assertTrue(row2["DOCUMENTED"])
        self.assertEqual(row2["RESOLUTION"], GENUINELY_MULTI_FIT)

    def test_out_of_scope_sku_groups_do_not_fail_the_coverage_gate(self):
        """sku_dim spans every category OFFLINE_MASTER carries. On the 2026-09-29
        trousers snapshot 183 shirt SKU groups have no -<digits> sequence and are all
        already quarantined; failing the run on SKUs the rule never touches is a false
        alarm, so the gate is scoped to the allocatable catalogue."""
        raw = synthetic_sources(TROUSERS)
        master = raw["offline_master"]
        extra = master[master["SKU_GROUP"].eq("EXIST1-01")].copy()
        extra["SKU_GROUP"] = "4MSFR0906"          # no sequence, and no metafields FIT row
        raw["offline_master"] = pd.concat([master, extra], ignore_index=True)
        frozen, _ = freeze_sources(raw)
        cfg = RunConfig(category="TROUSERS").normalized()
        result = enrich_result(run_v2_heuristic(deepcopy(frozen), cfg, "T-OOS"),
                               deepcopy(frozen), cfg, "T-OOS", "2026-09-03T00:00:00+05:30")
        sku_dim = result.datasets["sku_dim"]
        self.assertFalse(bool(sku_dim.loc[sku_dim["SKU_GROUP"].eq("4MSFR0906"), "IN_SCOPE"].iloc[0]))
        checks = result.datasets["validation_results"]
        row = checks[checks["CHECK"].eq("FAMILY_KEY_DERIVATION_COVERAGE")].iloc[0]
        self.assertEqual(row["STATUS"], "PASS")
        self.assertIn("out_of_scope_unparsed=1", row["DETAIL"])


# ----------------------------------------------------------------------- S3.3 / S3.4


class FamilySelectionTests(unittest.TestCase):
    """Branch A and Branch B are one ordering seen from two sides: take the largest
    family that fits inside the remaining need, preferring an exact fit; if nothing
    fits, break the smallest family that exceeds it."""

    FIT = "STRAIGHT"

    def _index(self, catalogue, pool=None):
        pool = pool or catalogue
        family_dim = pd.DataFrame(
            [{"STYLE_FAMILY": f, "NORMALIZED_FIT": self.FIT,
              "CATALOGUE_COLOURS": n, "POOL_COLOURS": pool.get(f, n)} for f, n in catalogue.items()])
        skus = [f + "-0%d" % (i + 1) for f, n in catalogue.items() for i in range(max(n, 1))]
        sku_dim = pd.DataFrame({"SKU_GROUP": skus,
                                "STYLE_FAMILY": [derive_style_family(s)[0] for s in skus]})
        return FamilyIndex(family_dim, pd.DataFrame(
            columns=["STYLE_FAMILY", "NORMALIZED_FIT", "NORMALIZED_COLOUR", "CHOSEN_SKU_GROUP"]), sku_dim)

    @staticmethod
    def _view(sizes):
        palette = ("Blue", "Black", "Grey", "Beige", "Olive", "Brown", "Others",
                   "C8", "C9", "C10", "C11", "C12")
        return {family: {palette[i]: (1, "FRESH", (0, 0), 10, "", family + "-0%d" % (i + 1),
                                      palette[i], None, [], {}) for i in range(size)}
                for family, size in sizes.items()}

    def _select(self, sizes, remaining_need, catalogue=None, started=(), held=(), pool=None):
        index = self._index(catalogue or sizes, pool)
        held_map = {("1", self.FIT, f): {"Blue"} for f in held}
        return select_family(self._view(sizes), remaining_need, index, self.FIT,
                             started, held_map, "1")

    def test_exact_fit_beats_a_smaller_family(self):
        family, reason = self._select({"FA": 3, "FB": 2}, remaining_need=3)
        self.assertEqual(family, frozenset({"FA"}))
        self.assertIn(reason, ("FAMILY_EXACT_FIT", "FAMILY_WHOLE_TAKEN"))

    def test_greedy_descending_takes_the_largest_family_that_fits(self):
        """'One 3, or a 2 + a 1' is partition enumeration -- exponential and, without a
        canonical tie-break, not reproducible. Greedy descent yields the identical
        3 -> 2+1 -> 1+1+1 sequence at O(n log n)."""
        family, _ = self._select({"FA": 2, "FB": 1, "FC": 5}, remaining_need=4)
        self.assertEqual(family, frozenset({"FA"}), "FC exceeds need; FA is the largest that fits")

    def test_terminal_fallback_breaks_the_smallest_family_that_exceeds_need(self):
        """Breaking the smallest orphans the fewest colours."""
        family, reason = self._select({"FA": 4, "FB": 6, "FC": 9}, remaining_need=2)
        self.assertEqual(family, frozenset({"FA"}))
        self.assertEqual(reason, "FAMILY_BROKEN_FALLBACK")

    def test_a_started_family_continues_before_any_new_one_is_opened(self):
        """Without continuation, Branch A cannot deliver 'every feasible sibling': each
        slot would open a fresh style and the store ends up with unrelated singles."""
        family, reason = self._select({"FA": 1, "FB": 5}, remaining_need=5, started=["FA"])
        self.assertEqual(family, frozenset({"FA"}))
        self.assertEqual(reason, "FAMILY_CONTINUATION")

    def test_an_exhausted_family_does_not_hold_the_slot(self):
        family, reason = self._select({"FB": 3}, remaining_need=3, started=["FA"])
        self.assertEqual(family, frozenset({"FB"}))
        self.assertNotEqual(reason, "FAMILY_CONTINUATION")

    def test_a_partly_held_family_is_preferred_over_a_bigger_fresh_one(self):
        """The completion bonus. A store holding 3 of 4 colours has effective size 1, so
        under plain greedy-descending it loses to any fresh 4-colour family and its
        colour story stays one short for good."""
        family, _ = self._select({"FA": 1, "FB": 4}, remaining_need=4, held=["FA"])
        self.assertEqual(family, frozenset({"FA"}))

    def test_the_completion_bonus_is_a_preference_not_a_gate(self):
        """D16. With nothing held, selection still proceeds normally."""
        family, _ = self._select({"FA": 1, "FB": 4}, remaining_need=4)
        self.assertEqual(family, frozenset({"FB"}))

    def test_the_remnant_guard_prefers_the_less_picked_over_family(self):
        """findings 3.7: among effective=1 families mean retention is 0.50 and 37% have
        catalogue >= 4. Without this, 'prefer the smallest family' becomes 'prefer the
        colours nobody wanted'."""
        family, _ = self._select({"FA": 2, "FB": 2}, remaining_need=2,
                                 catalogue={"FA": 8, "FB": 2})
        self.assertEqual(family, frozenset({"FB"}), "FB retains 2/2; FA is 2 of 8 left over")

    def test_a_full_tie_is_handed_to_the_guardrail_intact(self):
        """Determinism no longer needs a style-code tiebreak here: the candidate sort
        below is already total (colour score, residual, LIVE_DATE, SKU_GROUP)."""
        for _ in range(5):
            families, _ = self._select({"FB": 2, "FA": 2}, remaining_need=2)
            self.assertEqual(families, frozenset({"FA", "FB"}))

    def test_an_empty_view_reports_none_feasible(self):
        index = self._index({"FA": 2})
        family, reason = select_family({}, 3, index, self.FIT, (), {}, "1")
        self.assertEqual((family, reason), (frozenset(), "FAMILY_NONE_FEASIBLE"))

    def test_every_emitted_reason_is_in_the_catalogue(self):
        cases = [({"FA": 3, "FB": 2}, 3, (), ()), ({"FA": 2, "FB": 1, "FC": 5}, 4, (), ()),
                 ({"FA": 4, "FB": 6}, 2, (), ()), ({"FA": 1}, 1, (), ()),
                 ({"FA": 1, "FB": 5}, 5, ("FA",), ()), ({}, 3, (), ())]
        for sizes, need, started, held in cases:
            with self.subTest(sizes=sizes, need=need):
                _, reason = self._select(sizes, need, started=started, held=held)
                self.assertIn(reason, FAMILY_REASONS)


class FamilySortOrderTests(unittest.TestCase):
    """family_fit_score sits BELOW status_rank. Ranked above it, the engine prefers Store
    Repeat over Fresh because old stock packs better -- an inversion no gate would catch,
    because every individual allocation still looks legal."""

    @staticmethod
    def _evaluation(status_rank, sku, colour_score=(0, 0), residual=10):
        return (status_rank, "X", colour_score, residual, "2026-01-01", sku, "Blue", None, [], {})

    def _index(self):
        family_dim = pd.DataFrame([{"STYLE_FAMILY": f, "NORMALIZED_FIT": "STRAIGHT",
                                    "CATALOGUE_COLOURS": 3, "POOL_COLOURS": 3} for f in ("FA", "FB")])
        sku_dim = pd.DataFrame({"SKU_GROUP": ["FA-01", "FB-01"], "STYLE_FAMILY": ["FA", "FB"]})
        return FamilyIndex(family_dim, pd.DataFrame(
            columns=["STYLE_FAMILY", "NORMALIZED_FIT", "NORMALIZED_COLOUR", "CHOSEN_SKU_GROUP"]), sku_dim)

    def test_a_fresh_candidate_outranks_a_preferred_family_in_a_worse_status_tier(self):
        index = self._index()
        fresh_other = self._evaluation(STATUS_RANK["FRESH"], "FB-01")
        repeat_preferred = self._evaluation(STATUS_RANK["STORE REPEAT"], "FA-01")
        ordered = sorted([repeat_preferred, fresh_other],
                         key=lambda x: evaluation_sort_key(x, "FA", index))
        self.assertEqual(ordered[0][5], "FB-01")

    def test_within_one_tier_the_preferred_family_wins(self):
        index = self._index()
        ordered = sorted([self._evaluation(1, "FB-01"), self._evaluation(1, "FA-01")],
                         key=lambda x: evaluation_sort_key(x, "FA", index))
        self.assertEqual(ordered[0][5], "FA-01")

    def test_colour_score_still_outranks_residual(self):
        """Keeps a leftover Mauve from being forced in on packing grounds alone."""
        index = self._index()
        good_colour_low_stock = self._evaluation(1, "FA-01", colour_score=(0, 1), residual=1)
        bad_colour_high_stock = self._evaluation(1, "FB-01", colour_score=(1, 9), residual=99)
        ordered = sorted([bad_colour_high_stock, good_colour_low_stock],
                         key=lambda x: evaluation_sort_key(x, "", index))
        self.assertEqual(ordered[0][5], "FA-01")

    def test_with_no_preferred_family_the_key_is_the_pre_S3_ordering(self):
        """The family term is a constant 0, so jeans and every family_policy=OFF run keep
        byte-identical ordering on this one shared code path."""
        index = self._index()
        for evaluation in (self._evaluation(1, "FA-01"), self._evaluation(3, "FB-01")):
            key = evaluation_sort_key(evaluation, "", index)
            self.assertEqual(key[1], 0)
            self.assertEqual((key[0], key[2], key[3], key[5]),
                             (evaluation[0], evaluation[2], evaluation[3], evaluation[5]))


class HeldFamilyColourTests(unittest.TestCase):
    """Effective size excludes held SKUs -- a held colourway is not a shippable option.
    The completion bonus asks a different question and must read holdings directly."""

    def _master(self, rows):
        return pd.DataFrame(rows, columns=["BRANCH_CODE", "SKU_GROUP", "INVENTORY", "JIT_QTY"])

    def _sku_dim(self, rows):
        frame = pd.DataFrame(rows, columns=["SKU_GROUP", "NORMALIZED_FIT", "NORMALIZED_COLOUR"])
        frame["STYLE_FAMILY"] = [derive_style_family(s)[0] for s in frame["SKU_GROUP"]]
        return frame

    def test_held_colours_are_keyed_within_fit(self):
        """D16: colours held under SLIM do not complete the same style code's STRAIGHT
        colours -- they are separate need pools."""
        held = _held_family_colours(
            self._master([("1", "4MSR5188-01", 5, 0), ("1", "4MSR5188-03", 2, 0)]),
            self._sku_dim([("4MSR5188-01", "SLIM", "Blue"), ("4MSR5188-03", "STRAIGHT", "Black")]),
            TROUSERS)
        self.assertEqual(held[("1", "SLIM", "4MSR5188")], {"Blue"})
        self.assertEqual(held[("1", "STRAIGHT", "4MSR5188")], {"Black"})

    def test_zero_quantity_is_not_held(self):
        held = _held_family_colours(
            self._master([("1", "4MSR5411-01", 0, 0)]),
            self._sku_dim([("4MSR5411-01", "STRAIGHT", "Blue")]), TROUSERS)
        self.assertEqual(held, {})

    def test_jit_counts_toward_held_exactly_as_it_does_for_feasibility(self):
        """Using a different quantity test here would make a SKU 'held' for the bonus and
        'not held' for feasibility."""
        held = _held_family_colours(
            self._master([("1", "4MSR5411-01", 0, 4)]),
            self._sku_dim([("4MSR5411-01", "STRAIGHT", "Blue")]), TROUSERS)
        self.assertEqual(held[("1", "STRAIGHT", "4MSR5411")], {"Blue"})

    def test_a_colour_outside_the_rule_table_is_held_as_Others(self):
        held = _held_family_colours(
            self._master([("1", "4MSR5411-01", 3, 0)]),
            self._sku_dim([("4MSR5411-01", "STRAIGHT", "Maroon")]), TROUSERS)
        self.assertEqual(held[("1", "STRAIGHT", "4MSR5411")], {"Others"})


class FamilyBranchSummaryTests(unittest.TestCase):
    def _result(self, policy):
        spec = replace(TROUSERS, family_policy=policy)
        frozen, _ = freeze_sources(synthetic_sources(spec))
        cfg = RunConfig(category="TROUSERS").normalized()
        return enrich_result(run_v2_heuristic(deepcopy(frozen), cfg, "T-BR", spec=spec),
                             deepcopy(frozen), cfg, "T-BR", "2026-09-03T00:00:00+05:30", spec=spec)

    def test_every_reason_code_is_listed_even_at_zero(self):
        """A branch that stopped firing must read as a zero, not as a missing row."""
        summary = self._result("PREFER").datasets["family_branch_summary"]
        self.assertEqual(list(summary["FAMILY_REASON"]), list(FAMILY_REASONS))

    def test_audit_decides_no_slots_and_names_no_branch(self):
        """At AUDIT no branch ran, so naming one would be a fiction."""
        result = self._result("AUDIT")
        self.assertEqual(result.metrics["family_rule_slots_decided"], 0)
        self.assertTrue(result.datasets["family_effective_audit"]["FAMILY_REASON"].eq("").all())

    def test_prefer_decides_at_least_one_slot(self):
        self.assertGreater(self._result("PREFER").metrics["family_rule_slots_decided"], 0)

    def test_the_no_over_allocation_gate_holds_under_prefer(self):
        """Branch A takes a whole family uncapped (D12). That is safe only because it
        fires when need >= effective size; this is what proves it run after run."""
        checks = self._result("PREFER").datasets["validation_results"]
        row = checks[checks["CHECK"].eq("FAMILY_NO_OVER_ALLOCATION")].iloc[0]
        self.assertEqual(row["STATUS"], "PASS")


# ------------------------------------------------------------- D25 / D23 / S3.5


class StoreRepeatCompletionStatusTests(unittest.TestCase):
    """D25. Measured on BWV2-TROUSERS-20260929-153318-20cd4890: 5,218 of 16,468
    completion candidates (31.7%) rank STORE REPEAT, so ranked bottom of three a FRESH
    option from an unrelated style beat them every time and roughly a third of family
    completions could never happen."""

    def test_the_new_status_outranks_fresh_in_both_categories(self):
        """Jeans took the trousers ranks unchanged (Kanishk, 2026-10-07) rather than
        inventing a second ordering -- a rank is a commercial priority decision."""
        for spec in (TROUSERS, JEANS):
            self.assertEqual(spec.status_rank[STORE_REPEAT_COMPLETION], 0, spec.category)
            self.assertLess(spec.status_rank[STORE_REPEAT_COMPLETION],
                            spec.status_rank["FRESH"], spec.category)

    def test_both_categories_share_one_rank_object(self):
        """They are deliberately the SAME object, not two equal dicts: one ordering, so a
        future change cannot land in only one category."""
        self.assertIs(JEANS.status_rank, TROUSERS_STATUS_RANK)
        self.assertIs(TROUSERS.status_rank, TROUSERS_STATUS_RANK)
        self.assertEqual(dict(JEANS.status_rank),
                         {STORE_REPEAT_COMPLETION: 0, "FRESH": 1, "ONLINE NOOS": 2, "STORE REPEAT": 3})
        # STATUS_RANK is the pre-D25 ordering and is still what APPROVED_STATUSES derives
        # from; it must not have acquired the new status by reference.
        self.assertNotIn(STORE_REPEAT_COMPLETION, STATUS_RANK)

    def test_the_status_is_approved_or_every_option_carrying_it_would_be_rejected(self):
        """It is derived in the loop, not a warehouse value, but
        APPROVED_ALLOCATION_STATUS_ONLY tests the derived status."""
        self.assertIn(STORE_REPEAT_COMPLETION, TROUSERS.approved_statuses)
        self.assertIn(STORE_REPEAT_COMPLETION, JEANS.approved_statuses)

    def test_governed_rules_publishes_the_extra_rank_for_both_categories(self):
        for spec in (TROUSERS, JEANS):
            statuses = build_governed_rules(spec)
            statuses = statuses[statuses["RULE_TYPE"].eq("ALLOCATION_STATUS")]
            self.assertIn(STORE_REPEAT_COMPLETION, set(statuses["RULE_KEY"]), spec.category)
            self.assertEqual(
                int(statuses.loc[statuses["RULE_KEY"].eq(STORE_REPEAT_COMPLETION), "PRIORITY"].iloc[0]),
                0, spec.category)

    def test_the_promotion_only_happens_under_prefer(self):
        """At OFF and AUDIT the status set stays exactly what it was, which is what keeps
        AUDIT byte-identical to OFF."""
        for policy in ("OFF", "AUDIT"):
            spec = replace(TROUSERS, family_policy=policy)
            frozen, _ = freeze_sources(synthetic_sources(spec))
            cfg = RunConfig(category="TROUSERS").normalized()
            alloc = run_v2_heuristic(deepcopy(frozen), cfg, "T-S", spec=spec).datasets["allocation_options"]
            self.assertNotIn(STORE_REPEAT_COMPLETION, set(alloc["ALLOCATION_STATUS"]),
                             f"{policy} must not mint the derived status")


class FullSizeCompletionTests(unittest.TestCase):
    """D22. Only a full-size option counts as a family worth completing; a broken-size
    remnant is not a colour story to finish."""

    def _master(self, rows):
        cols = [f"{s}_UNITS" for s in SIZE_ORDER] + [f"JIT_{'2XL' if s == 'XXL' else s}_UNITS" for s in SIZE_ORDER]
        frame = pd.DataFrame(rows, columns=["BRANCH_CODE", "SKU_GROUP"] + cols)
        frame["INVENTORY"] = frame[[f"{s}_UNITS" for s in SIZE_ORDER]].sum(axis=1)
        frame["JIT_QTY"] = 0
        frame["IS_FULL_OPTION"] = frame.apply(_bool_full_option, axis=1)
        return frame

    @staticmethod
    def _sku_dim():
        frame = pd.DataFrame({"SKU_GROUP": ["4MSR5411-01"], "NORMALIZED_FIT": ["STRAIGHT"],
                              "NORMALIZED_COLOUR": ["Blue"], "STYLE_FAMILY": ["4MSR5411"]})
        return frame

    def test_a_full_size_option_earns_the_completion_bonus(self):
        # 6 of 6 sizes present: comfortably >=3 core and >=4 total.
        held = _held_family_colours(self._master([("1", "4MSR5411-01") + (3,) * 6 + (0,) * 6]),
                                    self._sku_dim(), TROUSERS)
        self.assertEqual(held[("1", "STRAIGHT", "4MSR5411")], {"Blue"})

    def test_a_broken_size_remnant_does_not(self):
        # Only XS and S carry stock: 1 core size, 2 total -- fails both thresholds.
        held = _held_family_colours(self._master([("1", "4MSR5411-01", 2, 2, 0, 0, 0, 0) + (0,) * 6]),
                                    self._sku_dim(), TROUSERS)
        self.assertEqual(held, {})

    def test_the_threshold_matches_the_dashboard_predicate(self):
        """server_build.full_size_predicate() is >=3 of 4 core and >=4 of 6 total,
        physical + JIT. Verified identical 2026-09-30, so this is the dashboard's rule
        rather than a second copy of it."""
        row = pd.Series({**{f"{s}_UNITS": 0 for s in SIZE_ORDER},
                         **{f"JIT_{'2XL' if s == 'XXL' else s}_UNITS": 0 for s in SIZE_ORDER}})
        three_core_four_total = row.copy()
        for s in ("S", "M", "L", "XS"):
            three_core_four_total[f"{s}_UNITS"] = 1
        self.assertTrue(_bool_full_option(three_core_four_total))
        two_core_four_total = row.copy()
        for s in ("S", "M", "XS", "XXL"):
            two_core_four_total[f"{s}_UNITS"] = 1
        self.assertFalse(_bool_full_option(two_core_four_total))


class TiedFamilyGuardrailTests(unittest.TestCase):
    """D23. Everything that ranks equally is returned together so the colour guardrail --
    immediately below the family term in the candidate sort -- chooses between them."""

    FIT = "STRAIGHT"

    def _index(self, catalogue):
        family_dim = pd.DataFrame([{"STYLE_FAMILY": f, "NORMALIZED_FIT": self.FIT,
                                    "CATALOGUE_COLOURS": n, "POOL_COLOURS": n} for f, n in catalogue.items()])
        skus = [f + "-0%d" % (i + 1) for f, n in catalogue.items() for i in range(max(n, 1))]
        sku_dim = pd.DataFrame({"SKU_GROUP": skus, "STYLE_FAMILY": [derive_style_family(s)[0] for s in skus]})
        return FamilyIndex(family_dim, pd.DataFrame(
            columns=["STYLE_FAMILY", "NORMALIZED_FIT", "NORMALIZED_COLOUR", "CHOSEN_SKU_GROUP"]), sku_dim)

    @staticmethod
    def _view(sizes):
        palette = ("Blue", "Black", "Grey", "Beige", "Olive", "Brown")
        return {f: {palette[i]: (1, "FRESH", (0, 0), 10, "", f + "-0%d" % (i + 1), palette[i], None, [], {})
                    for i in range(n)} for f, n in sizes.items()}

    def _select(self, sizes, need, started=(), held=()):
        index = self._index(sizes)
        held_map = {("1", self.FIT, f): {"Blue"} for f in held}
        return select_family(self._view(sizes), need, index, self.FIT, started, held_map, "1")

    def test_equally_ranked_families_are_all_returned(self):
        """Five one-colour families and two slots: collapsing to one here would decide by
        style code, making the shipped colours an alphabetical accident."""
        families, _ = self._select({"FA": 1, "FB": 1, "FC": 1, "FD": 1, "FE": 1}, need=2)
        self.assertEqual(families, frozenset({"FA", "FB", "FC", "FD", "FE"}))

    def test_a_clear_winner_is_still_returned_alone(self):
        families, reason = self._select({"FA": 3, "FB": 1}, need=3)
        self.assertEqual(families, frozenset({"FA"}))
        self.assertIn(reason, ("FAMILY_EXACT_FIT", "FAMILY_WHOLE_TAKEN"))

    def test_all_live_started_families_continue_together(self):
        families, reason = self._select({"FA": 2, "FB": 2, "FC": 4}, need=4, started=["FA", "FB"])
        self.assertEqual(families, frozenset({"FA", "FB"}))
        self.assertEqual(reason, "FAMILY_CONTINUATION")

    def test_completion_still_wins_outright_over_a_tie(self):
        families, _ = self._select({"FA": 1, "FB": 1, "FC": 1}, need=2, held=["FB"])
        self.assertEqual(families, frozenset({"FB"}))

    def test_the_sort_key_accepts_a_set_and_a_bare_string(self):
        index = self._index({"FA": 1, "FB": 1})
        ev = lambda sku: (1, "F", (0, 0), 10, "", sku, "Blue", None, [], {})
        self.assertEqual(evaluation_sort_key(ev("FA-01"), frozenset({"FA", "FB"}), index)[1], 0)
        self.assertEqual(evaluation_sort_key(ev("FA-01"), "FA", index)[1], 0)
        self.assertEqual(evaluation_sort_key(ev("FA-01"), frozenset({"FB"}), index)[1], 1)
        self.assertEqual(evaluation_sort_key(ev("FA-01"), frozenset(), index)[1], 0,
                         "no preference means a constant 0, so OFF runs keep their old ordering")


class FamilyIntentReservationTests(unittest.TestCase):
    """S3.5 / D24. Default threshold 0 -- reserve on the first depth-only failure
    (Kanishk, 2026-09-30). The plan's D11 proposed 2; S3.6 measures both."""

    def test_the_threshold_defaults_to_zero_and_is_a_setting(self):
        self.assertEqual(TROUSERS.family_intent_min_siblings, 0)
        self.assertEqual(replace(TROUSERS, family_intent_min_siblings=2).family_intent_min_siblings, 2)

    def test_the_reason_code_is_in_the_catalogue(self):
        self.assertIn("FAMILY_INTENT_DEPTH_FALLBACK", FAMILY_REASONS)

    def test_only_depth_codes_can_trigger_a_reservation(self):
        """A colour that is short on stock, not on depth, must never hold a slot open --
        reducing the depth would not help it."""
        self.assertEqual(DEPTH_ONLY_FAILURE_CODES,
                         frozenset({"INSUFFICIENT_TOTAL_DEPTH", "RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE"}))
        self.assertNotIn("MISSING_MANDATORY_SIZE", DEPTH_ONLY_FAILURE_CODES)

    def test_the_cost_of_reserving_is_reported_every_run(self):
        """A reserved slot whose intent SKU is also infeasible at fallback depth ends
        empty, having refused a full-depth option. That is the number that decides
        whether D24's default is right."""
        spec = replace(TROUSERS, family_policy="PREFER")
        frozen, _ = freeze_sources(synthetic_sources(spec))
        cfg = RunConfig(category="TROUSERS").normalized()
        result = run_v2_heuristic(deepcopy(frozen), cfg, "T-INT", spec=spec)
        for metric in ("family_intent_reserved", "family_intent_reserved_unfilled", "family_intent_min_siblings"):
            self.assertIn(metric, result.metrics)
        self.assertLessEqual(result.metrics["family_intent_reserved_unfilled"],
                             result.metrics["family_intent_reserved"])

    def test_no_reservation_happens_when_the_family_rule_is_off(self):
        for policy in ("OFF", "AUDIT"):
            spec = replace(TROUSERS, family_policy=policy)
            frozen, _ = freeze_sources(synthetic_sources(spec))
            cfg = RunConfig(category="TROUSERS").normalized()
            result = run_v2_heuristic(deepcopy(frozen), cfg, "T-NR", spec=spec)
            self.assertEqual(result.metrics.get("family_intent_reserved", 0), 0)

    def test_the_fallback_audit_carries_the_intent(self):
        spec = replace(TROUSERS, family_policy="PREFER")
        frozen, _ = freeze_sources(synthetic_sources(spec))
        cfg = RunConfig(category="TROUSERS").normalized()
        audit = run_v2_heuristic(deepcopy(frozen), cfg, "T-FA", spec=spec).datasets["depth_fallback_audit"]
        if len(audit):
            for col in ("FAMILY_INTENT_SKU", "FAMILY_INTENT_FAMILY", "FAMILY_INTENT_COLOUR"):
                self.assertIn(col, audit.columns)


class ExcludedSkuPrefixTests(unittest.TestCase):
    """A per-category commercial hold on SKU prefixes. Excluded SKUs still count in store
    inventory and in the mix denominators -- they are physically on the shelf -- so need
    is unchanged and the only effect is that no more of them can ship."""

    def _scoped(self, spec):
        frozen, _ = freeze_sources(synthetic_sources(spec))
        cfg = RunConfig(category=spec.category).normalized()
        return run_v2_heuristic(deepcopy(frozen), cfg, "T-PFX", spec=spec)

    def test_an_excluded_prefix_never_reaches_the_candidate_pool(self):
        spec = replace(TROUSERS, excluded_sku_prefixes=("SKU-BLUE",))
        ds = self._scoped(spec).datasets
        self.assertNotIn("SKU-BLUE-01", set(ds["candidate_base"]["SKU_GROUP"]))
        alloc = ds["allocation_options"]
        # On this fixture SKU-BLUE is most of the supply, so excluding it empties the
        # frame entirely -- which has no columns to index.
        self.assertNotIn("SKU-BLUE-01", set(alloc["SKU_GROUP"]) if len(alloc) else set())

    def test_the_exclusion_is_auditable_not_silent(self):
        spec = replace(TROUSERS, excluded_sku_prefixes=("SKU-BLUE",))
        sku_dim = self._scoped(spec).datasets["sku_dim"]
        row = sku_dim[sku_dim["SKU_GROUP"].eq("SKU-BLUE-01")].iloc[0]
        self.assertFalse(bool(row["IN_SCOPE"]))
        self.assertEqual(row["FILTER_REASON"], "SKU_PREFIX_BUSINESS_HOLD")

    def test_an_empty_prefix_tuple_excludes_nothing(self):
        """str.startswith(()) returns False for every row, so an empty tuple reads as
        'nothing excluded' only by accident. The code computes it explicitly instead."""
        spec = replace(TROUSERS, excluded_sku_prefixes=())
        sku_dim = self._scoped(spec).datasets["sku_dim"]
        self.assertNotIn("SKU_PREFIX_BUSINESS_HOLD", set(sku_dim["FILTER_REASON"]))
        self.assertIn("SKU-BLUE-01", set(sku_dim.loc[sku_dim["IN_SCOPE"], "SKU_GROUP"]))

    def test_a_held_prefix_does_not_change_need(self):
        """The SKUs are still on the shelf, so the store's coverage is unchanged; only
        the ability to ship more of them is removed."""
        base = self._scoped(TROUSERS)
        held = self._scoped(replace(TROUSERS, excluded_sku_prefixes=("SKU-BLUE",)))
        self.assertEqual(base.metrics["need_options"], held.metrics["need_options"])

    def test_the_prefixes_are_matched_on_the_normalized_sku_group(self):
        for sku in ("4CH002-01", "4LCH002-03"):
            self.assertTrue(normalize_sku(sku).startswith(TROUSERS.excluded_sku_prefixes))
        for sku in ("4MSR5411-01", "4TR033-05"):
            self.assertFalse(normalize_sku(sku).startswith(TROUSERS.excluded_sku_prefixes))


class FacilityMinimumOrderTests(unittest.TestCase):
    """The 15-unit facility minimum (Kanishk, 2026-10-07).

    No facility dispatches fewer than `minimum_facility_order_units` to one store. These
    lines used to be deleted by hand after the WMS file was produced -- unrecorded, and
    repeated every run.
    """

    SIZES = ("XS", "S", "M", "L", "XL", "XXL")

    def wms(self, rows):
        """rows: (store, facility, sku, size, qty) -> a wms_mapping-shaped frame."""
        return pd.DataFrame([
            {"BRANCH_CODE": s, "FACILITY": f, "SKU_GROUP": k, "SIZE": z,
             "ITEM_SKUCODE": f"{k}-{z}", "WAREHOUSE_LOCATION": "SOUTH", "FIT": "STRAIGHT",
             "NEED_SLOT": 1, "WMS_FEASIBLE_QTY": q, "PLANNED_QTY": q}
            for s, f, k, z, q in rows])

    def units(self, wms):
        return (wms.groupby(["BRANCH_CODE", "FIT", "NEED_SLOT", "SKU_GROUP", "SIZE",
                             "WAREHOUSE_LOCATION"], as_index=False)["WMS_FEASIBLE_QTY"]
                .sum().rename(columns={"WMS_FEASIBLE_QTY": "ALLOCATED_QTY"}))

    def test_window_survival_requires_a_contiguous_approved_window(self):
        """The test that did not exist before: curves are built at REGION level and never
        see facilities, so a curve valid when built can be split across two of them."""
        self.assertTrue(_window_survives(self.SIZES))
        self.assertTrue(_window_survives(("S", "M", "L", "XL")))
        self.assertTrue(_window_survives(("M", "L", "XL", "XXL")))
        self.assertFalse(_window_survives(("XL", "XXL")))
        self.assertFalse(_window_survives(("XS", "M", "L", "XL")))
        self.assertFalse(_window_survives(("S", "M", "XL", "XXL")))
        self.assertFalse(_window_survives(()))

    def test_case1_trims_only_the_small_facility_when_the_window_survives(self):
        """Depth-only loss: the SKU still holds a full window from the other facility, so
        the store simply receives less of it."""
        rows = [("1", "WH1", "SKU-A", z, 1) for z in self.SIZES]
        rows += [("1", "WH2", "SKU-A", z, 4) for z in self.SIZES]
        w = self.wms(rows)
        kept, units, audit, metrics = apply_facility_minimum_order(w, self.units(w), {}, "T", TROUSERS)
        self.assertEqual(set(kept["FACILITY"]), {"WH2"}, "WH2 must be untouched")
        self.assertEqual(int(kept["WMS_FEASIBLE_QTY"].sum()), 24)
        self.assertEqual(list(audit["ACTION"]), ["TRIMMED_CASE1"])
        self.assertEqual(metrics["units_trimmed_cascade"], 0)

    def test_case2_removes_only_the_cut_sku_group_not_the_whole_order(self):
        """Kanishk, 2026-10-07: when the window breaks, pull that SKU GROUP from the other
        facilities -- never the rest of that store's order there."""
        rows = [("1", "WH1", "CUT", z, 1) for z in ("XS", "S", "M")]
        rows += [("1", "WH2", "CUT", z, 2) for z in ("XL", "XXL")]
        rows += [("1", "WH2", "SAFE", z, 4) for z in self.SIZES]
        w = self.wms(rows)
        kept, units, audit, metrics = apply_facility_minimum_order(w, self.units(w), {}, "T", TROUSERS)
        self.assertEqual(set(kept["SKU_GROUP"]), {"SAFE"}, "the untouched SKU must remain")
        self.assertEqual(int(kept["WMS_FEASIBLE_QTY"].sum()), 24)
        self.assertEqual(list(audit["ACTION"]), ["TRIMMED_CASE2_CASCADE"])
        self.assertEqual(metrics["units_trimmed_cascade"], 4, "only CUT's 4 orphaned units")
        self.assertEqual(metrics["units_trimmed_small_orders"], 3,
                         "the small order's own units are counted separately from the cascade")

    def test_top_up_raises_an_order_to_the_minimum_from_live_stock(self):
        rows = [("1", "WH1", "SKU-A", z, 2) for z in self.SIZES]
        w = self.wms(rows)
        live = {(f"SKU-A-{z}", "WH1"): 50 for z in self.SIZES}
        kept, units, audit, metrics = apply_facility_minimum_order(w, self.units(w), live, "T", TROUSERS)
        self.assertEqual(int(kept["WMS_FEASIBLE_QTY"].sum()), 15)
        self.assertEqual(list(audit["ACTION"]), ["TOPPED_UP"])
        self.assertEqual(metrics["units_topped_up"], 3)
        # Spread, never piled (2026-12-14): no line got more than +1.
        self.assertLessEqual(int(kept["WMS_FEASIBLE_QTY"].max()), 3)

    def test_top_up_never_piles_onto_one_size(self):
        """Only M has spare stock: the old top-up put all 3 units on M. Now a line gets at
        most +1, so 15 is unreachable and the order is trimmed instead."""
        rows = [("1", "WH1", "SKU-A", z, 2) for z in self.SIZES]
        w = self.wms(rows)
        kept, units, audit, metrics = apply_facility_minimum_order(
            w, self.units(w), {("SKU-A-M", "WH1"): 50}, "T", TROUSERS)
        self.assertEqual(list(audit["ACTION"]), ["TRIMMED_AFTER_FAILED_TOPUP"])

    def test_remove_mode_trims_every_order_under_the_minimum(self):
        rows = [("1", "WH1", "SKU-A", z, 2) for z in self.SIZES]
        w = self.wms(rows)
        live = {(f"SKU-A-{z}", "WH1"): 50 for z in self.SIZES}
        kept, units, audit, metrics = apply_facility_minimum_order(w, self.units(w), live, "T", TROUSERS, mode="REMOVE")
        self.assertEqual(len(kept), 0)
        self.assertNotIn("TOPPED_UP", set(audit["ACTION"]))
        self.assertEqual(RunConfig(facility_minimum_mode="remove").normalized().facility_minimum_mode, "REMOVE")
        self.assertEqual(RunConfig(facility_minimum_mode="junk").normalized().facility_minimum_mode, "TOPUP")

    def test_top_up_that_cannot_reach_the_minimum_falls_through_to_trim(self):
        """Kanishk's call: every emitted order is at or above the minimum, or absent.
        Leaving it short would mean someone still deletes the line by hand."""
        rows = [("1", "WH1", "SKU-A", z, 2) for z in self.SIZES]
        w = self.wms(rows)
        kept, units, audit, metrics = apply_facility_minimum_order(
            w, self.units(w), {("SKU-A-M", "WH1"): 1}, "T", TROUSERS)
        self.assertEqual(len(kept), 0)
        self.assertEqual(list(audit["ACTION"]), ["TRIMMED_AFTER_FAILED_TOPUP"])
        self.assertEqual(metrics["units_trimmed_failed_topup"], 12)

    def test_top_up_is_capped_by_the_catalogue_ledger_as_well_as_live_stock(self):
        """The two ledgers are different systems and genuinely disagree. Taking the live
        figure alone drives stock_ledger_end negative and trips NO_NEGATIVE_STOCK."""
        rows = [("1", "WH1", "SKU-A", z, 2) for z in self.SIZES]
        w = self.wms(rows)
        live = {("SKU-A-M", "WH1"): 50}
        catalogue = {("SKU-A", "SOUTH", "M"): 1}
        kept, units, audit, metrics = apply_facility_minimum_order(
            w, self.units(w), live, "T", TROUSERS, catalogue_ledger=catalogue)
        self.assertEqual(list(audit["ACTION"]), ["TRIMMED_AFTER_FAILED_TOPUP"],
                         "capped at 1 spare unit, so 15 is unreachable")

    def test_every_surviving_order_meets_the_minimum_and_units_reconcile(self):
        rows = [("1", "WH1", "SKU-A", z, 1) for z in self.SIZES]
        rows += [("1", "WH2", "SKU-A", z, 4) for z in self.SIZES]
        rows += [("2", "WH2", "SKU-B", z, 5) for z in self.SIZES]
        w = self.wms(rows)
        kept, units, audit, metrics = apply_facility_minimum_order(w, self.units(w), {}, "T", TROUSERS)
        totals = kept.groupby(["BRANCH_CODE", "FACILITY"])["WMS_FEASIBLE_QTY"].sum()
        self.assertTrue((totals >= TROUSERS.minimum_facility_order_units).all())
        self.assertEqual(metrics["orders_left_below_minimum"], 0)
        self.assertEqual(int(units["ALLOCATED_QTY"].sum()), int(kept["WMS_FEASIBLE_QTY"].sum()))

    def test_a_zero_minimum_disables_the_pass_entirely(self):
        """How a category opts out -- and what keeps a frozen baseline reproducible."""
        spec = replace(TROUSERS, minimum_facility_order_units=0)
        rows = [("1", "WH1", "SKU-A", "M", 1)]
        w = self.wms(rows)
        kept, units, audit, metrics = apply_facility_minimum_order(w, self.units(w), {}, "T", spec)
        pd.testing.assert_frame_equal(kept, w)
        self.assertEqual(len(audit), 0)
        self.assertEqual(metrics["facility_orders_below_minimum"], 0)

    def test_a_run_may_override_the_category_threshold(self):
        """The per-RUN override (2026-11-27). The spec stays at 15; this run asks for 3.

        The point of the field: dropping the minimum for one run must not mean editing
        the spec, which would change every later run too.
        """
        rows = [("1", "WH1", "SKU-A", z, 1) for z in ("S", "M", "L", "XL")]
        w = self.wms(rows)
        # 4 units: below the spec's 15, at or above an override of 3.
        kept, units, audit, metrics = apply_facility_minimum_order(
            w, self.units(w), {}, "T", TROUSERS, minimum_units=3)
        pd.testing.assert_frame_equal(kept, w)
        self.assertEqual(len(audit), 0, "4 units clears a minimum of 3")
        # ...and the same order against the spec's own 15 is trimmed.
        kept15, _, audit15, _ = apply_facility_minimum_order(w, self.units(w), {}, "T", TROUSERS)
        self.assertEqual(len(kept15), 0)
        self.assertTrue(len(audit15) > 0)

    def test_the_override_is_READ_and_not_merely_gated(self):
        """The half-fix guard, and the reason this patch has three edits and not two.

        `apply_facility_minimum_order` re-reads the threshold off the spec internally.
        Patching only the CALLER would work for "off" -- gate false, pass skipped -- and
        be silently ignored for every other value: a run asking for 20 would get 15 and
        record 20 in its own CONFIG_JSON. Wrong and self-certifying.

        So: an override HIGHER than the spec's must trim an order the spec would keep.
        """
        self.assertEqual(TROUSERS.minimum_facility_order_units, 15)
        rows = [("1", "WH1", "SKU-A", z, 3) for z in ("S", "M", "L", "XL", "XXL", "XS")]
        w = self.wms(rows)                       # 18 units: clears 15, fails 20
        kept15, _, audit15, _ = apply_facility_minimum_order(w, self.units(w), {}, "T", TROUSERS)
        self.assertEqual(int(kept15["WMS_FEASIBLE_QTY"].sum()), 18, "18 clears the spec's 15")
        self.assertEqual(len(audit15), 0)

        kept20, _, audit20, m20 = apply_facility_minimum_order(
            w, self.units(w), {}, "T", TROUSERS, minimum_units=20)
        self.assertEqual(len(kept20), 0, "18 must FAIL an override of 20 -- the value is read")
        self.assertTrue(len(audit20) > 0)
        self.assertEqual(m20["facility_orders_below_minimum"], 1)

    def test_minimum_units_none_is_exactly_the_spec_value(self):
        """The default path must be untouched: every existing caller omits the argument."""
        rows = [("1", "WH1", "SKU-A", z, 2) for z in self.SIZES]   # 12 units, below 15
        w = self.wms(rows)
        a = apply_facility_minimum_order(w, self.units(w), {}, "T", TROUSERS)
        b = apply_facility_minimum_order(w, self.units(w), {}, "T", TROUSERS, minimum_units=None)
        pd.testing.assert_frame_equal(a[0], b[0])
        pd.testing.assert_frame_equal(a[2], b[2])
        self.assertEqual(a[3], b[3])

    def test_a_run_level_zero_disables_the_pass_without_touching_the_spec(self):
        """What RPL's --no-facility-minimum does, now available to a fresh run too."""
        rows = [("1", "WH1", "SKU-A", "M", 1)]
        w = self.wms(rows)
        kept, units, audit, metrics = apply_facility_minimum_order(
            w, self.units(w), {}, "T", TROUSERS, minimum_units=0)
        pd.testing.assert_frame_equal(kept, w)
        self.assertEqual(len(audit), 0)
        # The spec is untouched, so the NEXT run still has its 15.
        self.assertEqual(TROUSERS.minimum_facility_order_units, 15)

    def test_the_run_config_field_defaults_to_None_and_serialises(self):
        """None means "use the category's own value" -- the behaviour of every run
        written before this field existed. And a run that overrode it must SAY so in
        its own metadata, because CONFIG_JSON is what a later reader rebuilds it from."""
        self.assertIsNone(RunConfig(category="TROUSERS").minimum_facility_order_units)
        cfg = RunConfig(category="TROUSERS", minimum_facility_order_units=0).normalized()
        self.assertEqual(cfg.minimum_facility_order_units, 0)
        self.assertIn("minimum_facility_order_units", cfg.__dict__)

    def test_the_cascade_runs_to_a_fixed_point(self):
        """Trimming one facility can pull a SKU from another, dropping THAT order below
        the minimum. Measured on real data it settles in 3 passes; it must not stop at 1."""
        rows = [("1", "WH1", "CUT", z, 1) for z in ("XS", "S", "M")]
        rows += [("1", "WH2", "CUT", z, 6) for z in ("XL", "XXL")]
        rows += [("1", "WH2", "OTHER", z, 1) for z in ("XS", "S", "M")]
        w = self.wms(rows)
        kept, units, audit, metrics = apply_facility_minimum_order(w, self.units(w), {}, "T", TROUSERS)
        self.assertEqual(len(kept), 0, "WH2 falls below the minimum once CUT is removed")
        self.assertGreaterEqual(metrics["facility_minimum_iterations"], 2)
        self.assertEqual(metrics["orders_left_below_minimum"], 0)


class SaleStockSwitchTests(unittest.TestCase):
    """Sale stock (BDAY SALE / EOSS) is allocated by default since 2026-10-08.

    spec.excluded_wh_statuses still DEFINES what counts as sale stock; the run decides
    whether to hold it back. Measured when the switch was added: EOSS is 20.1% of jeans
    warehouse stock (675 SKU groups, 41,661 units) and 5.0% of trousers.
    """

    def _pool(self, exclude, spec=TROUSERS):
        raw = synthetic_sources(spec)
        wh = raw["warehouse_stock"].copy()
        # Re-tag an EXISTING sku group rather than inventing one: a SKU absent from
        # sku_scope is dropped as out-of-scope before the sale rule is ever reached, so a
        # made-up SKU-SALE-01 would make this test pass for the wrong reason.
        sale = wh.iloc[[0]].copy()
        sale["ALLOCATION_STATUS"] = "EOSS"
        sale["WAREHOUSE_LOCATION"] = "SOUTH" if str(wh.iloc[0]["WAREHOUSE_LOCATION"]).upper() == "NORTH" else "NORTH"
        raw["warehouse_stock"] = pd.concat([wh, sale], ignore_index=True)
        frozen, _ = freeze_sources(raw)
        cfg = RunConfig(category=spec.category, exclude_sale_stock=exclude).normalized()
        result = run_v2_heuristic(deepcopy(frozen), cfg, "SALE", spec=spec)
        return result

    def test_the_default_allocates_sale_stock(self):
        self.assertFalse(RunConfig().normalized().exclude_sale_stock)
        pool = self._pool(exclude=False).datasets["candidate_base"]
        self.assertIn("EOSS", set(pool["ALLOCATION_STATUS"]),
                      "EOSS must reach the candidate pool by default")

    def test_the_switch_still_holds_sale_stock_back(self):
        """The option Kanishk asked to keep: this is the pre-2026-10-08 behaviour."""
        pool = self._pool(exclude=True).datasets["candidate_base"]
        self.assertNotIn("EOSS", set(pool["ALLOCATION_STATUS"]))

    def test_the_spec_still_defines_what_counts_as_sale_stock(self):
        """The switch changes whether the rule APPLIES, never what it covers -- so
        turning it back on cannot quietly hold back a different set."""
        for spec in (JEANS, TROUSERS):
            self.assertEqual(spec.excluded_wh_statuses, ("BDAY SALE", "BDAY_SALE", "EOSS"),
                             spec.category)

    def test_the_metric_reports_what_the_switch_let_in(self):
        """Always emitted, including 0, so the number is on the face of the output
        rather than inferred from the config."""
        included = self._pool(exclude=False).metrics
        excluded = self._pool(exclude=True).metrics
        self.assertIn("sale_stock_units_in_pool", included)
        self.assertGreater(included["sale_stock_units_in_pool"], 0)
        self.assertEqual(excluded["sale_stock_units_in_pool"], 0)

    def test_build_candidate_stock_still_defaults_to_excluding(self):
        """Its own default is the historical behaviour, so a direct caller that predates
        the switch is unaffected; only run_v2_heuristic opts in to the new default."""
        import inspect
        sig = inspect.signature(build_candidate_stock)
        self.assertTrue(sig.parameters["exclude_sale_stock"].default)


class SelectableSizeWindowTests(unittest.TestCase):
    """Per-run size-window selection (Kanishk, 2026-12-01).

    Mirrors the idiom bottomwear_rpl_engine has carried since 2026-11-02, so the two
    engines do not need two vocabularies for one concept.
    """

    def test_empty_selection_is_every_approved_window_in_canonical_order(self):
        self.assertEqual(resolve_allowed_windows(), tuple(SIZE_WINDOWS))

    def test_allowlist_keeps_canonical_order_not_the_order_given(self):
        """A run picks WHICH windows, never the order they are tried in: that order is a
        registered decision about curve shape and must not be reopened by argument order."""
        picked = resolve_allowed_windows(["XS-S-M-L", "XS-S-M-L-XL-XXL"])
        self.assertEqual(picked, (SIZE_ORDER, ("XS", "S", "M", "L")))

    def test_denylist_applies_after_the_allowlist(self):
        picked = resolve_allowed_windows(included=["XS-S-M-L-XL-XXL", "S-M-L-XL"],
                                         excluded=["S-M-L-XL"])
        self.assertEqual(picked, (SIZE_ORDER,))

    def test_unknown_window_key_raises_rather_than_being_ignored(self):
        with self.assertRaises(ValueError):
            resolve_allowed_windows(["S-M-L"])
        with self.assertRaises(ValueError):
            resolve_allowed_windows(excluded=["NOT-A-WINDOW"])

    def test_a_selection_that_leaves_nothing_raises(self):
        """Silently allocating nothing all run is the failure this prevents."""
        with self.assertRaises(ValueError):
            resolve_allowed_windows(excluded=list(APPROVED_WINDOW_KEYS))

    def test_run_config_normalized_carries_the_selection(self):
        """normalized() rebuilds field by field, so an omitted field is silently dropped
        and the option becomes a no-op exactly where it is meant to be used."""
        cfg = RunConfig(included_windows=["s-m-l-xl"], excluded_windows=[" M-L-XL-XXL "]).normalized()
        self.assertEqual(cfg.included_windows, ("S-M-L-XL",))
        self.assertEqual(cfg.excluded_windows, ("M-L-XL-XXL",))

    def test_build_size_curve_honours_a_narrowed_window_list(self):
        available = {s: 10 for s in SIZE_ORDER}
        full = build_size_curve(available, None, 18, SIZE_WINDOWS)
        self.assertEqual(full.window, SIZE_ORDER)
        narrowed = build_size_curve(available, None, 18, resolve_allowed_windows(["S-M-L-XL"]))
        self.assertEqual(narrowed.window, CORE_SIZES)
        self.assertEqual(narrowed.allocation["XS"], 0)
        self.assertEqual(narrowed.allocation["XXL"], 0)

    def test_run_records_its_selection_and_the_gate_sees_it(self):
        sources = synthetic_sources()
        config = RunConfig(category="JEANS", excluded_windows=["XS-S-M-L"])
        result = run_v2_heuristic(sources, config, "WINDOW_SELECT")
        self.assertNotIn("XS-S-M-L", result.metrics["allowed_size_windows"].split("|"))
        self.assertEqual(result.metrics["excluded_size_windows"], "XS-S-M-L")
        alloc = result.datasets["allocation_options"]
        if len(alloc):
            self.assertNotIn("XS-S-M-L", set(alloc["WINDOW"]))
        gates = validate_result(result, pd.DataFrame(), pd.DataFrame(), config, "WINDOW_SELECT")
        row = gates[gates["CHECK"] == "NO_EXCLUDED_SIZE_WINDOW"]
        self.assertEqual(len(row), 1)
        self.assertEqual(row.iloc[0]["STATUS"], "PASS")

    def test_excluding_the_six_size_window_empties_loop1_rather_than_ignoring_it(self):
        """Loop 1 is six-size only. If the exclusion did not reach it, every loop-1
        allocation would quietly use a window the run had ruled out."""
        sources = synthetic_sources()
        result = run_v2_heuristic(sources, RunConfig(category="JEANS",
                                                     excluded_windows=["XS-S-M-L-XL-XXL"]),
                                  "NO_SIX")
        alloc = result.datasets["allocation_options"]
        if len(alloc):
            self.assertNotIn("-".join(SIZE_ORDER), set(alloc["WINDOW"]))
            self.assertFalse(alloc["PASS"].isin(["LOOP1_SAME", "LOOP1_CROSS"]).any())


class ShortWindowDepthCapTests(unittest.TestCase):
    """Four-size windows drop 18/24 to 15 (jeans) or 12 (trousers). Kanishk, 2026-12-01.

    FRESH ONLY: bottomwear_rpl_engine, bottomwear_optimizer_shadow and
    bottomwear_v1_baseline share build_size_curve and must keep the old rule.
    """

    CAP = {18: 15, 24: 15}

    def test_default_is_off_so_every_other_caller_is_unaffected(self):
        """The guarantee that lets this ship without editing RPL, the shadow or V1."""
        available = {s: 20 for s in SIZE_ORDER}
        curve = build_size_curve(available, None, 18, (CORE_SIZES,))
        self.assertEqual(sum(curve.allocation.values()), 18)
        self.assertEqual(curve.depth_used, 18)

    def test_four_size_window_at_18_is_served_at_15(self):
        available = {s: 20 for s in SIZE_ORDER}
        curve = build_size_curve(available, None, 18, (CORE_SIZES,),
                                 short_window_depth_cap=self.CAP)
        self.assertTrue(curve.feasible)
        self.assertEqual(curve.window, CORE_SIZES)
        self.assertEqual(curve.depth_used, 15)
        self.assertEqual(sum(curve.allocation.values()), 15)

    def test_four_size_window_at_24_is_served_at_15_not_18(self):
        """24 maps straight to 15: the cap is a lookup, never a walk down the ladder."""
        curve = build_size_curve({s: 30 for s in SIZE_ORDER}, None, 24, (CORE_SIZES,),
                                 short_window_depth_cap=self.CAP)
        self.assertEqual(curve.depth_used, 15)

    def test_trousers_uses_12_where_jeans_uses_15(self):
        for spec, expected in ((JEANS, 15), (TROUSERS, 12)):
            curve = build_size_curve({s: 30 for s in SIZE_ORDER}, None, 18, (CORE_SIZES,),
                                     short_window_depth_cap=spec.short_window_depth_cap)
            self.assertEqual(curve.depth_used, expected, spec.key)

    def test_wider_windows_keep_the_full_depth(self):
        """The cap must not leak into the five- and six-size windows: a store that can
        take 18 across six sizes still gets 18."""
        available = {s: 20 for s in SIZE_ORDER}
        for window in (SIZE_ORDER, ("XS", "S", "M", "L", "XL"), ("S", "M", "L", "XL", "XXL")):
            curve = build_size_curve(available, None, 18, (window,),
                                     short_window_depth_cap=self.CAP)
            self.assertEqual(curve.depth_used, 18, window)
            self.assertEqual(sum(curve.allocation.values()), 18, window)

    def test_window_preference_order_is_unchanged_by_the_cap(self):
        """The cheaper four-size window must not jump the queue: the wider windows are
        still tried first and still win when they are feasible."""
        curve = build_size_curve({s: 20 for s in SIZE_ORDER}, None, 18, SIZE_WINDOWS,
                                 short_window_depth_cap=self.CAP)
        self.assertEqual(curve.window, SIZE_ORDER)
        self.assertEqual(curve.depth_used, 18)

    def test_a_depth_not_in_the_table_is_untouched(self):
        curve = build_size_curve({s: 20 for s in SIZE_ORDER}, None, 15, (CORE_SIZES,),
                                 short_window_depth_cap=self.CAP)
        self.assertEqual(curve.depth_used, 15)
        self.assertEqual(sum(curve.allocation.values()), 15)

    def test_cap_makes_a_four_size_window_feasible_that_full_depth_could_not_fill(self):
        """The commercially material effect, stated as a test so it cannot regress
        silently: at 15 the curve fits stock that 18 did not."""
        available = {"XS": 0, "S": 3, "M": 5, "L": 5, "XL": 2, "XXL": 0}
        self.assertFalse(build_size_curve(available, None, 18, (CORE_SIZES,)).feasible)
        capped = build_size_curve(available, None, 18, (CORE_SIZES,),
                                  short_window_depth_cap=self.CAP)
        self.assertTrue(capped.feasible)
        self.assertEqual(capped.depth_used, 15)

    def test_infeasible_result_reports_no_depth_used(self):
        curve = build_size_curve({s: 0 for s in SIZE_ORDER}, None, 18, (CORE_SIZES,),
                                 short_window_depth_cap=self.CAP)
        self.assertFalse(curve.feasible)
        self.assertEqual(curve.depth_used, 0)

    def test_specs_carry_the_registered_tables(self):
        self.assertEqual(JEANS.short_window_depth_cap, {18: 15, 24: 15})
        self.assertEqual(TROUSERS.short_window_depth_cap, {18: 12, 24: 12})
        self.assertEqual(JEANS.short_window_size, 4)

    def test_capped_options_record_the_delta_and_the_depth_gate_still_passes(self):
        """NORMAL_DEPTH_UNCHANGED must account for the audited reduction rather than
        exempt the rows carrying it, or a genuinely silent depth change walks through."""
        sources = synthetic_sources()
        config = RunConfig(category="JEANS")
        result = run_v2_heuristic(sources, config, "CAP_RUN")
        alloc = result.datasets["allocation_options"]
        self.assertIn("SHORT_WINDOW_DEPTH_DELTA", alloc.columns)
        capped = alloc[alloc["SHORT_WINDOW_DEPTH_DELTA"] != 0]
        for _, row in capped.iterrows():
            self.assertEqual(len(str(row["WINDOW"]).split("-")), 4)
            self.assertEqual(int(row["EFFECTIVE_DEPTH"]),
                             int(sum(row[f"UNITS_{s}"] for s in SIZE_ORDER)))
        gates = validate_result(result, pd.DataFrame(), pd.DataFrame(), config, "CAP_RUN")
        for check in ("NORMAL_DEPTH_UNCHANGED", "ALLOCATED_UNITS_EQUAL_EFFECTIVE_DEPTH",
                      "WINDOW_SIZE_COMPLIANCE", "DEPTH_FALLBACK_HIERARCHY"):
            row = gates[gates["CHECK"] == check]
            self.assertEqual(row.iloc[0]["STATUS"], "PASS", check)


def short_window_sources(depth: int = 18, spec: CategorySpec = JEANS):
    """synthetic_sources narrowed so ONLY a four-size window can be built.

    XS and XXL are removed from warehouse stock, which makes every window containing
    them infeasible (build_size_curve needs >= 1 of each window size), so the curve falls
    through to S-M-L-XL and the short-window cap is the thing under test end to end.
    """
    sources = synthetic_sources(spec)
    sources["offline_ideal"]["DEPTH"] = depth
    sources["offline_ideal_v1"]["DEPTH"] = depth
    wh = sources["warehouse_stock"]
    wh["XS_UNITS"] = 0
    wh["XXL_UNITS"] = 0
    return sources


class ShortWindowDepthCapEndToEndTests(unittest.TestCase):
    """The cap firing through the whole pipeline, not just inside build_size_curve."""

    def _run(self, spec, category):
        sources = short_window_sources(18, spec)
        config = RunConfig(category=category)
        result = run_v2_heuristic(sources, config, f"CAP-{category}", spec=spec)
        return sources, config, result

    def test_jeans_at_depth_18_on_a_four_size_window_ships_15(self):
        _, config, result = self._run(JEANS, "JEANS")
        alloc = result.datasets["allocation_options"]
        self.assertTrue(len(alloc), "the fixture must allocate something to be a test")
        self.assertEqual(set(alloc["WINDOW"]), {"S-M-L-XL"})
        self.assertEqual(set(alloc["ORIGINAL_DEPTH"]), {18})
        self.assertEqual(set(alloc["EFFECTIVE_DEPTH"]), {15})
        self.assertEqual(set(alloc["SHORT_WINDOW_DEPTH_DELTA"]), {-3})
        self.assertEqual(result.metrics["options_capped_by_short_window"], len(alloc))
        self.assertEqual(result.metrics["units_removed_by_short_window_cap"], 3 * len(alloc))

    def test_trousers_at_depth_18_on_a_four_size_window_ships_12(self):
        _, config, result = self._run(TROUSERS, "TROUSERS")
        alloc = result.datasets["allocation_options"]
        self.assertTrue(len(alloc))
        self.assertEqual(set(alloc["EFFECTIVE_DEPTH"]), {12})
        self.assertEqual(set(alloc["SHORT_WINDOW_DEPTH_DELTA"]), {-6})

    def test_every_depth_gate_passes_while_the_cap_is_firing(self):
        """The point of the delta column: the gates must still be able to tell an audited
        reduction from the silent depth drift they exist to catch."""
        sources, config, result = self._run(JEANS, "JEANS")
        result = enrich_result(result, sources, config, "CAP-GATES", "2026-12-01T00:00:00+05:30")
        gates = result.datasets["validation_results"]
        failed = gates[gates["STATUS"] == "FAIL"]
        self.assertEqual(len(failed), 0, failed.to_dict("records"))

    def test_units_actually_shipped_match_the_capped_depth(self):
        """EFFECTIVE_DEPTH is a claim; allocation_units is what leaves the warehouse."""
        _, _, result = self._run(JEANS, "JEANS")
        alloc = result.datasets["allocation_options"]
        units = result.datasets["allocation_units"]
        self.assertEqual(int(units["ALLOCATED_QTY"].sum()), int(alloc["EFFECTIVE_DEPTH"].sum()))
        self.assertEqual(int(units["ALLOCATED_QTY"].sum()), 15 * len(alloc))

    def test_a_category_with_no_cap_table_keeps_the_full_depth(self):
        """How a category opts out, and proof the cap is spec-driven rather than global."""
        spec = replace(JEANS, short_window_depth_cap={})
        sources = short_window_sources(18, spec)
        result = run_v2_heuristic(sources, RunConfig(category="JEANS"), "NO_CAP", spec=spec)
        alloc = result.datasets["allocation_options"]
        self.assertTrue(len(alloc))
        self.assertEqual(set(alloc["EFFECTIVE_DEPTH"]), {18})
        self.assertEqual(set(alloc["SHORT_WINDOW_DEPTH_DELTA"]), {0})


class PrepackPackCountTests(unittest.TestCase):
    """Packs = closest multiple of six, TIES ROUNDING UP, then capped."""

    def test_rounding_is_to_the_nearest_six(self):
        for units, expected in ((0, 0), (2, 0), (3, 1), (5, 1), (6, 1), (8, 1), (9, 2), (12, 2), (15, 3)):
            self.assertEqual(_prepack_pack_count(units, 0), expected, units)

    def test_a_tie_rounds_up_not_to_even(self):
        """9 units is exactly 1.5 packs. Kanishk's rule is UP, which is also why the swap
        can ship more units than the loop allocated."""
        self.assertEqual(_prepack_pack_count(9, 0), 2)
        self.assertEqual(_prepack_pack_count(21, 0), 4)

    def test_the_cap_applies_after_rounding(self):
        self.assertEqual(_prepack_pack_count(30, 3), 3)
        self.assertEqual(_prepack_pack_count(30, 0), 5)

    def test_the_pack_ratio_is_the_registered_box(self):
        self.assertEqual(PREPACK_RATIO, {"S": 1, "M": 2, "L": 2, "XL": 1})
        self.assertEqual(PREPACK_UNITS_PER_PACK, 6)
        self.assertEqual(set(PREPACK_CORE), set(CORE_SIZES))


class PrepackSwapTests(unittest.TestCase):
    """The swap itself, moved inside the engine so it runs BEFORE the facility minimum."""

    SIZES = ("XS", "S", "M", "L", "XL", "XXL")
    SKU = "4BJE1234-01"

    def wms(self, rows, sp=100.0):
        """rows: (store, facility, sku, size, qty)."""
        return pd.DataFrame([
            {"BRANCH_CODE": s, "FACILITY": f, "SKU_GROUP": k, "SIZE": z,
             "ITEM_SKUCODE": f"{k}-{z}", "WAREHOUSE_LOCATION": "NORTH", "FIT": "STRAIGHT",
             "NEED_SLOT": 1, "WMS_FEASIBLE_QTY": q, "PLANNED_QTY": q,
             "STORE_SHORT_NAME": f"STORE{s}", "SP": sp}
            for s, f, k, z, q in rows])

    def units(self, wms):
        return (wms.groupby(["BRANCH_CODE", "FIT", "NEED_SLOT", "SKU_GROUP", "SIZE",
                             "WAREHOUSE_LOCATION"], as_index=False)["WMS_FEASIBLE_QTY"]
                .sum().rename(columns={"WMS_FEASIBLE_QTY": "ALLOCATED_QTY"}))

    def sources(self, skus, facility="SAPL-NORTH-TAURU", codes_per_sku=5):
        rows = [{"ITEM_SKUCODE": f"PP6-{sku}-{i:03d}", "FACILITY": facility, "INVENTORY": 1}
                for sku in skus for i in range(1, codes_per_sku + 1)]
        # A loose row alongside, to prove the PP prefix is what selects the pool.
        rows += [{"ITEM_SKUCODE": f"{sku}-32", "FACILITY": facility, "INVENTORY": 1} for sku in skus]
        return {"unicommerce": pd.DataFrame(rows)}

    def store_info(self, branches=("1", "2"), zone="NORTH"):
        return pd.DataFrame([{"BRANCH_CODE": b, "STORE_NAME": f"Store {b}", "ZONE": zone,
                              "TARGET_RANK": i + 1} for i, b in enumerate(branches)])

    def swap(self, wms, **cfg):
        config = RunConfig(category="JEANS", enable_prepack_swap=True, **cfg).normalized()
        return apply_prepack_swap(wms, self.units(wms), self.sources([self.SKU]), config,
                                  "PP", JEANS, store_info=self.store_info())

    def test_a_full_core_curve_becomes_packs_and_the_loose_rows_go(self):
        """Topwear fresh rule (2026-12-17): exactly 2 packs + XS1 + XXL1. S/M/L/XL rows go."""
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q) for z, q in (("XS", 1), ("S", 2), ("M", 4), ("L", 4), ("XL", 2), ("XXL", 1))]
        kept, units, frames, metrics, sizes, pack_units = self.swap(self.wms(rows))
        self.assertEqual(metrics["prepack_packs_allocated"], 2)
        self.assertEqual(metrics["prepack_units_allocated"], 12)
        self.assertEqual(sorted(kept["SIZE"]), ["XS", "XXL"])
        self.assertEqual(int(kept["WMS_FEASIBLE_QTY"].sum()), 2)
        self.assertEqual(sizes[("1", self.SKU)], PREPACK_CORE)
        self.assertEqual(pack_units[("1", self.SKU)], 12)

    def test_fresh_needs_a_loose_xs_and_xxl_or_gets_no_packs(self):
        """Complete set or no pack line: without the XS / XXL the pack lacks, stay loose."""
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("S", 2), ("M", 4), ("L", 4), ("XL", 2))]
        wms = self.wms(rows)
        kept, _, _, metrics, _, _ = self.swap(wms)
        self.assertEqual(metrics["prepack_packs_allocated"], 0)
        self.assertEqual(int(kept["WMS_FEASIBLE_QTY"].sum()), 12)

    def test_fresh_cuts_extra_xs_and_xxl_to_one_each(self):
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("XS", 2), ("S", 3), ("M", 4), ("L", 4), ("XL", 3), ("XXL", 2))]
        kept, units, _, metrics, _, _ = self.swap(self.wms(rows))
        self.assertEqual(metrics["prepack_packs_allocated"], 2)
        self.assertEqual(dict(zip(kept["SIZE"], kept["WMS_FEASIBLE_QTY"])), {"XS": 1, "XXL": 1})
        self.assertEqual(int(units["ALLOCATED_QTY"].sum()), 2)
    def test_xs_and_xxl_are_never_removed(self):
        """The standing rule. A pack carries S/M/L/XL only; the edges stay loose."""
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("XS", 1), ("S", 2), ("M", 4), ("L", 4), ("XL", 2), ("XXL", 1))]
        wms = self.wms(rows)
        kept, units, frames, metrics, sizes, pack_units = self.swap(wms)
        self.assertEqual(set(kept["SIZE"]), {"XS", "XXL"})
        self.assertEqual(int(kept["WMS_FEASIBLE_QTY"].sum()), 2)

    def test_packs_never_enter_the_wms_frame(self):
        """Decision 3: the codes are a separate sheet. This is also what makes the
        facility minimum downstream see loose units only, with no special case."""
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("S", 2), ("M", 4), ("L", 4), ("XL", 2))]
        kept, units, frames, metrics, _, _ = self.swap(self.wms(rows))
        self.assertFalse(kept["ITEM_SKUCODE"].astype(str).str.startswith("PP").any())
        self.assertTrue(frames["prepack_allocation"]["ITEM_SKUCODE"].str.startswith("PP").all())

    def test_fresh_is_exactly_two_packs_whatever_the_depth(self):
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("XS", 1), ("S", 5), ("M", 10), ("L", 10), ("XL", 5), ("XXL", 1))]
        _, _, _, metrics, _, _ = self.swap(self.wms(rows), prepack_cap=3)
        self.assertEqual(metrics["prepack_packs_allocated"], 2)
    def test_cp_per_pack_is_the_loose_price_times_six(self):
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q) for z, q in (("XS", 1), ("S", 2), ("M", 4), ("L", 4), ("XL", 2), ("XXL", 1))]
        _, _, frames, _, _, _ = self.swap(self.wms(rows, sp=250.0))
        self.assertEqual(list(frames["prepack_allocation"]["CP"]), [1500.0, 1500.0])
    def test_a_used_code_is_never_handed_out_again(self):
        """The register rule. The engine takes the codes as data; the runner owns the file."""
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("S", 1), ("M", 2), ("L", 2), ("XL", 1))]
        used = [f"PP6-{self.SKU}-{i:03d}" for i in range(1, 6)]
        _, _, frames, metrics, _, _ = self.swap(self.wms(rows), prepack_used_codes=used)
        self.assertEqual(metrics["prepack_packs_allocated"], 0)
        self.assertEqual(metrics["prepack_codes_usable"], 0)

    def test_short_stock_serves_by_target_rank_and_leaves_the_rest_loose(self):
        """Rank 1 first. Fresh is strictly 2 packs, so with 3 codes store 2 gets none and
        keeps its whole loose line."""
        rows = []
        for store in ("1", "2"):
            rows += [(store, "SAPL-NORTH-TAURU", self.SKU, z, q) for z, q in (("XS", 1), ("S", 2), ("M", 4), ("L", 4), ("XL", 2), ("XXL", 1))]
        wms = self.wms(rows)
        config = RunConfig(category="JEANS", enable_prepack_swap=True).normalized()
        kept, units, frames, metrics, sizes, _ = apply_prepack_swap(
            wms, self.units(wms), self.sources([self.SKU], codes_per_sku=3), config, "PP",
            JEANS, store_info=self.store_info())
        self.assertEqual(metrics["prepack_packs_allocated"], 2)
        by_store = frames["prepack_allocation"].groupby("BRANCH_CODE").size().to_dict()
        self.assertEqual(by_store, {"1": 2})
        self.assertEqual(int(kept.loc[kept["BRANCH_CODE"] == "2", "WMS_FEASIBLE_QTY"].sum()), 14)
    def test_a_line_with_no_available_code_is_left_completely_untouched(self):
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("S", 2), ("M", 4), ("L", 4), ("XL", 2))]
        wms = self.wms(rows)
        config = RunConfig(category="JEANS", enable_prepack_swap=True).normalized()
        kept, units, frames, metrics, _, _ = apply_prepack_swap(
            wms, self.units(wms), {"unicommerce": pd.DataFrame(
                [{"ITEM_SKUCODE": "PP6-OTHER-99-001", "FACILITY": "SAPL-NORTH-TAURU", "INVENTORY": 1}])},
            config, "PP", JEANS, store_info=self.store_info())
        pd.testing.assert_frame_equal(kept.reset_index(drop=True), wms.reset_index(drop=True))
        self.assertEqual(metrics["prepack_packs_allocated"], 0)

    def test_out_of_stock_and_wrong_facility_codes_are_not_used(self):
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("S", 1), ("M", 2), ("L", 2), ("XL", 1))]
        wms = self.wms(rows)
        uni = pd.DataFrame([
            {"ITEM_SKUCODE": f"PP6-{self.SKU}-{i:03d}", "FACILITY": "SAPL-NORTH-TAURU", "INVENTORY": 0} for i in range(1, 4)
        ] + [
            {"ITEM_SKUCODE": f"PP6-{self.SKU}-{i:03d}", "FACILITY": "SAPL-WH2", "INVENTORY": 1} for i in range(4, 7)
        ])
        config = RunConfig(category="JEANS", enable_prepack_swap=True,
                           prepack_facilities=["SAPL-NORTH-TAURU"]).normalized()
        _, _, _, metrics, _, _ = apply_prepack_swap(wms, self.units(wms), {"unicommerce": uni},
                                                    config, "PP", JEANS,
                                                    store_info=self.store_info())
        self.assertEqual(metrics["prepack_packs_allocated"], 0,
                         "INVENTORY=0 and an out-of-scope facility are both unusable")

    def test_allocation_units_follows_the_wms_cut(self):
        """The two frames must agree or WMS_PLANNED_RECONCILIATION breaks."""
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q) for z, q in (("XS", 1), ("S", 2), ("M", 4), ("L", 4), ("XL", 2), ("XXL", 1))]
        wms = self.wms(rows)
        kept, units, _, _, _, _ = self.swap(wms)
        self.assertEqual(int(units["ALLOCATED_QTY"].sum()), int(kept["WMS_FEASIBLE_QTY"].sum()))
        self.assertEqual(set(units["SIZE"]), {"XS", "XXL"})
    def test_the_rounding_overshoot_is_measured_not_hidden(self):
        """9 core units become 2 packs = 12 units: 3 units the loop never allocated."""
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("XS", 1), ("S", 2), ("M", 3), ("L", 3), ("XL", 1), ("XXL", 1))]
        _, _, _, metrics, _, _ = self.swap(self.wms(rows))
        self.assertEqual(metrics["prepack_packs_allocated"], 2)
        self.assertEqual(metrics["prepack_loose_units_released"], 9)
        self.assertEqual(metrics["prepack_rounding_overshoot_units"], 3)

    def test_only_codes_at_a_known_depth_are_used(self):
        """PP4 / PP16 contents are not defined for bottomwear: never shipped as 6 units."""
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("XS", 1), ("S", 2), ("M", 4), ("L", 4), ("XL", 2), ("XXL", 1))]
        wms = self.wms(rows)
        uni = pd.DataFrame([{"ITEM_SKUCODE": f"PP4-{self.SKU}-{i:03d}", "FACILITY": "SAPL-NORTH-TAURU",
                             "INVENTORY": 1} for i in range(1, 5)])
        config = RunConfig(category="JEANS", enable_prepack_swap=True).normalized()
        _, _, _, metrics, _, _ = apply_prepack_swap(wms, self.units(wms), {"unicommerce": uni}, config,
                                                    "PP", JEANS, store_info=self.store_info())
        self.assertEqual(metrics["prepack_packs_allocated"], 0)
        self.assertEqual(metrics["prepack_codes_unknown_depth"], 4)

    def test_a_code_reading_inventory_two_is_usable(self):
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("XS", 1), ("S", 2), ("M", 4), ("L", 4), ("XL", 2), ("XXL", 1))]
        wms = self.wms(rows)
        uni = pd.DataFrame([{"ITEM_SKUCODE": f"PP6-{self.SKU}-{i:03d}", "FACILITY": "SAPL-NORTH-TAURU",
                             "INVENTORY": 2} for i in range(1, 3)])
        config = RunConfig(category="JEANS", enable_prepack_swap=True).normalized()
        _, _, _, metrics, _, _ = apply_prepack_swap(wms, self.units(wms), {"unicommerce": uni}, config,
                                                    "PP", JEANS, store_info=self.store_info())
        self.assertEqual(metrics["prepack_packs_allocated"], 2)

    def test_packs_come_from_the_stores_own_zone_only(self):
        """A South store is never sent a North code -- it would land on a separate SO."""
        rows = [("1", "SAPL-WH2", self.SKU, z, q)
                for z, q in (("XS", 1), ("S", 2), ("M", 4), ("L", 4), ("XL", 2), ("XXL", 1))]
        wms = self.wms(rows)
        config = RunConfig(category="JEANS", enable_prepack_swap=True).normalized()
        _, _, frames, metrics, _, _ = apply_prepack_swap(
            wms, self.units(wms), self.sources([self.SKU], facility="SAPL-NORTH-TAURU"), config, "PP",
            JEANS, store_info=self.store_info(zone="SOUTH"))
        self.assertEqual(metrics["prepack_packs_allocated"], 0)
        _, _, frames, metrics, _, _ = apply_prepack_swap(
            wms, self.units(wms), self.sources([self.SKU], facility="SAPL-WH2"), config, "PP",
            JEANS, store_info=self.store_info(zone="SOUTH"))
        self.assertEqual(set(frames["prepack_allocation"]["FACILITY"]), {"SAPL-WH2"})

    def test_master_prepack_sets_cap_the_codes_per_zone(self):
        """topwear: sendable = min(AV_MASTER PREPACK_SETS, live codes at PREPACK_DEPTH)."""
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("XS", 1), ("S", 2), ("M", 4), ("L", 4), ("XL", 2), ("XXL", 1))]
        wms = self.wms(rows)
        src = self.sources([self.SKU])
        config = RunConfig(category="JEANS", enable_prepack_swap=True).normalized()
        for sets, depth, packs in ((1, 6, 0), (2, 6, 2), (5, 12, 0)):
            src["warehouse_stock"] = pd.DataFrame([{"SKU_GROUP": self.SKU, "WAREHOUSE_LOCATION": "NORTH",
                                                    "PREPACK_SETS": sets, "PREPACK_DEPTH": depth}])
            _, _, _, metrics, _, _ = apply_prepack_swap(wms, self.units(wms), src, config, "PP", JEANS,
                                                        store_info=self.store_info())
            self.assertEqual(metrics["prepack_packs_allocated"], packs, (sets, depth))

    def test_rpl_pack_count_follows_the_store_replen_prepack_rule(self):
        r = PREPACK_RATIO
        self.assertEqual(rpl_pack_count({"S": 1, "M": 2, "L": 2, "XL": 1}, r, 5, 6), 1)
        self.assertEqual(rpl_pack_count({"S": 2, "M": 3, "L": 3, "XL": 1}, r, 5, 6), 2)
        self.assertEqual(rpl_pack_count({"S": 1, "M": 5, "L": 2, "XL": 1}, r, 5, 6), 2,
                         "+1 for a size needing 5+, but never above 2")
        self.assertEqual(rpl_pack_count({"S": 3, "M": 6, "L": 6, "XL": 3}, r, 1, 6), 1, "only 1 available")
        self.assertEqual(rpl_pack_count({"S": 0, "M": 0, "L": 0, "XL": 0}, r, 5, 6), 0)

    def test_rpl_mode_keeps_the_loose_above_the_packs_and_the_edges(self):
        rows = [("1", "SAPL-NORTH-TAURU", self.SKU, z, q)
                for z, q in (("XS", 2), ("S", 2), ("M", 5), ("L", 3), ("XL", 1), ("XXL", 1))]
        wms = self.wms(rows)
        config = RunConfig(category="JEANS", enable_prepack_swap=True).normalized()
        kept, _, frames, metrics, _, _ = apply_prepack_swap(
            wms, self.units(wms), self.sources([self.SKU]), config, "PP", JEANS,
            store_info=self.store_info(), mode="RPL")
        self.assertEqual(metrics["prepack_packs_allocated"], 2)
        left = dict(zip(kept["SIZE"], kept["WMS_FEASIBLE_QTY"]))
        self.assertEqual(left, {"XS": 2, "M": 1, "XXL": 1})   # M 5 - 4 packed; S/L/XL fully packed
    def test_disabled_by_default(self):
        self.assertFalse(RunConfig().enable_prepack_swap)
        self.assertEqual(RunConfig().prepack_cap, 3)

    def test_run_config_normalized_carries_the_prepack_fields(self):
        cfg = RunConfig(enable_prepack_swap=True, prepack_cap=2,
                        prepack_facilities=["sapl-wh2"], prepack_used_codes=["pp1-a-1-x"]).normalized()
        self.assertTrue(cfg.enable_prepack_swap)
        self.assertEqual(cfg.prepack_cap, 2)
        self.assertEqual(cfg.prepack_facilities, ("SAPL-WH2",))
        self.assertEqual(cfg.prepack_used_codes, ("PP1-A-1-X",))


class PrepackFacilityMinimumInteractionTests(unittest.TestCase):
    """Decisions 2 and 4: the minimum sees loose units only, but the window test counts
    the sizes a pack delivers."""

    def test_fifteen_or_more_loose_units_is_fine_whatever_is_packed(self):
        """Kanishk, 2026-12-01: "if from one wh the loose units to one store is 15 or
        greater and still xs/xxl sizes are going then no issue bcz other size in
        prepacks." The unit test is on LOOSE units alone."""
        rows = [{"BRANCH_CODE": "1", "FACILITY": "WH1", "SKU_GROUP": "A", "SIZE": z,
                 "ITEM_SKUCODE": f"A-{z}", "WAREHOUSE_LOCATION": "NORTH", "FIT": "STRAIGHT",
                 "NEED_SLOT": 1, "WMS_FEASIBLE_QTY": 8, "PLANNED_QTY": 8}
                for z in ("XS", "XXL")]                      # 16 loose units
        wms = pd.DataFrame(rows)
        units = (wms.groupby(["BRANCH_CODE", "FIT", "NEED_SLOT", "SKU_GROUP", "SIZE",
                              "WAREHOUSE_LOCATION"], as_index=False)["WMS_FEASIBLE_QTY"]
                 .sum().rename(columns={"WMS_FEASIBLE_QTY": "ALLOCATED_QTY"}))
        kept, _, audit, _ = apply_facility_minimum_order(
            wms, units, {}, "T", JEANS, prepack_sizes={("1", "A"): CORE_SIZES})
        self.assertEqual(len(kept), 2, "16 loose units clears the minimum, nothing is touched")
        self.assertEqual(len(audit), 0)

    def test_below_fifteen_the_pack_sizes_still_stop_the_cascade(self):
        """Trimming happens on the loose units, but "keeping in consideration that 4
        sizes have gone in prepack": the window survives on the pack, so the trim stays
        Case 1 and does not pull this SKU out of the store's other facilities."""
        rows = [{"BRANCH_CODE": "1", "FACILITY": f, "SKU_GROUP": "A", "SIZE": z,
                 "ITEM_SKUCODE": f"A-{z}", "WAREHOUSE_LOCATION": "NORTH", "FIT": "STRAIGHT",
                 "NEED_SLOT": 1, "WMS_FEASIBLE_QTY": q, "PLANNED_QTY": q}
                for f, z, q in (("WH1", "XS", 1), ("WH1", "XXL", 1),     # 2 units: short
                                ("WH2", "XS", 20), ("WH2", "XXL", 20))]  # 40 units: fine
        wms = pd.DataFrame(rows)
        units = (wms.groupby(["BRANCH_CODE", "FIT", "NEED_SLOT", "SKU_GROUP", "SIZE",
                              "WAREHOUSE_LOCATION"], as_index=False)["WMS_FEASIBLE_QTY"]
                 .sum().rename(columns={"WMS_FEASIBLE_QTY": "ALLOCATED_QTY"}))
        kept, _, audit, metrics = apply_facility_minimum_order(
            wms, units, {}, "T", JEANS, prepack_sizes={("1", "A"): CORE_SIZES})
        self.assertEqual(set(kept["FACILITY"]), {"WH2"}, "only the short facility is trimmed")
        self.assertEqual(metrics["units_trimmed_cascade"], 0,
                         "the pack covers S/M/L/XL, so no approved window is broken")
        self.assertEqual(list(audit["ACTION"]), ["TRIMMED_CASE1"])

    def test_a_pack_completes_the_window_so_the_edges_survive_the_cascade(self):
        """Without the prepack_sizes map the store reads as holding XS and XXL alone, no
        approved window survives, and the cascade trims the very rows the pack completes."""
        rows = [{"BRANCH_CODE": "1", "FACILITY": "WH1", "SKU_GROUP": "A", "SIZE": z,
                 "ITEM_SKUCODE": f"A-{z}", "WAREHOUSE_LOCATION": "NORTH", "FIT": "STRAIGHT",
                 "NEED_SLOT": 1, "WMS_FEASIBLE_QTY": 8, "PLANNED_QTY": 8}
                for z in ("XS", "XXL")]
        wms = pd.DataFrame(rows)
        units = (wms.groupby(["BRANCH_CODE", "FIT", "NEED_SLOT", "SKU_GROUP", "SIZE",
                              "WAREHOUSE_LOCATION"], as_index=False)["WMS_FEASIBLE_QTY"]
                 .sum().rename(columns={"WMS_FEASIBLE_QTY": "ALLOCATED_QTY"}))
        # 16 loose units: above the minimum, so nothing is trimmed for being small. The
        # question under test is purely whether the window survives.
        kept, _, _, _ = apply_facility_minimum_order(
            wms, units, {}, "T", JEANS, prepack_sizes={("1", "A"): CORE_SIZES})
        self.assertEqual(len(kept), 2)
        self.assertTrue(_window_survives(set(kept["SIZE"]) | set(CORE_SIZES)))

    def test_window_survival_respects_the_runs_own_window_selection(self):
        """A run that excluded a window must not be rescued by it inside the cascade."""
        self.assertTrue(_window_survives(("S", "M", "L", "XL")))
        self.assertFalse(_window_survives(("S", "M", "L", "XL"),
                                          resolve_allowed_windows(excluded=["S-M-L-XL"])))

    def test_window_survival_with_a_pack_plus_loose_edges_is_the_full_six(self):
        """Kanishk's example: a pack plus loose XS and XXL means all six sizes ship."""
        self.assertTrue(_window_survives(set(CORE_SIZES) | {"XS", "XXL"},
                                         (tuple(SIZE_ORDER),)))


def prepack_sources(depth: int = 12, codes_per_sku: int = 6, spec: CategorySpec = JEANS):
    """synthetic_sources with prepack codes in the Unicommerce table for both warehouse
    SKUs, so the in-engine swap has a pool to draw from end to end."""
    sources = synthetic_sources(spec)
    sources["offline_ideal"]["DEPTH"] = depth
    sources["offline_ideal_v1"]["DEPTH"] = depth
    uni = sources["unicommerce"]
    extra = []
    for sku, facility in (("SKU-BLUE-01", "SAPL-NORTH-TAURU"), ("SKU-GREY-01", "SAPL-WH2")):
        for i in range(1, codes_per_sku + 1):
            extra.append({"CATEGORY_NAME": spec.category, "FACILITY": facility,
                          "ITEM_SKUCODE": f"PP6-{sku}-{i:03d}", "COLOR": "Blue",
                          "INVENTORY": 1, "COST_PRICE": 600})
    sources["unicommerce"] = pd.concat([uni, pd.DataFrame(extra)], ignore_index=True)
    return sources


class PrepackSwapEndToEndTests(unittest.TestCase):
    """The swap inside enrich_result: after WMS mapping, before the facility minimum."""

    AS_OF = "2026-12-01T00:00:00+05:30"

    def _run(self, **cfg):
        sources = prepack_sources()
        config = RunConfig(category="JEANS", enable_prepack_swap=True, **cfg)
        result = run_v2_heuristic(sources, config, "PP-E2E")
        return sources, config, enrich_result(result, sources, config, "PP-E2E", self.AS_OF)

    def test_the_swap_runs_and_emits_its_own_dataset(self):
        _, _, result = self._run()
        self.assertIn("prepack_allocation", result.datasets)
        frame = result.datasets["prepack_allocation"]
        self.assertTrue(len(frame))
        self.assertTrue(frame["ITEM_SKUCODE"].str.startswith("PP").all())
        self.assertEqual(set(frame["QTY"]), {1}, "one row per pack, qty 1")
        self.assertGreater(result.metrics["prepack_packs_allocated"], 0)

    def test_every_gate_passes_with_the_swap_on(self):
        """Hard rule 4: official output is blocked when any gate fails, so the swap is
        only usable if it leaves every identity intact."""
        _, _, result = self._run()
        gates = result.datasets["validation_results"]
        failed = gates[gates["STATUS"] == "FAIL"]
        self.assertEqual(len(failed), 0, failed.to_dict("records"))

    def test_packs_stay_out_of_the_wms_file(self):
        _, _, result = self._run()
        wms = result.datasets["wms_mapping"]
        self.assertFalse(wms["ITEM_SKUCODE"].astype(str).str.startswith("PP").any())

    def test_effective_depth_still_counts_the_pack_units(self):
        """A store that received a 12-unit pack plus 2 loose units must not read as 2."""
        _, _, result = self._run()
        alloc = result.datasets["allocation_options"]
        packed = alloc[alloc["PREPACK_UNITS"] > 0]
        self.assertTrue(len(packed), "the fixture must pack something")
        for _, row in packed.iterrows():
            loose = sum(int(row[f"UNITS_{s}"]) for s in SIZE_ORDER)
            self.assertEqual(int(row["EFFECTIVE_DEPTH"]), loose + int(row["PREPACK_UNITS"]))

    def test_the_run_is_byte_identical_when_the_swap_is_off(self):
        """Opt-in means opt-in: the default path must be untouched by any of this."""
        sources = prepack_sources()
        config = RunConfig(category="JEANS")
        result = enrich_result(run_v2_heuristic(sources, config, "OFF"), sources, config,
                               "OFF", self.AS_OF)
        self.assertNotIn("prepack_allocation", result.datasets)
        self.assertNotIn("prepack_packs_allocated", result.metrics)
        wms = result.datasets["wms_mapping"]
        self.assertTrue(len(wms))

    def test_pack_units_count_in_the_minimum_at_their_depth(self):
        """Topwear rule (2026-12-17), superseding 2026-12-01's loose-only count: a pack
        counts as its 6 units. Here loose XS+XXL (2) + 2 packs (12) = 14: above the top-up
        floor of 10, so the order is topped up to 15 instead of the loose being trimmed
        (it was trimmed as a "2-unit order" before)."""
        _, _, result = self._run()
        self.assertTrue(len(result.datasets["prepack_allocation"]))
        audit = result.datasets["wms_minimum_order_audit"]
        self.assertEqual(set(audit["ACTION"]), {"TOPPED_UP"})
        self.assertEqual(int(audit["UNITS_BEFORE"].max()), 14)
        self.assertEqual(int(audit["UNITS_AFTER"].max()), 15)
    def test_packs_are_never_trimmed_even_when_the_loose_order_is(self):
        """Indivisible. The loose rows went; the packs stand."""
        _, _, result = self._run()
        self.assertEqual(len(result.datasets["prepack_allocation"]),
                         int(result.metrics["prepack_packs_allocated"]))
        self.assertGreater(int(result.metrics["prepack_units_allocated"]), 0)

    def test_a_code_in_stock_from_an_earlier_run_is_reused(self):
        """Kanishk, 2026-12-01: the register records, the FRESH PULL decides. A code
        handed out days ago that still reads INVENTORY = 1 was never dispatched."""
        _, _, baseline = self._run()
        handed_out = list(baseline.datasets["prepack_allocation"]["ITEM_SKUCODE"])
        old = {code: "2026-11-20T10:00:00+05:30" for code in handed_out}
        _, _, second = self._run(prepack_code_last_used=old)
        reused = set(second.datasets["prepack_allocation"]["ITEM_SKUCODE"]) & set(handed_out)
        self.assertTrue(reused, "a week-old code still in stock must come back into the pool")
        self.assertEqual(second.metrics["prepack_codes_held_back_recent"], 0)

    def test_a_code_used_within_24_hours_is_held_back(self):
        """The safety margin: the pull may not yet reflect an order placed hours ago."""
        _, _, baseline = self._run()
        handed_out = list(baseline.datasets["prepack_allocation"]["ITEM_SKUCODE"])
        recent = {code: "2026-12-01T00:00:00+05:30" for code in handed_out}
        _, _, second = self._run(prepack_code_last_used=recent)
        reused = set(second.datasets.get("prepack_allocation", pd.DataFrame(
            columns=["ITEM_SKUCODE"]))["ITEM_SKUCODE"]) & set(handed_out)
        self.assertEqual(reused, set())
        self.assertEqual(second.metrics["prepack_codes_held_back_recent"], len(handed_out))

    def test_every_pack_row_carries_the_timestamp_the_register_needs(self):
        _, _, result = self._run()
        frame = result.datasets["prepack_allocation"]
        self.assertIn("USED_AT", frame.columns)
        self.assertTrue(frame["USED_AT"].astype(bool).all())
        self.assertEqual(set(frame["USED_AT"]), {pd.Timestamp(self.AS_OF).isoformat()})

    def test_used_codes_are_honoured_end_to_end(self):
        _, _, baseline = self._run()
        handed_out = list(baseline.datasets["prepack_allocation"]["ITEM_SKUCODE"])
        _, _, second = self._run(prepack_used_codes=handed_out)
        reused = set(second.datasets.get("prepack_allocation", pd.DataFrame(
            columns=["ITEM_SKUCODE"]))["ITEM_SKUCODE"]) & set(handed_out)
        self.assertEqual(reused, set(), "a registered code must never be handed out twice")

    def test_stock_conservation_holds_after_the_swap(self):
        """Loose units pulled out of a line stay in the warehouse; pack units draw on the
        PP codes' own inventory, which is not in the planning catalogue. Both sides have
        to reconcile or STOCK_CONSERVATION reports a phantom imbalance."""
        _, _, result = self._run()
        gates = result.datasets["validation_results"]
        for check in ("STOCK_CONSERVATION", "NO_NEGATIVE_STOCK"):
            row = gates[gates["CHECK"] == check]
            self.assertEqual(row.iloc[0]["STATUS"], "PASS", check)

    def test_prepack_sku_resolution_does_not_assume_a_code_shape(self):
        """SKU-BLUE-01 does not match the old ^PP\\d+-([A-Z0-9]+-\\d+)- regex, which would
        have dropped it from the swap silently. Matching the run's own groups does not."""
        _, _, result = self._run()
        self.assertIn("SKU-BLUE-01", set(result.datasets["prepack_allocation"]["SKU_GROUP"]))
