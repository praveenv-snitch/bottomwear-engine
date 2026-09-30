"""S3.6 -- family_policy OFF vs AUDIT vs PREFER on one frozen snapshot.

Offline and re-runnable: reads only the immutable snapshot. No Snowflake connection,
no writes outside each run's own output directory.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py run_trousers_s36.py <snapshot-dir-name> [OFF|AUDIT|PREFER ...] [--tag=<name>]

--tag suffixes the output directory. Without it a re-run of the same policy overwrites
the previous one, which silently destroys the baseline you were comparing against.

One policy per invocation is the point: each run takes ~15 minutes, so the three are
meant to be started in parallel and compared from their written CSVs afterwards, not
run in one process.

BELLBOTTOM stays held (Kanishk, 2026-09-29) via inactive_fits, matching run_trousers_s24.

Every dataset is written to CSV BEFORE anything is summarised. A reporting bug cost a
full 11-minute run once; keep that ordering.
"""
from __future__ import annotations

import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import (
    STORE_REPEAT_COMPLETION, TROUSERS, RunConfig, enrich_result, run_v2_heuristic,
)
from bottomwear_v2_io import load_frozen_snapshot

HERE = Path(__file__).resolve().parent
pd.set_option("display.width", 220)

# Reported for every policy so the three runs line up column for column.
HEADLINE = ("need_options", "allocated_options", "unfilled_options", "allocated_units",
            "family_keys", "family_duplicate_colourway_skus_dropped",
            "family_rule_slots_decided", "family_intent_reserved",
            "family_intent_reserved_unfilled", "family_intent_min_siblings",
            "slots_with_no_effective_family", "mean_max_effective_family_size",
            "selected_was_dedupe_winner", "wms_blocked_units")


def completeness_by_decile(result, spec) -> pd.DataFrame:
    """Colour-completeness of style-at-store, by store-rank decile.

    (allocated + held colours) / catalogue colours, for every (store, style, fit) that
    received anything. Reported as a DISTRIBUTION across deciles, never a mean: the claim
    the family rule makes is that top-ranked stores converge on complete colour stories
    while the tail stays fragmented, and a single average hides exactly that shape.
    """
    ds = result.datasets
    alloc, sku_dim = ds["allocation_options"], ds["sku_dim"]
    if not len(alloc) or "STYLE_FAMILY" not in sku_dim.columns:
        return pd.DataFrame()
    fam = dict(zip(sku_dim["SKU_GROUP"], sku_dim["STYLE_FAMILY"]))
    catalogue = (sku_dim[sku_dim["IN_SCOPE"]]
                 .groupby(["STYLE_FAMILY", "NORMALIZED_FIT"])["NORMALIZED_COLOUR"].nunique())
    inv = ds.get("store_sku_inventory", pd.DataFrame())
    held = set()
    if len(inv) and "FULL_OPTION_INCLUDED_UNITS" in inv.columns:
        live = inv[inv["FULL_OPTION_INCLUDED_UNITS"] > 0]
        for row in live.itertuples(index=False):
            family = fam.get(row.SKU_GROUP)
            if family:
                held.add((row.BRANCH_CODE, family, row.NORMALIZED_FIT, row.NORMALIZED_COLOUR))

    rows = []
    a = alloc.assign(STYLE_FAMILY=alloc["SKU_GROUP"].map(fam))
    for (branch, family, fit), grp in a.groupby(["BRANCH_CODE", "STYLE_FAMILY", "FIT"]):
        total = int(catalogue.get((family, fit), 0))
        if not total:
            continue
        colours = set(grp["NORMALIZED_COLOUR"]) | {
            c for (b, f, ft, c) in held if b == branch and f == family and ft == fit}
        rows.append({"BRANCH_CODE": branch, "STYLE_FAMILY": family, "NORMALIZED_FIT": fit,
                     "COMPLETENESS": min(len(colours) / total, 1.0)})
    if not rows:
        return pd.DataFrame()
    out = pd.DataFrame(rows)
    rank = ds["priority"][["BRANCH_CODE", "TARGET_RANK"]].drop_duplicates("BRANCH_CODE")
    out = out.merge(rank, on="BRANCH_CODE", how="left")
    out["DECILE"] = pd.qcut(out["TARGET_RANK"].rank(method="first"), 10,
                            labels=range(1, 11), duplicates="drop")
    return out


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    snapshot_dir = HERE / "frozen_snapshots" / argv[0]
    # A run writes to outputs/trousers_s36_<policy>, so re-running the same policy with a
    # different spec OVERWRITES the earlier comparison baseline. --tag=<name> keeps both.
    # This nearly cost the pre-chino PREFER outputs on 2026-09-30.
    tag = next((a.split("=", 1)[1] for a in argv[1:] if a.startswith("--tag=")), "")
    policies = [a.upper() for a in argv[1:] if not a.startswith("--")] or ["PREFER"]

    sources, manifest = load_frozen_snapshot(snapshot_dir)
    print(f"Snapshot    : {snapshot_dir.name}")
    print(f"Hash        : {manifest['snapshot_hash'][:16]}...  (SHA-256 manifest validated on load)")

    for policy in policies:
        spec = replace(TROUSERS, family_policy=policy, inactive_fits=frozenset({"BELLBOTTOM"}))
        run_id = f"TR-S36-{policy}"
        print(f"\n{'=' * 72}\nfamily_policy = {policy}   (BELLBOTTOM held, guardrail ON)\n{'=' * 72}")

        cfg = RunConfig(category="TROUSERS", enable_colour_guardrail=True,
                        enable_depth_fallback=True).normalized()
        result = enrich_result(
            run_v2_heuristic(deepcopy(sources), cfg, run_id, spec=spec),
            deepcopy(sources), cfg, run_id,
            pd.Timestamp.now(tz="Asia/Kolkata").isoformat(), spec=spec)
        ds = result.datasets

        out = HERE / "outputs" / f"trousers_s36_{policy.lower()}{'_' + tag if tag else ''}"
        out.mkdir(parents=True, exist_ok=True)
        for name, frame in ds.items():
            if isinstance(frame, pd.DataFrame):
                frame.to_csv(out / f"{spec.output_prefix}{name}.csv", index=False)
        pd.Series(result.metrics).to_csv(out / f"{spec.output_prefix}metrics.csv")
        print(f"{len(ds)} datasets written to {out}\n")

        print("=== HEADLINE ===")
        for key in HEADLINE:
            value = result.metrics.get(key)
            if value is None:
                continue
            print(f"  {key:38s} {value:,.2f}" if isinstance(value, float) else f"  {key:38s} {value:,}")

        checks = ds["validation_results"]
        failed = checks[checks["STATUS"].eq("FAIL")]
        print(f"\n=== GATES === {dict(checks['STATUS'].value_counts())}")
        print(failed[["CHECK", "OBSERVED", "DETAIL"]].to_string(index=False) if len(failed)
              else "  No hard gate failed.")

        alloc = ds["allocation_options"]
        if len(alloc):
            print("\n=== ALLOCATED OPTIONS BY STATUS ===")
            status = alloc["ALLOCATION_STATUS"].value_counts()
            for name, count in status.items():
                flag = "  <- D25" if name == STORE_REPEAT_COMPLETION else ""
                print(f"  {name:26s} {count:6,}  {count / len(alloc):6.1%}{flag}")

        summary = ds.get("family_branch_summary")
        if summary is not None and len(summary):
            print("\n=== BRANCH REASONS ===")
            print(summary[["FAMILY_REASON", "SLOT_COUNT"]].to_string(index=False))

        eff = ds.get("family_effective_summary")
        if eff is not None and len(eff):
            print("\n=== EFFECTIVE FAMILY SIZE, LOOP2_GLOBAL ===")
            g = eff[eff["PASS"].eq("LOOP2_GLOBAL")]
            print(g[["MAX_EFFECTIVE_SIZE", "SLOT_COUNT", "SHARE_OF_PASS"]].to_string(index=False))

        comp = completeness_by_decile(result, spec)
        if len(comp):
            comp.to_csv(out / f"{spec.output_prefix}completeness_by_decile.csv", index=False)
            print("\n=== COLOUR COMPLETENESS OF STYLE-AT-STORE, BY STORE-RANK DECILE ===")
            print("  (allocated + held colours) / catalogue colours -- 1 = best-ranked stores")
            table = comp.groupby("DECILE", observed=True)["COMPLETENESS"].agg(
                rows="size", mean="mean",
                complete=lambda s: float((s >= 0.999).mean()),
                half_or_less=lambda s: float((s <= 0.5).mean()))
            print(table.to_string(float_format=lambda v: f"{v:.3f}"))
            print(f"\n  overall mean {comp['COMPLETENESS'].mean():.3f} over {len(comp):,} (store, style, fit) rows")

        unf = ds["unfulfilled_need"]
        if len(unf):
            print("\n=== UNFILLED BY PRIMARY REASON ===")
            print(unf["PRIMARY_REASON"].value_counts().to_string())

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
