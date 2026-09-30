"""Family-rule benefit breakdown, read from written run outputs. Runs nothing.

    & $py analyse_family_benefit.py [off|audit|prefer ...]

Answers, per policy:
  - of the allocated options, how many families received 1 / 2 / 3 ... colours
  - fit and size breakdown of what shipped
  - how many families the store held INCOMPLETE full-size, and how many got completed

"Incomplete full-size family" means: at this (store, fit) the store holds at least one
full-size colour of the family and fewer than the family's whole catalogue of colours.
That is the population the completion bonus exists to act on, so it is the denominator
every benefit figure below is measured against.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import SIZE_ORDER, derive_style_family

HERE = Path(__file__).resolve().parent
pd.set_option("display.width", 220)


def run_dir(policy: str) -> Path:
    """Accept an S3.6 policy name, a live-run snapshot id, or a full directory name."""
    for candidate in (f"trousers_s36_{policy}", f"trousers_live_{policy}", policy):
        path = HERE / "outputs" / candidate
        if path.is_dir():
            return path
    return HERE / "outputs" / f"trousers_s36_{policy}"


def load(policy: str, name: str) -> pd.DataFrame:
    path = run_dir(policy) / f"Trousers_{name}.csv"
    return pd.read_csv(path, dtype={"BRANCH_CODE": str}) if path.exists() else pd.DataFrame()


def report(policy: str) -> None:
    alloc, units = load(policy, "allocation_options"), load(policy, "allocation_units")
    sku_dim, inv = load(policy, "sku_dim"), load(policy, "store_sku_inventory")
    if not len(alloc):
        print(f"\n{policy.upper()}: no allocation_options written")
        return

    sku_dim = sku_dim.copy()
    sku_dim["STYLE_FAMILY"] = sku_dim["SKU_GROUP"].map(lambda s: derive_style_family(s)[0])
    fam = dict(zip(sku_dim["SKU_GROUP"], sku_dim["STYLE_FAMILY"]))
    in_scope = sku_dim[sku_dim["IN_SCOPE"].astype(bool)]
    catalogue = in_scope.groupby(["STYLE_FAMILY", "NORMALIZED_FIT"])["NORMALIZED_COLOUR"].nunique()

    print("\n" + "=" * 78)
    print(f"  {policy.upper()}   {len(alloc):,} options   "
          f"{int(units['ALLOCATED_QTY'].sum()) if len(units) else 0:,} units")
    print("=" * 78)

    a = alloc.copy()
    a["STYLE_FAMILY"] = a["SKU_GROUP"].map(fam)

    # ---- 1. colours per family, per store
    print("\n--- COLOURS ALLOCATED PER (STORE, FAMILY, FIT) ---")
    per = a.groupby(["BRANCH_CODE", "STYLE_FAMILY", "FIT"])["NORMALIZED_COLOUR"].nunique()
    dist = per.value_counts().sort_index()
    total_groups, total_options = len(per), int(per.sum())
    print(f"{'colours':>8}{'groups':>9}{'% groups':>10}{'options':>9}{'% options':>11}")
    for colours, groups in dist.items():
        opts = colours * groups
        print(f"{colours:>8}{groups:>9,}{groups / total_groups:>10.1%}{opts:>9,}{opts / total_options:>11.1%}")
    print(f"{'TOTAL':>8}{total_groups:>9,}{1.0:>10.1%}{total_options:>9,}{1.0:>11.1%}")
    multi = int((per >= 2).sum())
    print(f"\n  groups receiving 2+ colours: {multi:,} of {total_groups:,} ({multi / total_groups:.1%})")
    print(f"  options landing in a 2+ colour group: {int(per[per >= 2].sum()):,} "
          f"({int(per[per >= 2].sum()) / total_options:.1%})")
    print(f"  mean colours per group: {per.mean():.2f}")

    # ---- 2. fit
    print("\n--- BY FIT ---")
    fit_tbl = pd.DataFrame({
        "options": a.groupby("FIT").size(),
        "units": units.groupby("FIT")["ALLOCATED_QTY"].sum() if len(units) else 0,
        "stores": a.groupby("FIT")["BRANCH_CODE"].nunique(),
        "families": a.groupby("FIT")["STYLE_FAMILY"].nunique(),
    }).fillna(0).astype(int)
    fit_tbl["mean_colours_per_group"] = (
        a.groupby(["FIT", "BRANCH_CODE", "STYLE_FAMILY"])["NORMALIZED_COLOUR"].nunique()
        .groupby("FIT").mean().round(2))
    print(fit_tbl.sort_values("options", ascending=False).to_string())

    # ---- 3. size
    print("\n--- BY SIZE ---")
    if len(units) and "SIZE" in units.columns:
        by_size = units.groupby("SIZE")["ALLOCATED_QTY"].sum().reindex(SIZE_ORDER).fillna(0).astype(int)
    else:
        by_size = pd.Series({s: int(alloc.get(f"UNITS_{s}", pd.Series(dtype=int)).sum()) for s in SIZE_ORDER})
    total_units = int(by_size.sum())
    for size in SIZE_ORDER:
        qty = int(by_size.get(size, 0))
        bar = "#" * int(round(qty / max(total_units, 1) * 50))
        print(f"  {size:<4}{qty:>8,}{qty / max(total_units, 1):>8.1%}  {bar}")
    print(f"  {'ALL':<4}{total_units:>8,}")
    print("\n  window used:")
    print("   " + alloc["WINDOW"].value_counts().to_string().replace("\n", "\n   "))

    # ---- 4. the benefit: incomplete full-size families, and what happened to them
    print("\n--- INCOMPLETE FULL-SIZE FAMILIES IN STORE, AND WHAT HAPPENED ---")
    if not len(inv) or "FULL_OPTION_INCLUDED_UNITS" not in inv.columns:
        print("  store_sku_inventory not available; skipped")
        return
    live = inv[pd.to_numeric(inv["FULL_OPTION_INCLUDED_UNITS"], errors="coerce").fillna(0) > 0].copy()
    live["STYLE_FAMILY"] = live["SKU_GROUP"].map(fam)
    live = live[live["STYLE_FAMILY"].notna()]
    held = live.groupby(["BRANCH_CODE", "STYLE_FAMILY", "NORMALIZED_FIT"])["NORMALIZED_COLOUR"].apply(set)

    allocated = a.groupby(["BRANCH_CODE", "STYLE_FAMILY", "FIT"])["NORMALIZED_COLOUR"].apply(set)
    rows = []
    for (branch, family, fit), held_colours in held.items():
        total = int(catalogue.get((family, fit), 0))
        if not total or len(held_colours) >= total:
            continue                      # not incomplete: nothing to complete
        got = allocated.get((branch, family, fit), set()) - held_colours
        rows.append({"BRANCH_CODE": branch, "STYLE_FAMILY": family, "NORMALIZED_FIT": fit,
                     "CATALOGUE": total, "HELD": len(held_colours), "GAP": total - len(held_colours),
                     "ADDED": len(got), "AFTER": min(len(held_colours) + len(got), total)})
    if not rows:
        print("  none found")
        return
    inc = pd.DataFrame(rows)
    inc["COMPLETED"] = inc["AFTER"] >= inc["CATALOGUE"]
    inc["TOUCHED"] = inc["ADDED"] > 0
    inc.to_csv(run_dir(policy) / "Trousers_incomplete_family_benefit.csv", index=False)

    n = len(inc)
    print(f"  incomplete full-size families at a store-fit   {n:,}")
    print(f"  of those, received at least one colour         {int(inc['TOUCHED'].sum()):,}  ({inc['TOUCHED'].mean():.1%})")
    print(f"  of those, FULLY COMPLETED                      {int(inc['COMPLETED'].sum()):,}  ({inc['COMPLETED'].mean():.1%})")
    print(f"  colour gaps before                             {int(inc['GAP'].sum()):,}")
    print(f"  colour gaps closed                             {int(inc['ADDED'].sum()):,}  "
          f"({inc['ADDED'].sum() / max(inc['GAP'].sum(), 1):.1%})")
    print(f"  mean coverage before -> after                  "
          f"{(inc['HELD'] / inc['CATALOGUE']).mean():.3f} -> {(inc['AFTER'] / inc['CATALOGUE']).mean():.3f}")

    print("\n  by size of the gap:")
    by_gap = inc.groupby("GAP").agg(families=("GAP", "size"), completed=("COMPLETED", "sum"),
                                    colours_added=("ADDED", "sum"))
    by_gap["completed_%"] = (by_gap["completed"] / by_gap["families"]).map(lambda v: f"{v:.1%}")
    print(by_gap.to_string())

    print("\n  by fit:")
    by_fit = inc.groupby("NORMALIZED_FIT").agg(families=("GAP", "size"), completed=("COMPLETED", "sum"),
                                               gaps=("GAP", "sum"), closed=("ADDED", "sum"))
    by_fit["completed_%"] = (by_fit["completed"] / by_fit["families"]).map(lambda v: f"{v:.1%}")
    print(by_fit.sort_values("families", ascending=False).to_string())


def main(argv: list[str]) -> int:
    for policy in ([a.lower() for a in argv] or ["off", "prefer"]):
        report(policy)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
