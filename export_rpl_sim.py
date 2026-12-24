"""Write the dashboard's RPL simulator payload: every replenishment candidate and the warehouse pool.

The Run config page re-plans the replenishment in the browser (public/v2/components/rplsim.js in
bottomwear-dashboard) as the pareto %, need days, full-size check, max held, windows, cross zone and
the facility minimum are switched, so the planner sees units before dispatching a run. The browser
must start from exactly what run_replenishment would read, so this reuses prepare_rpl_inputs:

  * candidates are taken with NO held bar and NO pareto bar (both are re-applied client side),
    keeping every other eligibility rule; their order is the run's SKU x priority order;
  * the size curve TARGET is precomputed per store x fit x depth x window (build_size_curve with
    unlimited stock, as build_topup_curve does), so the browser never re-implements the rounding;
  * the pool is published with and without sale stock.

  * live Unicommerce stock per SKU x size x facility, which codes have no cost price, and which
    stores have no WMS short name, so the browser replays map_wms_feasibility, the blocked-option
    drop and the per-building 15-unit minimum as enrich_rpl_result does.

What it does NOT replay: priority re-ranking when the pareto bar removes rows (the order is the
run's order with no bar), and facility include/exclude selectors. Hence "estimate".

    python export_rpl_sim.py --snapshot _snapshot --category JEANS [--out rpl_sim_jeans.json.gz]
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from bottomwear_rpl_engine import (
    CORE_SIZES, FULL_SIZE_MIN_CORE, FULL_SIZE_MIN_TOTAL, RPL_MAX_HELD, RPL_NEED_DAYS, RPL_NEED_DAYS_OPTIONS,
    RPL_PARETO_PCT, RPL_REQUIRE_FULL_SIZE, RPL_SHORTFALL_ALLOWANCE, RPL_SHORTFALL_MIN_DEPTH, RPL_SIZE_CAP,
    _UNBOUNDED, depth_ladder, held_col, prepare_rpl_inputs,
)
from bottomwear_v2_engine import (
    CATEGORY_SPECS, SIZE_CODE, SIZE_ORDER, SIZE_WINDOWS, TOPUP_MAX_PER_LINE, TRIM_ORDER, WAREHOUSE_FACILITIES, RunConfig,
    _ledger_from_candidates, _text, build_candidate_stock, build_size_curve, normalize_branch, normalize_sku,
)
from bottomwear_v2_io import load_frozen_snapshot

SIM_VERSION = 1


def _pool(ledger: dict) -> dict[str, dict[str, list[int]]]:
    out: dict[str, dict[str, list[int]]] = {}
    for (sku, wh, size), qty in ledger.items():
        if int(qty) <= 0:
            continue
        out.setdefault(sku, {}).setdefault(wh, [0] * len(SIZE_ORDER))[SIZE_ORDER.index(size)] += int(qty)
    return out


def _live(sources, skus: set[str]) -> tuple[dict, dict, list]:
    """map_wms_feasibility's inputs, per candidate SKU: live stock, unpriced codes, unmapped stores."""
    code_size = {v: s for s, v in SIZE_CODE.items()}
    uni = sources["unicommerce"].copy()
    uni["ITEM_SKUCODE"] = uni["ITEM_SKUCODE"].map(normalize_sku)
    uni["FACILITY"] = uni["FACILITY"].map(normalize_sku)
    uni["INVENTORY"] = pd.to_numeric(uni["INVENTORY"], errors="coerce").fillna(0).clip(lower=0).astype(int)
    uni["COST_PRICE"] = pd.to_numeric(uni["COST_PRICE"], errors="coerce")
    split = uni["ITEM_SKUCODE"].str.rsplit("-", n=1, expand=True)
    uni["SKU"], uni["CODE"] = split[0], split[1] if split.shape[1] > 1 else None
    uni = uni[uni["SKU"].isin(skus) & uni["CODE"].isin(code_size)]
    stock: dict = {}
    for r in uni.groupby(["SKU", "CODE", "FACILITY"], as_index=False)["INVENTORY"].sum().itertuples(index=False):
        if r.INVENTORY > 0:
            stock.setdefault(r.SKU, {}).setdefault(r.FACILITY, [0] * len(SIZE_ORDER))[
                SIZE_ORDER.index(code_size[r.CODE])] += int(r.INVENTORY)
    price = uni.groupby(["SKU", "CODE"])["COST_PRICE"].max()
    priced = {(sku, code) for (sku, code), v in price.items() if pd.notna(v)}
    unpriced = {sku: [i for i, s in enumerate(SIZE_ORDER) if (sku, SIZE_CODE[s]) not in priced] for sku in skus}
    st = sources["uc_import"].copy()
    st["STORE_CODE"] = st["STORE_CODE"].map(normalize_branch)
    named = {r["STORE_CODE"] for r in st.drop_duplicates("STORE_CODE").to_dict("records") if _text(r.get("SHORT_NAME"))}
    return stock, {k: v for k, v in unpriced.items() if v}, sorted(named)


def build_payload(sources, category: str, snapshot_hash: str = "", as_of: str = "") -> dict:
    spec = CATEGORY_SPECS[category]
    config = RunConfig(category=category)
    prep = prepare_rpl_inputs(sources, config, spec, max_held=None, pareto_pct=None)
    cand = prep["candidates"]
    cand = cand[cand["ELIGIBLE"]].sort_values(["SKU_GROUP", "SKU_PRIORITY_RANK"], kind="mergesort")
    ratios = prep["ratios"]

    # One target table per store x fit x depth: windows in SIZE_WINDOWS order, null = infeasible.
    targets: dict[str, list] = {}
    for store, fit, depth in cand[["BRANCH_CODE", "NORMALIZED_FIT", "DEPTH"]].drop_duplicates().itertuples(index=False):
        ratio, hist = ratios.get((store, fit), ({}, 0))
        for d in depth_ladder(int(depth)):
            key = f"{store}|{fit}|{d}"
            if key in targets:
                continue
            row = []
            for w in SIZE_WINDOWS:
                c = build_size_curve({s: _UNBOUNDED for s in SIZE_ORDER}, ratio, d, [w], historical_units=hist)
                row.append([int(c.allocation[s]) for s in SIZE_ORDER] if c.feasible else None)
            targets[key] = row

    pool_sale = prep["pool"]
    pool_nosale = build_candidate_stock(prep["sources"], prep["sku_scope"], prep["wh_scope"], spec, exclude_sale_stock=True)
    skus = sorted(cand["SKU_GROUP"].unique())
    fits = sorted(cand["NORMALIZED_FIT"].astype(str).unique())
    sku_i, fit_i = {s: i for i, s in enumerate(skus)}, {f: i for i, f in enumerate(fits)}
    stores = (cand[["BRANCH_CODE", "STORE_NAME", "ZONE"]].drop_duplicates("BRANCH_CODE")
              .set_index("BRANCH_CODE").to_dict("index"))
    cols = {
        "b": cand["BRANCH_CODE"].astype(str).tolist(),
        "k": [sku_i[s] for s in cand["SKU_GROUP"]],
        "f": [fit_i[str(f)] for f in cand["NORMALIZED_FIT"]],
        "held": [[int(r[held_col(s)]) for s in SIZE_ORDER] for r in cand.to_dict("records")],
        "hq": [int(v) for v in cand["HELD_QTY"]],
        "d": [int(v) for v in cand["DEPTH"]],
        "l30": [float(v) for v in cand["SALES_LAST_30_DAYS"]],
        "pp": [float(v) for v in cand["PARETO_PRIOR_PCT"]],
        "pr": [int(v) for v in cand["PARETO_RANK"]],
        # NEED_SLOT on allocation_units: the order map_wms_feasibility consumes live stock in.
        "slot": [int(v) for v in cand["SKU_PRIORITY_RANK"]],
    }
    live, unpriced, wms_stores = _live(prep["sources"], set(skus))
    return {
        "version": SIM_VERSION, "category": category, "snapshot_hash": snapshot_hash, "as_of": as_of,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sizes": list(SIZE_ORDER), "core_sizes": list(CORE_SIZES), "windows": ["-".join(w) for w in SIZE_WINDOWS],
        "trim_order": list(TRIM_ORDER), "zones": {z: list(f) for z, f in WAREHOUSE_FACILITIES.items()},
        "rules": {"full_size_min_core": FULL_SIZE_MIN_CORE, "full_size_min_total": FULL_SIZE_MIN_TOTAL,
                  "size_cap": [int(RPL_SIZE_CAP[s]) for s in SIZE_ORDER] if RPL_SIZE_CAP else None,
                  "short_allowance": RPL_SHORTFALL_ALLOWANCE, "short_min_depth": RPL_SHORTFALL_MIN_DEPTH,
                  "facility_minimum": int(spec.minimum_facility_order_units or 0),
                  "facility_topup_floor": int(spec.facility_order_topup_floor or 0),
                  "topup_max_per_line": int(TOPUP_MAX_PER_LINE),
                  "depth_fallback": {str(d): list(depth_ladder(d)) for d in sorted(set(cols["d"]))}},
        "defaults": {"pareto_pct": RPL_PARETO_PCT, "need_days": RPL_NEED_DAYS,
                     "need_days_options": list(RPL_NEED_DAYS_OPTIONS),
                     "require_full_size": RPL_REQUIRE_FULL_SIZE, "max_held": RPL_MAX_HELD},
        "stores": {str(k): {"name": v["STORE_NAME"], "zone": v["ZONE"]} for k, v in stores.items()},
        "skus": skus, "fits": fits, "cand": cols, "targets": targets,
        "pool": {"with_sale": _pool(prep["ledger_start"]), "without_sale": _pool(_ledger_from_candidates(pool_nosale))},
        "live": live, "unpriced": unpriced, "wms_stores": wms_stores,
    }


def upload(key: str, body: bytes) -> str:
    required = ("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    if any(not os.getenv(n) for n in required):
        return "not uploaded: R2 credentials not set"
    import boto3
    client = boto3.client("s3", endpoint_url=f"https://{os.environ['CLOUDFLARE_ACCOUNT_ID'].strip()}.r2.cloudflarestorage.com",
                          aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(),
                          aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip(), region_name="auto")
    bucket = os.getenv("R2_BUCKET", "bottomwear-allocation")
    client.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json; charset=utf-8",
                      ContentEncoding="gzip", CacheControl="no-cache")
    return f"uploaded r2://{bucket}/{key}"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--category", default="JEANS", choices=sorted(CATEGORY_SPECS))
    ap.add_argument("--out", default=None, help="write locally instead of uploading")
    args = ap.parse_args(argv)
    sources, manifest = load_frozen_snapshot(args.snapshot)
    meta = manifest.get("metadata", {}) or {}
    payload = build_payload(sources, args.category, manifest.get("snapshot_hash", ""),
                            str(meta.get("extracted_at") or meta.get("created_at") or ""))
    body = gzip.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    n = len(payload["cand"]["b"])
    if args.out:
        Path(args.out).write_bytes(body)
        print(f"rpl_sim {args.category}: {n} candidates, {len(body) / 1024:.0f} KB -> {args.out}")
    else:
        print(f"rpl_sim {args.category}: {n} candidates, {len(body) / 1024:.0f} KB; "
              + upload(f"rpl_sim/{args.category.lower()}.json.gz", body))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
