"""S4.1 residual -- do the WMS order's `Store Name` values resolve in Unicommerce?

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py verify_wms_store_names.py <snapshot-dir-name> [options]

      --order=<path>        the WMS order to check, when it is not under the default
                            outputs/trousers_legacy_<snapshot>/ (the production notebook
                            writes to BOTTOMWEAR_OUTPUT_DIR instead)
      --jeans-order=<path>  the comparison jeans order, to identify trousers-only stores

`reconcile_wms_stores.py` answers the opposite question -- which branches are ABSENT
from the order file. This answers the one S4.1 left open: of the stores that ARE in it,
does every emitted `Store Name` correspond to exactly one real Unicommerce store, and
is that still true for stores that only ever appear in a TROUSERS order?

Why the second half matters. `Store Name` is `uc_import.SHORT_NAME`, selected by
BRANCH_CODE. `map_wms_feasibility` already blocks a row whose SHORT_NAME is missing or
blank (`WMS_STORE_CODE_UNMAPPED`), so presence is covered by the existing gate. What is
NOT covered is ambiguity: two STORE_CODEs sharing one SHORT_NAME emit the same literal
into the order and Unicommerce cannot tell the two stores apart. That silently misroutes
stock rather than blocking it, so no gate would have caught it.

A "trousers-only" store is one receiving trousers that is absent from the comparison
jeans order. Its SHORT_NAME has never been exercised operationally, so it is exactly
where an ambiguous or stale short name would first surface. Pass --jeans-order to name
the comparison file; without it every store in the trousers order is treated as
unverified-by-jeans and the check still runs, it just cannot narrow the set.

Reads only; writes one CSV beside the order file.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bottomwear_v2_engine import normalize_branch
from bottomwear_v2_io import load_frozen_snapshot

HERE = Path(__file__).resolve().parent
pd.set_option("display.width", 250)
pd.set_option("display.max_colwidth", 46)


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
    jeans_arg = next((a.split("=", 1)[1] for a in argv[1:] if a.startswith("--jeans-order=")), "")
    order_arg = next((a.split("=", 1)[1] for a in argv[1:] if a.startswith("--order=")), "")

    snap_dir = HERE / "frozen_snapshots" / snapshot
    run = HERE / "outputs" / f"trousers_live_{snapshot}"
    if not snap_dir.is_dir():
        print(f"FAIL: no snapshot at {snap_dir}")
        return 1
    if order_arg:
        op = Path(order_arg)
        order_path = op if op.is_absolute() else HERE / op
        if not order_path.is_file():
            print(f"FAIL: no order file at {order_path}")
            return 1
        legacy = order_path.parent
        # The production notebook writes the run's datasets and its order into one
        # directory, so look for the wms_mapping beside the order before the live-run
        # layout, which keeps them apart.
        if not (run / "Trousers_wms_mapping.csv").is_file():
            run = legacy
    else:
        legacy = HERE / "outputs" / f"trousers_legacy_{snapshot}"
        if not legacy.is_dir():
            legacy = run / "legacy"
        order_files = sorted(legacy.glob("wms_format - *.csv"))
        if not order_files:
            print(f"FAIL: no 'wms_format - *.csv' under {legacy}")
            return 1
        order_path = order_files[-1]

    sources, manifest = load_frozen_snapshot(snap_dir)
    uc = sources["uc_import"].copy()
    uc["STORE_CODE"] = uc["STORE_CODE"].map(normalize_branch)
    for c in ("SHORT_NAME", "STORE_NAME"):
        uc[c] = uc[c].astype(str).str.strip()

    order = read(order_path)
    wmsmap = read(run / "Trousers_wms_mapping.csv", dtype={"BRANCH_CODE": str})

    print(f"Snapshot    : {snapshot}")
    print(f"Order file  : {order_path.name}  ({len(order):,} rows)")
    print(f"uc_import   : {len(uc):,} rows, {uc['STORE_CODE'].nunique():,} distinct STORE_CODE\n")

    order_names = sorted({str(v).strip() for v in order["Store Name"].dropna()})
    print(f"distinct Store Name in order : {len(order_names)}")

    # 1. Every emitted name exists in Unicommerce's own store master.
    known = set(uc.loc[uc["SHORT_NAME"].ne("") & uc["SHORT_NAME"].ne("nan"), "SHORT_NAME"])
    unresolved = [n for n in order_names if n not in known]

    # 2. No emitted name is shared by two STORE_CODEs. This is the failure the existing
    #    WMS gate cannot see: both rows map, both emit, Unicommerce cannot disambiguate.
    counts = (uc[uc["SHORT_NAME"].isin(order_names)]
              .drop_duplicates(["STORE_CODE", "SHORT_NAME"])
              .groupby("SHORT_NAME")["STORE_CODE"].agg(["nunique", lambda s: ",".join(sorted(s))]))
    counts.columns = ["STORE_CODES", "CODES"]
    ambiguous = counts[counts["STORE_CODES"] > 1]

    # 3. Which of those stores are trousers-only?
    jeans_names: set[str] = set()
    if jeans_arg:
        jp = Path(jeans_arg)
        jo = read(jp if jp.is_absolute() else HERE / jp)
        col = next((c for c in jo.columns if c.strip().lower() == "store name"), None)
        if col:
            jeans_names = {str(v).strip() for v in jo[col].dropna()}
            print(f"jeans order  : {jp.name}  ({len(jeans_names)} stores)")
        else:
            print(f"*** jeans order {jp.name} has no 'Store Name' column; ignoring.")
    else:
        print("jeans order  : not supplied -- every store counts as unverified-by-jeans")
    trousers_only = [n for n in order_names if n not in jeans_names]
    print(f"trousers-only (absent from the jeans order) : {len(trousers_only)}\n")

    # 4. Per-store rollup, so a failure names the store rather than a count.
    branch_by_name = (wmsmap.drop_duplicates(["STORE_SHORT_NAME", "BRANCH_CODE"])
                      .groupby("STORE_SHORT_NAME")["BRANCH_CODE"]
                      .agg(lambda s: ",".join(sorted(s))).to_dict()
                      if len(wmsmap) and "STORE_SHORT_NAME" in wmsmap else {})
    qty = order.groupby("Store Name")["Qty"].sum().to_dict() if len(order) else {}
    full = uc.drop_duplicates("SHORT_NAME").set_index("SHORT_NAME")["STORE_NAME"].to_dict()

    rows = []
    for name in order_names:
        if name not in known:
            status = "*** UNRESOLVED_IN_UNICOMMERCE ***"
        elif name in ambiguous.index:
            status = "*** AMBIGUOUS_SHORT_NAME ***"
        else:
            status = "OK"
        rows.append({"STORE_NAME_EMITTED": name, "BRANCH": branch_by_name.get(name, ""),
                     "UC_FULL_NAME": full.get(name, ""), "UNITS": int(qty.get(name, 0)),
                     "TROUSERS_ONLY": name in trousers_only, "STATUS": status})
    out = pd.DataFrame(rows).sort_values(["STATUS", "TROUSERS_ONLY", "STORE_NAME_EMITTED"],
                                         ascending=[True, False, True])

    bad = out[out["STATUS"].str.startswith("***")]
    print("=== TROUSERS-ONLY STORES ===")
    tro = out[out["TROUSERS_ONLY"]]
    print(tro.to_string(index=False) if len(tro) else "  none -- every store in the trousers order also appears in the jeans order")

    if len(bad):
        print(f"\n=== {len(bad)} PROBLEM STORE(S) ===")
        print(bad.to_string(index=False))

    print("\n=== SUMMARY ===")
    print(f"  resolved in Unicommerce      {len(order_names) - len(unresolved)} / {len(order_names)}")
    print(f"  ambiguous short names        {len(ambiguous)}")
    print(f"  trousers-only stores         {len(trousers_only)}")
    print(f"  trousers-only with a problem {int((tro['STATUS'] != 'OK').sum()) if len(tro) else 0}")

    path = legacy / "wms_store_name_resolution.csv"
    out.to_csv(path, index=False)
    print(f"\nwritten: {path}")

    if len(bad):
        print("\n*** Store names did not resolve cleanly. Do not dispatch until explained.")
        return 1
    print("\nEvery emitted Store Name resolves to exactly one Unicommerce store.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
