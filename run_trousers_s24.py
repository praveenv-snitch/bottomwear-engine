"""S2.4 step 2 -- first trousers allocation run against a frozen snapshot.

Offline and re-runnable: reads only the immutable snapshot written by
extract_trousers_snapshot.py. No Snowflake connection, no writes outside the run's
own output directory.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py run_trousers_s24.py <snapshot-dir-name> [--include-bellbottom]

Colour guardrail ON, family_policy AUDIT as of S3.1 -- family keys, colour dedupe and the
four family gates are live; the allocation loop itself is still byte-identical to OFF.
S3.3 onward turns it to PREFER.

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

    # The colour guardrail scores the POST-allocation store mix, not the allocation in
    # isolation: colour_state starts from each branch's current full-option inventory and
    # _colour_score evaluates (current + candidate). Reporting the allocated mix against
    # the target alone invites the exact wrong reading -- "Beige is over target" when Beige
    # is being pushed hard precisely because stores are starved of it. Show all three.
    print("\n=== COLOUR: store NOW -> allocated -> POST-allocation, vs target ===")
    sc = ds.get("colour_scorecard")
    if sc is not None and len(sc):
        g = sc.groupby("NORMALIZED_COLOUR").agg(start=("START_UNITS", "sum"),
                                                alloc=("ALLOCATED_UNITS", "sum"))
        g = g.reindex(list(spec.colour_rules)).fillna(0)
        tot_s, tot_a = g["start"].sum(), g["alloc"].sum()
        g["store_now_%"] = (g["start"] / tot_s * 100).round(2) if tot_s else 0.0
        g["alloc_%"] = (g["alloc"] / tot_a * 100).round(2) if tot_a else 0.0
        g["post_%"] = ((g["start"] + g["alloc"]) / (tot_s + tot_a) * 100).round(2)
        g["target_%"] = [round(r["target"] * 100, 1) for r in spec.colour_rules.values()]
        g["band"] = ["{:.0f}-{:.0f}".format(r["lower"] * 100, r["upper"] * 100)
                     for r in spec.colour_rules.values()]
        g["post_vs_target"] = (g["post_%"] - g["target_%"]).round(2)
        print(g.to_string())
        # Did allocation actually move stores toward target? The headline claim, measured.
        denom = sc.groupby("BRANCH_CODE")["START_UNITS"].transform("sum").replace(0, pd.NA)
        before = (sc["START_UNITS"] / denom - sc["TARGET_PCT"]).abs()
        after = (sc["POST_ALLOCATION_PCT"] - sc["TARGET_PCT"]).abs()
        ok = before.notna()
        print("\n  mean |share - target|  before {:.2f} pt  ->  after {:.2f} pt".format(
            before[ok].mean() * 100, after[ok].mean() * 100))
        print("  store-colour rows closer to target after allocation: {:,} of {:,}".format(
            int((after[ok] < before[ok]).sum()), int(ok.sum())))
        print("  STATUS (on POST_ALLOCATION_PCT): {}".format(dict(sc["STATUS"].value_counts())))

    roll = ds.get("colour_scorecard_rollups")
    if roll is not None and len(roll):
        print("\n=== COLOUR GUARDRAIL STATE (store-colour rows) ===")
        status_col = next((c for c in roll.columns if "STATUS" in c.upper()), None)
        print(roll.groupby(status_col).size().to_string() if status_col
              else roll.head(20).to_string(index=False))

    # S3.1. Reported against the findings doc's measured numbers so a drift in the
    # underlying data is visible as a disagreement rather than quietly adopted.
    fam = ds.get("family_dim")
    if fam is not None and len(fam):
        print("\n=== STYLE FAMILIES (S3.1, family_policy={}) ===".format(spec.family_policy))
        print("  (STYLE_FAMILY, NORMALIZED_FIT) keys      {:,}".format(len(fam)))
        print("  distinct style families                  {:,}".format(fam["STYLE_FAMILY"].nunique()))
        print("  key parse coverage                       {:,}/{:,}".format(
            int(fam["FAMILY_KEY_PARSED"].sum()), len(fam)))
        live = fam[fam["POOL_COLOURS"].gt(0)]
        print("  families with warehouse stock            {:,} of {:,}".format(len(live), len(fam)))
        print("  mean catalogue colours / key             {:.2f}".format(fam["CATALOGUE_COLOURS"].mean()))
        print("  mean pool colours / key (live only)      {:.2f}".format(
            live["POOL_COLOURS"].mean() if len(live) else 0.0))
        print("  duplicate-colourway SKUs deduped away    {:,}".format(int(fam["DROPPED_DUPLICATE_SKUS"].sum())))
        print("  keys carrying a duplicate colourway      {:,}".format(int(fam["DROPPED_DUPLICATE_SKUS"].gt(0).sum())))
        print("  mean FAMILY_POOL_RETENTION (live only)   {:.2f}".format(
            live["FAMILY_POOL_RETENTION"].mean() if len(live) else 0.0))
        print("\n  catalogue colours per key:")
        print(fam["CATALOGUE_COLOURS"].value_counts().sort_index().to_string())
        top = fam.sort_values(["DROPPED_DUPLICATE_SKUS", "CATALOGUE_SKUS"], ascending=False).head(10)
        print("\n  largest keys by duplicate colourways:")
        print(top[["STYLE_FAMILY", "NORMALIZED_FIT", "CATALOGUE_SKUS", "CATALOGUE_COLOURS",
                   "POOL_SKUS", "POOL_COLOURS", "DROPPED_DUPLICATE_SKUS"]].to_string(index=False))
        fa = ds.get("family_fit_audit")
        print("\n  multi-fit families: {} ({} undocumented)".format(
            len(fa) if fa is not None else 0,
            int((~fa["DOCUMENTED"]).sum()) if fa is not None and len(fa) else 0))
        if fa is not None and len(fa):
            print(fa[["STYLE_FAMILY", "FITS", "SKU_COUNT", "DOCUMENTED"]].to_string(index=False))

    print("\n=== UNMAPPED FIT CORRECTIONS ===")
    umc = ds["unmapped_fit_corrections"]
    print(umc.to_string(index=False) if len(umc) else "  (empty)")

    return 0 if not len(failed) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
