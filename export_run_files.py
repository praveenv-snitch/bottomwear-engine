#!/usr/bin/env python
"""Upload a run's downloadable files to R2 so the dashboard can offer them (2026-12-14).

    python export_run_files.py --run-dir outputs/dispatch-<token> --category-key jeans \
        --allocation-type FRESH --outcome PASS [--dry-run DIR]

Runs for FRESH and RPL alike, PASS or BLOCKED. Writes under `runs/{cat}/{run_id}/`:

    exports/allocation_detailed.csv  one row per store x option: store, short name, zone,
                                     fit, colour, pass, window, depth, units per size,
                                     prepack units, facilities, priority
    exports/wms_order.csv            the WMS upload (loose units + prepack codes)
    exports/wms_mapping.csv          unit-level sourcing: SKU code x facility x qty
    exports/unfilled.csv             unfilled need with its primary reason
    exports/wms_dropped.csv          options dropped for live-stock shortfall (if any)
    exports/so_order.csv             Unicommerce sale-order upload with NEW SO codes (so_codes.py);
                                     needs Snowflake, skipped with a reason in the manifest without it
    exports/so_dropped.csv           SOs under 15 units left out of so_order.csv (if any)
    exports/manifest.json            what the dashboard lists for this run
    block.json                       the stock a SAVE of this run holds back

and `runs/{cat}/latest_any.json` -> the newest run of ANY type or status, which is what
the header's "data as of" reads. `latest.json` keeps meaning "newest PASS fresh run".

An RPL run has no browsable payloads (no meta.json.gz), so the Worker's save accepts
`exports/manifest.json` in its place.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import SIZE_ORDER, get_category_spec
from promote_run import LocalSink, R2Sink, put_json

LEAD_COLS = ["RUN_ID", "ALLOCATION_TYPE", "TARGET_RANK", "BRANCH_CODE", "STORE_NAME", "STORE_SHORT_NAME",
             "ZONE", "FIT", "SKU_GROUP", "NORMALIZED_COLOUR", "PASS", "WINDOW", "ORIGINAL_DEPTH",
             "EFFECTIVE_DEPTH", "TOTAL_UNITS"] + [f"UNITS_{s}" for s in SIZE_ORDER] + [
             "PREPACK_UNITS", "FACILITIES", "WAREHOUSE_LOCATIONS"]


def _read(run_dir: Path, prefix: str, name: str) -> pd.DataFrame:
    path = run_dir / f"{prefix}{name}.csv"
    if not path.exists() or path.stat().st_size == 0:
        return pd.DataFrame()
    try:
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _num(frame: pd.DataFrame, col: str) -> pd.Series:
    return pd.to_numeric(frame.get(col, pd.Series(dtype=str)), errors="coerce").fillna(0)


def detailed_allocation(ds: dict, run_id: str, alloc_type: str) -> pd.DataFrame:
    alloc = ds["allocation_options"].copy()
    if not len(alloc):
        return pd.DataFrame(columns=LEAD_COLS)
    wms = ds["wms_mapping"]
    if len(wms):
        per = (wms.assign(Q=_num(wms, "WMS_FEASIBLE_QTY"))
               .groupby(["BRANCH_CODE", "SKU_GROUP"], as_index=False)
               .agg(FACILITIES=("FACILITY", lambda s: "|".join(sorted(set(s)))),
                    WAREHOUSE_LOCATIONS=("WAREHOUSE_LOCATION", lambda s: "|".join(sorted(set(s)))),
                    STORE_SHORT_NAME=("STORE_SHORT_NAME", "first")))
        alloc = alloc.drop(columns=[c for c in ("FACILITIES", "WAREHOUSE_LOCATIONS", "STORE_SHORT_NAME")
                                    if c in alloc.columns]).merge(per, on=["BRANCH_CODE", "SKU_GROUP"], how="left")
    stores = ds["store_dim"]
    for col in ("STORE_NAME", "ZONE"):
        if col not in alloc.columns and len(stores) and col in stores.columns:
            alloc = alloc.merge(stores[["BRANCH_CODE", col]].drop_duplicates("BRANCH_CODE"), on="BRANCH_CODE", how="left")
    pri = ds["priority"]
    if "TARGET_RANK" not in alloc.columns and len(pri) and "TARGET_RANK" in pri.columns:
        alloc = alloc.merge(pri[["BRANCH_CODE", "TARGET_RANK"]].drop_duplicates("BRANCH_CODE"), on="BRANCH_CODE", how="left")
    if "FIT" not in alloc.columns and "NORMALIZED_FIT" in alloc.columns:
        alloc["FIT"] = alloc["NORMALIZED_FIT"]
    alloc["RUN_ID"] = run_id
    alloc["ALLOCATION_TYPE"] = alloc_type
    lead = [c for c in LEAD_COLS if c in alloc.columns]
    rest = [c for c in alloc.columns if c not in lead]
    out = alloc[lead + rest]
    sort = [c for c in ("TARGET_RANK", "BRANCH_CODE", "FIT", "SKU_GROUP") if c in out.columns]
    if "TARGET_RANK" in out.columns:
        out = out.assign(_R=pd.to_numeric(out["TARGET_RANK"], errors="coerce")).sort_values(
            ["_R"] + sort[1:], kind="mergesort").drop(columns="_R")
    elif sort:
        out = out.sort_values(sort, kind="mergesort")
    return out


def wms_order(ds: dict, alloc_type: str) -> pd.DataFrame:
    wms, packs = ds["wms_mapping"], ds["prepack_allocation"]
    rows = pd.DataFrame({"SO Number": "", "Store Name": wms.get("STORE_SHORT_NAME", pd.Series(dtype=str)),
                         "SKU": wms.get("ITEM_SKUCODE", pd.Series(dtype=str)),
                         "Qty": _num(wms, "WMS_FEASIBLE_QTY").astype(int) if len(wms) else pd.Series(dtype=int),
                         "SP": wms.get("SP", pd.Series(dtype=str)),
                         "Warehouse": wms.get("FACILITY", pd.Series(dtype=str)), "ORDER_TYPE": alloc_type})
    if len(packs):
        short = (wms.drop_duplicates("BRANCH_CODE").set_index("BRANCH_CODE")["STORE_SHORT_NAME"].to_dict()
                 if len(wms) and "STORE_SHORT_NAME" in wms.columns else {})
        pk = pd.DataFrame({"SO Number": "", "Store Name": packs["BRANCH_CODE"].map(short).fillna(packs.get("STORE_NAME")),
                           "SKU": packs["ITEM_SKUCODE"], "Qty": _num(packs, "QTY").astype(int),
                           "SP": packs.get("CP", ""), "Warehouse": packs["FACILITY"], "ORDER_TYPE": alloc_type})
        rows = pd.concat([rows, pk], ignore_index=True)
    return rows


def block_lines(ds: dict) -> list[dict]:
    wms, packs = ds["wms_mapping"], ds["prepack_allocation"]
    lines = []
    for r in wms.to_dict("records"):
        q = int(float(r.get("WMS_FEASIBLE_QTY") or 0))
        if q > 0:
            lines.append({"ITEM_SKUCODE": r.get("ITEM_SKUCODE", ""), "FACILITY": r.get("FACILITY", ""), "QTY": q,
                          "SKU_GROUP": r.get("SKU_GROUP", ""), "WAREHOUSE_LOCATION": r.get("WAREHOUSE_LOCATION", ""),
                          "SIZE": r.get("SIZE", "")})
    for r in packs.to_dict("records"):
        q = int(float(r.get("QTY") or 0))
        if q > 0:
            lines.append({"ITEM_SKUCODE": r.get("ITEM_SKUCODE", ""), "FACILITY": r.get("FACILITY", ""), "QTY": q,
                          "SKU_GROUP": "", "WAREHOUSE_LOCATION": "", "SIZE": ""})
    return lines


def _csv_bytes(frame: pd.DataFrame) -> bytes:
    buf = io.StringIO()
    frame.to_csv(buf, index=False)
    return buf.getvalue().encode("utf-8-sig")  # BOM so Excel opens it as UTF-8


def export(run_dir: Path, category_key: str, alloc_type: str, outcome: str, sink, conn=None) -> dict:
    run_id = (run_dir / ".run_id").read_text(encoding="utf-8").strip()
    spec = get_category_spec("JEANS" if category_key == "jeans" else "TROUSERS")
    names = ("allocation_options", "wms_mapping", "unfulfilled_need", "wms_dropped", "store_dim",
             "priority", "prepack_allocation", "validation_results")
    ds = {n: _read(run_dir, spec.output_prefix, n) for n in names}
    meta = _read(run_dir, spec.output_prefix, "run_metadata")
    as_of = meta["RUN_AS_OF_TS"].iloc[0] if len(meta) and "RUN_AS_OF_TS" in meta.columns else None
    status = meta["RUN_STATUS"].iloc[0] if len(meta) and "RUN_STATUS" in meta.columns else outcome
    snapshot = meta["SNAPSHOT_HASH"].iloc[0] if len(meta) and "SNAPSHOT_HASH" in meta.columns else None

    prefix = f"runs/{category_key}/{run_id}"
    files = {
        "allocation_detailed.csv": detailed_allocation(ds, run_id, alloc_type),
        "wms_order.csv": wms_order(ds, alloc_type),
        "wms_mapping.csv": ds["wms_mapping"],
        "unfilled.csv": ds["unfulfilled_need"],
    }
    if len(ds["wms_dropped"]):
        files["wms_dropped.csv"] = ds["wms_dropped"]
    so_info = None
    if conn is not None:
        try:
            import so_codes
            lines = so_codes.order_lines(ds["wms_mapping"], ds["prepack_allocation"], ds["allocation_options"])
            so, so_dropped, so_info = so_codes.generate(conn, sink, lines, "RPL" if alloc_type == "RPL" else "FRESH")
            files["so_order.csv"] = so.reindex(columns=so_codes.COLUMNS)
            # Same rows + PASS / CANDIDATE_CLASS: the dashboard filters this one, renumbers
            # "Sale Order Item Code*" so it stays continuous, and strips the tags before download.
            files["so_tagged.csv"] = so
            if len(so_dropped):
                files["so_dropped.csv"] = so_dropped
            print("SO: %(orders)d orders, numbers %(base)d+10.. (B2B max %(b2b_max)d, register %(register_max)d); "
                  "%(dropped_orders)d under 15 units left out; %(missing_store_rows)d lines with no UC_IMPORT row" % so_info)
        except Exception as e:                       # never cost the run its other files
            so_info = {"error": str(e)[:300]}
            print("::warning::SO file not built: %s" % e)
    else:
        so_info = {"error": "no Snowflake connection at export time"}
    listed = {}
    for name, frame in files.items():
        body = _csv_bytes(frame)
        sink.put_bytes(f"{prefix}/exports/{name}", body, "text/csv; charset=utf-8", None)
        listed[name] = {"rows": int(len(frame)), "bytes": len(body)}

    lines = block_lines(ds)
    units = sum(l["QTY"] for l in lines)
    put_json(sink, f"{prefix}/block.json", {"run_id": run_id, "category": category_key,
                                            "allocation_type": alloc_type, "units": units, "lines": lines})
    failed = ds["validation_results"]
    failed_checks = (sorted(failed.loc[failed["STATUS"].eq("FAIL"), "CHECK"].tolist())
                     if len(failed) and "STATUS" in failed.columns else [])
    alloc = ds["allocation_options"]
    manifest = {
        "run_id": run_id, "category": category_key, "allocation_type": alloc_type,
        "run_status": status, "as_of_ts": as_of, "snapshot_hash": snapshot,
        "headline": {"allocated_options": int(len(alloc)),
                     "stores": int(alloc["BRANCH_CODE"].nunique()) if len(alloc) else 0,
                     "units": units, "unfilled_options": int(len(ds["unfulfilled_need"])),
                     "wms_dropped_units": int(_num(ds["wms_dropped"], "BLOCKED_QTY").sum()) if len(ds["wms_dropped"]) else 0},
        "failed_checks": failed_checks,
        "files": listed,
        "so": so_info,
    }
    put_json(sink, f"{prefix}/exports/manifest.json", manifest)
    put_json(sink, f"runs/{category_key}/latest_any.json",
             {"run_id": run_id, "category": category_key, "allocation_type": alloc_type,
              "run_status": status, "as_of_ts": as_of})
    return manifest


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--category-key", required=True, choices=["jeans", "trousers"])
    ap.add_argument("--allocation-type", default="FRESH", choices=["FRESH", "RPL"])
    ap.add_argument("--outcome", default="")
    ap.add_argument("--dry-run", metavar="DIR")
    ap.add_argument("--so", action="store_true", help="also build exports/so_order.csv (needs Snowflake env)")
    args = ap.parse_args(argv)
    run_dir = Path(args.run_dir)
    if not (run_dir / ".run_id").exists():
        print("export: no .run_id -- the engine did not finish; nothing to export")
        return 0
    sink = LocalSink(Path(args.dry_run)) if args.dry_run else R2Sink()
    conn = None
    if args.so and not args.dry_run:
        try:
            from bottomwear_v2_io import create_snowflake_connection_from_env
            conn = create_snowflake_connection_from_env()
        except Exception as e:                       # the other files still upload
            print("::warning::no Snowflake connection for the SO file: %s" % e)
    try:
        m = export(run_dir, args.category_key, args.allocation_type, args.outcome, sink, conn=conn)
    finally:
        if conn is not None:
            conn.close()
    print(f"export: {m['run_id']} {m['run_status']} -> {', '.join(m['files'])}; "
          f"block {m['headline']['units']} units")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
