"""S3.6 -- compare the OFF / AUDIT / PREFER runs from their written CSVs.

Reads only outputs/trousers_s36_*/; runs nothing. STYLE_FAMILY is derived here rather
than read from sku_dim, because the OFF run does not emit that column -- deriving it
locally is what makes the three runs comparable on the same basis.

    & $py compare_s36_policies.py
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import derive_style_family

HERE = Path(__file__).resolve().parent
POLICIES = ("off", "audit", "prefer")
pd.set_option("display.width", 220)


def load(policy: str, name: str) -> pd.DataFrame:
    path = HERE / "outputs" / f"trousers_s36_{policy}" / f"Trousers_{name}.csv"
    return pd.read_csv(path, dtype={"BRANCH_CODE": str}) if path.exists() else pd.DataFrame()


def completeness(policy: str) -> pd.DataFrame:
    """(allocated + held full-size colours) / catalogue colours, per (store, style, fit)."""
    alloc, sku_dim = load(policy, "allocation_options"), load(policy, "sku_dim")
    inv, priority = load(policy, "store_sku_inventory"), load(policy, "priority")
    if not len(alloc) or not len(sku_dim):
        return pd.DataFrame()
    sku_dim = sku_dim.copy()
    sku_dim["STYLE_FAMILY"] = sku_dim["SKU_GROUP"].map(lambda s: derive_style_family(s)[0])
    fam = dict(zip(sku_dim["SKU_GROUP"], sku_dim["STYLE_FAMILY"]))
    catalogue = (sku_dim[sku_dim["IN_SCOPE"].astype(bool)]
                 .groupby(["STYLE_FAMILY", "NORMALIZED_FIT"])["NORMALIZED_COLOUR"].nunique())

    held: dict[tuple, set] = {}
    if len(inv) and "FULL_OPTION_INCLUDED_UNITS" in inv.columns:
        live = inv[pd.to_numeric(inv["FULL_OPTION_INCLUDED_UNITS"], errors="coerce").fillna(0) > 0]
        for row in live.itertuples(index=False):
            family = fam.get(row.SKU_GROUP)
            if family:
                held.setdefault((row.BRANCH_CODE, family, row.NORMALIZED_FIT), set()).add(row.NORMALIZED_COLOUR)

    a = alloc.copy()
    a["STYLE_FAMILY"] = a["SKU_GROUP"].map(fam)
    rows = []
    for (branch, family, fit), grp in a.groupby(["BRANCH_CODE", "STYLE_FAMILY", "FIT"]):
        total = int(catalogue.get((family, fit), 0))
        if not total:
            continue
        colours = set(grp["NORMALIZED_COLOUR"]) | held.get((branch, family, fit), set())
        rows.append({"BRANCH_CODE": branch, "STYLE_FAMILY": family, "NORMALIZED_FIT": fit,
                     "COLOURS": len(colours), "CATALOGUE": total,
                     "COMPLETENESS": min(len(colours) / total, 1.0)})
    out = pd.DataFrame(rows)
    if not len(out) or not len(priority):
        return out
    rank = priority[["BRANCH_CODE", "TARGET_RANK"]].drop_duplicates("BRANCH_CODE")
    out = out.merge(rank, on="BRANCH_CODE", how="left")
    out["DECILE"] = pd.qcut(out["TARGET_RANK"].rank(method="first"), 10, labels=range(1, 11), duplicates="drop")
    return out


def main() -> int:
    print("=" * 78)
    print("S3.6 -- family_policy comparison on BWV2-TROUSERS-20260929-153318-20cd4890")
    print("=" * 78)

    head = {}
    for policy in POLICIES:
        metrics = load(policy, "metrics")
        if len(metrics):
            head[policy] = dict(zip(metrics.iloc[:, 0], metrics.iloc[:, 1]))
    keys = ["need_options", "allocated_options", "unfilled_options", "allocated_units",
            "family_rule_slots_decided", "family_intent_reserved",
            "family_intent_reserved_unfilled", "wms_blocked_units"]
    print("\n--- HEADLINE ---")
    print(f"{'metric':38s} " + "".join(f"{p.upper():>12s}" for p in POLICIES))
    for key in keys:
        cells = ""
        for policy in POLICIES:
            value = head.get(policy, {}).get(key, "")
            try:
                cells += f"{int(float(value)):>12,}"
            except (TypeError, ValueError):
                cells += f"{'-':>12s}"
        print(f"{key:38s} {cells}")

    print("\n--- ALLOCATED OPTIONS BY STATUS ---")
    for policy in POLICIES:
        alloc = load(policy, "allocation_options")
        if not len(alloc):
            continue
        counts = alloc["ALLOCATION_STATUS"].value_counts()
        print(f"  {policy.upper():7s} " + "  ".join(
            f"{name}={count:,} ({count / len(alloc):.1%})" for name, count in counts.items()))

    print("\n--- COLOUR GUARDRAIL: post-allocation store mix vs target ---")
    for policy in POLICIES:
        sc = load(policy, "colour_scorecard")
        if not len(sc) or "POST_ALLOCATION_PCT" not in sc.columns:
            continue
        denom = sc.groupby("BRANCH_CODE")["START_UNITS"].transform("sum").replace(0, pd.NA)
        before = (sc["START_UNITS"] / denom - sc["TARGET_PCT"]).abs()
        after = (sc["POST_ALLOCATION_PCT"] - sc["TARGET_PCT"]).abs()
        ok = before.notna()
        print(f"  {policy.upper():7s} mean |share-target| before {before[ok].mean() * 100:.2f}pt "
              f"-> after {after[ok].mean() * 100:.2f}pt   "
              f"closer: {int((after[ok] < before[ok]).sum()):,}/{int(ok.sum()):,}   "
              f"{dict(sc['STATUS'].value_counts())}")

    print("\n--- COLOUR COMPLETENESS OF STYLE-AT-STORE, BY STORE-RANK DECILE ---")
    print("    (allocated + held full-size colours) / catalogue colours; decile 1 = best-ranked")
    tables = {}
    for policy in POLICIES:
        comp = completeness(policy)
        if not len(comp):
            print(f"  {policy.upper():7s} (no rows)")
            continue
        tables[policy] = comp
        print(f"\n  {policy.upper()}  --  {len(comp):,} (store, style, fit) rows, "
              f"overall mean {comp['COMPLETENESS'].mean():.3f}, "
              f"fully complete {(comp['COMPLETENESS'] >= 0.999).mean():.1%}")
        if "DECILE" in comp:
            table = comp.groupby("DECILE", observed=True)["COMPLETENESS"].agg(
                rows="size", mean="mean",
                complete=lambda s: float((s >= 0.999).mean()),
                half_or_less=lambda s: float((s <= 0.5).mean()))
            print(table.to_string(float_format=lambda v: f"{v:.3f}"))

    if "off" in tables and "prefer" in tables:
        off, prefer = tables["off"], tables["prefer"]
        print("\n--- OFF vs PREFER, the headline claim ---")
        print(f"  mean completeness      {off['COMPLETENESS'].mean():.3f} -> {prefer['COMPLETENESS'].mean():.3f}")
        print(f"  fully complete stories {(off['COMPLETENESS'] >= 0.999).mean():.1%} -> {(prefer['COMPLETENESS'] >= 0.999).mean():.1%}")
        print(f"  (store,style,fit) cells touched  {len(off):,} -> {len(prefer):,}"
              "   <- fewer cells for the same options means less fragmentation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
