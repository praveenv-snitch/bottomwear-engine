"""Focused replenishment (RPL) engine: top a store's thin, proven SKUs back up to full size.

Run separately from the fresh allocation (Kanishk, 2026-10-26): a run is either FRESH
(bottomwear_v2_engine.run_v2_heuristic) or RPL (run_replenishment here), never both.
Design and the locked decisions: 2026-10-26-focused-replenishment-design.md.

What is different from fresh, and why it is a separate module rather than a fifth pass:
  * The SKU is GIVEN. Fresh asks "which SKU fills this store-fit's need?"; RPL asks
    "how many units of each size does this store need of the SKU it already sells?".
    Need slots, status ranks, the colour guardrail and the family rule do not apply.
  * Fresh refuses any SKU the store holds (SKU_ALREADY_AT_STORE) -- exactly the SKUs
    RPL exists for.
  * The curve is a TOP-UP: target curve at depth minus what the store holds per size.

What is reused unchanged: dimensions and scopes, the need formula (used here to RANK, not
to create slots), size ratios, the approved windows, the warehouse planning ledger and its
transactional deduction, and the live-Unicommerce WMS mapping. The 15-unit facility
minimum is deliberately NOT applied to RPL output (Kanishk, 2026-10-26).

Production code: imports neither V1 nor the optimizer shadow.
"""
from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from bottomwear_v2_engine import (
    CATEGORY_SPECS,
    CORE_SIZES,
    DEPTH_FALLBACK,
    JEANS,
    OPP_SALES_WEIGHTS,
    SIZE_CODE,
    SIZE_ORDER,
    SIZE_WINDOWS,
    TRIM_ORDER,
    WAREHOUSE_FACILITIES,
    CategorySpec,
    EngineResult,
    RunConfig,
    _allocate_physical,
    _apply_ledger_delta,
    _rebuild_allocation_units,
    _available,
    _ledger_from_candidates,
    _prepare_master,
    _ratio_lookup,
    apply_authorized_source_overrides,
    apply_scopes,
    build_candidate_stock,
    build_dimensions,
    build_size_curve,
    build_size_ratios,
    calculate_need_v2,
    is_plus_size_sku,
    map_wms_feasibility,
    spread_topup_plan,
    _apply_ledger_delta,
    WMS_SHORTFALL_REASON,
    normalize_branch,
    normalize_sku,
    normalize_token,
    scope_need,
    validate_config,
    validate_required_schema,
    validate_selector_matches,
    validate_source_quality,
    FACILITY_MINIMUM_TRIM_REASON,
)

RULE_VERSION = "BOTTOMWEAR_RPL_2026-10-27"
ORDER_TYPE_RPL = "RPL"

# Trigger (Kanishk, 2026-10-27): 1 <= INVENTORY + JIT_QTY <= 18, the option is CUT SIZE at the
# store, it has sold there before, and its store-fit NEED is > 0. Zero-held SKUs with history
# stay with fresh as STORE REPEAT. (2026-10-26 was 1..8 with no cut-size or need condition.)
RPL_MIN_HELD = 1
RPL_MAX_HELD = 18

# Cut size = the store holds the option but it fails the dashboard's full-size test
# (server_build.full_size_predicate, and the engine's _bool_full_option): at least 3 of the 4
# core sizes AND at least 4 of all 6 sizes carry physical + JIT stock.
FULL_SIZE_MIN_CORE = 3
FULL_SIZE_MIN_TOTAL = 4


def is_cut_size(held: Mapping[str, Any]) -> bool:
    present = {s for s in SIZE_ORDER if float(held.get(s, 0) or 0) > 0}
    return not (len(present & set(CORE_SIZES)) >= FULL_SIZE_MIN_CORE and len(present) >= FULL_SIZE_MIN_TOTAL)


def is_full_size(stock: Mapping[str, Any]) -> bool:
    return not is_cut_size(stock)


def need_units(l30_sales: float, need_days: int | None) -> int | None:
    """Units of demand over need_days at the L30 rate; None when the need cap is off."""
    if not need_days:
        return None
    return int(np.ceil(max(float(l30_sales or 0), 0.0) / 30.0 * int(need_days) - 1e-9))


def need_by_size(target: Mapping[str, int], total_need: int) -> dict[str, int]:
    """Spread the option need over sizes in the curve's own shape; every target size >= 1 when need > 0."""
    tot = sum(int(v) for v in target.values())
    if total_need <= 0 or tot <= 0:
        return {s: 0 for s in SIZE_ORDER}
    return {s: (int(np.ceil(total_need * int(target.get(s, 0)) / tot - 1e-9)) if int(target.get(s, 0)) > 0 else 0)
            for s in SIZE_ORDER}

# Fresh steps depth down ONCE. RPL may step down TWICE (Kanishk, 2026-10-26):
# 24 -> 18 -> 15, 18 -> 15 -> 12, 15 -> 12. Walking DEPTH_FALLBACK keeps one ladder table.
RPL_MAX_FALLBACK_STEPS = 2

# Priority among stores competing for the SAME SKU (Kanishk, 2026-10-26): the store-fit NEED
# from the fresh need formula and lifetime units of the SKU sold at the store, 50/50, each a
# percentile WITHIN the SKU so options and units land on one scale. Recent velocity is a
# TIEBREAK only: the first run showed it is suppressed by the very stockout RPL exists to fix
# (median ROS 0.000 at 1-2 held vs 0.134 at 6-8, while lifetime sold was 15 vs 13), so as a
# score term it pushed the most broken stores to the back of the queue.
RPL_PRIORITY_WEIGHTS = {"FIT_NEED": 0.5, "LIFE_SOLD": 0.5}

# How stores competing for one SKU are ordered (Kanishk asked 2026-10-27 to measure "thinner
# store first"):
#   SCORE       -- the 50/50 score above, velocity tiebreak.
#   HELD_FIRST  -- fewest held units first (held buckets 1-4 / 5-8 / 9-12 / 13-18), score within.
#   SCORE_HELD  -- score with a third, equal term: the inverse percentile of held units.
RPL_PRIORITY_MODES = ("SCORE", "HELD_FIRST", "SCORE_HELD")
RPL_PRIORITY_MODE = "HELD_FIRST"  # Kanishk 2026-10-27: thinner stores first; measured +29 options at 1-4 held
# The last edge is open so a run with the held bar lifted (max_held=None) still buckets every row.
RPL_HELD_BUCKETS = (0, 4, 8, 12, RPL_MAX_HELD, float("inf"))

# Post-top-up cap (Kanishk, 2026-10-27): the store's total units for the option after RPL --
# held in every size plus what is sent -- may not exceed depth + this tolerance. Units the
# store already held used to push 150 options up to 4 over depth.
RPL_OVER_DEPTH_TOLERANCE = 0

# Loop structure (Kanishk, 2026-10-27): the FRESH engine's passes, plus the second fallback step.
#   RPL_SAME_FULL  own zone, full 6-size window only, original depth     (fresh LOOP1_SAME)
#   RPL_CROSS_FULL other zone, full 6-size window only, original depth   (fresh LOOP1_CROSS)
#   RPL_POOLED     both zones, any approved window, original depth       (fresh LOOP2_GLOBAL)
#   RPL_FALLBACK_1 both zones, any window, one depth step down           (fresh DEPTH_FALLBACK_GLOBAL)
#   RPL_FALLBACK_2 both zones, any window, two steps down                (RPL only)
# PASS_FIRST runs each pass over every store before the next pass, as fresh does, so every store
# gets its full-depth, full-width chance before anyone falls back. STORE_FIRST runs all five
# passes for one store before the next store. The first build used neither: own zone with ANY
# window first, which let a narrow North window beat a 6-size window needing South XS/S.
RPL_LOOP_MODES = ("PASS_FIRST", "STORE_FIRST")
RPL_LOOP_MODE = "STORE_FIRST"  # Kanishk 2026-10-27: honours the thinnest-first ranking; 661 vs 631 options with short sends

# Short-of-target allowance (Kanishk, 2026-10-27): when a size is short in the warehouse by a
# unit or two, send what there is rather than nothing -- provided every window size is still
# covered and the store ends no more than this many units below depth. Only at depth >= 15.
RPL_SHORTFALL_ALLOWANCE = 3
RPL_SHORTFALL_MIN_DEPTH = 15

# Per-size cap on the units SENT in one replenishment (2026-12-23). Depth caps the option's
# total, not a size: a store whose size ratio leans on one size got 9-11 units of it at depth
# 24 (e.g. ratio M 45% -> M 11). Same caps as topwear replen and the RPL prepack rule. Units
# over the cap are dropped, never moved to another size; None switches the cap off.
RPL_SIZE_CAP = {"XS": 3, "S": 6, "M": 6, "L": 6, "XL": 6, "XXL": 3}

# Eligibility rules (2026-12-23). Each can be switched off for a run (None / False).
#   Pareto: within store x category, styles ranked by L30 units sold; a style is eligible when the
#     cumulative L30 share BEFORE it is under this %, so the style crossing the line is in. No L30
#     sales -> never eligible.
#   Need days: each size is filled to max(its share of ceil(L30/30 x days), its depth-ratio units),
#     less what the store holds, then the size cap and depth cap. The ratio is the floor, so a
#     style is never sent as 1 unit per size. L30, not 7D: a stocked-out style's recent sales are suppressed.
#   Full size post: held + JIT + send must be a full size set (>= 3 of S/M/L/XL and >= 4 sizes,
#     the same definition is_cut_size uses), otherwise the option is not sent at all.
RPL_PARETO_PCT = 50.0
RPL_NEED_DAYS = 7
RPL_NEED_DAYS_RANGE = (1, 60)   # whole days; None = off
RPL_REQUIRE_FULL_SIZE = True


def shortfall_allowance(depth: int, allowance: int | None = RPL_SHORTFALL_ALLOWANCE) -> int:
    return int(allowance or 0) if int(depth) >= RPL_SHORTFALL_MIN_DEPTH else 0


# Stand-in for "unlimited" when asking build_size_curve for the IDEAL curve only.
_UNBOUNDED = 10 ** 9

SALES_WINDOW_DAYS = (("7D", "SALES_LAST_7_DAYS", 7), ("15D", "SALES_LAST_15_DAYS", 15), ("30D", "SALES_LAST_30_DAYS", 30))


def held_col(size: str) -> str:
    return f"HELD_{size}"


def jit_col(size: str) -> str:
    """JIT columns spell XXL as 2XL; physical columns do not."""
    return f"JIT_{'2XL' if size == 'XXL' else size}_UNITS"


def depth_ladder(depth: int) -> tuple[int, ...]:
    ladder = [int(depth)]
    while len(ladder) <= RPL_MAX_FALLBACK_STEPS and ladder[-1] in DEPTH_FALLBACK:
        ladder.append(DEPTH_FALLBACK[ladder[-1]])
    return tuple(ladder)


@dataclass
class TopupResult:
    feasible: bool
    send: dict[str, int]
    target: dict[str, int]
    window: tuple[str, ...] | None
    ratio_source: str
    failure_code: str | None = None
    trimmed: dict[str, int] | None = None
    cap_limited: bool = False
    shorted: dict[str, int] | None = None
    size_capped: dict[str, int] | None = None
    planned_post: int | None = None
    need_added: dict[str, int] | None = None


def cap_to_depth(held: Mapping[str, int], send: Mapping[str, int], window: Sequence[str], depth: int,
                 tolerance: int = 0) -> tuple[dict[str, int], dict[str, int], bool]:
    """Trim the send until the store's total for the option is <= depth + tolerance.

    HELD SIZES FIRST (Kanishk, 2026-10-27): units come off sizes the store already holds, one at
    a time, from the size that would end up holding the most (ties: the bigger send, then
    TRIM_ORDER). A size the store was MISSING is touched only when no held size can give, and
    never below min(its planned send, 2). The first version trimmed the biggest send, which is
    usually the missing size, and cut 83 missing sizes on 10-27 down to a single unit.
    Returns (send, trimmed, cap_limited); cap_limited means the cap could not be reached
    without breaking those floors -- the store already held too much in other sizes.
    """
    send = {s: int(send.get(s, 0)) for s in SIZE_ORDER}
    planned = dict(send)
    trimmed = {s: 0 for s in SIZE_ORDER}
    cap = int(depth) + int(tolerance)
    while sum(int(held.get(s, 0)) for s in SIZE_ORDER) + sum(send.values()) > cap:
        held_sizes = [s for s in window if send[s] > 0 and int(held.get(s, 0)) > 0]
        missing_sizes = [s for s in window if int(held.get(s, 0)) == 0 and send[s] > min(planned[s], 2)]
        options = held_sizes or missing_sizes
        if not options:
            return send, trimmed, True
        s = max(options, key=lambda x: (int(held.get(x, 0)) + send[x], send[x], -TRIM_ORDER.index(x)))
        send[s] -= 1; trimmed[s] += 1
    return send, trimmed, False


def build_topup_curve(held: Mapping[str, Any], available: Mapping[str, Any], ratio_by_size: Mapping[str, Any] | None,
                      depth: int, historical_units: float | None = None,
                      allowed_windows: Sequence[Sequence[str]] = SIZE_WINDOWS,
                      over_depth_tolerance: int | None = RPL_OVER_DEPTH_TOLERANCE,
                      short_allowance: int | None = RPL_SHORTFALL_ALLOWANCE,
                      size_cap: Mapping[str, int] | None = RPL_SIZE_CAP,
                      need_total: int | None = None,
                      require_full_size: bool = False) -> TopupResult:
    """Units to send so the store's stock reaches the depth-``depth`` curve on an approved window.

    The TARGET is exactly the curve fresh would ship to an empty store (build_size_curve with
    unlimited stock, so rounding, the >=1 floor, trim order and the L/M top-up all match).
    send[s] = max(target[s] - held[s], 0) inside the window, 0 outside it. A size the store
    already holds over target is not clawed back and does not offset another size.

    Windows are tried in the governed order, widest first. Feasible = every send is available.
    Because target >= 1 on every window size, the post-replenishment store stock always covers
    the chosen window -- the "full size or send nothing" rule (Kanishk, 2026-10-26).

    need_total (units, from need_units) raises each size to max(its share of the need, its ratio units);
    require_full_size rejects a send whose post stock is not a full size set (is_full_size).
    """
    held_i = {s: max(int(pd.to_numeric(held.get(s, 0), errors="coerce") or 0), 0) for s in SIZE_ORDER}
    avail_i = {s: max(int(pd.to_numeric(available.get(s, 0), errors="coerce") or 0), 0) for s in SIZE_ORDER}
    last_failure, ratio_source = "APPROVED_WINDOW_UNAVAILABLE", ""
    # The reason must describe the BEST window, not the last one tried: if any window had every
    # size present (store or warehouse) but not enough units, that is a depth shortage -- even
    # when a narrower window later failed on a size that is absent everywhere.
    depth_short = False
    for raw_window in allowed_windows:
        window = tuple(raw_window)
        ideal = build_size_curve({s: _UNBOUNDED for s in SIZE_ORDER}, ratio_by_size, depth, [window],
                                 historical_units=historical_units)
        ratio_source = ideal.ratio_source
        if not ideal.feasible:
            last_failure = ideal.failure_code or "CURVE_REBALANCE_FAILED"
            continue
        target = dict(ideal.allocation)
        send = {s: (max(target[s] - held_i[s], 0) if s in window else 0) for s in SIZE_ORDER}
        # Need days (2026-12-24): each size is filled to max(its need, its depth-ratio units), so the
        # ratio is the floor and a faster seller can go above it. need_add is the part over the ratio.
        need_add = {s: 0 for s in SIZE_ORDER}
        if need_total is not None:
            need_s = need_by_size(target, need_total)
            need_add = {s: (max(max(target[s], need_s[s]) - held_i[s], 0) - send[s]) if s in window else 0
                        for s in SIZE_ORDER}
            send = {s: send[s] + need_add[s] for s in SIZE_ORDER}
        # Per-size cap, then the depth cap on what is left.
        capped_sz = {s: (max(send[s] - int(size_cap.get(s, send[s])), 0) if size_cap else 0) for s in SIZE_ORDER}
        send = {s: send[s] - capped_sz[s] for s in SIZE_ORDER}
        trimmed, cap_limited = {s: 0 for s in SIZE_ORDER}, False
        if over_depth_tolerance is not None:
            send, trimmed, cap_limited = cap_to_depth(held_i, send, window, depth, over_depth_tolerance)
        if sum(send.values()) == 0:
            last_failure = "NO_TOPUP_REQUIRED"
            continue
        shorted = {s: 0 for s in SIZE_ORDER}
        # What the store would end with if the warehouse had everything: depth, or less when a
        # size cap dropped units. The short-send allowance is measured from this, not from depth.
        planned_post = min(int(depth), sum(held_i.values()) + sum(send.values()))
        if any(send[s] > avail_i[s] for s in window):
            # Send what the warehouse has when the store still covers every window size and ends
            # within the allowance of depth; otherwise this window fails as before.
            capped = {s: min(send[s], avail_i[s]) for s in SIZE_ORDER}
            post_total = sum(held_i.values()) + sum(capped.values())
            allowance = shortfall_allowance(depth, short_allowance)
            # allowance 0 (depth < 15, or switched off) means no short send at all -- not "short
            # is fine while other held sizes keep the total at depth".
            if (allowance > 0 and all(held_i[s] + capped[s] >= 1 for s in window)
                    and post_total >= planned_post - allowance
                    and sum(capped.values()) > 0):
                shorted = {s: send[s] - capped[s] for s in SIZE_ORDER}
                send = capped
            else:
                # A size with no stock anywhere -- store or warehouse -- cannot be fixed by a lower
                # depth; anything else is a depth problem, which the ladder may solve.
                if all(held_i[s] + avail_i[s] >= 1 for s in window):
                    depth_short = True
                last_failure = "MISSING_MANDATORY_SIZE"
                continue
        if require_full_size and not is_full_size({s: held_i[s] + send[s] for s in SIZE_ORDER}):
            last_failure = "RPL_NOT_FULL_SIZE_POST"
            continue
        return TopupResult(True, send, target, window, ratio_source, trimmed=trimmed, cap_limited=cap_limited,
                           shorted=shorted, size_capped=capped_sz, planned_post=planned_post, need_added=need_add)
    if depth_short:
        last_failure = "RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE"
    return TopupResult(False, {s: 0 for s in SIZE_ORDER}, {}, None, ratio_source, last_failure)


_SIZE_OF_CODE = {**{v: k for k, v in SIZE_CODE.items()}, **{s: s for s in SIZE_ORDER}, "2XL": "XXL"}
_PP_CODE_RE = re.compile(r"^PP(?P<depth>\d+)-(?P<group>[^-]+-[^-]+)-")


def late_jit_by_size(late: pd.DataFrame | None) -> tuple[pd.DataFrame, dict]:
    """Late JIT (bottomwear_v2_io "late_jit") -> one row per BRANCH_CODE x SKU_GROUP with LATE_JIT_<size>.

    A loose code <group>-<waist> is one unit of that size; a prepack code PP<n>-<group>-... is n
    units split by the pack ratio (PREPACK_RATIOS). Codes that map to no size, and rows whose
    store is not in OFFLINE_STORE_DETAILED_MAPPING, are counted in the audit and left out.
    """
    cols = ["BRANCH_CODE", "SKU_GROUP"] + [f"LATE_JIT_{s}" for s in SIZE_ORDER]
    audit = {"late_jit_rows": 0, "late_jit_units": 0, "late_jit_unmapped_store_units": 0, "late_jit_unmapped_code_units": 0,
             "late_jit_snapshot_date": ""}
    if late is None or not len(late):
        return pd.DataFrame(columns=cols), audit
    from bottomwear_v2_engine import PREPACK_RATIOS   # noqa: PLC0415
    rows = {}
    if "SNAPSHOT_DATE" in late and late["SNAPSHOT_DATE"].notna().any():
        audit["late_jit_snapshot_date"] = str(late["SNAPSHOT_DATE"].dropna().iloc[0])[:10]
    for r in late.to_dict("records"):
        q = int(pd.to_numeric(r.get("QTY"), errors="coerce") or 0)
        if q <= 0:
            continue
        audit["late_jit_rows"] += 1
        bc = normalize_branch(r.get("BRANCH_CODE")) if pd.notna(r.get("BRANCH_CODE")) else ""
        if not bc:
            audit["late_jit_unmapped_store_units"] += q
            continue
        code = normalize_sku(r.get("ITEM_SKUCODE"))
        m = _PP_CODE_RE.match(code)
        if m:
            ratio = PREPACK_RATIOS.get(int(m["depth"]))
            if not ratio:
                audit["late_jit_unmapped_code_units"] += q * int(m["depth"])
                continue
            group, add = m["group"], {s: q * int(n) for s, n in ratio.items()}
        else:
            group, _, tail = code.rpartition("-")
            size = _SIZE_OF_CODE.get(tail)
            if not group or not size:
                audit["late_jit_unmapped_code_units"] += q
                continue
            add = {size: q}
        row = rows.setdefault((bc, group), {s: 0 for s in SIZE_ORDER})
        for s, n in add.items():
            row[s] += n
            audit["late_jit_units"] += n
    out = pd.DataFrame([{"BRANCH_CODE": b, "SKU_GROUP": g, **{f"LATE_JIT_{s}": v[s] for s in SIZE_ORDER}}
                        for (b, g), v in rows.items()], columns=cols)
    return out, audit


def _life_sold(sources: Mapping[str, pd.DataFrame]) -> pd.DataFrame:
    """Lifetime units of each SKU sold at each store (STORE_FACT_ITEMS_OFFLINE, all sizes).

    The extracted table carries no date, so it can only answer "ever sold" and "how much in
    total" -- velocity comes from OFFLINE_MASTER's 7/15/30-day columns instead.
    """
    sales = sources["sales_history"][["BRANCH_CODE", "SKU_GROUP", "SHIPPING_QUANTITY"]].copy()
    sales["BRANCH_CODE"] = sales["BRANCH_CODE"].map(normalize_branch)
    sales["SKU_GROUP"] = sales["SKU_GROUP"].map(normalize_sku)
    sales["SHIPPING_QUANTITY"] = pd.to_numeric(sales["SHIPPING_QUANTITY"], errors="coerce").fillna(0)
    return sales.groupby(["BRANCH_CODE", "SKU_GROUP"], as_index=False)["SHIPPING_QUANTITY"].sum().rename(
        columns={"SHIPPING_QUANTITY": "LIFE_SOLD"})


def pareto_rank(om: pd.DataFrame) -> pd.DataFrame:
    """Per store, its styles in this category ranked by L30 units (ties: L7, then SKU).

    PARETO_CUM_PCT is the share of the store's L30 up to and including the style, PRIOR_PCT up to
    the one before it. A store with no L30 sales has 100 everywhere, so nothing is top.
    """
    g = om.groupby(["BRANCH_CODE", "SKU_GROUP"], as_index=False, dropna=False)[
        ["SALES_LAST_30_DAYS", "SALES_LAST_7_DAYS"]].sum()
    g = g.sort_values(["BRANCH_CODE", "SALES_LAST_30_DAYS", "SALES_LAST_7_DAYS", "SKU_GROUP"],
                      ascending=[True, False, False, True], kind="mergesort")
    tot = g.groupby("BRANCH_CODE")["SALES_LAST_30_DAYS"].transform("sum")
    cum = g.groupby("BRANCH_CODE")["SALES_LAST_30_DAYS"].cumsum()
    safe = tot.where(tot > 0, 1.0)
    g["PARETO_RANK"] = g.groupby("BRANCH_CODE").cumcount() + 1
    g["PARETO_CUM_PCT"] = np.where(tot > 0, cum / safe * 100, 100.0).round(4)
    g["PARETO_PRIOR_PCT"] = np.where(tot > 0, (cum - g["SALES_LAST_30_DAYS"]) / safe * 100, 100.0).round(4)
    g["PARETO_L30"] = g["SALES_LAST_30_DAYS"]
    return g[["BRANCH_CODE", "SKU_GROUP", "PARETO_RANK", "PARETO_CUM_PCT", "PARETO_PRIOR_PCT", "PARETO_L30"]]


def build_replenishment_candidates(sources: Mapping[str, pd.DataFrame], prepared_master: pd.DataFrame,
                                   store_scope: pd.DataFrame, sku_scope: pd.DataFrame, need: pd.DataFrame,
                                   spec: CategorySpec = JEANS, max_held: int | None = RPL_MAX_HELD,
                                   pareto_pct: float | None = RPL_PARETO_PCT,
                                   estate_out: list | None = None) -> pd.DataFrame:
    """Every store x SKU holding RPL_MIN_HELD..max_held units (no upper bar when max_held is None),
    with ELIGIBLE and a reason when it is not.

    Ineligible rows are kept, not dropped, so the run can say why a thin SKU was not topped up.
    """
    om = prepared_master.copy()
    for s in SIZE_ORDER:
        om[held_col(s)] = om[f"{s}_UNITS"] + om[jit_col(s)]
    for c in ("INVENTORY", "JIT_QTY") + tuple(col for _, col, _ in SALES_WINDOW_DAYS):
        om[c] = pd.to_numeric(om[c], errors="coerce").fillna(0) if c in om else 0.0
    # One row per store x SKU BEFORE the trigger. OFFLINE_MASTER can carry two rows for one
    # store-SKU -- branch 150 gets a second row from the authorised Bouleward Walk blank-branch
    # mapping -- and both are real stock (the need formula sums them too). Testing each row
    # alone would top up 8 + 5 = 13 held units as two separate thin options.
    sums = [held_col(s) for s in SIZE_ORDER] + ["INVENTORY", "JIT_QTY"] + [col for _, col, _ in SALES_WINDOW_DAYS]
    om = om.groupby(["BRANCH_CODE", "SKU_GROUP", "NORMALIZED_FIT"], as_index=False, dropna=False)[sums].sum()
    # Pareto BEFORE the held trigger: the rank is among every style the store carries in the category.
    om = om.merge(pareto_rank(om), on=["BRANCH_CODE", "SKU_GROUP"], how="left")
    # Late JIT: orders placed after the morning JIT snapshot count as held, per size.
    late, _ = late_jit_by_size(sources.get("late_jit"))
    if len(late):
        om = om.merge(late, on=["BRANCH_CODE", "SKU_GROUP"], how="left")
        for s in SIZE_ORDER:
            add = pd.to_numeric(om[f"LATE_JIT_{s}"], errors="coerce").fillna(0)
            om[held_col(s)] = om[held_col(s)] + add
            om["JIT_QTY"] = om["JIT_QTY"] + add
        om["LATE_JIT_QTY"] = om[[f"LATE_JIT_{s}" for s in SIZE_ORDER]].apply(pd.to_numeric, errors="coerce").fillna(0).sum(axis=1)
        om = om.drop(columns=[f"LATE_JIT_{s}" for s in SIZE_ORDER])
    else:
        om["LATE_JIT_QTY"] = 0
    # The trigger reads the aggregate (what Kanishk defined); the curve reads the per-size
    # columns. On 2026-10 jeans data the two bases were identical row for row.
    om["HELD_QTY"] = om["INVENTORY"] + om["JIT_QTY"]
    # Every store x SKU before the held trigger, for the dashboard's estate view (export_rpl_sim).
    if estate_out is not None:
        estate_out.append(om[["BRANCH_CODE", "SKU_GROUP", "NORMALIZED_FIT", "HELD_QTY", "PARETO_PRIOR_PCT",
                              "PARETO_L30"] + [held_col(s) for s in SIZE_ORDER]].copy())
    om = om[om["HELD_QTY"].ge(RPL_MIN_HELD) & (om["HELD_QTY"].le(max_held) if max_held is not None else True)].copy()
    om["IS_CUT_SIZE"] = [is_cut_size({s: r[held_col(s)] for s in SIZE_ORDER})
                         for r in om[[held_col(s) for s in SIZE_ORDER]].to_dict("records")]
    om = om.merge(_life_sold(sources), on=["BRANCH_CODE", "SKU_GROUP"], how="left")
    om["LIFE_SOLD"] = om["LIFE_SOLD"].fillna(0)
    om["RECENT_ROS"] = sum(OPP_SALES_WEIGHTS[label] * om[col] / days for label, col, days in SALES_WINDOW_DAYS)
    stores = store_scope[["BRANCH_CODE", "STORE_NAME", "ZONE", "IN_SCOPE", "FILTER_REASON"]].drop_duplicates("BRANCH_CODE")
    om = om.merge(stores.rename(columns={"IN_SCOPE": "STORE_IN_SCOPE", "FILTER_REASON": "STORE_FILTER_REASON"}),
                  on="BRANCH_CODE", how="left")
    skus = sku_scope[["SKU_GROUP", "IN_SCOPE", "FILTER_REASON"]].drop_duplicates("SKU_GROUP")
    om = om.merge(skus.rename(columns={"IN_SCOPE": "SKU_IN_SCOPE", "FILTER_REASON": "SKU_FILTER_REASON"}),
                  on="SKU_GROUP", how="left")
    fit_need = need[["BRANCH_CODE", "NORMALIZED_FIT", "NEED", "DEPTH"]].rename(columns={"NEED": "FIT_NEED"})
    om = om.merge(fit_need, on=["BRANCH_CODE", "NORMALIZED_FIT"], how="left")
    om["FIT_NEED"] = pd.to_numeric(om["FIT_NEED"], errors="coerce").fillna(0).astype(int)
    om["DEPTH"] = pd.to_numeric(om["DEPTH"], errors="coerce")
    om["STORE_IN_SCOPE"] = om["STORE_IN_SCOPE"].fillna(False).astype(bool)
    om["SKU_IN_SCOPE"] = om["SKU_IN_SCOPE"].fillna(False).astype(bool)
    zone_ok = om["ZONE"].isin(WAREHOUSE_FACILITIES)
    depth_ok = om["DEPTH"].notna() & om["DEPTH"].gt(0)
    sold = om["LIFE_SOLD"].gt(0)
    store_reason = om["STORE_FILTER_REASON"].fillna("").astype(str)
    sku_reason = om["SKU_FILTER_REASON"].fillna("").astype(str)
    # Most specific business exclusion first, matching fresh's INELIGIBLE_PRECEDENCE spirit.
    # Need is a GATE as well as a ranking term (Kanishk, 2026-10-27): a store-fit already at or
    # above its target mix gets no top-up, however proven the SKU.
    om["PARETO_TOP"] = (om["PARETO_PRIOR_PCT"].lt(float(pareto_pct)) & om["PARETO_L30"].gt(0)
                        if pareto_pct is not None else True)
    om["INELIGIBLE_REASON"] = np.select(
        [~om["STORE_IN_SCOPE"], ~om["SKU_IN_SCOPE"], ~zone_ok, ~om["IS_CUT_SIZE"], ~sold, ~depth_ok,
         ~om["FIT_NEED"].gt(0), ~om["PARETO_TOP"]],
        [np.where(store_reason.isin(("", "IN_SCOPE", "nan")), "STORE_NOT_IN_SCOPE", store_reason),
         np.where(sku_reason.isin(("", "IN_SCOPE", "nan")), "SKU_NOT_IN_SCOPE", sku_reason),
         "STORE_ZONE_MISSING_OR_UNRECOGNISED", "RPL_ALREADY_FULL_SIZE", "RPL_NEVER_SOLD_AT_STORE",
         "STORE_FIT_DEPTH_MISSING_OR_INVALID", "RPL_FIT_NEED_ZERO", "RPL_NOT_TOP_PARETO"],
        default="")
    om["ELIGIBLE"] = om["INELIGIBLE_REASON"].eq("")
    om["DEPTH"] = om["DEPTH"].fillna(0).astype(int)
    keep = (["BRANCH_CODE", "STORE_NAME", "ZONE", "SKU_GROUP", "NORMALIZED_FIT", "HELD_QTY"]
            + [held_col(s) for s in SIZE_ORDER]
            + ["LIFE_SOLD"] + [col for _, col, _ in SALES_WINDOW_DAYS]
            + ["RECENT_ROS", "IS_CUT_SIZE", "FIT_NEED", "DEPTH", "ELIGIBLE", "INELIGIBLE_REASON", "LATE_JIT_QTY",
               "PARETO_RANK", "PARETO_CUM_PCT", "PARETO_PRIOR_PCT"])
    return om[keep].sort_values(["SKU_GROUP", "BRANCH_CODE"], kind="mergesort").reset_index(drop=True)


def score_priority(candidates: pd.DataFrame, mode: str = RPL_PRIORITY_MODE) -> pd.DataFrame:
    """Rank eligible stores within each SKU. Ineligible rows get no score and no rank."""
    if mode not in RPL_PRIORITY_MODES:
        raise ValueError(f"Unknown RPL priority mode {mode!r}; expected one of {RPL_PRIORITY_MODES}")
    out = candidates.copy()
    eligible = out["ELIGIBLE"]
    weights = dict(RPL_PRIORITY_WEIGHTS)
    if mode == "SCORE_HELD":
        out["LOW_HELD"] = -out["HELD_QTY"]
        weights = {metric: 1 / 3 for metric in (*RPL_PRIORITY_WEIGHTS, "LOW_HELD")}
    for metric in weights:
        out[f"PCT_{metric}"] = np.nan
        out.loc[eligible, f"PCT_{metric}"] = (out[eligible].groupby("SKU_GROUP")[metric]
                                              .rank(method="average", pct=True))
    out["RPL_SCORE"] = sum(weight * out[f"PCT_{metric}"] for metric, weight in weights.items())
    keys = ["SKU_GROUP", "RPL_SCORE", "RECENT_ROS", "FIT_NEED", "LIFE_SOLD", "BRANCH_CODE"]
    ascending = [True, False, False, False, False, True]
    if mode == "HELD_FIRST":
        out["HELD_BUCKET"] = pd.cut(out["HELD_QTY"], RPL_HELD_BUCKETS, labels=False)
        keys.insert(1, "HELD_BUCKET"); ascending.insert(1, True)
    ordered = out[eligible].sort_values(keys, ascending=ascending, kind="mergesort")
    out["SKU_PRIORITY_RANK"] = pd.Series(ordered.groupby("SKU_GROUP").cumcount() + 1, index=ordered.index)
    out["SKU_PRIORITY_RANK"] = out["SKU_PRIORITY_RANK"].astype("Int64")
    return out


def _validate_inputs(sources: Mapping[str, pd.DataFrame], config: RunConfig, spec: CategorySpec):
    schema = validate_required_schema(sources)
    if (schema["STATUS"] == "FAIL").any():
        raise ValueError(f"Required source schema missing: {schema.loc[schema['STATUS'].eq('FAIL'), ['SOURCE', 'COLUMN']].to_dict('records')}")
    config_checks = validate_config(config, spec)
    if len(config_checks) and config_checks["STATUS"].eq("FAIL").any():
        raise ValueError(config_checks[config_checks["STATUS"].eq("FAIL")].to_dict("records"))
    return schema, config_checks


def prepare_rpl_inputs(sources: Mapping[str, pd.DataFrame], config: RunConfig, spec: CategorySpec | None = None,
                       priority_mode: str = RPL_PRIORITY_MODE, max_held: int | None = RPL_MAX_HELD,
                       pareto_pct: float | None = RPL_PARETO_PCT, estate_out: list | None = None) -> dict[str, Any]:
    """Everything run_replenishment reads before its loop: scoped candidates, ratios, warehouse pool.

    Shared with export_rpl_sim.py so the dashboard simulator starts from exactly the run's inputs.
    """
    cfg = config.normalized()
    spec = spec or CATEGORY_SPECS.get(normalize_token(config.category), JEANS)
    schema, config_checks = _validate_inputs(sources, config, spec)
    sources, source_override_audit = apply_authorized_source_overrides(sources)
    store_dim, sku_dim, warehouse_dim, unmapped = build_dimensions(sources, spec)
    source_quality = validate_source_quality(sources, store_dim, sku_dim, spec)
    if source_quality["STATUS"].eq("FAIL").any():
        raise ValueError(source_quality[source_quality["STATUS"].eq("FAIL")].to_dict("records"))
    selector_checks = validate_selector_matches(cfg, store_dim, sku_dim, warehouse_dim, spec)
    config_checks = pd.concat([config_checks, selector_checks], ignore_index=True)
    if len(config_checks) and config_checks["STATUS"].eq("FAIL").any():
        raise ValueError(config_checks[config_checks["STATUS"].eq("FAIL")].to_dict("records"))
    store_scope, sku_scope, wh_scope, filter_audit = apply_scopes(store_dim, sku_dim, warehouse_dim, cfg, spec)
    # The delivery-day filter is fresh's (FRESH_ORDER_DAY); RPL has its own RPL_ORDER_DAY in
    # the rulebooks, not wired yet -- a run with delivery_filter_enabled is refused rather
    # than silently filtered by the wrong day.
    if cfg.delivery_filter_enabled:
        raise ValueError("delivery_filter_enabled is not supported for RPL runs yet (RPL_ORDER_DAY is not wired).")
    calculated_need, prepared_master = calculate_need_v2(sources, sku_dim, spec)
    fit_includes, fit_excludes = set(cfg.include.get("fit", ())), set(cfg.exclude.get("fit", ()))
    need = scope_need(calculated_need, store_scope, fit_includes, fit_excludes, spec)
    # calculate_need_v2 returns the ACTIVE-fit population; plus/MP are flagged, and scoping
    # below removes them through sku_scope.
    candidates = score_priority(build_replenishment_candidates(
        sources, prepared_master, store_scope, sku_scope, need, spec, max_held, pareto_pct, estate_out), priority_mode)
    ratios = _ratio_lookup(build_size_ratios(sources, sku_dim, spec=spec))
    pool = build_candidate_stock(sources, sku_scope, wh_scope, spec, exclude_sale_stock=cfg.exclude_sale_stock)
    ledger_start = _ledger_from_candidates(pool)
    pool_skus = set(pool["SKU_GROUP"])
    return {"cfg": cfg, "spec": spec, "schema": schema, "config_checks": config_checks,
            "source_quality": source_quality, "store_scope": store_scope, "sku_scope": sku_scope,
            "wh_scope": wh_scope, "filter_audit": filter_audit, "need": need, "candidates": candidates,
            "ratios": ratios, "pool": pool, "ledger_start": ledger_start, "pool_skus": pool_skus,
            "sources": sources, "source_override_audit": source_override_audit, "unmapped": unmapped}


def run_replenishment(sources: Mapping[str, pd.DataFrame], config: RunConfig, run_id: str = "RPL",
                      spec: CategorySpec | None = None, priority_mode: str = RPL_PRIORITY_MODE,
                      over_depth_tolerance: int | None = RPL_OVER_DEPTH_TOLERANCE,
                      max_held: int | None = RPL_MAX_HELD, loop_mode: str = RPL_LOOP_MODE,
                      short_allowance: int | None = RPL_SHORTFALL_ALLOWANCE,
                      excluded_windows: Sequence[str] = (),
                      pareto_pct: float | None = RPL_PARETO_PCT, need_days: int | None = RPL_NEED_DAYS,
                      require_full_size: bool = RPL_REQUIRE_FULL_SIZE) -> EngineResult:
    """Plan the RPL top-ups against the warehouse planning ledger. WMS mapping is in enrich_rpl_result."""
    cfg = config.normalized()
    # Run-level window exclusion (Kanishk, 2026-11-02: a run without M-L-XL-XXL and XS-S-M-L). The
    # excluded windows leave EVERY pass, the "taken by a higher-priority store" test and the gates.
    approved = {"-".join(w): tuple(w) for w in SIZE_WINDOWS}
    excluded = tuple(dict.fromkeys(str(w).strip().upper() for w in excluded_windows if str(w).strip()))
    unknown = [w for w in excluded if w not in approved]
    if unknown:
        raise ValueError(f"excluded_windows not in the approved list {sorted(approved)}: {unknown}")
    windows = tuple(w for key, w in approved.items() if key not in excluded)
    if not windows:
        raise ValueError("excluded_windows removes every approved window")
    lo, hi = RPL_NEED_DAYS_RANGE
    if need_days is not None and not (float(need_days).is_integer() and lo <= int(need_days) <= hi):
        raise ValueError(f"need_days must be a whole number {lo}-{hi} or None, got {need_days!r}")
    if pareto_pct is not None and not 0 < float(pareto_pct) <= 100:
        raise ValueError(f"pareto_pct must be in (0, 100] or None, got {pareto_pct!r}")
    if loop_mode not in RPL_LOOP_MODES:
        raise ValueError(f"Unknown RPL loop mode {loop_mode!r}; expected one of {RPL_LOOP_MODES}")
    prep = prepare_rpl_inputs(sources, config, spec, priority_mode, max_held, pareto_pct)
    (spec, schema, config_checks, source_quality, store_scope, sku_scope, wh_scope, filter_audit, need, candidates,
     ratios, pool, ledger_start, pool_skus, sources, source_override_audit, unmapped) = (
        prep[k] for k in ("spec", "schema", "config_checks", "source_quality", "store_scope", "sku_scope", "wh_scope",
                          "filter_audit", "need", "candidates", "ratios", "pool", "ledger_start", "pool_skus",
                          "sources", "source_override_audit", "unmapped"))
    ledger = deepcopy(ledger_start)

    allocations, units, evaluations, stock_events, unfilled = [], [], [], [], []
    queue = candidates[candidates["ELIGIBLE"]].sort_values(["SKU_GROUP", "SKU_PRIORITY_RANK"], kind="mergesort")
    rows = queue.to_dict("records")
    reasons: dict[int, list[str]] = {i: [] for i in range(len(rows))}
    done: set[int] = set()

    def passes(row: Mapping[str, Any]) -> list[tuple[str, list[str], Sequence[Sequence[str]], int]]:
        zone = row["ZONE"]
        # allow_cross_zone False (default): own zone only. The pass list keeps its
        # length because attempt() indexes it; an empty warehouse list is a no-op.
        others = [w for w in WAREHOUSE_FACILITIES if w != zone] if cfg.allow_cross_zone else []
        own_first = [zone] + others
        full = [w for w in windows if w == SIZE_WINDOWS[0]]
        return [("RPL_SAME_FULL", [zone], full, 0),
                ("RPL_CROSS_FULL", others, full, 0),
                ("RPL_POOLED", own_first, windows, 0),
                ("RPL_FALLBACK_1", own_first, windows, 1),
                ("RPL_FALLBACK_2", own_first, windows, 2)]

    def commit(row, pass_name, warehouses, depth, step, curve, held) -> None:
        store, sku, fit, zone = row["BRANCH_CODE"], row["SKU_GROUP"], row["NORMALIZED_FIT"], row["ZONE"]
        event_base = {"RUN_ID": run_id, "BRANCH_CODE": store, "STORE_NAME": row["STORE_NAME"], "FIT": fit,
                      "SKU_GROUP": sku, "NEED_SLOT": int(row["SKU_PRIORITY_RANK"]), "PASS": pass_name,
                      "ORIGINAL_DEPTH": int(row["DEPTH"]), "EFFECTIVE_DEPTH": depth, "ORDER_TYPE": ORDER_TYPE_RPL}
        new_units, events = _allocate_physical(ledger, sku, warehouses, curve.send, event_base)
        units.extend(new_units); stock_events.extend(events)
        allocations.append({**event_base, "ZONE": zone, "WINDOW": "-".join(curve.window or ()),
                            "RATIO_SOURCE": curve.ratio_source, "FALLBACK_STEPS": step,
                            "DEPTH_FALLBACK_USED": step > 0, "HELD_QTY": row["HELD_QTY"],
                            **{held_col(s): int(held[s]) for s in SIZE_ORDER},
                            **{f"TARGET_{s}": int(curve.target.get(s, 0)) for s in SIZE_ORDER},
                            **{f"UNITS_{s}": int(curve.send[s]) for s in SIZE_ORDER},
                            **{f"TRIM_{s}": int((curve.trimmed or {}).get(s, 0)) for s in SIZE_ORDER},
                            "TOTAL_UNITS": int(sum(curve.send.values())),
                            "POST_TOTAL_UNITS": int(sum(held.values()) + sum(curve.send.values())),
                            **{f"SHORT_{s}": int((curve.shorted or {}).get(s, 0)) for s in SIZE_ORDER},
                            **{f"SIZECAP_{s}": int((curve.size_capped or {}).get(s, 0)) for s in SIZE_ORDER},
                            **{f"NEEDADD_{s}": int((curve.need_added or {}).get(s, 0)) for s in SIZE_ORDER},
                            "NEED_UNITS": need_units(row["SALES_LAST_30_DAYS"], need_days),
                            "SALES_LAST_30_DAYS": row["SALES_LAST_30_DAYS"],
                            "PARETO_RANK": row["PARETO_RANK"], "PARETO_CUM_PCT": row["PARETO_CUM_PCT"],
                            "PARETO_PRIOR_PCT": row["PARETO_PRIOR_PCT"],
                            "PLANNED_POST_TOTAL": int(curve.planned_post if curve.planned_post is not None else depth),
                            "SHORT_ALLOWANCE": shortfall_allowance(depth, short_allowance),
                            "OVER_DEPTH_TOLERANCE": over_depth_tolerance, "CAP_LIMITED": bool(curve.cap_limited),
                            "LIFE_SOLD": row["LIFE_SOLD"], "RECENT_ROS": row["RECENT_ROS"], "FIT_NEED": row["FIT_NEED"],
                            "RPL_SCORE": row["RPL_SCORE"], "SKU_PRIORITY_RANK": int(row["SKU_PRIORITY_RANK"])})

    def attempt(i: int, pass_no: int) -> bool:
        row = rows[i]
        store, sku, fit = row["BRANCH_CODE"], row["SKU_GROUP"], row["NORMALIZED_FIT"]
        if sku not in pool_skus:
            if "RPL_NO_WAREHOUSE_STOCK" not in reasons[i]:
                reasons[i].append("RPL_NO_WAREHOUSE_STOCK")
            return False
        pass_name, warehouses, windows, step = passes(row)[pass_no]
        ladder = depth_ladder(row["DEPTH"])
        if step >= len(ladder) or not warehouses or not windows:
            return False
        depth = ladder[step]
        held = {s: row[held_col(s)] for s in SIZE_ORDER}
        ratio, hist_units = ratios.get((store, fit), ({}, 0))
        avail = _available(ledger, sku, warehouses)
        curve = build_topup_curve(held, avail, ratio, depth, historical_units=hist_units, allowed_windows=windows,
                                  over_depth_tolerance=over_depth_tolerance, short_allowance=short_allowance,
                                  need_total=need_units(row["SALES_LAST_30_DAYS"], need_days),
                                  require_full_size=require_full_size)
        evaluations.append({"RUN_ID": run_id, "BRANCH_CODE": store, "SKU_GROUP": sku, "FIT": fit,
                            "PASS": pass_name, "REQUESTED_DEPTH": depth, "FALLBACK_STEP": step,
                            "WAREHOUSES_TESTED": "|".join(warehouses),
                            "DECISION": "FEASIBLE" if curve.feasible else "REJECT",
                            "REASON_CODE": "FEASIBLE" if curve.feasible else curve.failure_code,
                            "HELD_BY_SIZE": json.dumps(held, sort_keys=True, default=int),
                            "STOCK_BEFORE_BY_SIZE": json.dumps(avail, sort_keys=True),
                            "SEND_BY_SIZE": json.dumps(curve.send, sort_keys=True),
                            "CHOSEN_WINDOW": "-".join(curve.window or ())})
        if not curve.feasible:
            reasons[i].append(curve.failure_code or "NO_FEASIBLE_TOPUP")
            return False
        commit(row, pass_name, warehouses, depth, step, curve, held)
        done.add(i)
        return True

    n_passes = 5
    if loop_mode == "PASS_FIRST":
        for pass_no in range(n_passes):
            for i in range(len(rows)):
                if i not in done:
                    attempt(i, pass_no)
    else:
        for i in range(len(rows)):
            for pass_no in range(n_passes):
                if attempt(i, pass_no):
                    break

    for i, row in enumerate(rows):
        if i in done:
            continue
        sku = row["SKU_GROUP"]
        held = {s: row[held_col(s)] for s in SIZE_ORDER}
        ratio, hist_units = ratios.get((row["BRANCH_CODE"], row["NORMALIZED_FIT"]), ({}, 0))
        # Would this store have been served had it been first in the SKU's queue? Then the
        # warehouse had the stock and a higher-priority store took it -- scarcity BETWEEN
        # stores, which reads very differently from stock that was never there.
        taken = sku in pool_skus and any(
            build_topup_curve(held, _available(ledger_start, sku, list(WAREHOUSE_FACILITIES)), ratio, depth,
                              historical_units=hist_units, allowed_windows=windows,
                              over_depth_tolerance=over_depth_tolerance,
                              short_allowance=short_allowance,
                              need_total=need_units(row["SALES_LAST_30_DAYS"], need_days),
                              require_full_size=require_full_size).feasible
            for depth in depth_ladder(row["DEPTH"]))
        rs = reasons[i]
        if taken:
            rs.append("RPL_STOCK_TAKEN_BY_HIGHER_PRIORITY_STORE")
        primary = ("RPL_NO_WAREHOUSE_STOCK" if "RPL_NO_WAREHOUSE_STOCK" in rs
                   else "RPL_STOCK_TAKEN_BY_HIGHER_PRIORITY_STORE" if taken
                   else "INSUFFICIENT_DEPTH_AFTER_FALLBACK" if "RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE" in rs
                   else "WINDOW_SIZE_STOCK_SHORTAGE" if "MISSING_MANDATORY_SIZE" in rs
                   else "RPL_NOT_FULL_SIZE_POST" if "RPL_NOT_FULL_SIZE_POST" in rs
                   else (rs[-1] if rs else "NO_FEASIBLE_TOPUP"))
        unfilled.append({**{k: row[k] for k in ("BRANCH_CODE", "STORE_NAME", "ZONE", "SKU_GROUP", "NORMALIZED_FIT",
                                                "HELD_QTY", "DEPTH", "SKU_PRIORITY_RANK", "RPL_SCORE")},
                         "RUN_ID": run_id, "ELIGIBLE": True, "PRIMARY_REASON": primary,
                         "CONTRIBUTING_REASONS": "|".join(sorted(set(rs)))})

    def ledger_frame(entries: Mapping, column: str) -> pd.DataFrame:
        return pd.DataFrame([{"SKU_GROUP": k[0], "WAREHOUSE_LOCATION": k[1], "SIZE": k[2], column: v}
                             for k, v in sorted(entries.items())],
                            columns=["SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE", column])

    allocation_options = pd.DataFrame(allocations)
    allocation_units = pd.DataFrame(units, columns=["RUN_ID", "BRANCH_CODE", "STORE_NAME", "FIT", "SKU_GROUP", "NEED_SLOT",
                                                    "PASS", "ORIGINAL_DEPTH", "EFFECTIVE_DEPTH", "ORDER_TYPE",
                                                    "WAREHOUSE_LOCATION", "SIZE", "ALLOCATED_QTY"])
    unfulfilled = pd.DataFrame(unfilled)
    eligible_n = int(candidates["ELIGIBLE"].sum())
    metrics = {"rpl_trigger_rows": len(candidates), "rpl_eligible_options": eligible_n,
               "rpl_allocated_options": len(allocation_options), "rpl_unfilled_options": len(unfulfilled),
               "allocated_units": int(allocation_units["ALLOCATED_QTY"].sum()) if len(allocation_units) else 0,
               "rpl_priority_mode": priority_mode, "rpl_loop_mode": loop_mode, "rpl_excluded_windows": "|".join(excluded), "rpl_short_allowance": short_allowance, "rpl_max_held": max_held, "rpl_over_depth_tolerance": over_depth_tolerance,
               "rpl_trimmed_units": int(allocation_options[[f"TRIM_{s}" for s in SIZE_ORDER]].sum().sum()) if len(allocation_options) else 0,
               "rpl_cap_limited_options": int(allocation_options["CAP_LIMITED"].sum()) if len(allocation_options) else 0,
               **late_jit_by_size(sources.get("late_jit"))[1],
               "rpl_late_jit_options": int(candidates["LATE_JIT_QTY"].gt(0).sum()) if "LATE_JIT_QTY" in candidates else 0,
               "rpl_size_capped_units": int(allocation_options[[f"SIZECAP_{s}" for s in SIZE_ORDER]].sum().sum()) if len(allocation_options) else 0,
               "rpl_size_capped_options": int(allocation_options[[f"SIZECAP_{s}" for s in SIZE_ORDER]].sum(axis=1).gt(0).sum()) if len(allocation_options) else 0,
               "rpl_pareto_pct": pareto_pct, "rpl_need_days": need_days, "rpl_require_full_size": bool(require_full_size),
               "rpl_pareto_excluded_options": int(candidates["INELIGIBLE_REASON"].eq("RPL_NOT_TOP_PARETO").sum()),
               "rpl_need_added_units": int(allocation_options[[f"NEEDADD_{s}" for s in SIZE_ORDER]].sum().sum()) if len(allocation_options) else 0,
               "rpl_need_added_options": int(allocation_options[[f"NEEDADD_{s}" for s in SIZE_ORDER]].sum(axis=1).gt(0).sum()) if len(allocation_options) else 0,
               "rpl_not_full_size_post_options": int(unfulfilled["PRIMARY_REASON"].eq("RPL_NOT_FULL_SIZE_POST").sum()) if len(unfulfilled) else 0,
               "rpl_fallback_options": int(allocation_options["DEPTH_FALLBACK_USED"].sum()) if len(allocation_options) else 0,
               "rpl_stores_served": int(allocation_options["BRANCH_CODE"].nunique()) if len(allocation_options) else 0}
    datasets = {"schema_validation": schema, "source_quality": source_quality, "config_validation": config_checks,
                "store_dim": store_scope, "sku_dim": sku_scope, "warehouse_dim": wh_scope, "filter_audit": filter_audit,
                "need_components": need, "rpl_candidates": candidates, "candidate_base": pool,
                "allocation_options": allocation_options, "allocation_units": allocation_units,
                "candidate_evaluations": pd.DataFrame(evaluations), "stock_ledger_events": pd.DataFrame(stock_events),
                "stock_ledger_start": ledger_frame(ledger_start, "START_QTY"),
                "stock_ledger_end": ledger_frame(ledger, "END_QTY"),
                "unfulfilled_need": _unfilled_frame(unfulfilled),
                "unmapped_fit_corrections": unmapped, "source_override_audit": source_override_audit}
    return EngineResult("RPL", datasets, metrics)


def _unfilled_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["RUN_ID", "BRANCH_CODE", "STORE_NAME", "ZONE", "SKU_GROUP", "NORMALIZED_FIT",
                                       "HELD_QTY", "DEPTH", "SKU_PRIORITY_RANK", "RPL_SCORE", "ELIGIBLE",
                                       "PRIMARY_REASON", "CONTRIBUTING_REASONS"])


def validate_rpl_result(result: EngineResult, wms_feasible: pd.DataFrame, wms_blocked: pd.DataFrame,
                        run_id: str) -> pd.DataFrame:
    """Hard gates for an RPL run. Any FAIL blocks the WMS file."""
    ds = result.datasets
    alloc, units, unfilled, cands = ds["allocation_options"], ds["allocation_units"], ds["unfulfilled_need"], ds["rpl_candidates"]
    checks = []
    def add(name: str, ok: bool, observed: Any, detail: str = ""):
        checks.append({"RUN_ID": run_id, "CHECK": name, "STATUS": "PASS" if ok else "FAIL", "OBSERVED": observed, "DETAIL": detail})
    add("REQUIRED_SCHEMA_PRESENT", ds["schema_validation"]["STATUS"].eq("PASS").all(), int(ds["schema_validation"]["STATUS"].eq("FAIL").sum()))
    add("SOURCE_QUALITY_HAS_NO_FAILURE", not ds["source_quality"]["STATUS"].eq("FAIL").any(), int(ds["source_quality"]["STATUS"].eq("FAIL").sum()))
    add("CONFIGURATION_VALID", not ds["config_validation"]["STATUS"].eq("FAIL").any(), int(ds["config_validation"]["STATUS"].eq("FAIL").sum()))
    eligible_n = int(cands["ELIGIBLE"].sum())
    add("RPL_CANDIDATE_RECONCILIATION", eligible_n == len(alloc) + len(unfilled), f"{eligible_n}={len(alloc)}+{len(unfilled)}",
        "Every eligible store x SKU is either topped up or unfilled with a reason.")
    if len(alloc):
        key = cands.set_index(["BRANCH_CODE", "SKU_GROUP"])
        joined = alloc.join(key[["HELD_QTY", "LIFE_SOLD", "IS_CUT_SIZE", "FIT_NEED", "ELIGIBLE"]],
                            on=["BRANCH_CODE", "SKU_GROUP"], rsuffix="_CAND")
        # Cut size is re-derived from the per-size HELD columns on the allocated row itself, not
        # trusted from the candidate flag, so the gate checks the rule rather than its own output.
        recut = alloc.apply(lambda r: is_cut_size({s: r[held_col(s)] for s in SIZE_ORDER}), axis=1)
        max_held = result.metrics.get("rpl_max_held", RPL_MAX_HELD)
        held_ok = joined["HELD_QTY_CAND"].ge(RPL_MIN_HELD) & (joined["HELD_QTY_CAND"].le(max_held) if max_held is not None else True)
        trigger_bad = int((~held_ok
                           | ~joined["LIFE_SOLD_CAND"].gt(0) | ~recut | ~joined["FIT_NEED_CAND"].gt(0)
                           | ~joined["ELIGIBLE"].fillna(False).astype(bool)).sum())
        zero_held = int(alloc["HELD_QTY"].le(0).sum())
        topup_bad = 0
        post_window_bad = 0
        for row in alloc.to_dict("records"):
            window = tuple(str(row["WINDOW"]).split("-"))
            # The top-up identity is defined on the window the curve was BUILT for; the facility
            # minimum may have restated WINDOW to a narrower allowed one (TARGET_WINDOW keeps it).
            built = tuple(str(row.get("TARGET_WINDOW") or row["WINDOW"]).split("-")) if pd.notna(row.get("TARGET_WINDOW")) else window
            for s in SIZE_ORDER:
                expected = (max(row[f"TARGET_{s}"] - row[held_col(s)], 0) + row.get(f"NEEDADD_{s}", 0) - row.get(f"SIZECAP_{s}", 0) - row.get(f"TRIM_{s}", 0)
                            - row.get(f"SHORT_{s}", 0) + row.get(f"FACMIN_{s}", 0)) if s in built else 0
                topup_bad += int(row[f"UNITS_{s}"] != expected)
            post_window_bad += int(any(row[held_col(s)] + row[f"UNITS_{s}"] < 1 for s in window))
            topup_bad += int(sum(row[f"UNITS_{s}"] for s in SIZE_ORDER) != row["TOTAL_UNITS"] or row["TOTAL_UNITS"] <= 0)
        # Shortfall and cap are judged on the allocation loop's own result, BEFORE the facility
        # minimum moved units (its top-ups and trims are audited separately, as in fresh).
        pre_min_post = alloc["POST_TOTAL_UNITS"] - (pd.to_numeric(alloc["FACILITY_MINIMUM_DELTA"], errors="coerce").fillna(0)
                                                    if "FACILITY_MINIMUM_DELTA" in alloc else 0)
        shorted_rows = alloc[[f"SHORT_{s}" for s in SIZE_ORDER]].sum(axis=1).gt(0) if "SHORT_XS" in alloc else pd.Series(False, index=alloc.index)
        planned = alloc["PLANNED_POST_TOTAL"] if "PLANNED_POST_TOTAL" in alloc else alloc["EFFECTIVE_DEPTH"]
        short_bad = int((shorted_rows & (pre_min_post.lt(planned - alloc["SHORT_ALLOWANCE"])
                                         | alloc["SHORT_ALLOWANCE"].le(0))).sum()) if shorted_rows.any() else 0
        tol = alloc["OVER_DEPTH_TOLERANCE"]
        cap_bad = int((tol.notna() & ~alloc["CAP_LIMITED"]
                       & pre_min_post.gt(alloc["EFFECTIVE_DEPTH"] + tol.fillna(0))).sum())
        ladder_bad = int(sum(int(r["EFFECTIVE_DEPTH"]) not in depth_ladder(int(r["ORIGINAL_DEPTH"]))
                             for r in alloc.to_dict("records")))
        window_bad = int((~alloc["WINDOW"].isin({"-".join(w) for w in SIZE_WINDOWS})).sum())
        dupes = int(alloc.duplicated(["BRANCH_CODE", "SKU_GROUP"], keep=False).sum())
        plus = int(alloc["SKU_GROUP"].map(is_plus_size_sku).sum())
        in_scope_stores = set(ds["store_dim"].loc[ds["store_dim"]["IN_SCOPE"], "BRANCH_CODE"])
        in_scope_skus = set(ds["sku_dim"].loc[ds["sku_dim"]["IN_SCOPE"], "SKU_GROUP"])
        excluded = int((~alloc["BRANCH_CODE"].isin(in_scope_stores) | ~alloc["SKU_GROUP"].isin(in_scope_skus)).sum())
        order_type_bad = int(alloc["ORDER_TYPE"].ne(ORDER_TYPE_RPL).sum())
    else:
        trigger_bad = zero_held = topup_bad = post_window_bad = ladder_bad = window_bad = dupes = plus = excluded = order_type_bad = cap_bad = short_bad = 0
    add("RPL_TRIGGER_COMPLIANCE", trigger_bad == 0, trigger_bad, f"Allocated rows must hold {RPL_MIN_HELD}..{result.metrics.get('rpl_max_held', RPL_MAX_HELD) or 'no limit'}, be cut size, have sold at the store and have fit NEED > 0.")
    add("RPL_NO_ZERO_HELD_SKU", zero_held == 0, zero_held, "Zero-held SKUs belong to fresh STORE REPEAT.")
    add("RPL_UNITS_EQUAL_TOPUP", topup_bad == 0, topup_bad, "UNITS = max(TARGET - HELD, 0) - TRIM - SHORT inside the window, 0 outside, total > 0.")
    add("RPL_POST_WINDOW_COMPLIANCE", post_window_bad == 0, post_window_bad, "Store stock after RPL covers every size of the window.")
    add("APPROVED_SIZE_WINDOW_ONLY", window_bad == 0, window_bad)
    run_excluded = {w for w in str(result.metrics.get("rpl_excluded_windows", "") or "").split("|") if w}
    excluded_bad = int(alloc["WINDOW"].isin(run_excluded).sum()) if len(alloc) and run_excluded else 0
    add("RPL_NO_EXCLUDED_WINDOW", excluded_bad == 0, excluded_bad,
        f"Windows excluded for this run: {sorted(run_excluded) or 'none'}.")
    add("RPL_SHORTFALL_WITHIN_ALLOWANCE", short_bad == 0, short_bad,
        "A short send (warehouse below target in a size) only at depth >= 15 and only to within the allowance of depth.")
    size_bad = int(sum(int(r.get(f"UNITS_{s}", 0)) > RPL_SIZE_CAP[s] for r in alloc.to_dict("records") for s in SIZE_ORDER)) \
        if len(alloc) and RPL_SIZE_CAP else 0
    m = result.metrics
    pareto_pct, need_days, full_req = m.get("rpl_pareto_pct"), m.get("rpl_need_days"), m.get("rpl_require_full_size")
    recs = alloc.to_dict("records") if len(alloc) else []
    pareto_bad = sum(not (float(r.get("PARETO_PRIOR_PCT", 100)) < float(pareto_pct)
                          and float(r.get("SALES_LAST_30_DAYS", 0)) > 0) for r in recs) if pareto_pct is not None else 0
    need_bad = 0
    if need_days:
        for r in recs:
            ns = need_by_size({s: int(r[f"TARGET_{s}"]) for s in SIZE_ORDER}, int(r["NEED_UNITS"] or 0))
            need_bad += int(any(int(r[f"UNITS_{s}"]) - int(r.get(f"FACMIN_{s}", 0) or 0)
                                > max(max(ns[s], int(r[f"TARGET_{s}"])) - int(r[held_col(s)]), 0)
                                for s in SIZE_ORDER))
    full_bad = sum(not is_full_size({s: int(r[held_col(s)]) + int(r[f"UNITS_{s}"]) for s in SIZE_ORDER})
                   for r in recs) if full_req else 0
    add("RPL_PARETO", pareto_bad == 0, pareto_bad,
        f"Allocated styles are in the store's top {pareto_pct}% by L30 units." if pareto_pct is not None else "Pareto off.")
    add("RPL_NEED_CAP", need_bad == 0, need_bad,
        f"Units per size <= max({need_days}-day L30 need, depth-ratio units) less held." if need_days else "Need cap off.")
    add("RPL_FULL_SIZE_POST", full_bad == 0, full_bad,
        "Held + JIT + replen is a full size set (>=3 of S/M/L/XL, >=4 sizes)." if full_req else "Full-size check off.")
    add("RPL_SIZE_CAP", size_bad == 0, size_bad,
        f"Units sent per size <= {RPL_SIZE_CAP} (after the facility minimum too)." if RPL_SIZE_CAP else "Per-size cap off.")
    add("RPL_POST_TOTAL_WITHIN_CAP", cap_bad == 0, cap_bad,
        "Store total after RPL <= effective depth + tolerance, unless CAP_LIMITED (held stock alone exceeds it).")
    add("RPL_DEPTH_LADDER", ladder_bad == 0, ladder_bad, "Effective depth is the original or at most two fallback steps.")
    add("NO_DUPLICATE_STORE_SKU", dupes == 0, dupes)
    add("NO_PLUS_SIZE_ALLOCATION", plus == 0, plus)
    add("NO_EXCLUDED_ENTITY_ALLOCATION", excluded == 0, excluded)
    add("RPL_ORDER_TYPE", order_type_bad == 0, order_type_bad)
    end = ds["stock_ledger_end"]
    add("NO_NEGATIVE_STOCK", not end["END_QTY"].lt(0).any(), int(end["END_QTY"].lt(0).sum()))
    stock_alloc = (units.groupby(["SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE"], as_index=False)["ALLOCATED_QTY"].sum()
                   if len(units) else pd.DataFrame(columns=["SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE", "ALLOCATED_QTY"]))
    rec = ds["stock_ledger_start"].merge(end, on=["SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE"]).merge(
        stock_alloc, on=["SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE"], how="left")
    rec["ALLOCATED_QTY"] = rec["ALLOCATED_QTY"].fillna(0)
    rec["DIFF"] = rec["START_QTY"] - rec["ALLOCATED_QTY"] - rec["END_QTY"]
    ds["stock_conservation"] = rec
    add("STOCK_CONSERVATION", rec["DIFF"].eq(0).all(), float(rec["DIFF"].abs().sum()))
    option_units = int(alloc["TOTAL_UNITS"].sum()) if len(alloc) else 0
    planned = int(units["ALLOCATED_QTY"].sum()) if len(units) else 0
    add("RPL_OPTION_UNIT_RECONCILIATION", option_units == planned, f"{option_units}={planned}")
    allowed_wh = set(ds["warehouse_dim"].loc[ds["warehouse_dim"]["IN_SCOPE"], "WAREHOUSE_LOCATION"])
    add("NO_EXCLUDED_WAREHOUSE_ALLOCATION", not len(units) or units["WAREHOUSE_LOCATION"].isin(allowed_wh).all(),
        int((~units["WAREHOUSE_LOCATION"].isin(allowed_wh)).sum()) if len(units) else 0)
    allowed_fac = set(ds["warehouse_dim"].loc[ds["warehouse_dim"]["IN_SCOPE"], "FACILITY"])
    fac_bad = int((~wms_feasible["FACILITY"].isin(allowed_fac)).sum()) if len(wms_feasible) else 0
    add("NO_EXCLUDED_FACILITY_WMS_ROW", fac_bad == 0, fac_bad)
    feasible = int(wms_feasible["WMS_FEASIBLE_QTY"].sum()) if len(wms_feasible) else 0
    blocked = int(wms_blocked["BLOCKED_QTY"].sum()) if len(wms_blocked) else 0
    add("WMS_PLANNED_RECONCILIATION", planned == feasible + blocked, f"{planned}={feasible}+{blocked}")
    minimum = int(result.metrics.get("rpl_facility_minimum", 0) or 0)
    if minimum and len(wms_feasible):
        orders = wms_feasible.groupby(["BRANCH_CODE", "FACILITY"])["WMS_FEASIBLE_QTY"].sum()
        below = int(orders.lt(minimum).sum())
    else:
        below = 0
    add("RPL_FACILITY_MINIMUM_ORDER", below == 0, below,
        f"Every store x facility order >= {minimum} units." if minimum else "Facility minimum switched off for this run.")
    add("WMS_100_PERCENT_FEASIBLE", blocked == 0, blocked, "Hard production gate; blocked rows remain excluded from the WMS order.")
    traced = (unfilled["PRIMARY_REASON"].astype(str).str.len().gt(0)
              & unfilled["CONTRIBUTING_REASONS"].astype(str).str.len().gt(0)) if len(unfilled) else pd.Series(dtype=bool)
    add("TERMINAL_REASON_COVERAGE", bool(traced.all()) if len(unfilled) else True, f"{int(traced.sum())}/{len(unfilled)}")
    ds["validation_results"] = pd.DataFrame(checks)
    return ds["validation_results"]


def apply_rpl_facility_minimum(result: EngineResult, wms_mapping: pd.DataFrame, live_ledger: Mapping[tuple, int],
                               run_id: str, spec: CategorySpec = JEANS, max_iterations: int = 5,
                               mode: str = "TOPUP") -> pd.DataFrame:
    """The fresh engine's per-(store, facility) minimum order (apply_facility_minimum_order), for RPL.

    Same rule (Kanishk, 2026-11-02: "the working of minimum 15 from one warehouse"): orders under
    the floor (10) are trimmed, orders of floor..14 are topped up to the minimum (15) from units free
    in BOTH the live Unicommerce ledger and the planning ledger -- by adding to lines already in that
    order, as fresh does -- or trimmed when the top-up cannot reach it; trims run before top-ups and
    the loop repeats to a fixed point. Two RPL-specific changes, both because RPL sends a TOP-UP:
      * Cascade test: after a facility's lines go, does the store's HELD stock plus what still
        arrives from the other facility cover ANY window allowed in this run (Kanishk, 2026-11-02:
        "any of the allowed windows works")? Fresh counts sent sizes only and accepts any approved
        window; RPL counts held stock too and never accepts a window excluded for the run. An
        option kept on a narrower window is restated to it (TARGET_WINDOW keeps the one built).
      * Option restatement keeps EFFECTIVE_DEPTH (fresh resets it to units sent, which is its
        depth); the per-size change is recorded in FACMIN_<size> so the gates can account for it.
    Returns the adjusted WMS frame; allocation_options/units/ledger/unfilled are updated in place.
    """
    minimum = int(getattr(spec, "minimum_facility_order_units", 0) or 0)
    floor = int(getattr(spec, "facility_order_topup_floor", 0) or 0)
    if str(mode).upper() == "REMOVE":
        floor = minimum  # every order under the minimum is removed; nothing is topped up
    audit_cols = ["RUN_ID", "ITERATION", "BRANCH_CODE", "FACILITY", "ACTION", "UNITS_BEFORE",
                  "UNITS_AFTER", "UNITS_DELTA", "SKU_GROUPS", "REASON"]
    metrics = {"facility_orders_below_minimum": 0, "units_trimmed_small_orders": 0, "units_trimmed_cascade": 0,
               "units_topped_up": 0, "units_trimmed_failed_topup": 0, "orders_left_below_minimum": 0,
               "facility_minimum_iterations": 0, "rpl_options_dropped_by_facility_minimum": 0}
    ds = result.datasets
    alloc = ds["allocation_options"]
    if minimum <= 0 or not len(wms_mapping) or not len(alloc):
        ds["wms_minimum_order_audit"] = pd.DataFrame(columns=audit_cols)
        result.metrics.update(metrics)
        return wms_mapping
    held = {(r["BRANCH_CODE"], r["SKU_GROUP"]): {s: int(r[held_col(s)]) for s in SIZE_ORDER} for r in alloc.to_dict("records")}
    window_of = {(r["BRANCH_CODE"], r["SKU_GROUP"]): tuple(str(r["WINDOW"]).split("-")) for r in alloc.to_dict("records")}
    run_excluded = {w for w in str(result.metrics.get("rpl_excluded_windows", "") or "").split("|") if w}
    allowed = [tuple(w) for w in SIZE_WINDOWS if "-".join(w) not in run_excluded]
    full_required = bool(result.metrics.get("rpl_require_full_size", False))

    def covered_window(h: Mapping[str, int], sent: Mapping[str, int], own: tuple) -> tuple | None:
        """The option's own window if still covered, else the first (widest) allowed one covered."""
        post = {s: int(h.get(s, 0)) + int(sent.get(s, 0)) for s in SIZE_ORDER}
        # A trim may not leave a broken set when the run requires a full size set after replen.
        if full_required and not is_full_size(post):
            return None
        for w in [own] + [w for w in allowed if w != own]:
            if all(post[s] >= 1 for s in w):
                return w
        return None

    wms = wms_mapping.copy().reset_index(drop=True)
    wms["_KEEP"] = True
    ledger = {k: int(v) for k, v in live_ledger.items()}
    end = ds.get("stock_ledger_end", pd.DataFrame())
    catalogue = {(r["SKU_GROUP"], r["WAREHOUSE_LOCATION"], r["SIZE"]): int(r["END_QTY"]) for r in end.to_dict("records")}
    audit_rows: list[dict] = []

    def order_totals() -> pd.Series:
        live = wms[wms["_KEEP"]]
        return live.groupby(["BRANCH_CODE", "FACILITY"])["WMS_FEASIBLE_QTY"].sum() if len(live) else pd.Series(dtype=int)

    def option_survives(store: str, sku: str) -> bool:
        m = wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["SKU_GROUP"].eq(sku)
        sent = wms.loc[m].groupby("SIZE")["WMS_FEASIBLE_QTY"].sum().to_dict()
        return covered_window(held.get((store, sku), {}), sent, window_of.get((store, sku), ())) is not None

    def release(idx) -> None:
        for row in wms.loc[idx].to_dict("records"):
            key = (row["ITEM_SKUCODE"], row["FACILITY"])
            ledger[key] = ledger.get(key, 0) + int(row["WMS_FEASIBLE_QTY"])

    def current_qty(store: str, facility: str) -> int:
        # Read live, not from the totals taken at the start of the pass: a cascade earlier in the
        # same pass can already have removed some of this order's lines. (Fresh reads the stale
        # totals, which leaves its audit -- not its units -- overstating trims.)
        m = wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["FACILITY"].eq(facility)
        return int(wms.loc[m, "WMS_FEASIBLE_QTY"].sum())

    def trim(store: str, facility: str) -> tuple[list[str], int, list[str]]:
        own = wms.index[wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["FACILITY"].eq(facility)]
        skus = sorted(set(wms.loc[own, "SKU_GROUP"]))
        release(own); wms.loc[own, "_KEEP"] = False
        cascade_units, cascade_skus = 0, []
        for sku in skus:
            if option_survives(store, sku):
                continue
            other = wms.index[wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["SKU_GROUP"].eq(sku)]
            if not len(other):
                continue
            cascade_units += int(wms.loc[other, "WMS_FEASIBLE_QTY"].sum()); cascade_skus.append(sku)
            release(other); wms.loc[other, "_KEEP"] = False
        return skus, cascade_units, cascade_skus

    for iteration in range(1, max_iterations + 1):
        totals = order_totals()
        short = sorted(k for k, q in totals.items() if q < minimum)
        if not short:
            break
        metrics["facility_minimum_iterations"] = iteration
        if iteration == 1:
            metrics["facility_orders_below_minimum"] = len(short)
        progressed = False
        for store, facility in short:
            qty = current_qty(store, facility)
            if qty >= floor or qty == 0:
                continue
            skus, c_units, c_skus = trim(store, facility); progressed = True
            metrics["units_trimmed_small_orders"] += qty; metrics["units_trimmed_cascade"] += c_units
            audit_rows.append({"RUN_ID": run_id, "ITERATION": iteration, "BRANCH_CODE": store, "FACILITY": facility,
                               "ACTION": "TRIMMED_CASE2_CASCADE" if c_skus else "TRIMMED_CASE1",
                               "UNITS_BEFORE": qty, "UNITS_AFTER": 0, "UNITS_DELTA": -(qty + c_units),
                               "SKU_GROUPS": "|".join(skus),
                               "REASON": (f"below floor {floor}; window broke for {'|'.join(c_skus)} -> {c_units} units also "
                                          f"removed elsewhere") if c_skus
                                         else f"below floor {floor}; window still covered by store stock + other facility"})
        totals = order_totals()
        for store, facility in sorted(k for k, q in totals.items() if q < minimum):
            qty = current_qty(store, facility)
            if qty < floor or qty >= minimum:
                continue
            need = minimum - qty
            own = wms.index[wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["FACILITY"].eq(facility)]
            lines = [(idx, (wms.at[idx, "ITEM_SKUCODE"], facility),
                      (wms.at[idx, "SKU_GROUP"], wms.at[idx, "WAREHOUSE_LOCATION"], wms.at[idx, "SIZE"])) for idx in own]
            # The per-size cap holds for top-ups too: a store x SKU x size already at RPL_SIZE_CAP
            # takes no top-up unit, and one with room for n more keeps at most n of its lines here
            # (each line takes at most one unit).
            if RPL_SIZE_CAP:
                kept = wms[wms["_KEEP"] & wms["BRANCH_CODE"].eq(store)]
                used = kept.groupby(["SKU_GROUP", "SIZE"])["WMS_FEASIBLE_QTY"].sum().to_dict()
                room = {k: int(RPL_SIZE_CAP.get(k[1], 10 ** 9)) - int(v) for k, v in used.items()}
                capped_lines = []
                for line in lines:
                    k = (wms.at[line[0], "SKU_GROUP"], wms.at[line[0], "SIZE"])
                    if room.get(k, 0) > 0:
                        capped_lines.append(line); room[k] -= 1
                lines = capped_lines
            # Spread, never piled: one unit per line per round (spread_topup_plan).
            plan, need = spread_topup_plan(lines, need,
                                           lambda k, c: min(int(ledger.get(k, 0)), int(catalogue.get(c, 0))))
            if need <= 0:
                for idx, key, cat_key, take in plan:
                    ledger[key] -= take; catalogue[cat_key] -= take
                    wms.at[idx, "WMS_FEASIBLE_QTY"] = int(wms.at[idx, "WMS_FEASIBLE_QTY"]) + take
                metrics["units_topped_up"] += minimum - qty; progressed = True
                audit_rows.append({"RUN_ID": run_id, "ITERATION": iteration, "BRANCH_CODE": store, "FACILITY": facility,
                                   "ACTION": "TOPPED_UP", "UNITS_BEFORE": qty, "UNITS_AFTER": minimum,
                                   "UNITS_DELTA": minimum - qty,
                                   "SKU_GROUPS": "|".join(sorted({wms.at[i, "SKU_GROUP"] for i, _, _, _ in plan})),
                                   "REASON": f"raised to the {minimum}-unit minimum from leftover live stock"})
                continue
            skus, c_units, c_skus = trim(store, facility); progressed = True
            metrics["units_trimmed_failed_topup"] += qty; metrics["units_trimmed_cascade"] += c_units
            audit_rows.append({"RUN_ID": run_id, "ITERATION": iteration, "BRANCH_CODE": store, "FACILITY": facility,
                               "ACTION": "TRIMMED_AFTER_FAILED_TOPUP", "UNITS_BEFORE": qty, "UNITS_AFTER": 0,
                               "UNITS_DELTA": -(qty + c_units), "SKU_GROUPS": "|".join(skus),
                               "REASON": f"only {minimum - qty - need} of {minimum - qty} top-up units available"})
        if not progressed:
            break

    final = order_totals()
    metrics["orders_left_below_minimum"] = int((final < minimum).sum()) if len(final) else 0
    kept = wms[wms["_KEEP"]].drop(columns=["_KEEP"]).reset_index(drop=True)
    before_units = ds["allocation_units"]
    after_units = _rebuild_allocation_units(before_units, kept)
    _apply_ledger_delta(result, before_units, after_units)
    ds["allocation_units"] = after_units

    # Restate options: per-size units from what survived, FACMIN_<size> = the signed change.
    by_size: dict[tuple, dict[str, int]] = {}
    for r in after_units.groupby(["BRANCH_CODE", "SKU_GROUP", "SIZE"], as_index=False)["ALLOCATED_QTY"].sum().to_dict("records"):
        by_size.setdefault((r["BRANCH_CODE"], r["SKU_GROUP"]), {})[r["SIZE"]] = int(r["ALLOCATED_QTY"])
    keep_rows, dropped = [], []
    for row in alloc.to_dict("records"):
        key = (row["BRANCH_CODE"], row["SKU_GROUP"])
        sizes = by_size.get(key, {})
        h = held[key]
        window = covered_window(h, sizes, window_of[key])
        if not sizes or sum(sizes.values()) <= 0 or window is None:
            dropped.append(row)
            continue
        row["TARGET_WINDOW"] = row["WINDOW"]
        row["WINDOW"] = "-".join(window)
        for s in SIZE_ORDER:
            row[f"FACMIN_{s}"] = int(sizes.get(s, 0)) - int(row[f"UNITS_{s}"])
            row[f"UNITS_{s}"] = int(sizes.get(s, 0))
        row["FACILITY_MINIMUM_DELTA"] = sum(row[f"FACMIN_{s}"] for s in SIZE_ORDER)
        row["TOTAL_UNITS"] = int(sum(sizes.values()))
        row["POST_TOTAL_UNITS"] = int(sum(h.values()) + row["TOTAL_UNITS"])
        keep_rows.append(row)
    cols = list(alloc.columns) + [c for c in [f"FACMIN_{s}" for s in SIZE_ORDER] + ["FACILITY_MINIMUM_DELTA", "TARGET_WINDOW"]
                                  if c not in alloc.columns]
    ds["allocation_options"] = pd.DataFrame(keep_rows, columns=cols)
    if dropped:
        extra = pd.DataFrame([{"RUN_ID": run_id, "BRANCH_CODE": r["BRANCH_CODE"], "STORE_NAME": r["STORE_NAME"],
                               "ZONE": r["ZONE"], "SKU_GROUP": r["SKU_GROUP"], "NORMALIZED_FIT": r["FIT"],
                               "HELD_QTY": r["HELD_QTY"], "DEPTH": r["ORIGINAL_DEPTH"],
                               "SKU_PRIORITY_RANK": r["SKU_PRIORITY_RANK"], "RPL_SCORE": r["RPL_SCORE"], "ELIGIBLE": True,
                               "PRIMARY_REASON": FACILITY_MINIMUM_TRIM_REASON,
                               "CONTRIBUTING_REASONS": FACILITY_MINIMUM_TRIM_REASON} for r in dropped])
        ds["unfulfilled_need"] = pd.concat([ds["unfulfilled_need"], extra.reindex(columns=ds["unfulfilled_need"].columns)],
                                           ignore_index=True)
    metrics["rpl_options_dropped_by_facility_minimum"] = len(dropped)
    ds["wms_minimum_order_audit"] = pd.DataFrame(audit_rows, columns=audit_cols)
    result.metrics.update(metrics)
    result.metrics["rpl_allocated_options"] = len(keep_rows)
    result.metrics["rpl_unfilled_options"] = len(ds["unfulfilled_need"])
    result.metrics["allocated_units"] = int(after_units["ALLOCATED_QTY"].sum()) if len(after_units) else 0
    result.metrics["rpl_stores_served"] = int(ds["allocation_options"]["BRANCH_CODE"].nunique()) if keep_rows else 0
    return kept


def build_rpl_wms_order(wms: pd.DataFrame) -> pd.DataFrame:
    """The WMS upload, same columns as fresh's legacy_wms_order, ORDER_TYPE = RPL."""
    return pd.DataFrame({"SO Number": "", "Store Name": wms.get("STORE_SHORT_NAME", pd.Series(dtype=str)),
                         "SKU": wms.get("ITEM_SKUCODE", pd.Series(dtype=str)),
                         "Qty": wms.get("WMS_FEASIBLE_QTY", pd.Series(dtype=int)),
                         "SP": wms.get("SP", pd.Series(dtype=float)),
                         "Warehouse": wms.get("FACILITY", pd.Series(dtype=str)), "ORDER_TYPE": ORDER_TYPE_RPL})


def drop_rpl_wms_blocked(result: EngineResult, wms: pd.DataFrame, blocked: pd.DataFrame,
                         live_ledger: dict, run_id: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """RPL twin of drop_wms_blocked_options: an option with any unit WMS cannot fill is
    dropped whole, recorded in wms_dropped, and becomes WMS_LIVE_STOCK_SHORTFALL need."""
    if not len(blocked):
        return wms, blocked
    ds = result.datasets
    opt = ["BRANCH_CODE", "SKU_GROUP"]
    bad = set(map(tuple, blocked[opt].astype(str).values.tolist()))
    def hit(frame):
        return frame[opt].astype(str).apply(tuple, axis=1).isin(bad) if len(frame) else pd.Series([], dtype=bool)
    if len(wms):
        for r in wms[hit(wms)].to_dict("records"):
            k = (r["ITEM_SKUCODE"], r["FACILITY"])
            live_ledger[k] = live_ledger.get(k, 0) + int(r["WMS_FEASIBLE_QTY"])
        wms = wms[~hit(wms)].reset_index(drop=True)
    units = ds["allocation_units"]
    kept = units[~hit(units)].reset_index(drop=True) if len(units) else units
    _apply_ledger_delta(result, units, kept)
    ds["allocation_units"] = kept
    alloc = ds["allocation_options"]
    gone = alloc[hit(alloc)] if len(alloc) else alloc
    ds["allocation_options"] = alloc[~hit(alloc)].reset_index(drop=True) if len(alloc) else alloc
    if len(gone):
        extra = pd.DataFrame([{"RUN_ID": run_id, "BRANCH_CODE": r["BRANCH_CODE"], "STORE_NAME": r.get("STORE_NAME", ""),
                               "ZONE": r.get("ZONE", ""), "SKU_GROUP": r["SKU_GROUP"], "NORMALIZED_FIT": r.get("FIT", ""),
                               "HELD_QTY": r.get("HELD_QTY", 0), "DEPTH": r.get("ORIGINAL_DEPTH", 0),
                               "SKU_PRIORITY_RANK": r.get("SKU_PRIORITY_RANK", 0), "RPL_SCORE": r.get("RPL_SCORE", 0),
                               "ELIGIBLE": True, "PRIMARY_REASON": WMS_SHORTFALL_REASON,
                               "CONTRIBUTING_REASONS": WMS_SHORTFALL_REASON} for r in gone.to_dict("records")])
        un = ds["unfulfilled_need"]
        ds["unfulfilled_need"] = pd.concat([un, extra.reindex(columns=un.columns)], ignore_index=True) if len(un.columns) else extra
    dropped = blocked.copy()
    dropped["WMS_STATUS"] = "DROPPED_OPTION"
    ds["wms_dropped"] = dropped
    result.metrics["wms_dropped_options"] = len(bad)
    result.metrics["wms_dropped_units"] = int(dropped["BLOCKED_QTY"].sum())
    result.metrics["allocated_units"] = int(kept["ALLOCATED_QTY"].sum()) if len(kept) else 0
    return wms, blocked.iloc[0:0]


def enrich_rpl_result(result: EngineResult, sources: Mapping[str, pd.DataFrame], config: RunConfig,
                      run_id: str, facility_minimum: bool = True, spec: CategorySpec | None = None) -> EngineResult:
    """Map to physical facilities against live Unicommerce, apply the facility minimum, then gate.

    The 15-unit minimum per store x facility is ON by default since 2026-11-02 (Kanishk); it was
    off for RPL from 10-26. facility_minimum=False reproduces the earlier output.
    """
    spec = spec or CATEGORY_SPECS.get(normalize_token(config.category), JEANS)
    live_ledger: dict = {}
    wms, blocked, flags = map_wms_feasibility(result, sources, config, run_id, live_ledger_out=live_ledger)
    wms, blocked = drop_rpl_wms_blocked(result, wms, blocked, live_ledger, run_id)
    result.metrics["rpl_facility_minimum"] = int(getattr(spec, "minimum_facility_order_units", 0) or 0) if facility_minimum else 0
    if facility_minimum:
        wms = apply_rpl_facility_minimum(result, wms, live_ledger, run_id, spec,
                                         mode=config.normalized().facility_minimum_mode)
    result.datasets["wms_mapping"] = wms
    result.datasets["wms_blocked"] = blocked
    result.datasets["flagged_issues"] = flags
    validate_rpl_result(result, wms, blocked, run_id)
    result.datasets["wms_order"] = build_rpl_wms_order(wms)
    unfilled = result.datasets["unfulfilled_need"]
    result.datasets["reason_summary"] = (unfilled.groupby("PRIMARY_REASON", as_index=False).size()
                                         .rename(columns={"size": "UNFILLED_OPTION_COUNT"})
                                         if len(unfilled) else pd.DataFrame(columns=["PRIMARY_REASON", "UNFILLED_OPTION_COUNT"]))
    cands = result.datasets["rpl_candidates"]
    result.datasets["trigger_summary"] = (cands.assign(REASON=cands["INELIGIBLE_REASON"].replace("", "ELIGIBLE"))
                                          .groupby("REASON", as_index=False).size().rename(columns={"size": "OPTIONS"}))
    result.metrics["wms_feasible_units"] = int(wms["WMS_FEASIBLE_QTY"].sum()) if len(wms) else 0
    result.metrics["wms_blocked_units"] = int(blocked["BLOCKED_QTY"].sum()) if len(blocked) else 0
    result.metrics["gates_failed"] = int(result.datasets["validation_results"]["STATUS"].eq("FAIL").sum())
    return result
