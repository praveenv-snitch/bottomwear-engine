"""S2.4 step 2 -- first trousers allocation run against a frozen snapshot.

Offline and re-runnable: reads only the immutable snapshot written by
extract_trousers_snapshot.py. No Snowflake connection, no writes outside the run's
own output directory.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py run_trousers_s24.py <snapshot-dir-name> [--include-bellbottom]

Colour guardrail ON, family policy OFF (S3 turns it to PREFER).

BELLBOTTOM: excluded by default for this run on Kanishk's instruction (2026-09-29) --
its META_MIX has not yet been set against its supply ceiling. The exclusion uses the
same mechanism jeans uses to hold BARREL (inactive_fits), so BELLBOTTOM is still
normalised and audited, but is out of need, mix denominators and allocation.
Pass --include-bellbottom to run the unmodified registered spec instead.

The allocation takes ~11 minutes. Every dataset is written to CSV BEFORE anything is
summarised, so a bug in the reporting below can never cost the run.
"""
from __future__ import annotations

import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import TROUSERS, RunConfig, enrich_result, run_v2_heuristic
from bottomwear_v2_io import load_frozen_snapshot

HERE = Path(__file__).resolve().parent
pd.set_option("display.width", 220)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    snapshot_dir = HERE / "frozen_snapshots" / argv[0]
    include_bellbottom = "--include-bellbottom" in argv

    spec = TROUSERS if include_bellbottom else replace(
        TROUSERS, inactive_fits=frozenset({"BELLBOTTOM"}))
    tag = "full" if include_bellbottom else "nobell"
    run_id = f"TR-S24-{tag.upper()}"

    sources, manifest = load_frozen_snapshot(snapshot_dir)
    print(f"Snapshot    : {snapshot_dir.name}")
    print(f"Hash        : {manifest['snapshot_hash'][:16]}...  (SHA-256 manifest validated on load)")
    print(f"Extracted   : {manifest['metadata'].get('run_as_of_ts')}")
    print(f"Active fits : {spec.active_fit_values}")
    print(f"Held fits   : {sorted(spec.inactive_fits) or 'none'}")
    print(f"Colour rules: {list(spec.colour_rules)}")
    print(f"Guardrail   : ON   Family policy: {spec.family_policy}\n")

    cfg = RunConfig(category="TROUSERS", enable_colour_guardrail=True,
                    enable_depth_fallback=True).normalized()
    result = enrich_result(
        run_v2_heuristic(deepcopy(sources), cfg, run_id, spec=spec),
        deepcopy(sources), cfg, run_id,
        pd.Timestamp.now(tz="Asia/Kolkata").isoformat(), spec=spec)
    ds = result.datasets

    # Persist first. The run is ~11 minutes; a display bug must never throw it away.
    out = HERE / "outputs" / f"trousers_s24_{tag}"
    out.mkdir(parents=True, exist_ok=True)
    for name, frame in ds.items():
        if isinstance(frame, pd.DataFrame):
            frame.to_csv(out / f"{spec.output_prefix}{name}.csv", index=False)
    pd.Series(result.metrics).to_csv(out / f"{spec.output_prefix}metrics.csv")
    print(f"{len(ds)} datasets written to {out}\n")

    print("=== METRICS ===")
    for k, v in result.metrics.items():
        print(f"  {k:28s} {v:,.2f}" if isinstance(v, float) else f"  {k:28s} {v:,}")

    print("\n=== GATES ===")
    checks = ds["validation_results"]
    print(f"  validation_results   {dict(checks['STATUS'].value_counts())}")
    failed = checks[checks["STATUS"].eq("FAIL")]
    print(failed[["CHECK", "OBSERVED"]].to_string(index=False) if len(failed)
          else "  No hard gate failed.")
    for name in ("config_validation", "source_quality", "schema_validation"):
        sub = ds[name]
        print(f"  {name:20s} {dict(sub['STATUS'].value_counts())}")
        odd = sub[~sub["STATUS"].eq("PASS")]
        if len(odd):
            cols = [c for c in ("CHECK", "STATUS", "DETAIL", "OBSERVED") if c in odd]
            print(odd[cols].to_string(index=False))

    print("\n=== NEED, ALLOCATED, FILL BY FIT ===")
    alloc, units = ds["allocation_options"], ds["allocation_units"]
    need = ds["need_components"]
    tbl = pd.DataFrame({
        "need_opts": need.groupby("NORMALIZED_FIT")["NEED"].sum(),
        "alloc_opts": alloc.groupby("FIT").size() if len(alloc) else 0,
        "alloc_units": units.groupby("FIT")["ALLOCATED_QTY"].sum() if len(units) else 0,
        "stores": alloc.groupby("FIT")["BRANCH_CODE"].nunique() if len(alloc) else 0,
    }).fillna(0).astype(int)
    tbl["fill_%"] = (tbl["alloc_opts"] / tbl["need_opts"].where(tbl["need_opts"] > 0) * 100).round(1)
    tbl["opt_mix_%"] = (tbl["alloc_opts"] / tbl["alloc_opts"].sum() * 100).round(2)
    print(tbl.sort_values("need_opts", ascending=False).to_string())
    print(f"  TOTAL  need={tbl['need_opts'].sum():,}  allocated={tbl['alloc_opts'].sum():,}  "
          f"units={tbl['alloc_units'].sum():,}")

    print("\n=== UNFILLED BY PRIMARY REASON ===")
    unf = ds["unfulfilled_need"]
    if len(unf):
        print(unf["PRIMARY_REASON"].value_counts().to_string())
        print("\n  by fit:")
        print(unf.groupby(["NORMALIZED_FIT", "PRIMARY_REASON"]).size()
              .sort_values(ascending=False).to_string())

    print("\n=== ALLOCATED COLOUR MIX vs TARGET ===")
    if len(alloc):
        mix = alloc["NORMALIZED_COLOUR"].value_counts(normalize=True).mul(100).round(2)
        rows = [{"colour": c, "target_%": round(r["target"] * 100, 1),
                 "band": f"{r['lower']*100:.0f}-{r['upper']*100:.0f}",
                 "allocated_%": float(mix.get(c, 0.0))} for c, r in spec.colour_rules.items()]
        cm = pd.DataFrame(rows)
        cm["delta_pt"] = (cm["allocated_%"] - cm["target_%"]).round(2)
        print(cm.to_string(index=False))

    roll = ds.get("colour_scorecard_rollups")
    if roll is not None and len(roll):
        print("\n=== COLOUR GUARDRAIL STATE (store-colour rows) ===")
        status_col = next((c for c in roll.columns if "STATUS" in c.upper()), None)
        print(roll.groupby(status_col).size().to_string() if status_col
              else roll.head(20).to_string(index=False))

    print("\n=== UNMAPPED FIT CORRECTIONS ===")
    umc = ds["unmapped_fit_corrections"]
    print(umc.to_string(index=False) if len(umc) else "  (empty)")

    return 0 if not len(failed) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
