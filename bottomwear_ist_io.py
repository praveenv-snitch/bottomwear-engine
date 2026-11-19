"""Extraction and workbook authoring for the IST engine."""
from __future__ import annotations

import json
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

import pandas as pd

from bottomwear_ist_engine import ISTResult
from bottomwear_v2_io import create_snowflake_connection_from_env  # noqa: F401  (re-exported for callers)

IST_SOURCE_QUERY = """
SELECT BRANCH_CODE, SKU_GROUP, NEW_CATEGORY, FIT, CITY, STATE, MARKETPLACE_MAPPED,
       INVENTORY, JIT_QTY, TOTAL_SALES, SALES_LAST_30_DAYS,
       XS_UNITS, S_UNITS, M_UNITS, L_UNITS, XL_UNITS, XXL_UNITS,
       JIT_XS_UNITS, JIT_S_UNITS, JIT_M_UNITS, JIT_L_UNITS, JIT_XL_UNITS, JIT_2XL_UNITS
FROM SNITCH_DB.MAPLEMONK.OFFLINE_MASTER
WHERE UPPER(TRIM(NEW_CATEGORY)) = 'JEANS'
"""

SHEET_NAMES = {
    "ist_lines": "ist output",
    "eligible": "ist health",
    "near": "ist near possible",
    "not_possible": "ist not possible",
    "coverage": "coverage",
    "filter_audit": "filter audit",
    "city_override_audit": "city overrides",
    "gates": "gates",
}


def extract_master(conn) -> pd.DataFrame:
    """One read-only query. The caller owns the single connection attempt."""
    return pd.read_sql(IST_SOURCE_QUERY, conn)


def save_snapshot(master: pd.DataFrame, directory: str | Path) -> Path:
    """Development aid only — production runs query live."""
    path = Path(directory)
    path.mkdir(parents=True, exist_ok=True)
    master.to_pickle(path / "offline_master.pkl")
    digest = sha256(master.to_json(orient="split", date_format="iso", default_handler=str).encode()).hexdigest()
    (path / "manifest.json").write_text(json.dumps({
        "snapshot_hash": digest, "rows": int(len(master)),
        "columns": list(master.columns), "frozen_at": datetime.now().isoformat(timespec="seconds"),
    }, indent=2), encoding="utf-8")
    return path


def load_snapshot(directory: str | Path) -> pd.DataFrame:
    path = Path(directory)
    manifest_path = path / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"No frozen snapshot at {path}. A snapshot is created by a live run: "
            f"rerun with --freeze-snapshot \"{path}\" (this needs Snowflake and a Duo approval), "
            "then --snapshot will replay it offline."
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    master = pd.read_pickle(path / "offline_master.pkl")
    digest = sha256(master.to_json(orient="split", date_format="iso", default_handler=str).encode()).hexdigest()
    if digest != manifest["snapshot_hash"]:
        raise RuntimeError(f"Snapshot hash mismatch: expected {manifest['snapshot_hash']}, got {digest}")
    return master


def write_workbook(result: ISTResult, output_directory: str | Path, run_date: str | None = None) -> Path:
    """Write the IST workbook. Refuses to write when any hard gate fails."""
    if result.blocked:
        failed = result.gates.loc[result.gates["STATUS"] == "FAIL", "CHECK"].tolist()
        raise RuntimeError(f"IST output blocked by failed gates: {failed}")

    run_date = run_date or datetime.now().strftime("%Y-%m-%d")
    out_dir = Path(output_directory)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"IST_JEANS_{run_date}.xlsx"

    frames: dict[str, pd.DataFrame] = {
        "ist_lines": result.ist_lines,
        "eligible": result.eligible,
        "near": result.near,
        "not_possible": result.not_possible,
        "coverage": result.coverage,
        "filter_audit": result.filter_audit,
        "city_override_audit": result.city_override_audit,
        "gates": result.gates,
    }
    with pd.ExcelWriter(target, engine="openpyxl") as writer:
        for key, frame in frames.items():
            frame.to_excel(writer, sheet_name=SHEET_NAMES[key], index=False)
    return target


def summarise(result: ISTResult) -> dict[str, Any]:
    return {
        "ist_lines": int(len(result.ist_lines)),
        "units_moved": int(result.ist_lines["Quantity"].sum()) if len(result.ist_lines) else 0,
        "eligible_pools": int(result.eligible.groupby(["CITY", "SKU_GROUP"]).ngroups) if len(result.eligible) else 0,
        "near_pools": int(result.near.groupby(["CITY", "SKU_GROUP"]).ngroups) if len(result.near) else 0,
        "not_possible_pools": int(result.not_possible.groupby(["CITY", "SKU_GROUP"]).ngroups) if len(result.not_possible) else 0,
        "gates_failed": int((result.gates["STATUS"] == "FAIL").sum()) if len(result.gates) else 0,
    }
