"""Account for every branch in the store universe that is absent from the WMS order file.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py reconcile_wms_stores.py <snapshot-dir-name> [--date=YYYY-MM-DD]

Reads outputs/trousers_live_<snapshot>/ and outputs/trousers_legacy_<snapshot>/; runs
nothing. A store can be absent for five materially different reasons and they are not
interchangeable: a hardcoded exclusion is correct, a zone gap is a data defect upstream
of the engine, and an unmapped WMS code would mean stock was allocated and then silently
dropped. The last of those is the one that must always come back empty.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
pd.set_option("display.width", 250)
pd.set_option("display.max_colwidth", 44)
ALLOCATABLE_ZONES = ("NORTH", "SOUTH")


def read(path: Path, **kw) -> pd.DataFrame:
    """An emitted dataset with no rows is written as an empty file with no header."""
    try:
        return pd.read_csv(path, **kw)
    except (pd.errors.EmptyDataError, FileNotFoundError):
        return pd.DataFrame()


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    snapshot = argv[0]
    run = HERE / "outputs" / f"trousers_live_{snapshot}"
    legacy = HERE / "outputs" / f"trousers_legacy_{snapshot}"
    if not run.is_dir() or not legacy.is_dir():
        print(f"FAIL: need both {run.name} and {legacy.name} under outputs/")
        return 1
    order_files = sorted(legacy.glob("wms_format - *.csv"))
    if not order_files:
        print(f"FAIL: no 'wms_format - *.csv' in {legacy.name}")
        return 1

    br = {"BRANCH_CODE": str}
    sd = read(run / "Trousers_store_dim.csv", dtype=br)
    alloc = read(run / "Trousers_allocation_options.csv", dtype=br)
    need = read(run / "Trousers_need_components.csv", dtype=br)
    unf = read(run / "Trousers_unfulfilled_need.csv", dtype=br)
    wmsmap = read(run / "Trousers_wms_mapping.csv", dtype=br)
    blocked = read(run / "Trousers_wms_blocked.csv", dtype=br)
    order = read(order_files[-1])

    wms_stores = set(order["Store Name"].dropna().astype(str)) if len(order) else set()
    print(f"store universe (store_dim)      {len(sd):,}")
    print(f"allocated to                    {alloc['BRANCH_CODE'].nunique():,}")
    print(f"present in WMS order file       {len(wms_stores):,}   ({order_files[-1].name})")
    print(f"wms_blocked rows                {len(blocked):,}")

    short = {}
    if len(wmsmap):
        col = next((c for c in wmsmap.columns if "SHORT" in c.upper()), None)
        if col:
            short = wmsmap.dropna(subset=[col]).groupby("BRANCH_CODE")[col].first().to_dict()

    alloc_branches = set(alloc["BRANCH_CODE"]) if len(alloc) else set()
    need_by_branch = need.groupby("BRANCH_CODE")["NEED"].sum() if len(need) else pd.Series(dtype=int)
    unf_reason = (unf.groupby("BRANCH_CODE")["PRIMARY_REASON"]
                  .agg(lambda s: "|".join(sorted(set(s)))) if len(unf) else pd.Series(dtype=str))

    rows = []
    for r in sd.itertuples(index=False):
        branch = r.BRANCH_CODE
        if short.get(branch, "") in wms_stores:
            continue
        total_need = int(need_by_branch.get(branch, 0))
        zone = str(getattr(r, "ZONE", "") or "").strip()
        if bool(getattr(r, "HARDCODED_EXCLUDED", False)):
            why = "EXCLUDED_BY_RULE"
        elif zone not in ALLOCATABLE_ZONES:
            why = f"ZONE_NOT_ALLOCATABLE ({zone or 'blank'})"
        elif not bool(getattr(r, "HAS_IDEAL", True)):
            why = "NO_IDEAL_ROW -> no need"
        elif not bool(getattr(r, "HAS_UC_MAPPING", True)):
            why = "WMS_STORE_CODE_UNMAPPED"
        elif total_need == 0:
            why = "NO_NEED"
        elif branch in alloc_branches:
            why = "*** ALLOCATED BUT ABSENT FROM WMS ***"
        else:
            why = f"NEED_UNFILLED ({unf_reason.get(branch, 'n/a')})"
        rows.append({"BRANCH": branch, "STORE_NAME": getattr(r, "STORE_NAME", ""), "ZONE": zone,
                     "CLUSTER": getattr(r, "CLUSTER", ""), "NEED": total_need,
                     "ALLOCATED": int((alloc["BRANCH_CODE"] == branch).sum()) if len(alloc) else 0,
                     "HAS_IDEAL": bool(getattr(r, "HAS_IDEAL", True)),
                     "HAS_UC_MAP": bool(getattr(r, "HAS_UC_MAPPING", True)),
                     "EXCLUDED": bool(getattr(r, "HARDCODED_EXCLUDED", False)),
                     "WHY_ABSENT": why})

    out = pd.DataFrame(rows).sort_values(["WHY_ABSENT", "BRANCH"])
    print(f"\n=== {len(out)} BRANCHES ABSENT FROM THE WMS ORDER FILE ===")
    print(out.to_string(index=False) if len(out) else "  none")
    print("\n=== SUMMARY BY REASON ===")
    print(out["WHY_ABSENT"].value_counts().to_string() if len(out) else "  n/a")

    bad = out[out["WHY_ABSENT"].str.startswith("***")] if len(out) else out
    unmapped = out[out["WHY_ABSENT"].eq("WMS_STORE_CODE_UNMAPPED")] if len(out) else out
    print()
    if len(bad):
        print(f"*** {len(bad)} store(s) were allocated stock that never reached the WMS file. "
              f"Do not dispatch until explained.")
    else:
        print("No store was allocated stock that failed to reach the WMS file.")
    if len(unmapped):
        print(f"*** {len(unmapped)} store(s) absent because their Unicommerce code is unmapped.")

    path = legacy / "wms_absent_store_reconciliation.csv"
    out.to_csv(path, index=False)
    print(f"\nwritten: {path}")
    return 1 if len(bad) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
