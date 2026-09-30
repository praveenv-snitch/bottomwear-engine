"""Trousers allocation against a snapshot, using the REGISTERED spec unmodified.

Unlike run_trousers_s24.py and run_trousers_s36.py, this script applies no run-scoped
override at all: whatever `TROUSERS` carries is what runs. As of 2026-09-30 that is
family_policy=PREFER, excluded_sku_prefixes=("4LCH","4CH"), and all 7 fits active --
BELLBOTTOM included, after Kanishk resolved its ideal-table rows.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py run_trousers_live.py <snapshot-dir-name> [--tag=<name>]

Output goes to outputs/trousers_live_<snapshot-id>[_<tag>], which is snapshot-specific,
so a re-run against a different snapshot cannot overwrite an earlier one.

Every dataset is written to CSV BEFORE anything is summarised. A reporting bug cost a
full 11-minute run once; keep that ordering.
"""
from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import STORE_REPEAT_COMPLETION, TROUSERS, RunConfig, enrich_result, run_v2_heuristic
from bottomwear_v2_io import load_frozen_snapshot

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
    tag = next((a.split("=", 1)[1] for a in argv[1:] if a.startswith("--tag=")), "")

    spec = TROUSERS                      # registered spec, unmodified. No overrides.
    run_id = f"TR-LIVE-{argv[0].split('-')[-1]}"
    sources, manifest = load_frozen_snapshot(snapshot_dir)

    print(f"Snapshot      : {snapshot_dir.name}")
    print(f"Hash          : {manifest['snapshot_hash'][:16]}...  (SHA-256 manifest validated on load)")
    print(f"Extracted     : {manifest['metadata'].get('run_as_of_ts')}")
    print(f"Active fits   : {spec.active_fit_values}")
    print(f"Held fits     : {sorted(spec.inactive_fits) or 'none -- all 7 fits active'}")
    print(f"Family policy : {spec.family_policy}   (intent threshold {spec.family_intent_min_siblings})")
    print(f"Excluded SKUs : {spec.excluded_sku_prefixes or 'none'}")
    print(f"Guardrail     : ON\n")

    # Does the ideal table actually carry rows for every active fit? A fit with no ideal
    # row generates zero need no matter what the spec says, so a run can look healthy
    # while one fit is silently absent. This is exactly how the BELLBOTTOM hold was
    # masked before 2026-09-30.
    ideal = sources["offline_ideal"]
    from bottomwear_v2_engine import normalize_fit
    ideal_fits = {normalize_fit(v, spec) for v in ideal["META1"]}
    missing = [f for f in spec.active_fit_values if f not in ideal_fits]
    print(f"Ideal table fits: {sorted(ideal_fits)}")
    if missing:
        print(f"*** WARNING: active fits with NO row in {spec.ideal_table}: {missing}")
        print("*** They will generate zero need. This is a data question, not an engine one.\n")
    else:
        print("All active fits have ideal-table coverage.\n")

    cfg = RunConfig(category="TROUSERS", enable_colour_guardrail=True,
                    enable_depth_fallback=True).normalized()
    result = enrich_result(
        run_v2_heuristic(deepcopy(sources), cfg, run_id, spec=spec),
        deepcopy(sources), cfg, run_id,
        pd.Timestamp.now(tz="Asia/Kolkata").isoformat(), spec=spec)
    ds = result.datasets

    out = HERE / "outputs" / f"trousers_live_{snapshot_dir.name}{'_' + tag if tag else ''}"
    out.mkdir(parents=True, exist_ok=True)
    for name, frame in ds.items():
        if isinstance(frame, pd.DataFrame):
            frame.to_csv(out / f"{spec.output_prefix}{name}.csv", index=False)
    pd.Series(result.metrics).to_csv(out / f"{spec.output_prefix}metrics.csv")
    print(f"{len(ds)} datasets written to {out}\n")

    print("=== METRICS ===")
    for key, value in result.metrics.items():
        print(f"  {key:38s} {value:,.2f}" if isinstance(value, float) else f"  {key:38s} {value:,}")

    checks = ds["validation_results"]
    failed = checks[checks["STATUS"].eq("FAIL")]
    print(f"\n=== GATES === {dict(checks['STATUS'].value_counts())}")
    print(failed[["CHECK", "OBSERVED", "DETAIL"]].to_string(index=False) if len(failed)
          else "  No hard gate failed.")
    for name in ("config_validation", "source_quality", "schema_validation"):
        sub = ds[name]
        print(f"  {name:20s} {dict(sub['STATUS'].value_counts())}")
        odd = sub[~sub["STATUS"].eq("PASS")]
        if len(odd):
            print(odd[[c for c in ("CHECK", "STATUS", "DETAIL", "OBSERVED") if c in odd]].to_string(index=False))

    print("\n=== NEED, ALLOCATED, FILL BY FIT ===")
    alloc, units, need = ds["allocation_options"], ds["allocation_units"], ds["need_components"]
    tbl = pd.DataFrame({
        "need_opts": need.groupby("NORMALIZED_FIT")["NEED"].sum(),
        "alloc_opts": alloc.groupby("FIT").size() if len(alloc) else 0,
        "alloc_units": units.groupby("FIT")["ALLOCATED_QTY"].sum() if len(units) else 0,
        "stores": alloc.groupby("FIT")["BRANCH_CODE"].nunique() if len(alloc) else 0,
    }).fillna(0).astype(int)
    tbl["fill_%"] = (tbl["alloc_opts"] / tbl["need_opts"].where(tbl["need_opts"] > 0) * 100).round(1)
    print(tbl.sort_values("need_opts", ascending=False).to_string())
    print(f"  TOTAL  need={tbl['need_opts'].sum():,}  allocated={tbl['alloc_opts'].sum():,}  "
          f"units={tbl['alloc_units'].sum():,}")

    if len(alloc):
        print("\n=== ALLOCATED OPTIONS BY STATUS ===")
        for name, count in alloc["ALLOCATION_STATUS"].value_counts().items():
            flag = "  <- D25" if name == STORE_REPEAT_COMPLETION else ""
            print(f"  {name:26s} {count:6,}  {count / len(alloc):6.1%}{flag}")

    summary = ds.get("family_branch_summary")
    if summary is not None and len(summary):
        print("\n=== BRANCH REASONS ===")
        print(summary[["FAMILY_REASON", "SLOT_COUNT"]].to_string(index=False))

    unf = ds["unfulfilled_need"]
    if len(unf):
        print("\n=== UNFILLED BY PRIMARY REASON ===")
        print(unf["PRIMARY_REASON"].value_counts().to_string())
        print("\n  by fit:")
        print(unf.groupby(["NORMALIZED_FIT", "PRIMARY_REASON"]).size().sort_values(ascending=False).to_string())

    # Colour: store NOW -> allocated -> POST. Never report the allocated mix against the
    # target alone; the guardrail scores where the candidate LEAVES the store.
    print("\n=== COLOUR: store NOW -> allocated -> POST-allocation, vs target ===")
    sc = ds.get("colour_scorecard")
    if sc is not None and len(sc):
        g = sc.groupby("NORMALIZED_COLOUR").agg(start=("START_UNITS", "sum"), alloc=("ALLOCATED_UNITS", "sum"))
        g = g.reindex(list(spec.colour_rules)).fillna(0)
        tot_s, tot_a = g["start"].sum(), g["alloc"].sum()
        g["store_now_%"] = (g["start"] / tot_s * 100).round(2) if tot_s else 0.0
        g["alloc_%"] = (g["alloc"] / tot_a * 100).round(2) if tot_a else 0.0
        g["post_%"] = ((g["start"] + g["alloc"]) / (tot_s + tot_a) * 100).round(2)
        g["target_%"] = [round(r["target"] * 100, 1) for r in spec.colour_rules.values()]
        print(g.to_string())
        denom = sc.groupby("BRANCH_CODE")["START_UNITS"].transform("sum").replace(0, pd.NA)
        before = (sc["START_UNITS"] / denom - sc["TARGET_PCT"]).abs()
        after = (sc["POST_ALLOCATION_PCT"] - sc["TARGET_PCT"]).abs()
        ok = before.notna()
        print("\n  mean |share - target|  before {:.2f} pt  ->  after {:.2f} pt".format(
            before[ok].mean() * 100, after[ok].mean() * 100))
        print("  STATUS: {}".format(dict(sc["STATUS"].value_counts())))

    print("\n=== UNMAPPED FIT CORRECTIONS ===")
    umc = ds["unmapped_fit_corrections"]
    print(umc.to_string(index=False) if len(umc) else "  (empty)")

    return 0 if not len(failed) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
