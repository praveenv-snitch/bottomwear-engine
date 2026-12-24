import ast
import unittest
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import SIZE_ORDER, SIZE_WINDOWS, RunConfig, build_size_curve, freeze_sources
from bottomwear_rpl_engine import (
    ORDER_TYPE_RPL, RPL_MAX_HELD, RPL_SIZE_CAP, build_topup_curve, is_full_size, need_by_size, need_units, pareto_rank, depth_ladder, enrich_rpl_result, held_col, is_cut_size,
    cap_to_depth, late_jit_by_size, run_replenishment, score_priority,
)
from test_bottomwear_v2 import synthetic_sources

JIT = {f"JIT_{'2XL' if s == 'XXL' else s}_UNITS": 0 for s in SIZE_ORDER}
RATIO = {"XS": 2, "S": 6, "M": 8, "L": 8, "XL": 4, "XXL": 2}


def units(**sizes):
    return {f"{s}_UNITS": sizes.get(s, 0) for s in SIZE_ORDER}


def master_row(branch, sku, sales=(5, 8, 12), **sizes):
    store, zone = {"1": ("Alpha", "NORTH"), "2": ("Beta", "SOUTH")}[branch]
    held = sum(sizes.values())
    return {"BRANCH_CODE": branch, "MARKETPLACE_MAPPED": store, "STATE": zone, "SKU_GROUP": sku, "COLOR": "Blue",
            "BASE_STOCK": 120, "NEW_CATEGORY": "JEANS", "INVENTORY": held, "JIT_QTY": 0,
            "SALES_LAST_7_DAYS": sales[0], "SALES_LAST_15_DAYS": sales[1], "SALES_LAST_30_DAYS": sales[2],
            **units(**sizes), **JIT}


def rpl_sources(wh=None, extra_master=(), extra_sales=()):
    """Two stores both thin on EXIST1-01 (4 and 2 held), one NORTH warehouse holding it.

    Store 1 sells it faster, so it ranks first for the SKU. Depth 18 (ladder 18 -> 15 -> 12).
    """
    src = synthetic_sources()
    src["offline_ideal"]["DEPTH"] = 18
    src["offline_master"] = pd.DataFrame([master_row("1", "EXIST1-01", M=1, L=2, XL=1),
                                          master_row("2", "EXIST1-01", sales=(1, 2, 3), M=1, L=1),
                                          *extra_master])
    wh = wh or {s: 10 for s in SIZE_ORDER}
    src["warehouse_stock"] = pd.concat([src["warehouse_stock"], pd.DataFrame([{
        "SKU_GROUP": "EXIST1-01", "FIT": "Baggy Fit", "ALLOCATION_STATUS": "Fresh", "WAREHOUSE_LOCATION": "NORTH",
        "LIVE_DATE": "2026-08-01", "COLOR": "Blue", **units(**wh)}])], ignore_index=True)
    src["unicommerce"] = pd.concat([src["unicommerce"], pd.DataFrame([
        {"CATEGORY_NAME": "JEANS", "FACILITY": "SAPL-NORTH-TAURU", "ITEM_SKUCODE": f"EXIST1-01-{code}",
         "COLOR": "Blue", "INVENTORY": 50, "COST_PRICE": 100} for code in (28, 30, 32, 34, 36, 38)])], ignore_index=True)
    if extra_sales:
        src["sales_history"] = pd.concat([src["sales_history"], pd.DataFrame(list(extra_sales))], ignore_index=True)
    frozen, _ = freeze_sources(src)
    return frozen


# The pareto / need-days / full-size rules (2026-12-23) have their own tests in EligibilityRuleTests;
# the older tests measure the loop without them, as it was built.
RULES_OFF = {"pareto_pct": None, "need_days": None, "require_full_size": False}


def run(sources, facility_minimum=False, allow_cross_zone=True, rules=False, **kwargs):
    # Most tests check the allocation loop itself; the facility minimum has its own tests below.
    # The fixtures were written when cross-zone was always on, so it stays on here; the
    # own-zone default has its own test.
    if not rules:
        kwargs = {**RULES_OFF, **kwargs}
    config = RunConfig(allow_cross_zone=allow_cross_zone)
    return enrich_rpl_result(run_replenishment(sources, config, "T", **kwargs), sources, config, "T",
                             facility_minimum=facility_minimum)


class TopupCurveTests(unittest.TestCase):
    def test_depth_ladder_allows_two_steps(self):
        self.assertEqual(depth_ladder(24), (24, 18, 15))
        self.assertEqual(depth_ladder(18), (18, 15, 12))
        self.assertEqual(depth_ladder(15), (15, 12))
        self.assertEqual(depth_ladder(12), (12,))

    def test_target_is_the_fresh_curve_and_only_the_gap_is_sent(self):
        held = {"M": 1, "L": 2, "XL": 1}
        result = build_topup_curve(held, {s: 99 for s in SIZE_ORDER}, RATIO, 18, historical_units=30)
        fresh = build_size_curve({s: 99 for s in SIZE_ORDER}, RATIO, 18, [SIZE_WINDOWS[0]], historical_units=30)
        self.assertTrue(result.feasible)
        self.assertEqual(result.target, fresh.allocation)
        self.assertEqual(result.send, {s: max(fresh.allocation[s] - held.get(s, 0), 0) for s in SIZE_ORDER})

    def test_overstocked_size_is_not_clawed_back(self):
        result = build_topup_curve({"L": 7}, {s: 99 for s in SIZE_ORDER}, RATIO, 18, historical_units=30)
        self.assertEqual(result.send["L"], 0)
        self.assertGreater(sum(result.send.values()), 0)
        self.assertTrue(all(v >= 0 for v in result.send.values()))

    def test_narrower_window_when_a_size_is_absent_everywhere(self):
        avail = {s: 99 for s in SIZE_ORDER} | {"XS": 0}
        result = build_topup_curve({"M": 1}, avail, RATIO, 18, historical_units=30)
        self.assertTrue(result.feasible)
        self.assertEqual(result.window, ("S", "M", "L", "XL", "XXL"))
        self.assertEqual(result.send["XS"], 0)

    def test_a_size_the_store_holds_needs_no_warehouse_stock(self):
        # The store already holds XS and the target asks for only 1, so 0 XS in the warehouse is fine.
        avail = {s: 99 for s in SIZE_ORDER} | {"XS": 0}
        result = build_topup_curve({"XS": 1, "M": 1}, avail, RATIO, 18, historical_units=30)
        self.assertEqual(result.window, SIZE_WINDOWS[0])

    def test_failure_codes_name_the_best_window(self):
        dead = build_topup_curve({}, {"L": 99, "XL": 99}, RATIO, 18, historical_units=30)
        self.assertEqual(dead.failure_code, "MISSING_MANDATORY_SIZE")
        thin = build_topup_curve({}, {s: 1 for s in SIZE_ORDER}, RATIO, 18, historical_units=30)
        self.assertEqual(thin.failure_code, "RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE")


class ReplenishmentRunTests(unittest.TestCase):
    def test_end_to_end_gates_pass_and_output_is_rpl_without_facility_minimum(self):
        result = run(rpl_sources())
        gates = result.datasets["validation_results"]
        self.assertTrue(gates["STATUS"].eq("PASS").all(), gates[gates["STATUS"].ne("PASS")].to_dict("records"))
        alloc = result.datasets["allocation_options"]
        self.assertEqual(set(alloc["BRANCH_CODE"]), {"1", "2"})
        order = result.datasets["wms_order"]
        self.assertTrue(order["ORDER_TYPE"].eq(ORDER_TYPE_RPL).all())
        self.assertEqual(int(order["Qty"].sum()), int(alloc["TOTAL_UNITS"].sum()))
        # No 15-unit minimum: store 1 holds 4, so its depth-18 top-up is 14 units and is still released.
        self.assertEqual(int(alloc.set_index("BRANCH_CODE").loc["1", "TOTAL_UNITS"]), 14)
        self.assertNotIn("wms_minimum_order_audit", result.datasets)

    def test_post_replenishment_store_covers_the_window(self):
        alloc = run(rpl_sources()).datasets["allocation_options"]
        for row in alloc.to_dict("records"):
            for s in row["WINDOW"].split("-"):
                self.assertGreaterEqual(row[held_col(s)] + row[f"UNITS_{s}"], 1)

    def test_trigger_is_one_to_eighteen_inclusive_and_needs_a_sale_at_the_store(self):
        sources = rpl_sources(
            extra_master=[master_row("1", "SKU-BLUE-01", L=18), master_row("1", "SKU-GREY-01", L=19),
                          master_row("2", "SKU-BLUE-01"), master_row("2", "SKU-GREY-01", M=3)],
            extra_sales=[{"BRANCH_CODE": b, "SKU_GROUP": sku, "SIZE": 34, "SHIPPING_QUANTITY": 2}
                         for b, sku in (("1", "SKU-BLUE-01"), ("1", "SKU-GREY-01"), ("2", "SKU-BLUE-01"))])
        cands = run_replenishment(sources, RunConfig(), "T", **RULES_OFF).datasets["rpl_candidates"].set_index(["BRANCH_CODE", "SKU_GROUP"])
        self.assertEqual(RPL_MAX_HELD, 18)
        self.assertIn(("1", "SKU-BLUE-01"), cands.index)          # 18 held: in
        self.assertNotIn(("1", "SKU-GREY-01"), cands.index)       # 19 held: out
        self.assertNotIn(("2", "SKU-BLUE-01"), cands.index)       # 0 held: fresh STORE REPEAT owns it
        self.assertEqual(cands.loc[("2", "SKU-GREY-01"), "INELIGIBLE_REASON"], "RPL_NEVER_SOLD_AT_STORE")
        self.assertTrue(cands["HELD_QTY"].between(1, RPL_MAX_HELD).all())

    def test_cut_size_matches_the_dashboard_full_size_rule(self):
        self.assertTrue(is_cut_size({"M": 1, "L": 2, "XL": 1}))                     # 3 core but only 3 sizes
        self.assertTrue(is_cut_size({"XS": 1, "S": 1, "XL": 1, "XXL": 1}))          # 4 sizes but only 2 core
        self.assertFalse(is_cut_size({"S": 1, "M": 1, "L": 1, "XXL": 1}))           # 3 core + 4 sizes = full
        self.assertFalse(is_cut_size({s: 2 for s in SIZE_ORDER}))

    def test_full_size_option_is_not_replenished(self):
        sources = rpl_sources(extra_master=[master_row("1", "SKU-BLUE-01", S=2, M=2, L=2, XL=2)],
                              extra_sales=[{"BRANCH_CODE": "1", "SKU_GROUP": "SKU-BLUE-01", "SIZE": 34, "SHIPPING_QUANTITY": 2}])
        result = run(sources)
        cands = result.datasets["rpl_candidates"].set_index(["BRANCH_CODE", "SKU_GROUP"])
        self.assertEqual(cands.loc[("1", "SKU-BLUE-01"), "INELIGIBLE_REASON"], "RPL_ALREADY_FULL_SIZE")
        self.assertNotIn("SKU-BLUE-01", set(result.datasets["allocation_options"]["SKU_GROUP"]))

    def test_store_fit_with_zero_need_is_not_replenished(self):
        sources = rpl_sources()
        ideal = sources["offline_ideal"]
        ideal.loc[ideal["BRANCH_CODE"].eq("2"), "META_MIX"] = 0.0
        master = sources["offline_master"]
        master.loc[master["BRANCH_CODE"].eq("2"), ["SALES_LAST_7_DAYS", "SALES_LAST_15_DAYS", "SALES_LAST_30_DAYS"]] = 0
        result = run(sources)
        cands = result.datasets["rpl_candidates"].set_index(["BRANCH_CODE", "SKU_GROUP"])
        self.assertEqual(int(cands.loc[("2", "EXIST1-01"), "FIT_NEED"]), 0)
        self.assertEqual(cands.loc[("2", "EXIST1-01"), "INELIGIBLE_REASON"], "RPL_FIT_NEED_ZERO")
        self.assertEqual(list(result.datasets["allocation_options"]["BRANCH_CODE"]), ["1"])
        self.assertTrue(result.datasets["validation_results"]["STATUS"].eq("PASS").all())

    def test_duplicate_store_sku_rows_are_summed_before_the_trigger(self):
        # 2 + 17 = 19 held across two OFFLINE_MASTER rows (the branch-150 pattern): above the bar.
        sources = rpl_sources(extra_master=[master_row("2", "EXIST1-01", L=17)])
        cands = run_replenishment(sources, RunConfig(), "T", **RULES_OFF).datasets["rpl_candidates"]
        self.assertFalse(((cands["BRANCH_CODE"] == "2") & (cands["SKU_GROUP"] == "EXIST1-01")).any())
        self.assertFalse(cands.duplicated(["BRANCH_CODE", "SKU_GROUP"]).any())

    def test_scarce_stock_goes_to_the_higher_priority_store(self):
        # Exactly enough M for one store; the faster-selling store 1 ranks first.
        result = run(rpl_sources(wh={"XS": 10, "S": 10, "M": 4, "L": 10, "XL": 10, "XXL": 10}), short_allowance=0)
        alloc, unfilled = result.datasets["allocation_options"], result.datasets["unfulfilled_need"]
        self.assertEqual(list(alloc["BRANCH_CODE"]), ["1"])
        self.assertEqual(unfilled.set_index("BRANCH_CODE").loc["2", "PRIMARY_REASON"], "RPL_STOCK_TAKEN_BY_HIGHER_PRIORITY_STORE")
        self.assertTrue(result.datasets["validation_results"]["STATUS"].eq("PASS").all())

    def test_priority_is_ranked_within_each_sku_and_skips_ineligible_rows(self):
        frame = pd.DataFrame([
            {"SKU_GROUP": "A", "BRANCH_CODE": "1", "FIT_NEED": 5, "LIFE_SOLD": 10, "RECENT_ROS": 0.5, "ELIGIBLE": True},
            {"SKU_GROUP": "A", "BRANCH_CODE": "2", "FIT_NEED": 1, "LIFE_SOLD": 2, "RECENT_ROS": 0.1, "ELIGIBLE": True},
            {"SKU_GROUP": "A", "BRANCH_CODE": "3", "FIT_NEED": 9, "LIFE_SOLD": 99, "RECENT_ROS": 9.0, "ELIGIBLE": False},
            {"SKU_GROUP": "B", "BRANCH_CODE": "2", "FIT_NEED": 0, "LIFE_SOLD": 1, "RECENT_ROS": 0.0, "ELIGIBLE": True},
        ])
        ranked = score_priority(frame, "SCORE").set_index(["SKU_GROUP", "BRANCH_CODE"])
        self.assertEqual(int(ranked.loc[("A", "1"), "SKU_PRIORITY_RANK"]), 1)
        self.assertEqual(int(ranked.loc[("A", "2"), "SKU_PRIORITY_RANK"]), 2)
        self.assertTrue(pd.isna(ranked.loc[("A", "3"), "SKU_PRIORITY_RANK"]))
        self.assertEqual(int(ranked.loc[("B", "2"), "SKU_PRIORITY_RANK"]), 1)

    def test_velocity_only_breaks_ties(self):
        # Store 1 is stocked out (ROS 0) but has more need and lifetime sales: it must rank first.
        frame = pd.DataFrame([
            {"SKU_GROUP": "A", "BRANCH_CODE": "1", "FIT_NEED": 5, "LIFE_SOLD": 40, "RECENT_ROS": 0.0, "ELIGIBLE": True},
            {"SKU_GROUP": "A", "BRANCH_CODE": "2", "FIT_NEED": 4, "LIFE_SOLD": 30, "RECENT_ROS": 5.0, "ELIGIBLE": True},
            {"SKU_GROUP": "B", "BRANCH_CODE": "1", "FIT_NEED": 3, "LIFE_SOLD": 10, "RECENT_ROS": 0.1, "ELIGIBLE": True},
            {"SKU_GROUP": "B", "BRANCH_CODE": "2", "FIT_NEED": 3, "LIFE_SOLD": 10, "RECENT_ROS": 0.9, "ELIGIBLE": True},
        ])
        ranked = score_priority(frame, "SCORE").set_index(["SKU_GROUP", "BRANCH_CODE"])["SKU_PRIORITY_RANK"]
        self.assertEqual(int(ranked[("A", "1")]), 1)
        self.assertEqual(int(ranked[("B", "2")]), 1)   # equal score: faster seller wins the tie

    def test_cap_trims_held_sizes_and_spares_missing_sizes(self):
        # Held S2 outside an M-XXL window pushes the store to depth + 2 without a cap.
        held = {"S": 2, "M": 1, "L": 1}
        uncapped = build_topup_curve(held, {s: 99 for s in SIZE_ORDER} | {"XS": 0}, RATIO, 12,
                                     historical_units=30, allowed_windows=[("M", "L", "XL", "XXL")],
                                     over_depth_tolerance=None)
        capped = build_topup_curve(held, {s: 99 for s in SIZE_ORDER} | {"XS": 0}, RATIO, 12,
                                   historical_units=30, allowed_windows=[("M", "L", "XL", "XXL")])
        self.assertEqual(sum(held.values()) + sum(uncapped.send.values()), 14)
        self.assertEqual(sum(held.values()) + sum(capped.send.values()), 12)
        self.assertEqual(sum(capped.trimmed.values()), 2)
        self.assertFalse(capped.cap_limited)
        self.assertTrue(all(held.get(s, 0) + capped.send[s] >= 1 for s in ("M", "L", "XL", "XXL")))
        # The two trimmed units come off M/L (held); XL and XXL (missing) keep their full send.
        self.assertEqual(capped.trimmed["XL"] + capped.trimmed["XXL"], 0)
        self.assertEqual(capped.trimmed["M"] + capped.trimmed["L"], 2)

    def test_missing_size_is_never_trimmed_below_two(self):
        # Store holds 11 L; depth 12. Missing M (3 planned) may give only down to 2, never to 1.
        send, trimmed, limited = cap_to_depth({"L": 11}, {"M": 3, "XL": 1, "XXL": 1}, ("M", "L", "XL", "XXL"), 12)
        self.assertEqual(send["M"], 2)
        self.assertEqual((send["XL"], send["XXL"]), (1, 1))
        self.assertTrue(limited)

    def test_cap_limited_when_held_stock_alone_exceeds_depth(self):
        send, trimmed, limited = cap_to_depth({"L": 14}, {"M": 1, "XL": 1, "XXL": 1}, ("M", "L", "XL", "XXL"), 12)
        self.assertTrue(limited)
        self.assertEqual(send, {"XS": 0, "S": 0, "M": 1, "L": 0, "XL": 1, "XXL": 1})

    def test_end_to_end_post_total_never_exceeds_depth(self):
        result = run(rpl_sources())
        alloc = result.datasets["allocation_options"]
        self.assertTrue((alloc["POST_TOTAL_UNITS"] <= alloc["EFFECTIVE_DEPTH"]).all())
        self.assertEqual(result.datasets["validation_results"].set_index("CHECK").loc["RPL_POST_TOTAL_WITHIN_CAP", "STATUS"], "PASS")

    def test_held_first_mode_serves_the_thinner_store_first(self):
        frame = pd.DataFrame([
            {"SKU_GROUP": "A", "BRANCH_CODE": "1", "HELD_QTY": 14, "FIT_NEED": 9, "LIFE_SOLD": 90, "RECENT_ROS": 1.0, "ELIGIBLE": True},
            {"SKU_GROUP": "A", "BRANCH_CODE": "2", "HELD_QTY": 2, "FIT_NEED": 1, "LIFE_SOLD": 5, "RECENT_ROS": 0.0, "ELIGIBLE": True},
        ])
        score = score_priority(frame, "SCORE").set_index("BRANCH_CODE")["SKU_PRIORITY_RANK"]
        held_first = score_priority(frame, "HELD_FIRST").set_index("BRANCH_CODE")["SKU_PRIORITY_RANK"]
        self.assertEqual(int(score["1"]), 1)
        self.assertEqual(int(held_first["2"]), 1)
        with self.assertRaises(ValueError):
            score_priority(frame, "NOPE")

    def test_short_send_within_allowance_instead_of_nothing(self):
        # Warehouse M is 2 short of the depth-18 gap: send what there is, store ends 2 under depth.
        held = {"M": 1, "L": 2, "XL": 1}
        full = build_topup_curve(held, {s: 99 for s in SIZE_ORDER}, RATIO, 18, historical_units=30)
        avail = {s: 99 for s in SIZE_ORDER} | {"M": full.send["M"] - 2}
        strict = build_topup_curve(held, avail, RATIO, 18, historical_units=30, short_allowance=0)
        short = build_topup_curve(held, avail, RATIO, 18, historical_units=30)
        self.assertFalse(strict.feasible and strict.window == SIZE_WINDOWS[0] and strict.send["M"] == full.send["M"])
        self.assertTrue(short.feasible)
        self.assertEqual(short.window, SIZE_WINDOWS[0])
        self.assertEqual(short.shorted["M"], 2)
        self.assertEqual(sum(held.values()) + sum(short.send.values()), 16)

    def test_no_short_send_below_depth_15_or_beyond_allowance(self):
        held = {"M": 1, "L": 2, "XL": 1}
        full12 = build_topup_curve(held, {s: 99 for s in SIZE_ORDER}, RATIO, 12, historical_units=30)
        avail = {s: 99 for s in SIZE_ORDER} | {"M": full12.send["M"] - 1}
        at12 = build_topup_curve(held, avail, RATIO, 12, historical_units=30, allowed_windows=[SIZE_WINDOWS[0]])
        self.assertTrue(not at12.feasible or sum((at12.shorted or {}).values()) == 0)
        full18 = build_topup_curve(held, {s: 99 for s in SIZE_ORDER}, RATIO, 18, historical_units=30)
        avail = {s: 99 for s in SIZE_ORDER} | {"M": max(full18.send["M"] - 4, 0)}
        far = build_topup_curve(held, avail, RATIO, 18, historical_units=30, allowed_windows=[SIZE_WINDOWS[0]])
        self.assertFalse(far.feasible)

    def test_a_missing_size_with_no_stock_is_never_short_sent(self):
        # XS absent from store and warehouse: the 6-size window must not be "short-sent" with 0 XS.
        curve = build_topup_curve({"M": 1}, {s: 99 for s in SIZE_ORDER} | {"XS": 0}, RATIO, 18, historical_units=30,
                                  allowed_windows=[SIZE_WINDOWS[0]])
        self.assertFalse(curve.feasible)

    def test_both_loop_modes_pass_every_gate(self):
        for mode in ("PASS_FIRST", "STORE_FIRST"):
            result = run(rpl_sources(wh={"XS": 10, "S": 10, "M": 4, "L": 10, "XL": 10, "XXL": 10}), loop_mode=mode)
            gates = result.datasets["validation_results"]
            self.assertTrue(gates["STATUS"].eq("PASS").all(), (mode, gates[gates["STATUS"].ne("PASS")].to_dict("records")))
        with self.assertRaises(ValueError):
            run(rpl_sources(), loop_mode="NOPE")

    def test_excluded_windows_are_never_used(self):
        excluded = ["XS-S-M-L-XL-XXL", "M-L-XL-XXL"]
        result = run(rpl_sources(), excluded_windows=excluded)
        alloc = result.datasets["allocation_options"]
        self.assertTrue(len(alloc))
        self.assertFalse(alloc["WINDOW"].isin(excluded).any())
        self.assertFalse(alloc["PASS"].isin(["RPL_SAME_FULL", "RPL_CROSS_FULL"]).any())
        gates = result.datasets["validation_results"]
        self.assertTrue(gates["STATUS"].eq("PASS").all(), gates[gates["STATUS"].ne("PASS")].to_dict("records"))
        with self.assertRaises(ValueError):
            run(rpl_sources(), excluded_windows=["M-L-XL"])

    def test_facility_minimum_tops_up_a_ten_to_fourteen_order_to_fifteen(self):
        # Store 1 receives 14 units from one facility (held 4, depth 18): topped up to 15.
        result = run(rpl_sources(), facility_minimum=True)
        orders = result.datasets["wms_mapping"].groupby(["BRANCH_CODE", "FACILITY"])["WMS_FEASIBLE_QTY"].sum()
        self.assertTrue((orders >= 15).all(), orders.to_dict())
        alloc = result.datasets["allocation_options"].set_index("BRANCH_CODE")
        self.assertEqual(int(alloc.loc["1", "TOTAL_UNITS"]), 15)
        self.assertEqual(int(alloc.loc["1", "FACILITY_MINIMUM_DELTA"]), 1)
        gates = result.datasets["validation_results"]
        self.assertTrue(gates["STATUS"].eq("PASS").all(), gates[gates["STATUS"].ne("PASS")].to_dict("records"))
        self.assertIn("TOPPED_UP", set(result.datasets["wms_minimum_order_audit"]["ACTION"]))

    def test_facility_minimum_trims_an_order_under_ten(self):
        # A store holding 13 needs only a few units: under the floor, trimmed, becomes unfilled.
        sources = rpl_sources(extra_master=[master_row("1", "SKU-BLUE-01", M=6, L=6, XL=1)],
                              extra_sales=[{"BRANCH_CODE": "1", "SKU_GROUP": "SKU-BLUE-01", "SIZE": 34, "SHIPPING_QUANTITY": 2}])
        result = run(sources, facility_minimum=True)
        orders = result.datasets["wms_mapping"].groupby(["BRANCH_CODE", "FACILITY"])["WMS_FEASIBLE_QTY"].sum()
        self.assertTrue((orders >= 15).all() or not len(orders))
        gates = result.datasets["validation_results"]
        self.assertTrue(gates["STATUS"].eq("PASS").all(), gates[gates["STATUS"].ne("PASS")].to_dict("records"))
        unfilled = result.datasets["unfulfilled_need"]
        trimmed = unfilled[unfilled["PRIMARY_REASON"].eq("FACILITY_MINIMUM_ORDER_TRIM")]
        self.assertEqual(len(trimmed) + len(result.datasets["allocation_options"]),
                         int(result.datasets["rpl_candidates"]["ELIGIBLE"].sum()) - int((unfilled["PRIMARY_REASON"] != "FACILITY_MINIMUM_ORDER_TRIM").sum()))

    def test_default_is_own_zone_only(self):
        result = run(rpl_sources(), allow_cross_zone=False)
        a = result.datasets["allocation_options"]
        self.assertTrue((a["ZONE"] == result.datasets["allocation_units"].groupby("BRANCH_CODE")["WAREHOUSE_LOCATION"].first()
                         .reindex(a["BRANCH_CODE"]).values).all() if len(a) else True)
        self.assertNotIn("RPL_CROSS_FULL", set(a["PASS"]) if len(a) else set())

    def test_wms_shortfall_blocks_the_rpl_output(self):
        sources = rpl_sources()
        sources["unicommerce"]["INVENTORY"] = 0
        result = run(sources)
        status = result.datasets["validation_results"].set_index("CHECK").loc["WMS_100_PERCENT_FEASIBLE", "STATUS"]
        # 2026-12-14: short options are dropped, not blocking.
        self.assertEqual(status, "PASS")
        self.assertGreater(result.metrics["wms_dropped_units"], 0)
        self.assertIn("WMS_LIVE_STOCK_SHORTFALL", set(result.datasets["unfulfilled_need"]["PRIMARY_REASON"]))

    def test_rpl_module_imports_neither_v1_nor_optimizer(self):
        tree = ast.parse(Path(__file__).with_name("bottomwear_rpl_engine.py").read_text(encoding="utf-8"))
        modules = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
            a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        self.assertFalse({"bottomwear_v1_baseline", "bottomwear_optimizer_shadow"} & modules)


SKEW = {"XS": 2, "S": 12, "M": 45, "L": 30, "XL": 8, "XXL": 3}   # an M-heavy store, as seen in live runs


class SizeCapTests(unittest.TestCase):
    """Per-size cap on units sent (2026-12-23): XS / XXL 3, S-XL 6; depth still caps the total."""

    def test_skewed_ratio_no_longer_sends_ten_plus_of_one_size(self):
        open_ = build_topup_curve({}, {s: 99 for s in SIZE_ORDER}, SKEW, 24, historical_units=30, size_cap=None)
        self.assertGreaterEqual(open_.send["M"], 10)                     # the behaviour being fixed
        capped = build_topup_curve({}, {s: 99 for s in SIZE_ORDER}, SKEW, 24, historical_units=30)
        self.assertTrue(capped.feasible)
        self.assertTrue(all(capped.send[s] <= RPL_SIZE_CAP[s] for s in SIZE_ORDER), capped.send)
        self.assertEqual(capped.send["M"], 6)
        self.assertEqual(capped.size_capped["M"], open_.send["M"] - 6)    # dropped, not moved
        for s in SIZE_ORDER:
            if s != "M" and open_.send[s] <= RPL_SIZE_CAP[s]:
                self.assertEqual(capped.send[s], open_.send[s])
        self.assertLess(sum(capped.send.values()), 24)
        self.assertEqual(capped.planned_post, sum(capped.send.values()))

    def test_cap_counts_units_sent_not_units_held(self):
        held = {"M": 3, "L": 1}
        curve = build_topup_curve(held, {s: 99 for s in SIZE_ORDER}, SKEW, 24, historical_units=30)
        self.assertLessEqual(curve.send["M"], 6)
        self.assertLessEqual(curve.send["L"], 6)
        self.assertTrue(all(held.get(s, 0) + curve.send[s] >= 1 for s in curve.window))

    def test_short_send_allowance_is_measured_from_the_capped_plan(self):
        full = build_topup_curve({}, {s: 99 for s in SIZE_ORDER}, SKEW, 18, historical_units=30)
        avail = {s: full.send[s] for s in SIZE_ORDER} | {"L": max(full.send["L"] - 1, 0)}
        short = build_topup_curve({}, avail, SKEW, 18, historical_units=30)
        self.assertTrue(short.feasible)
        self.assertEqual(short.shorted["L"], 1)

    def test_end_to_end_gate_and_metrics(self):
        result = run(rpl_sources(), facility_minimum=True)
        gates = result.datasets["validation_results"].set_index("CHECK")
        self.assertEqual(gates.loc["RPL_SIZE_CAP", "STATUS"], "PASS")
        self.assertTrue(gates["STATUS"].eq("PASS").all())
        alloc = result.datasets["allocation_options"]
        self.assertTrue(all(alloc[f"UNITS_{s}"].le(RPL_SIZE_CAP[s]).all() for s in SIZE_ORDER))
        self.assertIn("rpl_size_capped_units", result.metrics)


class LateJitTests(unittest.TestCase):
    """B2B orders placed after the morning JIT snapshot count as held (2026-12-23)."""

    def test_codes_map_to_sizes_and_packs_split_by_ratio(self):
        late = pd.DataFrame([
            {"BRANCH_CODE": 1.0, "ITEM_SKUCODE": "EXIST1-01-32", "QTY": 2, "SNAPSHOT_DATE": "2026-12-22"},
            {"BRANCH_CODE": "1", "ITEM_SKUCODE": "EXIST1-01-38", "QTY": 1, "SNAPSHOT_DATE": "2026-12-22"},
            {"BRANCH_CODE": "1", "ITEM_SKUCODE": "PP6-EXIST1-01-000123-00-01", "QTY": 1, "SNAPSHOT_DATE": "2026-12-22"},
            {"BRANCH_CODE": None, "ITEM_SKUCODE": "EXIST1-01-30", "QTY": 5, "SNAPSHOT_DATE": "2026-12-22"},
            {"BRANCH_CODE": "1", "ITEM_SKUCODE": "EXIST1-01", "QTY": 4, "SNAPSHOT_DATE": "2026-12-22"}])
        out, audit = late_jit_by_size(late)
        row = out.set_index(["BRANCH_CODE", "SKU_GROUP"]).loc[("1", "EXIST1-01")]
        from bottomwear_v2_engine import PREPACK_RATIOS
        pack = PREPACK_RATIOS[6]
        self.assertEqual(int(row["LATE_JIT_M"]), 2 + pack.get("M", 0))
        self.assertEqual(int(row["LATE_JIT_XXL"]), 1 + pack.get("XXL", 0))
        self.assertEqual(audit["late_jit_unmapped_store_units"], 5)
        self.assertEqual(audit["late_jit_unmapped_code_units"], 4)
        self.assertEqual(audit["late_jit_snapshot_date"], "2026-12-22")

    def test_late_orders_reduce_the_top_up(self):
        base = run(rpl_sources())
        src = rpl_sources()
        src["late_jit"] = pd.DataFrame([{"BRANCH_CODE": "1", "ITEM_SKUCODE": "EXIST1-01-32", "QTY": 3,
                                         "SNAPSHOT_DATE": "2026-12-22"}])
        late = run(src)
        b = base.datasets["allocation_options"].set_index("BRANCH_CODE").loc["1"]
        a = late.datasets["allocation_options"].set_index("BRANCH_CODE").loc["1"]
        self.assertEqual(int(a[held_col("M")]), int(b[held_col("M")]) + 3)
        self.assertEqual(int(a["UNITS_M"]), max(int(b["UNITS_M"]) - 3, 0))
        self.assertLess(int(a["TOTAL_UNITS"]), int(b["TOTAL_UNITS"]))
        self.assertEqual(late.metrics["late_jit_units"], 3)
        self.assertEqual(late.metrics["rpl_late_jit_options"], 1)
        gates = late.datasets["validation_results"]
        self.assertTrue(gates["STATUS"].eq("PASS").all(), gates[gates["STATUS"].ne("PASS")].to_dict("records"))

    def test_no_late_jit_source_changes_nothing(self):
        result = run(rpl_sources())
        self.assertEqual(result.metrics["late_jit_units"], 0)


if __name__ == "__main__":
    unittest.main()


class EligibilityRuleTests(unittest.TestCase):
    """Pareto top-X% by L30 within store x category, need-days cap at the L30 rate, full size after replen."""

    def test_pareto_includes_the_style_that_crosses_the_line(self):
        om = pd.DataFrame({"BRANCH_CODE": ["1"] * 4, "SKU_GROUP": ["A", "B", "C", "D"],
                           "SALES_LAST_30_DAYS": [40, 30, 20, 10], "SALES_LAST_7_DAYS": [0, 0, 0, 0]})
        p = pareto_rank(om).set_index("SKU_GROUP")
        self.assertEqual(p["PARETO_RANK"].tolist(), [1, 2, 3, 4])
        top = p.index[p["PARETO_PRIOR_PCT"].lt(50)].tolist()
        self.assertEqual(top, ["A", "B"])  # A 0-40%, B 40-70% crosses 50 and is in, C starts at 70
        self.assertEqual(p.loc["B", "PARETO_CUM_PCT"], 70.0)

    def test_pareto_is_within_each_store(self):
        om = pd.DataFrame({"BRANCH_CODE": ["1", "1", "2", "2"], "SKU_GROUP": ["A", "B", "A", "B"],
                           "SALES_LAST_30_DAYS": [90, 10, 10, 90], "SALES_LAST_7_DAYS": [0] * 4})
        p = pareto_rank(om).set_index(["BRANCH_CODE", "SKU_GROUP"])
        self.assertEqual(int(p.loc[("1", "A"), "PARETO_RANK"]), 1)
        self.assertEqual(int(p.loc[("2", "B"), "PARETO_RANK"]), 1)

    def test_need_units_use_the_l30_rate(self):
        self.assertEqual(need_units(30, 7), 7)
        self.assertEqual(need_units(12, 7), 3)   # 0.4/day x 7 = 2.8 -> 3
        self.assertEqual(need_units(12, 30), 12)
        self.assertEqual(need_units(0, 7), 0)
        self.assertIsNone(need_units(12, None))
        self.assertEqual(need_by_size({"XS": 0, "S": 2, "M": 4, "L": 4, "XL": 2, "XXL": 0}, 3),
                         {"XS": 0, "S": 1, "M": 1, "L": 1, "XL": 1, "XXL": 0})

    def test_full_size_definition(self):
        self.assertTrue(is_full_size({"S": 1, "M": 1, "L": 1, "XXL": 1}))       # 3 pivotal, 4 sizes
        self.assertFalse(is_full_size({"S": 1, "M": 1, "L": 1}))                # 3 sizes only
        self.assertFalse(is_full_size({"XS": 1, "S": 1, "M": 1, "XXL": 1}))     # 2 pivotal

    def test_need_never_goes_below_the_depth_ratio(self):
        # Slow seller: need 1 over 7 days, but M's ratio units at depth 12 are 3 -> M gets 3, not 1.
        held = {"XS": 0, "S": 0, "M": 0, "L": 1, "XL": 1, "XXL": 0}
        ratio_only = build_topup_curve(held, {s: 20 for s in SIZE_ORDER}, RATIO, 12)
        slow = build_topup_curve(held, {s: 20 for s in SIZE_ORDER}, RATIO, 12, need_total=1)
        self.assertTrue(slow.feasible)
        self.assertEqual(slow.send, ratio_only.send)
        self.assertGreaterEqual(slow.send["M"], 2)
        self.assertTrue(all(v == 0 for v in slow.need_added.values()))

    def test_fast_seller_goes_above_the_ratio_up_to_the_size_cap(self):
        held = {"XS": 0, "S": 0, "M": 0, "L": 1, "XL": 1, "XXL": 0}
        ratio_only = build_topup_curve(held, {s: 20 for s in SIZE_ORDER}, RATIO, 24, over_depth_tolerance=None)
        fast = build_topup_curve(held, {s: 20 for s in SIZE_ORDER}, RATIO, 24, need_total=60, over_depth_tolerance=None)
        for s in SIZE_ORDER:
            self.assertGreaterEqual(fast.send[s], ratio_only.send[s])
            self.assertLessEqual(fast.send[s], RPL_SIZE_CAP[s])
        self.assertGreater(sum(fast.need_added.values()), 0)

    def test_zero_l30_need_still_sends_the_ratio(self):
        held = {"XS": 0, "S": 0, "M": 1, "L": 2, "XL": 1, "XXL": 0}
        self.assertEqual(build_topup_curve(held, {s: 20 for s in SIZE_ORDER}, RATIO, 18, need_total=0).send,
                         build_topup_curve(held, {s: 20 for s in SIZE_ORDER}, RATIO, 18).send)

    def test_full_size_post_rejects_a_send_that_leaves_a_broken_set(self):
        held = {"XS": 0, "S": 0, "M": 1, "L": 2, "XL": 1, "XXL": 0}
        avail = {"XS": 0, "S": 0, "M": 5, "L": 5, "XL": 5, "XXL": 0}  # only the M-L-XL window is possible
        windows = [w for w in SIZE_WINDOWS if set(w) <= {"M", "L", "XL"}] or [("M", "L", "XL")]
        loose = build_topup_curve(held, avail, RATIO, 12, allowed_windows=windows)
        strict = build_topup_curve(held, avail, RATIO, 12, allowed_windows=windows, require_full_size=True)
        if loose.feasible:
            self.assertFalse(strict.feasible)
            self.assertEqual(strict.failure_code, "RPL_NOT_FULL_SIZE_POST")

    def test_end_to_end_rules_on_pass_every_gate_and_never_exceed_need(self):
        result = run(rpl_sources(), rules=True)
        gates = result.datasets["validation_results"].set_index("CHECK")
        for g in ("RPL_PARETO", "RPL_NEED_CAP", "RPL_FULL_SIZE_POST"):
            self.assertEqual(gates.loc[g, "STATUS"], "PASS", g)
        self.assertTrue(result.datasets["validation_results"]["STATUS"].eq("PASS").all(),
                        result.datasets["validation_results"].query("STATUS != 'PASS'").to_dict("records"))
        alloc = result.datasets["allocation_options"]
        for r in alloc.to_dict("records"):
            self.assertTrue(is_full_size({s: r[held_col(s)] + r[f"UNITS_{s}"] for s in SIZE_ORDER}))
        m = result.metrics
        self.assertEqual((m["rpl_pareto_pct"], m["rpl_need_days"], m["rpl_require_full_size"]), (50.0, 7, True))

    def test_pareto_drops_the_store_tail(self):
        # Store 2 sells SKU-GREY-01 far less than EXIST1-01 -> it is outside the store top 50%.
        extra = [master_row("2", "SKU-GREY-01", sales=(0, 0, 1), M=1, L=1)]
        sold = [{"BRANCH_CODE": "2", "SKU_GROUP": "SKU-GREY-01", "SIZE": 34, "SHIPPING_QUANTITY": 2}]
        cands = run_replenishment(rpl_sources(extra_master=extra, extra_sales=sold), RunConfig(allow_cross_zone=True), "T",
                                  pareto_pct=50).datasets["rpl_candidates"].set_index(["BRANCH_CODE", "SKU_GROUP"])
        self.assertEqual(cands.loc[("2", "SKU-GREY-01"), "INELIGIBLE_REASON"], "RPL_NOT_TOP_PARETO")
        self.assertNotEqual(cands.loc[("2", "EXIST1-01"), "INELIGIBLE_REASON"], "RPL_NOT_TOP_PARETO")

    def test_invalid_settings_are_refused(self):
        with self.assertRaises(ValueError):
            run_replenishment(rpl_sources(), RunConfig(), "T", need_days=10)
        with self.assertRaises(ValueError):
            run_replenishment(rpl_sources(), RunConfig(), "T", pareto_pct=0)


class SimExportTests(unittest.TestCase):
    """export_rpl_sim.build_payload: what the dashboard's estimate starts from."""

    def test_payload_has_every_eligible_candidate_and_its_targets(self):
        from export_rpl_sim import build_payload
        p = build_payload(rpl_sources(), "JEANS")
        self.assertEqual(p["cand"]["b"], ["1", "2"])
        for b, f, d in zip(p["cand"]["b"], p["cand"]["f"], p["cand"]["d"]):
            self.assertIn(f"{b}|{p['fits'][f]}|{d}", p["targets"])
        self.assertEqual(len(p["targets"]["1|BAGGY|18"]), len(SIZE_WINDOWS))
        self.assertEqual(p["pool"]["with_sale"]["EXIST1-01"]["NORTH"], [10] * 6)
        self.assertEqual(p["defaults"]["need_days"], 7)
