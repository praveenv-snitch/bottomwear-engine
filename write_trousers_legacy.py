"""Write the V1-format legacy operational outputs for a trousers snapshot.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py write_trousers_legacy.py <snapshot-dir-name> [--label=Trousers_]

Re-runs the engine rather than rebuilding an EngineResult from saved CSVs. The engine is
deterministic against a frozen snapshot, so the allocation is identical -- but a CSV
round trip is not: branch codes come back as ints, booleans as strings, and one of these
files is the WMS order that moves real stock. Eight minutes is cheaper than that risk.

Writes to outputs/trousers_legacy_<snapshot-id>/ and reconciles the WMS order against
allocation_units before declaring success.

REVIEW ONLY until S4.1 signs off the legacy path for a category with no V1 baseline.
"""
from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import TROUSERS, RunConfig, enrich_result, run_v2_heuristic
from bottomwear_v2_io import (build_legacy_frames, load_frozen_snapshot,
                              validate_legacy_contracts, write_legacy_outputs)

HERE = Path(__file__).resolve().parent
pd.set_option("display.width", 220)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    snapshot_dir = HERE / "frozen_snapshots" / argv[0]
    if not snapshot_dir.is_dir():
        print(f"FAIL: no snapshot at {snapshot_dir}")
        return 1
    label = next((a.split("=", 1)[1] for a in argv[1:] if a.startswith("--label=")), "Trousers_")

    spec = TROUSERS
    run_id = f"TR-LEGACY-{argv[0].split('-')[-1]}"
    sources, manifest = load_frozen_snapshot(snapshot_dir)
    run_ts = pd.Timestamp.now(tz="Asia/Kolkata")
    run_date = run_ts.strftime("%Y-%m-%d")

    print(f"Snapshot : {snapshot_dir.name}")
    print(f"Label    : {label!r}      Run date: {run_date}")
    print(f"Spec     : family_policy={spec.family_policy}, fits={len(spec.active_fit_values)}, "
          f"excluded={spec.excluded_sku_prefixes}\n")

    cfg = RunConfig(category="TROUSERS", enable_colour_guardrail=True,
                    enable_depth_fallback=True).normalized()
    result = enrich_result(
        run_v2_heuristic(deepcopy(sources), cfg, run_id, spec=spec),
        deepcopy(sources), cfg, run_id, run_ts.isoformat(), spec=spec)

    checks = result.datasets["validation_results"]
    failed = checks[checks["STATUS"].eq("FAIL")]
    print(f"Gates: {dict(checks['STATUS'].value_counts())}")
    if len(failed):
        # Hard rule 4: a failing gate blocks output. Never write an operational file from
        # a run that did not pass.
        print(failed[["CHECK", "OBSERVED", "DETAIL"]].to_string(index=False))
        print("\nFAIL: a hard gate failed; refusing to write operational output.")
        return 1

    out = HERE / "outputs" / f"trousers_legacy_{snapshot_dir.name}"
    out.mkdir(parents=True, exist_ok=True)
    # A timestamp, not a preformatted string -- write_legacy_outputs derives both the
    # filename date and the in-data date, so every entry point agrees on the format.
    paths = write_legacy_outputs(result, out, run_ts, label=label, spec=spec)

    print("\n=== FILES WRITTEN ===")
    for key, path in paths.items():
        print(f"  {key:12s} {path.name:58s} {path.stat().st_size:>12,} bytes")

    print("\n=== LEGACY CONTRACTS ===")
    contracts = validate_legacy_contracts(result, run_id)
    print(f"  {dict(contracts['STATUS'].value_counts())}")
    bad = contracts[~contracts["STATUS"].eq("PASS")]
    print(bad.to_string(index=False) if len(bad) else "  All legacy schema contracts PASS.")

    # Reconciliation. The WMS order is what moves stock, so its units must equal the
    # engine's own allocated units exactly -- not approximately.
    print("\n=== RECONCILIATION ===")
    legacy = build_legacy_frames(result)
    units = result.datasets["allocation_units"]
    engine_units = int(units["ALLOCATED_QTY"].sum()) if len(units) else 0
    wms = legacy["legacy_wms_order"]
    qty_col = next((c for c in wms.columns if "QTY" in c.upper() or "QUANTITY" in c.upper()), None)
    wms_units = int(pd.to_numeric(wms[qty_col], errors="coerce").fillna(0).sum()) if qty_col else -1
    combined_units = int(pd.to_numeric(legacy["legacy_combined"]["TOTAL_UNITS"], errors="coerce").fillna(0).sum())
    split_units = int(pd.to_numeric(legacy["legacy_store_splits"]["TOTAL_UNITS"], errors="coerce").fillna(0).sum())
    print(f"  engine allocated_units            {engine_units:,}")
    print(f"  legacy_combined TOTAL_UNITS       {combined_units:,}   {'OK' if combined_units == engine_units else 'MISMATCH'}")
    print(f"  legacy_store_splits TOTAL_UNITS   {split_units:,}   {'OK' if split_units == engine_units else 'MISMATCH'}")
    print(f"  wms_order {qty_col or '(no qty column)'}  {wms_units:,}   {'OK' if wms_units == engine_units else 'MISMATCH'}")
    print(f"  wms_order rows                    {len(wms):,}")
    print(f"  options: engine {len(result.datasets['allocation_options']):,}  "
          f"legacy_combined {len(legacy['legacy_combined']):,}")

    stores_engine = result.datasets["allocation_options"]["BRANCH_CODE"].nunique()
    store_col = next((c for c in wms.columns if "STORE" in c.upper() or "BRANCH" in c.upper()), None)
    if store_col:
        print(f"  stores: engine {stores_engine}  wms_order {wms[store_col].nunique()}"
              f"   <- a gap here means stores were dropped by WMS mapping")

    ok = combined_units == engine_units == split_units == wms_units
    print("\n" + ("Reconciled. REVIEW ONLY -- not signed off for dispatch (S4.1)."
                  if ok else "*** RECONCILIATION FAILED -- do not dispatch these files."))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
