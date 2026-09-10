"""Isolated V1 baseline adapter for the temporary validation notebook only."""
from __future__ import annotations

from copy import deepcopy
import math
from time import perf_counter
from typing import Any, Mapping

import numpy as np
import pandas as pd

from bottomwear_v2_engine import (
    ACTIVE_FIT_VALUES, APPROVED_STATUSES, DEFAULT_SIZE_WEIGHTS, HARDCODED_STORE_EXCLUSIONS, SIZE_ORDER,
    STATUS_RANK, EngineResult, RunConfig, apply_delivery_scope, apply_scopes, build_dimensions,
    apply_authorized_source_overrides, calculate_need_v1, canonicalize_columns, legacy_v1_fit, normalize_branch, normalize_fit, normalize_sku, normalize_token,
)


def v1_fit(value: Any) -> str:
    return legacy_v1_fit(value)


def _curve(stock: Mapping[str, int], ratios: Mapping[str, float] | str | None, depth: int, pooled: bool):
    is_default = not ratios or ratios == "LOW_DATA" or sum(ratios.values()) < .1
    ratio = {} if isinstance(ratios, str) or ratios is None else ratios
    windows = [SIZE_ORDER] if not pooled else [SIZE_ORDER, ("XS", "S", "M", "L", "XL"), ("S", "M", "L", "XL", "XXL"), ("S", "M", "L", "XL")]
    valid = []
    for window in windows:
        if any(stock.get(s, 0) < 1 for s in window): continue
        if is_default:
            required = {}
            remaining = depth
            for s in ("XS", "XXL"):
                if s in window: required[s] = 1; remaining -= 1
            middle = [s for s in window if s not in ("XS", "XXL")]
            denom = sum(DEFAULT_SIZE_WEIGHTS[s] for s in middle) or 1
            required.update({s: int(np.round(remaining * DEFAULT_SIZE_WEIGHTS[s] / denom)) for s in middle})
        else:
            required = {s: int(np.round(float(ratio.get(s, 0)) * depth)) for s in window}
        over = sum(required.values()) - depth
        for s in ("L", "M", "S", "XL", "XXL", "XS"):
            while over > 0 and required.get(s, 0) > 1:
                required[s] -= 1; over -= 1
        if over > 0 or any(stock.get(s, 0) < required.get(s, 0) for s in window): continue
        short = depth - sum(required.values())
        if short == 1:
            for s in ("L", "M"):
                if s in window and stock.get(s, 0) >= required[s] + 1:
                    required[s] += 1; short = 0; break
        elif short == 2 and all(s in window and stock.get(s, 0) >= required[s] + 1 for s in ("L", "M")):
            required["L"] += 1; required["M"] += 1; short = 0
        if short: continue
        alloc = {s: required.get(s, 0) for s in SIZE_ORDER}
        if not all(alloc[s] >= 1 for s in ("S", "M", "L", "XL")): continue
        valid.append((tuple(window), alloc))
    if not valid: return None, None
    valid.sort(key=lambda x: (len(x[0]), sum(float(ratio.get(s, 0)) for s in x[0]) if not is_default else 0), reverse=True)
    return valid[0]


def run_v1_baseline(raw_sources: Mapping[str, pd.DataFrame], selected_stores=(), selected_clusters=(),
                    config: RunConfig | None = None) -> EngineResult:
    started = perf_counter()
    sources = {k: canonicalize_columns(v).copy(deep=True) for k, v in raw_sources.items()}
    sources, _ = apply_authorized_source_overrides(sources)
    store_dim, sku_dim, warehouse_dim, _ = build_dimensions(sources)
    cfg = (config or RunConfig()).normalized()
    store_scope, _, warehouse_scope, _ = apply_scopes(store_dim, sku_dim, warehouse_dim, cfg)
    store_scope = apply_delivery_scope(store_scope, sources, cfg)
    allowed_stores = set(store_scope.loc[store_scope["IN_SCOPE"], "BRANCH_CODE"])
    allowed_warehouses = set(warehouse_scope.loc[warehouse_scope["IN_SCOPE"], "WAREHOUSE_LOCATION"])
    need = calculate_need_v1(sources, sku_dim)
    master = sources["offline_master"].copy(); master["BRANCH_CODE"] = master["BRANCH_CODE"].map(normalize_branch); master["SKU_GROUP"] = master["SKU_GROUP"].map(normalize_sku)
    holdings_qty = master.groupby(["BRANCH_CODE", "SKU_GROUP"], as_index=False).agg(INVENTORY=("INVENTORY", "sum"), JIT_QTY=("JIT_QTY", "sum"))
    holdings = set(map(tuple, holdings_qty.loc[(holdings_qty["INVENTORY"] + holdings_qty["JIT_QTY"]).gt(0), ["BRANCH_CODE", "SKU_GROUP"]].itertuples(index=False, name=None)))
    seen_store_skus = set(map(tuple, holdings_qty[["BRANCH_CODE", "SKU_GROUP"]].itertuples(index=False, name=None)))
    raw_fit = sources["metafields"].copy(); raw_fit["SKU_GROUP"] = raw_fit["SKU_GROUP"].map(normalize_sku); raw_fit["FIT"] = raw_fit["FIT"].map(v1_fit)
    fit_map = raw_fit.drop_duplicates("SKU_GROUP").set_index("SKU_GROUP")["FIT"].to_dict()
    wh = sources["warehouse_stock"].copy(); wh["SKU_GROUP"] = wh["SKU_GROUP"].map(normalize_sku); wh["WAREHOUSE_LOCATION"] = wh["WAREHOUSE_LOCATION"].map(normalize_token)
    wh["V2_NORMALIZED_FIT"] = wh["FIT"].map(normalize_fit)
    wh["FIT"] = wh["FIT"].map(v1_fit); wh["ALLOCATION_STATUS"] = wh["ALLOCATION_STATUS"].map(normalize_token)
    wh = wh[wh["V2_NORMALIZED_FIT"].isin(ACTIVE_FIT_VALUES)]
    wh = wh[~wh["ALLOCATION_STATUS"].isin(("BDAY SALE", "BDAY_SALE", "EOSS")) & ~wh["SKU_GROUP"].str.startswith("MP")]
    wh = wh[wh["WAREHOUSE_LOCATION"].isin(allowed_warehouses)]
    sku_include=set(cfg.include.get("sku_group",())); sku_exclude=set(cfg.exclude.get("sku_group",()))
    if sku_include: wh=wh[wh["SKU_GROUP"].isin(sku_include)]
    wh=wh[~wh["SKU_GROUP"].isin(sku_exclude)]
    fit_include=set(cfg.include.get("fit",())); fit_exclude=set(cfg.exclude.get("fit",()))
    if fit_include: wh=wh[wh["V2_NORMALIZED_FIT"].isin(fit_include)]
    wh=wh[~wh["V2_NORMALIZED_FIT"].isin(fit_exclude)]
    for s in SIZE_ORDER: wh[f"{s}_UNITS"] = pd.to_numeric(wh[f"{s}_UNITS"], errors="coerce").fillna(0).astype(int)
    ledger = {(r.SKU_GROUP, r.WAREHOUSE_LOCATION, s): int(getattr(r, f"{s}_UNITS")) for r in wh.itertuples() for s in SIZE_ORDER}
    start_ledger = deepcopy(ledger)
    delta = sources["store_category_delta"].copy(); delta["BRANCH_CODE"] = delta["BRANCH_CODE"].map(normalize_branch)
    delta = delta[delta["CATEGORY"].map(normalize_token).eq("JEANS")].drop_duplicates("BRANCH_CODE")
    need = need.merge(delta[["BRANCH_CODE", "ZONE", "CLUSTER"]], on="BRANCH_CODE", how="left")
    need["ZONE"] = need["ZONE"].map(normalize_token); need["CLUSTER"] = need["CLUSTER"].map(normalize_token)
    need = need[need["BRANCH_CODE"].isin(allowed_stores) & ~need["BRANCH_CODE"].isin(HARDCODED_STORE_EXCLUSIONS) & need["NEED"].gt(0)]
    if fit_include: need=need[need["FIT"].map(normalize_fit).isin(fit_include)]
    need=need[~need["FIT"].map(normalize_fit).isin(fit_exclude)]
    if selected_stores: need = need[need["BRANCH_CODE"].isin({normalize_branch(x) for x in selected_stores})]
    if selected_clusters: need = need[need["CLUSTER"].isin({normalize_token(x) for x in selected_clusters})]
    targets = sources["mtd_target"].copy(); targets["BRANCH_CODE"] = targets["BRANCH"].map(normalize_branch); targets["TARGET_NUM"] = pd.to_numeric(targets["TARGET"].astype(str).str.replace(",", "", regex=False), errors="coerce")
    targets = targets.groupby("BRANCH_CODE", as_index=False)["TARGET_NUM"].sum(); need = need.merge(targets, on="BRANCH_CODE", how="inner")
    need = need.sort_values(["TARGET_NUM", "BRANCH_CODE", "FIT"], ascending=[False, True, True], kind="mergesort")
    sales = sources["sales_history"].copy(); sales["BRANCH_CODE"] = sales["BRANCH_CODE"].map(normalize_branch); sales["SKU_GROUP"] = sales["SKU_GROUP"].map(normalize_sku)
    code_map = {"28":"XS","30":"S","32":"M","34":"L","36":"XL","38":"XXL","40":"3XL","42":"4XL","44":"5XL","46":"6XL","48":"7XL","50":"8XL"}
    sales["SIZE"] = sales["SIZE"].map(lambda x: code_map.get(str(x).replace(".0", ""))); sales["FIT"] = sales["SKU_GROUP"].map(fit_map)
    sales["SHIPPING_QUANTITY"] = pd.to_numeric(sales["SHIPPING_QUANTITY"], errors="coerce").fillna(0)
    sg = sales.dropna(subset=["SIZE", "FIT"]).groupby(["BRANCH_CODE", "FIT", "SIZE"], as_index=False)["SHIPPING_QUANTITY"].sum()
    sg["TOTAL"] = sg.groupby(["BRANCH_CODE", "FIT"])["SHIPPING_QUANTITY"].transform("sum"); sg["PCT"] = sg["SHIPPING_QUANTITY"] / sg["TOTAL"].replace(0, np.nan)
    ratios = {}
    for key, grp in sg.groupby(["BRANCH_CODE", "FIT"]): ratios[key] = "LOW_DATA" if grp["TOTAL"].iloc[0] < 20 else dict(zip(grp["SIZE"], grp["PCT"]))
    transformation_seconds = perf_counter() - started
    allocation_started = perf_counter()
    candidate_evaluations = 0
    used=set(); allocations=[]; units=[]
    def attempt(row, pooled, same_only=None):
        nonlocal candidate_evaluations
        store, fit, zone, depth = row.BRANCH_CODE, row.FIT, normalize_token(row.ZONE), int(row.DEPTH)
        cand = wh[wh["FIT"].eq(fit)].copy()
        if same_only is True: cand = cand[cand["WAREHOUSE_LOCATION"].eq(zone)]
        elif same_only is False: cand = cand[~cand["WAREHOUSE_LOCATION"].eq(zone)]
        choices=[]; candidate_evaluations += int(cand["SKU_GROUP"].nunique())
        for sku, grp in cand.groupby("SKU_GROUP"):
            if (store,sku) in holdings or (store,sku) in used: continue
            whs = list(grp["WAREHOUSE_LOCATION"].drop_duplicates()) if pooled else [grp["WAREHOUSE_LOCATION"].iloc[0]]
            stock={s:sum(ledger.get((sku,w,s),0) for w in whs) for s in SIZE_ORDER}
            if sum(stock.values()) < depth: continue
            window, curve = _curve(stock, ratios.get((store,fit), {}), depth, pooled)
            raw_status=grp["ALLOCATION_STATUS"].iloc[0]
            derived_status="STORE REPEAT" if (store,sku) in seen_store_skus else ("ONLINE NOOS" if raw_status=="ONLINE NOOS" else "FRESH")
            live_raw=grp.get("LIVE_DATE",pd.Series([""])).max(); live_date="" if pd.isna(live_raw) else str(live_raw)
            if curve: choices.append((STATUS_RANK.get(derived_status,99), sum(stock.values()), live_date, sku, whs, window, curve))
        if not choices: return False
        choices.sort(key=lambda x:(x[0],x[1],0 if x[2] else 1,"".join(chr(255-ord(c)) for c in x[2]),x[3])); _,_,_,sku,whs,window,curve=choices[0]
        wh_order=([zone]+[w for w in whs if w!=zone]) if pooled else whs
        for s,qty in curve.items():
            rem=qty
            for w in wh_order:
                take=min(ledger.get((sku,w,s),0),rem)
                if take: ledger[(sku,w,s)]-=take; units.append({"BRANCH_CODE":store,"FIT":fit,"SKU_GROUP":sku,"WAREHOUSE_LOCATION":w,"SIZE":s,"ALLOCATED_QTY":take}); rem-=take
        used.add((store,sku)); allocations.append({"BRANCH_CODE":store,"FIT":fit,"SKU_GROUP":sku,"WINDOW":"-".join(window),"DEPTH":depth,"TOTAL_UNITS":depth}); return True
    remaining=[]
    for row in need.itertuples():
        unfilled=int(row.NEED)
        while unfilled and attempt(row,False,True): unfilled-=1
        while unfilled and attempt(row,False,False): unfilled-=1
        remaining.extend([row]*unfilled)
    final_unfilled=[]
    for row in remaining:
        if not attempt(row,True,None): final_unfilled.append({"BRANCH_CODE":row.BRANCH_CODE,"FIT":row.FIT,"PRIMARY_REASON":"V1_RESIDUAL_DIAGNOSIS"})
    alloc_df=pd.DataFrame(allocations); units_df=pd.DataFrame(units)
    start=pd.DataFrame([{"SKU_GROUP":k[0],"WAREHOUSE_LOCATION":k[1],"SIZE":k[2],"START_QTY":v} for k,v in start_ledger.items()])
    end=pd.DataFrame([{"SKU_GROUP":k[0],"WAREHOUSE_LOCATION":k[1],"SIZE":k[2],"END_QTY":v} for k,v in ledger.items()])
    datasets={"need_components":need,"allocation_options":alloc_df,"allocation_units":units_df,"unfulfilled_need":pd.DataFrame(final_unfilled),"stock_ledger_start":start,"stock_ledger_end":end}
    metrics={"need_options":int(need["NEED"].sum()),"allocated_options":len(alloc_df),"unfilled_options":len(final_unfilled),"allocated_units":int(units_df["ALLOCATED_QTY"].sum()) if len(units_df) else 0,
             "runtime_seconds":perf_counter()-started,"transformation_seconds":transformation_seconds,
             "allocation_loop_seconds":perf_counter()-allocation_started,"fallback_seconds":0.0,
             "candidate_evaluations":candidate_evaluations,"peak_row_count":max([len(frame) for frame in sources.values()]+[len(wh),len(need)])}
    return EngineResult("V1_BASELINE",datasets,metrics)
