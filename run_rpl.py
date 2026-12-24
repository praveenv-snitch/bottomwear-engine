"""CLI entry point for a focused-replenishment (RPL) run.

    & $py run_rpl.py --snapshot frozen_snapshots/<dir> [--category JEANS] [--include-json '{"branch_code":[...]}']

The snapshot is the same immutable, hash-validated one extract_snapshot.py writes for a
fresh run (runbook step 2). An RPL run never applies the 15-unit facility minimum and
writes its own WMS file with ORDER_TYPE = RPL. If any hard gate fails the WMS file is
NOT written; the diagnostics still are, so the failure can be read.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

from bottomwear_rpl_engine import (RPL_MAX_HELD, RPL_NEED_DAYS, RPL_PARETO_PCT, RULE_VERSION, enrich_rpl_result,
                                   run_replenishment)
from bottomwear_v2_engine import RunConfig, SIZE_ORDER
from bottomwear_v2_io import load_frozen_snapshot

HERE = Path(__file__).resolve().parent


def summarise(result) -> list[str]:
    m, ds = result.metrics, result.datasets
    alloc = ds["allocation_options"]
    lines = [f"trigger rows (held 1-{m.get('rpl_max_held') or 'any'}, in category) {m['rpl_trigger_rows']:,}",
             f"eligible options                     {m['rpl_eligible_options']:,}",
             f"topped up                            {m['rpl_allocated_options']:,}"
             f"  ({m['rpl_allocated_options'] / m['rpl_eligible_options']:.1%})" if m["rpl_eligible_options"] else "",
             f"unfilled                             {m['rpl_unfilled_options']:,}",
             f"units planned / WMS-feasible         {m['allocated_units']:,} / {m['wms_feasible_units']:,}",
             f"stores served                        {m['rpl_stores_served']:,}",
             f"options on a fallback depth          {m['rpl_fallback_options']:,}",
             (f"facility minimum {m['rpl_facility_minimum']}: orders below at start {m.get('facility_orders_below_minimum', 0)}, "
              f"topped up +{m.get('units_topped_up', 0)}u, trimmed small {m.get('units_trimmed_small_orders', 0)}u, "
              f"failed top-up {m.get('units_trimmed_failed_topup', 0)}u, cascade {m.get('units_trimmed_cascade', 0)}u, "
              f"options dropped {m.get('rpl_options_dropped_by_facility_minimum', 0)}") if m.get("rpl_facility_minimum") else
             "facility minimum: OFF"]
    if len(alloc):
        by_fit = alloc.groupby("FIT").agg(OPTIONS=("SKU_GROUP", "size"), UNITS=("TOTAL_UNITS", "sum"))
        lines.append("by fit: " + " · ".join(f"{f} {r.OPTIONS}/{r.UNITS}u" for f, r in by_fit.sort_values("OPTIONS", ascending=False).iterrows()))
        depth = alloc.groupby(["ORIGINAL_DEPTH", "EFFECTIVE_DEPTH"]).size()
        lines.append("depth original->effective: " + " · ".join(f"{a}->{b}: {n}" for (a, b), n in depth.items()))
        lines.append("windows: " + " · ".join(f"{w} {n}" for w, n in alloc["WINDOW"].value_counts().items()))
    trig = ds["trigger_summary"].sort_values("OPTIONS", ascending=False)
    lines.append("trigger rows by outcome: " + " · ".join(f"{r.REASON} {r.OPTIONS}" for r in trig.itertuples()))
    reasons = ds["reason_summary"]
    if len(reasons):
        lines.append("unfilled reasons: " + " · ".join(f"{r.PRIMARY_REASON} {r.UNFILLED_OPTION_COUNT}" for r in reasons.itertuples()))
    return [line for line in lines if line]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the bottomwear focused-replenishment engine.")
    parser.add_argument("--snapshot", required=True, help="Frozen snapshot directory written by extract_snapshot.py.")
    parser.add_argument("--category", default="JEANS")
    parser.add_argument("--include-json", default="{}",
                        help='Same format as BOTTOMWEAR_INCLUDE_JSON, e.g. {"branch_code":["57"]}; @path reads it from a file')
    parser.add_argument("--exclude-json", default="{}",
                        help='e.g. {"sku_group":[...]}; @path reads it from a file (long SKU lists exceed the Windows command line)')
    parser.add_argument("--max-held", default=str(RPL_MAX_HELD),
                        help=f"Upper bar on INVENTORY + JIT_QTY (default {RPL_MAX_HELD}); 'none' removes it.")
    parser.add_argument("--exclude-windows", default="",
                        help="Comma-separated approved windows to leave out of every pass, e.g. M-L-XL-XXL,XS-S-M-L")
    parser.add_argument("--no-facility-minimum", action="store_true",
                        help="Skip the 15-unit store x facility minimum (RPL behaviour before 2026-11-02).")
    parser.add_argument("--include-sale-stock", choices=("true", "false"), default="true",
                        help="Sale stock (BDAY SALE / EOSS) is included by default, as in fresh runs.")
    parser.add_argument("--pareto-pct", default=str(RPL_PARETO_PCT),
                        help=f"Top % of the store's category L30 sales eligible (default {RPL_PARETO_PCT:g}); 'none' turns it off.")
    parser.add_argument("--need-days", default=str(RPL_NEED_DAYS), choices=("7", "15", "30", "none"),
                        help=f"Cap units at this many days of L30 sales (default {RPL_NEED_DAYS}); 'none' turns it off.")
    parser.add_argument("--no-full-size-check", action="store_true",
                        help="Allow a top-up that leaves the store short of a full size set.")
    parser.add_argument("--output-dir", default=None)
    args = parser.parse_args(argv)

    sources, manifest = load_frozen_snapshot(args.snapshot)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_date = datetime.now().strftime("%Y-%m-%d")
    category = args.category.strip().upper()
    run_id = f"RPL-{category}-{stamp}"
    def load_json(value: str) -> dict:
        return json.loads(Path(value[1:]).read_text(encoding="utf-8") if value.startswith("@") else value)
    config = RunConfig(category=category, include=load_json(args.include_json), exclude=load_json(args.exclude_json),
                       exclude_sale_stock=args.include_sale_stock == "false")
    print(f"{run_id}  snapshot {Path(args.snapshot).name}  hash {manifest['snapshot_hash'][:8]}  rule {RULE_VERSION}", flush=True)

    max_held = None if args.max_held.strip().lower() == "none" else int(args.max_held)
    excluded_windows = [w for w in args.exclude_windows.split(",") if w.strip()]
    if excluded_windows:
        print(f"excluding windows: {', '.join(excluded_windows)}", flush=True)
    pareto_pct = None if args.pareto_pct.strip().lower() == "none" else float(args.pareto_pct)
    need_days = None if args.need_days == "none" else int(args.need_days)
    result = enrich_rpl_result(run_replenishment(sources, config, run_id, max_held=max_held,
                                                 excluded_windows=excluded_windows, pareto_pct=pareto_pct,
                                                 need_days=need_days,
                                                 require_full_size=not args.no_full_size_check), sources, config, run_id,
                               facility_minimum=not args.no_facility_minimum)
    gates = result.datasets["validation_results"]
    for row in gates.itertuples():
        print(f"  [{row.STATUS}] {row.CHECK}: {row.OBSERVED}")
    print("\n" + "\n".join("  " + line for line in summarise(result)))

    out = Path(args.output_dir) if args.output_dir else HERE / "outputs" / (
        f"rpl-{category.lower()}-{stamp}" + ("" if max_held == RPL_MAX_HELD else f"-maxheld-{max_held or 'none'}")
        + ("-no-" + "-and-".join(w.strip().upper() for w in excluded_windows) if excluded_windows else ""))
    out.mkdir(parents=True, exist_ok=True)
    ds = result.datasets
    alloc = ds["allocation_options"]
    ds["validation_results"].to_csv(out / "rpl_validation.csv", index=False)
    ds["rpl_candidates"].to_csv(out / "rpl_candidates.csv", index=False)
    alloc.to_csv(out / "rpl_topups.csv", index=False)
    ds["unfulfilled_need"].to_csv(out / "rpl_unfilled.csv", index=False)
    ds["wms_mapping"].to_csv(out / f"Store wise mapping - RPL {category} - {run_date}.csv", index=False)
    if "wms_minimum_order_audit" in ds:
        ds["wms_minimum_order_audit"].to_csv(out / "rpl_wms_minimum_order_audit.csv", index=False)
    if len(ds["wms_blocked"]):
        ds["wms_blocked"].to_csv(out / "rpl_wms_blocked.csv", index=False)
    (out / "rpl_run_metadata.json").write_text(json.dumps(
        {"run_id": run_id, "rule_version": RULE_VERSION, "snapshot": str(args.snapshot),
         "snapshot_hash": manifest["snapshot_hash"], "config": {"category": category, "include": config.include,
                                                                "exclude": config.exclude,
                                                                "exclude_sale_stock": config.exclude_sale_stock},
         "metrics": result.metrics}, indent=2, default=str), encoding="utf-8")

    if gates["STATUS"].eq("FAIL").any():
        print(f"\nOutput BLOCKED - {int(gates['STATUS'].eq('FAIL').sum())} hard gate(s) failed. "
              f"No WMS file written. Diagnostics in {out}", file=sys.stderr)
        return 1
    wms_path = out / f"wms_format - RPL {category} - {run_date}.csv"
    ds["wms_order"].to_csv(wms_path, index=False)
    print(f"\nwrote {wms_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
