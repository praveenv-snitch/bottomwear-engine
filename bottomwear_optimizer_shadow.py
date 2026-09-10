"""Validation-only global optimizer shadow.

Uses deterministic lexicographic beam search across all need slots.  It is a true
global state search (shared stock and store-colour state), but does not claim a
mathematical optimality certificate.  It must never be used for production output.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Mapping
from time import perf_counter

import pandas as pd

from bottomwear_v2_engine import (
    COLOUR_RULES, DEPTH_FALLBACK, SIZE_ORDER, SIZE_WINDOWS, STATUS_RANK, EngineResult, RunConfig,
    _available, _colour_score, _colour_start, _ledger_from_candidates, _prepare_master,
    _ratio_lookup, _store_holdings, _store_seen, build_size_curve, build_size_ratios, enrich_result,
    run_v2_heuristic,
)


@dataclass
class _State:
    ledger: dict
    used: set
    colour: dict
    allocations: list
    units: list
    fulfilled_by_rank: dict
    cross_units: int
    status_cost: int


def _objective(state: _State, ranks: list[int]):
    # Strict lexicographic levels; no blended business weights.
    fulfil_vector = tuple(-state.fulfilled_by_rank.get(r, 0) for r in ranks)
    breaches = distance = 0.0
    for store_state in state.colour.values():
        total = sum(store_state.values())
        if not total: continue
        for colour, rule in COLOUR_RULES.items():
            share = store_state.get(colour, 0) / total
            breaches += max(rule["lower"] - share, 0) + max(share - rule["upper"], 0)
            distance += abs(share - rule["target"])
    return fulfil_vector + (-len(state.allocations), round(breaches, 10), round(distance, 10), state.cross_units, state.status_cost)


def run_global_optimizer_shadow(sources: Mapping[str, pd.DataFrame], config: RunConfig, run_id: str,
                                beam_width: int = 64, candidate_cap: int = 8) -> EngineResult:
    started = perf_counter()
    cfg = config.normalized()
    prep = run_v2_heuristic(deepcopy(sources), RunConfig(**{**cfg.__dict__, "enable_depth_fallback": False}), run_id + "_PREP")
    ds = prep.datasets
    candidates = ds["candidate_base"].copy()
    work = ds["work_queue"].copy()
    ratios = _ratio_lookup(build_size_ratios(sources, ds["sku_dim"]))
    master = _prepare_master(sources["offline_master"], ds["sku_dim"])
    holdings = _store_holdings(master)
    store_seen = _store_seen(master)
    initial_colour = _colour_start(master, ds["sku_dim"])
    initial_ledger = _ledger_from_candidates(candidates)
    ranks = sorted(int(x) for x in work["TARGET_RANK"].dropna().unique())
    slots = []
    for row in work.itertuples():
        if not bool(row.ELIGIBLE): continue
        for need_slot in range(1, int(row.NEED) + 1):
            slots.append({"BRANCH_CODE": row.BRANCH_CODE, "FIT": row.NORMALIZED_FIT, "ZONE": row.ZONE,
                          "TARGET_RANK": int(row.TARGET_RANK), "NEED_SLOT": need_slot, "DEPTH": int(row.DEPTH)})
    beams = [_State(deepcopy(initial_ledger), set(), deepcopy(initial_colour), [], [], {}, 0, 0)]
    for slot in slots:
        expanded = []
        for state in beams:
            expanded.append(state)  # unfilled alternative retained for global trade-offs
            pool = candidates[candidates["NORMALIZED_FIT"].eq(slot["FIT"])]
            choices = []
            for sku, grp in pool.groupby("SKU_GROUP", sort=True):
                if (slot["BRANCH_CODE"], sku) in holdings or (slot["BRANCH_CODE"], sku) in state.used: continue
                whs = [slot["ZONE"]] + sorted(w for w in set(grp["WAREHOUSE_LOCATION"]) if w != slot["ZONE"])
                available = _available(state.ledger, sku, whs)
                ratio, history = ratios.get((slot["BRANCH_CODE"], slot["FIT"]), ({}, 0))
                curve = build_size_curve(available, ratio, slot["DEPTH"], SIZE_WINDOWS, historical_units=history)
                if not curve.feasible: continue
                colour = grp["NORMALIZED_COLOUR"].iloc[0]
                raw_status = grp["ALLOCATION_STATUS"].iloc[0]
                status = "STORE REPEAT" if (slot["BRANCH_CODE"], sku) in store_seen else ("ONLINE NOOS" if raw_status == "ONLINE NOOS" else "FRESH")
                cscore = _colour_score(state.colour.get(slot["BRANCH_CODE"], {}), colour, slot["DEPTH"])
                live_raw=grp.get("LIVE_DATE",pd.Series([""])).max(); live_date="" if pd.isna(live_raw) else str(live_raw)
                choices.append((STATUS_RANK.get(status, 99), status, cscore, sum(available.values()) - slot["DEPTH"], live_date, sku, colour, curve, whs))
            choices.sort(key=lambda x: (x[0], x[2], x[3], 0 if x[4] else 1, "".join(chr(255-ord(c)) for c in x[4]), x[5]))
            for status_rank, status, _, _, _, sku, colour, curve, whs in choices[:candidate_cap]:
                new = _State(deepcopy(state.ledger), set(state.used), deepcopy(state.colour), list(state.allocations),
                             list(state.units), dict(state.fulfilled_by_rank), state.cross_units, state.status_cost)
                physical = []
                for size in SIZE_ORDER:
                    remaining = curve.allocation[size]
                    for wh in whs:
                        key = (sku, wh, size); take = min(new.ledger.get(key, 0), remaining)
                        if take:
                            new.ledger[key] -= take
                            physical.append({"RUN_ID": run_id, "BRANCH_CODE": slot["BRANCH_CODE"], "FIT": slot["FIT"],
                                             "NEED_SLOT": slot["NEED_SLOT"], "SKU_GROUP": sku, "PASS": "OPTIMIZER_SHADOW",
                                             "ORIGINAL_DEPTH": slot["DEPTH"], "EFFECTIVE_DEPTH": slot["DEPTH"],
                                             "WAREHOUSE_LOCATION": wh, "SIZE": size, "ALLOCATED_QTY": take})
                            if wh != slot["ZONE"]: new.cross_units += take
                            remaining -= take
                        if remaining == 0: break
                new.used.add((slot["BRANCH_CODE"], sku))
                new.colour.setdefault(slot["BRANCH_CODE"], {c: 0 for c in COLOUR_RULES})[colour] += slot["DEPTH"]
                new.fulfilled_by_rank[slot["TARGET_RANK"]] = new.fulfilled_by_rank.get(slot["TARGET_RANK"], 0) + 1
                new.status_cost += status_rank
                new.allocations.append({"RUN_ID": run_id, "BRANCH_CODE": slot["BRANCH_CODE"], "FIT": slot["FIT"],
                                        "NEED_SLOT": slot["NEED_SLOT"], "SKU_GROUP": sku, "PASS": "OPTIMIZER_SHADOW",
                                        "ORIGINAL_DEPTH": slot["DEPTH"], "EFFECTIVE_DEPTH": slot["DEPTH"],
                                        "ALLOCATION_STATUS": status, "NORMALIZED_COLOUR": colour, "WINDOW": "-".join(curve.window or ()),
                                        "RATIO_SOURCE": curve.ratio_source, "TOTAL_UNITS": slot["DEPTH"],
                                        "DEPTH_FALLBACK_USED": False, **{f"UNITS_{s}": curve.allocation[s] for s in SIZE_ORDER}})
                new.units.extend(physical); expanded.append(new)
        expanded.sort(key=lambda s: _objective(s, ranks))
        # Deduplicate equivalent assignment/stock signatures deterministically.
        unique=[]; seen=set()
        for state in expanded:
            signature=(tuple(sorted(state.used)), tuple(sorted((k,v) for k,v in state.ledger.items() if v)))
            if signature in seen: continue
            seen.add(signature); unique.append(state)
            if len(unique) >= beam_width: break
        beams=unique
    # Approved second phase: only after every full-depth slot has been globally
    # considered, test one direct fallback step for still-unfilled slots.
    fallback_started = perf_counter()
    depth_only_codes = {"INSUFFICIENT_TOTAL_DEPTH", "RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE"}
    for slot in slots:
        effective = DEPTH_FALLBACK.get(slot["DEPTH"])
        if not effective:
            continue
        expanded = []
        for state in beams:
            allocated_keys_state = {(a["BRANCH_CODE"], a["FIT"], a["NEED_SLOT"]) for a in state.allocations}
            slot_key = (slot["BRANCH_CODE"], slot["FIT"], slot["NEED_SLOT"])
            expanded.append(state)
            if slot_key in allocated_keys_state:
                continue
            pool = candidates[candidates["NORMALIZED_FIT"].eq(slot["FIT"])]
            fallback_choices = []
            original_still_feasible = False
            for sku, grp in pool.groupby("SKU_GROUP", sort=True):
                if (slot["BRANCH_CODE"], sku) in holdings or (slot["BRANCH_CODE"], sku) in state.used:
                    continue
                whs = [slot["ZONE"]] + sorted(w for w in set(grp["WAREHOUSE_LOCATION"]) if w != slot["ZONE"])
                available = _available(state.ledger, sku, whs)
                ratio, history = ratios.get((slot["BRANCH_CODE"], slot["FIT"]), ({}, 0))
                original_curve = build_size_curve(available, ratio, slot["DEPTH"], SIZE_WINDOWS, historical_units=history)
                if original_curve.feasible:
                    original_still_feasible = True
                    break
                if original_curve.failure_code not in depth_only_codes:
                    continue
                fallback_curve = build_size_curve(available, ratio, effective, SIZE_WINDOWS, historical_units=history)
                if not fallback_curve.feasible:
                    continue
                colour = grp["NORMALIZED_COLOUR"].iloc[0]
                raw_status = grp["ALLOCATION_STATUS"].iloc[0]
                status = "STORE REPEAT" if (slot["BRANCH_CODE"], sku) in store_seen else ("ONLINE NOOS" if raw_status == "ONLINE NOOS" else "FRESH")
                cscore = _colour_score(state.colour.get(slot["BRANCH_CODE"], {}), colour, effective)
                live_raw=grp.get("LIVE_DATE",pd.Series([""])).max(); live_date="" if pd.isna(live_raw) else str(live_raw)
                fallback_choices.append((STATUS_RANK.get(status, 99), status, cscore, sum(available.values()) - effective,
                                         live_date, sku, colour, fallback_curve, whs, original_curve.failure_code))
            if original_still_feasible:
                continue
            fallback_choices.sort(key=lambda x: (x[0], x[2], x[3], 0 if x[4] else 1, "".join(chr(255-ord(c)) for c in x[4]), x[5]))
            for status_rank, status, _, _, _, sku, colour, curve, whs, original_failure in fallback_choices[:candidate_cap]:
                new = _State(deepcopy(state.ledger), set(state.used), deepcopy(state.colour), list(state.allocations),
                             list(state.units), dict(state.fulfilled_by_rank), state.cross_units, state.status_cost)
                physical = []
                for size in SIZE_ORDER:
                    remaining = curve.allocation[size]
                    for wh in whs:
                        key = (sku, wh, size); take = min(new.ledger.get(key, 0), remaining)
                        if take:
                            new.ledger[key] -= take
                            physical.append({"RUN_ID": run_id, "BRANCH_CODE": slot["BRANCH_CODE"], "FIT": slot["FIT"],
                                             "NEED_SLOT": slot["NEED_SLOT"], "SKU_GROUP": sku, "PASS": "OPTIMIZER_SHADOW_FALLBACK",
                                             "ORIGINAL_DEPTH": slot["DEPTH"], "EFFECTIVE_DEPTH": effective,
                                             "WAREHOUSE_LOCATION": wh, "SIZE": size, "ALLOCATED_QTY": take})
                            if wh != slot["ZONE"]: new.cross_units += take
                            remaining -= take
                        if remaining == 0: break
                new.used.add((slot["BRANCH_CODE"], sku))
                new.colour.setdefault(slot["BRANCH_CODE"], {c: 0 for c in COLOUR_RULES})[colour] += effective
                new.fulfilled_by_rank[slot["TARGET_RANK"]] = new.fulfilled_by_rank.get(slot["TARGET_RANK"], 0) + 1
                new.status_cost += status_rank
                new.allocations.append({"RUN_ID": run_id, "BRANCH_CODE": slot["BRANCH_CODE"], "FIT": slot["FIT"],
                                        "NEED_SLOT": slot["NEED_SLOT"], "SKU_GROUP": sku, "PASS": "OPTIMIZER_SHADOW_FALLBACK",
                                        "ORIGINAL_DEPTH": slot["DEPTH"], "EFFECTIVE_DEPTH": effective,
                                        "ALLOCATION_STATUS": status, "NORMALIZED_COLOUR": colour, "WINDOW": "-".join(curve.window or ()),
                                        "RATIO_SOURCE": curve.ratio_source, "TOTAL_UNITS": effective,
                                        "DEPTH_FALLBACK_USED": True, "ORIGINAL_FAILURE_CODE": original_failure,
                                        **{f"UNITS_{s}": curve.allocation[s] for s in SIZE_ORDER}})
                new.units.extend(physical); expanded.append(new)
        expanded.sort(key=lambda s: _objective(s, ranks))
        unique=[]; seen=set()
        for state in expanded:
            signature=(tuple(sorted(state.used)), tuple(sorted((k,v) for k,v in state.ledger.items() if v)))
            if signature in seen: continue
            seen.add(signature); unique.append(state)
            if len(unique) >= beam_width: break
        beams=unique
    best=min(beams, key=lambda s:_objective(s,ranks))
    alloc=pd.DataFrame(best.allocations); units=pd.DataFrame(best.units)
    allocated_keys={(r["BRANCH_CODE"],r["FIT"],r["NEED_SLOT"]) for r in best.allocations}
    unfilled=pd.DataFrame([{**s,"NORMALIZED_FIT":s["FIT"],"PRIMARY_REASON":"OPTIMIZER_NO_SELECTED_FEASIBLE_ASSIGNMENT","CONTRIBUTING_REASONS":"GLOBAL_STOCK_AND_PRIORITY_TRADEOFF"}
                          for s in slots if (s["BRANCH_CODE"],s["FIT"],s["NEED_SLOT"]) not in allocated_keys])
    ds["allocation_options"]=alloc; ds["allocation_units"]=units; ds["unfulfilled_need"]=unfilled
    ds["stock_ledger_start"]=pd.DataFrame([{"SKU_GROUP":k[0],"WAREHOUSE_LOCATION":k[1],"SIZE":k[2],"START_QTY":v} for k,v in initial_ledger.items()])
    ds["stock_ledger_end"]=pd.DataFrame([{"SKU_GROUP":k[0],"WAREHOUSE_LOCATION":k[1],"SIZE":k[2],"END_QTY":v} for k,v in best.ledger.items()])
    ds["stock_ledger_current"]=ds["stock_ledger_end"].rename(columns={"END_QTY":"CURRENT_QTY"}).copy()
    ds["stock_ledger_events"]=pd.DataFrame()
    fallback_alloc = {(r["BRANCH_CODE"],r["FIT"],r["NEED_SLOT"]):r for r in best.allocations if r.get("DEPTH_FALLBACK_USED")}
    ds["depth_fallback_audit"]=pd.DataFrame([{"RUN_ID":run_id,"BRANCH_CODE":s["BRANCH_CODE"],"FIT":s["FIT"],"NEED_SLOT":s["NEED_SLOT"],
        "ORIGINAL_DEPTH":s["DEPTH"],"EFFECTIVE_DEPTH":DEPTH_FALLBACK.get(s["DEPTH"]),"ELIGIBLE":(s["BRANCH_CODE"],s["FIT"],s["NEED_SLOT"]) in fallback_alloc,
        "DEPTH_REDUCTION":s["DEPTH"]-DEPTH_FALLBACK.get(s["DEPTH"],s["DEPTH"]),
        "RESULT":"SUCCEEDED" if (s["BRANCH_CODE"],s["FIT"],s["NEED_SLOT"]) in fallback_alloc else "NOT_SELECTED_OR_NOT_ELIGIBLE"}
        for s in slots if s["DEPTH"] in DEPTH_FALLBACK])
    metrics={"need_options":len(slots),"allocated_options":len(alloc),"unfilled_options":len(unfilled),
             "allocated_units":int(units["ALLOCATED_QTY"].sum()) if len(units) else 0,
             "optimizer_method":"LEXICOGRAPHIC_BEAM_SEARCH_SHADOW","beam_width":beam_width,
             "candidate_cap":candidate_cap,"optimality_proven":False}
    metrics.update({"runtime_seconds":perf_counter()-started,
                    "transformation_seconds":prep.metrics.get("transformation_seconds"),
                    "allocation_loop_seconds":perf_counter()-started,
                    "fallback_seconds":perf_counter()-fallback_started,
                    "candidate_evaluations":len(slots)*min(candidate_cap, max(int(candidates["SKU_GROUP"].nunique()), 1)),
                    "peak_row_count":max([len(frame) for frame in sources.values()]+[len(candidates),len(slots),len(beams)])})
    return EngineResult("GLOBAL_OPTIMIZER_SHADOW",ds,metrics)
