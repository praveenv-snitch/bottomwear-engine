"""Trousers allocation against a snapshot, using the REGISTERED spec unmodified.

Unlike run_trousers_s24.py and run_trousers_s36.py, this script applies no run-scoped
override at all: whatever `TROUSERS` carries is what runs. As of 2026-09-30 that is
family_policy=PREFER, excluded_sku_prefixes=("4LCH","4CH"), and all 7 fits active --
BELLBOTTOM included, after Kanishk resolved its ideal-table rows.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py run_trousers_live.py <snapshot-dir-name> [options]

      --exclude=89,171,57       branch codes to hold out of this run
      --exclude-file=<path>     same, one branch code per line (for long lists)
      --legacy[=Trousers_]      also write the eight V1-format operational files
      --tag=<name>              suffix the output directory

Exclusions go through RunConfig.exclude["branch_code"], so they are normalised the same
way every other branch code is and land in filter_audit as STORE_USER_EXCLUSION -- an
excluded store is auditable, not silently missing. Excluded stores keep their rows in
store_dim with IN_SCOPE=False; they generate no need and receive nothing.

Output goes to outputs/trousers_live_<snapshot-id>[_ex<n>][_<tag>], which is
snapshot-specific, so a re-run against a different snapshot cannot overwrite an earlier
one, and an exclusion run cannot overwrite the full-estate run.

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

    excluded: list[str] = []
    for arg in argv[1:]:
        if arg.startswith("--exclude="):
            excluded += [v.strip() for v in arg.split("=", 1)[1].replace(";", ",").split(",")]
        elif arg.startswith("--exclude-file="):
            text = Path(arg.split("=", 1)[1]).read_text(encoding="utf-8")
            excluded += [line.strip() for line in text.replace(",", "\n").splitlines()]
    excluded = [v for v in dict.fromkeys(excluded) if v]

    legacy_arg = next((a for a in argv[1:] if a == "--legacy" or a.startswith("--legacy=")), None)
    legacy_label = (legacy_arg.split("=", 1)[1] if legacy_arg and "=" in legacy_arg
                    else "Trousers_") if legacy_arg else None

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
    print(f"Guardrail     : ON")
    print(f"Excluded brch : {len(excluded)}" + (f"  {','.join(excluded)}" if excluded else "  none"))
    print(f"Legacy files  : {'yes, label=' + repr(legacy_label) if legacy_label else 'no'}\n")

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

    run_ts = pd.Timestamp.now(tz="Asia/Kolkata")
    cfg = RunConfig(category="TROUSERS", enable_colour_guardrail=True,
                    enable_depth_fallback=True,
                    exclude={"branch_code": excluded} if excluded else {}).normalized()
    result = enrich_result(
        run_v2_heuristic(deepcopy(sources), cfg, run_id, spec=spec),
        deepcopy(sources), cfg, run_id, run_ts.isoformat(), spec=spec)
    ds = result.datasets

    # An exclusion that matched no store is a typo, not a no-op. Prove each one landed.
    if excluded:
        sd = ds["store_dim"]
        hit = set(sd.loc[sd["FILTER_REASON"].eq("STORE_USER_EXCLUSION"), "BRANCH_CODE"])
        known = set(sd["BRANCH_CODE"])
        asked = set(cfg.exclude.get("branch_code", ()))
        print(f"=== EXCLUSIONS === asked {len(asked)}, applied {len(hit & asked)}")
        unknown = sorted(asked - known)
        not_applied = sorted(asked & known - hit)
        if unknown:
            print(f"  *** NOT IN THE STORE UNIVERSE (check the code): {','.join(unknown)}")
        if not_applied:
            print(f"  *** known branch but not marked excluded: {','.join(not_applied)}")
        if not unknown and not not_applied:
            print("  every requested branch was found and excluded.")
        print()

    suffix = (f"_ex{len(excluded)}" if excluded else "") + (f"_{tag}" if tag else "")
    out = HERE / "outputs" / f"trousers_live_{snapshot_dir.name}{suffix}"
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

    if legacy_label is not None:
        print("\n=== LEGACY OPERATIONAL OUTPUT ===")
        if len(failed):
            # Hard rule 4: a failing gate blocks output. Never write an operational file
            # from a run that did not pass.
            print("  SKIPPED -- a hard gate failed; refusing to write operational output.")
        else:
            from bottomwear_v2_io import build_legacy_frames, validate_legacy_contracts, write_legacy_outputs
            legacy_out = out / "legacy"
            legacy_out.mkdir(parents=True, exist_ok=True)
            run_date = run_ts.strftime("%Y-%m-%d")
            paths = write_legacy_outputs(result, legacy_out, run_date, label=legacy_label, spec=spec)
            for key, path in paths.items():
                print(f"  {key:12s} {path.name:58s} {path.stat().st_size:>12,} bytes")

            contracts = validate_legacy_contracts(result, run_id)
            bad = contracts[~contracts["STATUS"].eq("PASS")]
            print(f"\n  legacy contracts: {dict(contracts['STATUS'].value_counts())}")
            if len(bad):
                print(bad.to_string(index=False))

            # The WMS order moves real stock, so it must equal the engine's units exactly.
            legacy = build_legacy_frames(result)
            engine_units = int(units["ALLOCATED_QTY"].sum()) if len(units) else 0
            wms = legacy["legacy_wms_order"]
            qty_col = next((c for c in wms.columns if "QTY" in c.upper()), None)
            wms_units = int(pd.to_numeric(wms[qty_col], errors="coerce").fillna(0).sum()) if qty_col else -1
            combined_units = int(pd.to_numeric(legacy["legacy_combined"]["TOTAL_UNITS"], errors="coerce").fillna(0).sum())
            split_units = int(pd.to_numeric(legacy["legacy_store_splits"]["TOTAL_UNITS"], errors="coerce").fillna(0).sum())
            print(f"  reconciliation: engine {engine_units:,} | combined {combined_units:,} | "
                  f"splits {split_units:,} | wms {wms_units:,}")
            store_col = next((c for c in wms.columns if "STORE" in c.upper()), None)
            if store_col:
                print(f"  stores: engine {alloc['BRANCH_CODE'].nunique()} | wms {wms[store_col].nunique()}")
            if engine_units == combined_units == split_units == wms_units:
                print("  Reconciled. REVIEW ONLY -- S4.1 has not signed off dispatch.")
            else:
                print("  *** RECONCILIATION FAILED -- do not dispatch these files.")
                return 1

    return 0 if not len(failed) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
