"""Print the standard post-run summary for a jeans or trousers allocation.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py summarise_run.py outputs/<run-directory>

Reads an output directory and prints the agreed summary: headline, fit-wise fill, stores,
size windows, allocation status, the 15-unit facility-minimum audit, colour families and
unfilled reasons. Runs nothing and changes nothing.

Why this exists: the summary used to be rebuilt by hand each time, and two of its
sections (colour families, minimum-order audit) are not in the legacy CSVs at all, so
producing them meant re-running the whole engine. The production notebook now always
writes v2_workbook_bundle.json; this reads it. Where the bundle is missing the script
still prints everything the legacy CSVs can support and says which sections it skipped,
rather than failing.

Read the colour table as the POST-ALLOCATION store mix against target, never the
allocated mix alone -- the guardrail scores where the candidate LEAVES the store.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
pd.set_option("display.width", 240)
pd.set_option("display.max_colwidth", 44)


def read(path: Path, **kw) -> pd.DataFrame:
    """An emitted dataset with no rows is written as an empty file with no header."""
    try:
        return pd.read_csv(path, **kw)
    except (pd.errors.EmptyDataError, FileNotFoundError):
        return pd.DataFrame()


def bundle_frame(bundle: dict, name: str) -> pd.DataFrame:
    block = (bundle or {}).get(name)
    if not block:
        return pd.DataFrame()
    if isinstance(block, dict) and "columns" in block and "rows" in block:
        return pd.DataFrame(block["rows"], columns=block["columns"])
    if isinstance(block, list):
        return pd.DataFrame(block)
    return pd.DataFrame()


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    out = Path(argv[0])
    if not out.is_absolute():
        out = HERE / out
    if not out.is_dir():
        print(f"FAIL: no run directory at {out}")
        return 1

    order_files = sorted(out.glob("wms_format - *.csv"))
    combined = next(iter(sorted(out.glob("*allocation_loop1_and_loop2.csv"))), None)
    unfilled_f = next(iter(sorted(out.glob("*unfulfilled_reasons.csv"))), None)
    if not order_files or combined is None:
        print(f"FAIL: {out.name} has no WMS order / combined file -- was the run blocked by a gate?")
        return 1

    order = read(order_files[-1])
    alloc = read(combined, dtype=str)
    unf = read(unfilled_f, dtype=str) if unfilled_f else pd.DataFrame()
    if len(unf) and "UNFILLED_NEED" in unf:
        unf["UNFILLED_NEED"] = pd.to_numeric(unf["UNFILLED_NEED"], errors="coerce").fillna(0).astype(int)

    bundle_path = out / "v2_workbook_bundle.json"
    bundle = {}
    if bundle_path.is_file():
        try:
            bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            bundle = {}
    bundle = bundle.get("datasets", bundle)

    meta = bundle_frame(bundle, "run_metadata")
    category = str(meta["CATEGORY"].iloc[0]) if len(meta) and "CATEGORY" in meta else "?"
    run_id = str(meta["RUN_ID"].iloc[0]) if len(meta) and "RUN_ID" in meta else "?"
    snap = str(meta["SNAPSHOT_HASH"].iloc[0])[:16] if len(meta) and "SNAPSHOT_HASH" in meta else "?"

    qty = next((c for c in order.columns if c.strip().lower() == "qty"), None)
    store_col = next((c for c in order.columns if "STORE" in c.upper()), None)
    wh_col = next((c for c in order.columns if "WAREHOUSE" in c.upper()), None)
    per_facility = order.groupby([store_col, wh_col])[qty].sum() if (store_col and wh_col and qty) else pd.Series(dtype=int)

    print("=" * 78)
    print(f"{category} ALLOCATION SUMMARY   run {run_id}   snapshot {snap}...")
    print(f"source: {out}")
    print("=" * 78)

    vr = bundle_frame(bundle, "validation_results")
    gates = f"{int(vr['STATUS'].eq('FAIL').sum())} FAIL / {len(vr)} checks" if len(vr) else "bundle absent"
    n_alloc = len(alloc)
    n_unf = int(unf["UNFILLED_NEED"].sum()) if len(unf) and "UNFILLED_NEED" in unf else 0
    need = n_alloc + n_unf
    print(f"\n--- HEADLINE ---")
    print(f"  gates                {gates}")
    print(f"  need                 {need:,}  ->  allocated {n_alloc:,} options   ({n_alloc/need*100:.1f}% fill)" if need else "  need 0")
    print(f"  units                {int(order[qty].sum()):,}" if qty else "")
    print(f"  stores               {order[store_col].nunique()}" if store_col else "")
    print(f"  order lines          {len(order):,}")
    if len(per_facility):
        print(f"  facility orders      {len(per_facility)} | below 15: {int((per_facility < 15).sum())} | smallest {int(per_facility.min())}")
    res = out / "wms_store_name_resolution.csv"
    if res.is_file():
        rr = read(res)
        bad = int(rr["STATUS"].ne("OK").sum()) if "STATUS" in rr else -1
        print(f"  store names          {len(rr) - bad}/{len(rr)} resolve in Unicommerce, {bad} problem(s)")

    fit_col = next((c for c in alloc.columns if c.upper() == "FIT"), None)
    if fit_col:
        a = alloc.groupby(fit_col).size().rename("allocated")
        u = (unf.groupby("FIT")["UNFILLED_NEED"].sum().rename("unfilled")
             if len(unf) and "FIT" in unf else pd.Series(dtype=int, name="unfilled"))
        t = pd.concat([a, u], axis=1).fillna(0).astype(int)
        t["need"] = t.allocated + t.unfilled
        t["fill_%"] = (t.allocated / t.need.where(t.need > 0) * 100).round(1)
        print("\n--- FIT-WISE FILL ---")
        print(t[["need", "allocated", "unfilled", "fill_%"]].sort_values("need", ascending=False).to_string())

    if store_col and qty:
        s = order.groupby(store_col)[qty].agg(["sum", "size"]).rename(columns={"sum": "units", "size": "lines"})
        s = s.sort_values("units", ascending=False)
        print(f"\n--- STORES ({len(s)}) ---")
        print(s.to_string() if len(s) <= 20 else
              s.head(12).to_string() + "\n   ...\n" + s.tail(5).to_string())
        print(f"  units per store: mean {s.units.mean():.0f} | min {int(s.units.min())} | max {int(s.units.max())}")

    if "WINDOW" in alloc.columns:
        w = alloc.groupby("WINDOW").size().sort_values(ascending=False).rename("options").to_frame()
        w["sizes"] = [len(i.split("-")) for i in w.index]
        w["%"] = (w.options / len(alloc) * 100).round(1)
        print("\n--- SIZE WINDOWS ---")
        print(w[["sizes", "options", "%"]].to_string())

    if "ALLOCATION_STATUS" in alloc.columns:
        print("\n--- ALLOCATION STATUS ---")
        print(alloc["ALLOCATION_STATUS"].value_counts().to_string())

    mo = bundle_frame(bundle, "wms_minimum_order_audit")
    print("\n--- FACILITY MINIMUM (15 units) ---")
    if len(mo):
        g = mo.groupby("ACTION").agg(orders=("ACTION", "size"),
                                     units=("UNITS_DELTA", lambda s: int(pd.to_numeric(s, errors="coerce").fillna(0).sum())))
        print(g.to_string())
        print(f"  iterations to settle: {sorted(pd.to_numeric(mo['ITERATION'], errors='coerce').dropna().unique().tolist())}")
    elif bundle:
        print("  no order fell below the minimum")
    else:
        print("  SKIPPED -- needs v2_workbook_bundle.json")

    sc = bundle_frame(bundle, "colour_scorecard")
    print("\n--- COLOUR FAMILIES (store now -> allocated -> POST, vs target) ---")
    if len(sc):
        for c in ("START_UNITS", "ALLOCATED_UNITS", "POST_ALLOCATION_PCT", "TARGET_PCT"):
            if c in sc:
                sc[c] = pd.to_numeric(sc[c], errors="coerce").fillna(0)
        g = sc.groupby("NORMALIZED_COLOUR").agg(start=("START_UNITS", "sum"), alloc=("ALLOCATED_UNITS", "sum"))
        ts, ta = g.start.sum(), g.alloc.sum()
        g["store_now_%"] = (g.start / ts * 100).round(1) if ts else 0.0
        g["alloc_%"] = (g.alloc / ta * 100).round(1) if ta else 0.0
        g["post_%"] = ((g.start + g.alloc) / (ts + ta) * 100).round(1)
        tgt = sc.groupby("NORMALIZED_COLOUR")["TARGET_PCT"].max() * 100
        g["target_%"] = tgt.reindex(g.index).round(1)
        g["gap_pt"] = (g["post_%"] - g["target_%"]).round(1)
        print(g.astype({"start": int, "alloc": int}).to_string())
        den = sc.groupby("BRANCH_CODE")["START_UNITS"].transform("sum").replace(0, pd.NA)
        before = (sc["START_UNITS"] / den - sc["TARGET_PCT"]).abs()
        after = (sc["POST_ALLOCATION_PCT"] - sc["TARGET_PCT"]).abs()
        ok = before.notna()
        if int(ok.sum()):
            b, a2 = before[ok].mean() * 100, after[ok].mean() * 100
            print(f"\n  mean |share - target|: before {b:.2f} pt -> after {a2:.2f} pt "
                  f"({'improved' if a2 < b else 'WORSENED'} {abs(a2-b):.2f} pt)")
        if "STATUS" in sc:
            print(f"  STATUS: {dict(sc['STATUS'].value_counts())}")
    else:
        print("  SKIPPED -- needs v2_workbook_bundle.json")

    if len(unf) and "REASON" in unf:
        print("\n--- UNFILLED REASONS ---")
        print(unf.groupby("REASON")["UNFILLED_NEED"].sum().sort_values(ascending=False).to_string())

    print("\n" + "=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
