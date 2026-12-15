"""IST (inter-store transfer) engine: merge cut-size fragments within a city into a full-size option.

Governed rules live here. Extraction and workbook authoring live in bottomwear_ist_io.py.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from bottomwear_v2_engine import (
    ACTIVE_FIT_VALUES,
    CORE_SIZES,
    SIZE_CODE,
    SIZE_ORDER,
    is_plus_size_sku,
    normalize_branch,
    normalize_fit,
    normalize_sku,
    normalize_token,
)

RULE_VERSION = "BOTTOMWEAR_IST_2026-09-16"

# Only these four are excluded — deliberately NOT the allocation engine's 12-code list.
# 76/94 are warehouses, 98/133 are closed or non-Snitch stores.
IST_STORE_EXCLUSIONS = ("98", "76", "94", "133")

# Branches whose OFFLINE_MASTER city is wrong, confirmed against GS__SO_IMPORT_MASTER
# and (for 85) the trousers WMS output, which ships it as NOIDASECTORFIFTY.
IST_CITY_OVERRIDES: dict[str, tuple[str, str]] = {
    "85": ("NOIDA", "UTTAR PRADESH"),
    "126": ("GHAZIABAD", "UTTAR PRADESH"),
    "127": ("HYDERABAD", "TELANGANA"),
}

# Same place, two spellings. Without this a city splits into two pools that never merge.
CITY_ALIASES = {
    "BENGALURU": "BANGALORE",
    "HUBBALLI": "HUBLI",
    "MYSURU": "MYSORE",
    "MANGALURU": "MANGALORE",
    "BELAGAVI": "BELGAUM",
    "KOZHIKODE": "CALICUT",
    "THIRUVANANTHAPURAM": "TRIVANDRUM",
    "VADODARA": "BARODA",
    "VISAKHAPATNAM": "VIZAG",
    "VIJAYAWADA": "VIJAYWADA",
    "CHHATRAPATI SAMBHAJINAGAR": "AURANGABAD",
    "PRAYAGRAJ": "ALLAHABAD",
    "NEW DELHI": "DELHI",
    "GURUGRAM": "GURGAON",
    "PIMPRI CHINCHWAD": "PIMPRI",
}

LIFETIME_MIX_WEIGHT = 0.60
RECENT_MIX_WEIGHT = 0.40
LOW_CONFIDENCE_FIT_SALES = 20

SHEET_ELIGIBLE = "ELIGIBLE"
SHEET_NEAR = "NEAR"
SHEET_NOT_POSSIBLE = "NOT_POSSIBLE"


def physical_col(size: str) -> str:
    return f"{size}_UNITS"


def jit_col(size: str) -> str:
    """JIT columns spell XXL as 2XL; physical columns do not."""
    return f"JIT_{'2XL' if size == 'XXL' else size}_UNITS"


def canonical_city(value: Any) -> str:
    token = normalize_token(value)
    return CITY_ALIASES.get(token, token)


def is_physically_full_size(units_by_size: Mapping[str, float]) -> bool:
    """>=3 of S/M/L/XL and >=4 of XS-XXL, on physical units only."""
    core = sum(1 for s in CORE_SIZES if units_by_size.get(s, 0) > 0)
    total = sum(1 for s in SIZE_ORDER if units_by_size.get(s, 0) > 0)
    return core >= 3 and total >= 4


def sizes_short_of_full(units_by_size: Mapping[str, float]) -> int:
    """Minimum count of additional distinct sizes needed to satisfy the full-size rule."""
    core = sum(1 for s in CORE_SIZES if units_by_size.get(s, 0) > 0)
    total = sum(1 for s in SIZE_ORDER if units_by_size.get(s, 0) > 0)
    core_short = max(0, 3 - core)
    total_short = max(0, 4 - (total + core_short))
    return core_short + total_short


def size_label(units_by_size: Mapping[str, float]) -> str:
    return ", ".join(s for s in SIZE_ORDER if units_by_size.get(s, 0) > 0)


@dataclass
class ISTResult:
    ist_lines: pd.DataFrame
    eligible: pd.DataFrame
    near: pd.DataFrame
    not_possible: pd.DataFrame
    coverage: pd.DataFrame
    filter_audit: pd.DataFrame
    city_override_audit: pd.DataFrame
    gates: pd.DataFrame
    run_id: str = ""
    datasets: dict[str, pd.DataFrame] = field(default_factory=dict)

    @property
    def blocked(self) -> bool:
        return bool(len(self.gates)) and bool((self.gates["STATUS"] == "FAIL").any())


def resolve_geography(master: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Attach canonical CITY/STATE, applying the audited override map."""
    out = master.copy()
    out["BRANCH_CODE"] = out["BRANCH_CODE"].map(normalize_branch)
    out["RAW_CITY"] = out["CITY"].map(canonical_city)
    out["RAW_STATE"] = out["STATE"].map(normalize_token)
    out["CITY"] = out["RAW_CITY"]
    out["STATE"] = out["RAW_STATE"]

    audit_rows = []
    for branch, (city, state) in IST_CITY_OVERRIDES.items():
        mask = out["BRANCH_CODE"].eq(branch)
        before = out.loc[mask, "RAW_CITY"].unique().tolist()
        before_state = out.loc[mask, "RAW_STATE"].unique().tolist()
        out.loc[mask, "CITY"] = canonical_city(city)
        out.loc[mask, "STATE"] = normalize_token(state)
        audit_rows.append({
            "BRANCH_CODE": branch,
            "CITY_BEFORE": "|".join(sorted(before)),
            "STATE_BEFORE": "|".join(sorted(before_state)),
            "CITY_AFTER": canonical_city(city),
            "STATE_AFTER": normalize_token(state),
            "AFFECTED_ROW_COUNT": int(mask.sum()),
            "OUTCOME": "AUTHORIZED_CITY_OVERRIDE_APPLIED",
        })
    return out, pd.DataFrame(audit_rows)


def build_universe(master: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Filter to the IST-eligible store x SKU universe. Returns (universe, filter_audit, override_audit)."""
    om, override_audit = resolve_geography(master)
    om["SKU_GROUP"] = om["SKU_GROUP"].map(normalize_sku)
    om["NORMALIZED_FIT"] = om["FIT"].map(normalize_fit)
    om["STORE_NAME"] = om.get("MARKETPLACE_MAPPED", "").astype(str).str.strip()

    for size in SIZE_ORDER:
        for col in (physical_col(size), jit_col(size)):
            if col not in om:
                om[col] = 0
            om[col] = pd.to_numeric(om[col], errors="coerce").fillna(0).clip(lower=0)
    for col in ("INVENTORY", "JIT_QTY", "TOTAL_SALES", "SALES_LAST_30_DAYS"):
        if col not in om:
            om[col] = 0
        om[col] = pd.to_numeric(om[col], errors="coerce").fillna(0)

    audit = []

    def drop(mask: pd.Series, reason: str) -> None:
        nonlocal om
        n = int(mask.sum())
        audit.append({"FILTER_REASON": reason, "ROWS_DROPPED": n,
                      "BRANCHES_AFFECTED": int(om.loc[mask, "BRANCH_CODE"].nunique())})
        om = om.loc[~mask].copy()

    drop(om["NEW_CATEGORY"].map(normalize_token).ne("JEANS"), "NOT_JEANS")
    drop(om["BRANCH_CODE"].eq(""), "BLANK_BRANCH_CODE_DROPPED")
    drop(om["BRANCH_CODE"].isin(IST_STORE_EXCLUSIONS), "STORE_EXCLUDED")
    drop(om["SKU_GROUP"].map(is_plus_size_sku), "SKU_PLUS_SIZE_EXCLUDED")
    # MP and FK groups are never allocated (2026-12-15); see ALWAYS_EXCLUDED_SKU_PREFIXES.
    drop(om["SKU_GROUP"].astype(str).str.strip().str.upper().str.startswith(("MP", "FK")), "SKU_MP_PREFIX_EXCLUDED")
    drop(~om["NORMALIZED_FIT"].isin(ACTIVE_FIT_VALUES), "FIT_INACTIVE_OR_UNMAPPED")
    drop(om["CITY"].eq(""), "BLANK_CITY")

    audit.append({"FILTER_REASON": "IN_SCOPE", "ROWS_DROPPED": 0,
                  "BRANCHES_AFFECTED": int(om["BRANCH_CODE"].nunique())})
    return om.reset_index(drop=True), pd.DataFrame(audit), override_audit


def _blend(lifetime: pd.Series, recent: pd.Series) -> pd.Series:
    return lifetime * LIFETIME_MIX_WEIGHT + recent * RECENT_MIX_WEIGHT


def attach_sales_metrics(universe: pd.DataFrame) -> pd.DataFrame:
    """Attach the ranking metrics plus the reported-only fit sales mix.

    CITY_SHARE (primary rank) — this store's sales of the SKU over all city sales of
    that SKU. Answers "where does this SKU sell best", which is the placement question,
    and is unaffected by how many options the store carries.

    FIT_STRENGTH_INDEX (tiebreak) — the fit's share of the store's sales divided by the
    fit's share of the city's sales. Above 1.0 means the fit over-indexes here.

    SALES_MIX (reported only) — the original SKU-over-fit definition. Retained for
    comparison; it is NOT used for ranking because it rises as a store's assortment
    narrows, so a store carrying one option in a fit scores 100% on it automatically.
    """
    out = universe.copy()
    both = ["TOTAL_SALES", "SALES_LAST_30_DAYS"]

    fit_store = out.groupby(["BRANCH_CODE", "NORMALIZED_FIT"])[both].transform("sum")
    city_sku = out.groupby(["CITY", "SKU_GROUP"])[both].transform("sum")
    store_total = out.groupby("BRANCH_CODE")[both].transform("sum")
    city_fit = out.groupby(["CITY", "NORMALIZED_FIT"])[both].transform("sum")
    city_total = out.groupby("CITY")[both].transform("sum")

    def share(num: pd.DataFrame, den: pd.DataFrame) -> pd.Series:
        lifetime = np.where(den["TOTAL_SALES"] > 0, num["TOTAL_SALES"] / den["TOTAL_SALES"], 0.0)
        recent = np.where(den["SALES_LAST_30_DAYS"] > 0,
                          num["SALES_LAST_30_DAYS"] / den["SALES_LAST_30_DAYS"], 0.0)
        return _blend(pd.Series(lifetime, index=num.index), pd.Series(recent, index=num.index))

    sku_sales = out[both]
    out["CITY_SHARE"] = share(sku_sales, city_sku)
    out["SALES_MIX"] = share(sku_sales, fit_store)

    store_fit_share = share(fit_store, store_total)
    city_fit_share = share(city_fit, city_total)
    out["FIT_STRENGTH_INDEX"] = np.where(city_fit_share > 0, store_fit_share / city_fit_share, 0.0)

    out["FIT_TOTAL_SALES"] = fit_store["TOTAL_SALES"]
    out["LOW_CONFIDENCE_MIX"] = fit_store["TOTAL_SALES"] < LOW_CONFIDENCE_FIT_SALES
    return out


def mark_donors(universe: pd.DataFrame) -> pd.DataFrame:
    """A row donates when it holds physical stock, carries no JIT, and is not already full size."""
    out = universe.copy()
    units = {s: out[physical_col(s)] for s in SIZE_ORDER}
    core_present = sum((units[s] > 0).astype(int) for s in CORE_SIZES)
    total_present = sum((units[s] > 0).astype(int) for s in SIZE_ORDER)
    out["PHYSICAL_UNITS_TOTAL"] = sum(units[s] for s in SIZE_ORDER)
    out["IS_PHYSICALLY_FULL_SIZE"] = (core_present >= 3) & (total_present >= 4)
    out["IS_DONOR"] = (
        out["INVENTORY"].gt(0)
        & out["JIT_QTY"].eq(0)
        & out["PHYSICAL_UNITS_TOTAL"].gt(0)
        & ~out["IS_PHYSICALLY_FULL_SIZE"]
    )
    return out


def _units_map(row: Mapping[str, Any]) -> dict[str, float]:
    return {s: float(row.get(physical_col(s), 0) or 0) for s in SIZE_ORDER}


def run_ist(master: pd.DataFrame, run_id: str = "") -> ISTResult:
    universe, filter_audit, override_audit = build_universe(master)
    universe = mark_donors(attach_sales_metrics(universe))

    ist_lines: list[dict[str, Any]] = []
    health: list[dict[str, Any]] = []

    donors_all = universe[universe["IS_DONOR"]]
    for (city, sku), donors in donors_all.groupby(["CITY", "SKU_GROUP"], sort=True):
        city_stores = universe[universe["CITY"].eq(city)]
        # Candidates are every store in the city, not only the ones holding the SKU.
        candidates = (city_stores[city_stores["SKU_GROUP"].eq(sku)]
                      if city_stores["SKU_GROUP"].eq(sku).any() else city_stores)
        candidates = candidates.drop_duplicates(subset=["BRANCH_CODE"])

        pool = {s: float(donors[physical_col(s)].sum()) for s in SIZE_ORDER}
        pool_total = sum(pool.values())

        # Rank: where the SKU sells best in the city, then where the fit over-indexes,
        # then who already holds most of the pool, then branch code for determinism.
        ranked = candidates.assign(
            _POOL_HELD=candidates["BRANCH_CODE"].map(
                donors.groupby("BRANCH_CODE")["PHYSICAL_UNITS_TOTAL"].sum()).fillna(0),
            _BRANCH_SORT=pd.to_numeric(candidates["BRANCH_CODE"], errors="coerce").fillna(10**9),
        ).sort_values(["CITY_SHARE", "FIT_STRENGTH_INDEX", "_POOL_HELD", "_BRANCH_SORT"],
                      ascending=[False, False, False, True])
        target = ranked.iloc[0]
        target_branch = target["BRANCH_CODE"]

        target_row = universe[universe["BRANCH_CODE"].eq(target_branch) & universe["SKU_GROUP"].eq(sku)]
        target_own = _units_map(target_row.iloc[0]) if len(target_row) else {s: 0.0 for s in SIZE_ORDER}

        shipping = donors[donors["BRANCH_CODE"].ne(target_branch)]
        shipped = {s: float(shipping[physical_col(s)].sum()) for s in SIZE_ORDER}
        final = {s: target_own[s] + shipped[s] for s in SIZE_ORDER}

        is_full = is_physically_full_size(final)
        short = sizes_short_of_full(final)
        has_movement = sum(shipped.values()) > 0

        if is_full and has_movement:
            bucket, reason = SHEET_ELIGIBLE, "FULL_SIZE_ACHIEVED"
        elif not has_movement:
            bucket = SHEET_NOT_POSSIBLE
            reason = "SINGLE_STORE_NO_MERGE" if donors["BRANCH_CODE"].nunique() <= 1 else "NO_TRANSFER_REQUIRED"
        elif short <= 2:
            bucket, reason = SHEET_NEAR, f"SHORT_BY_{short}_SIZE"
        else:
            bucket, reason = SHEET_NOT_POSSIBLE, "SIZE_GAP_UNRECOVERABLE"

        if bucket == SHEET_ELIGIBLE:
            for _, row in shipping.iterrows():
                for size in SIZE_ORDER:
                    qty = int(row[physical_col(size)])
                    if qty > 0:
                        ist_lines.append({
                            "SKU": f"{sku}-{SIZE_CODE[size]}",
                            "Quantity": qty,
                            "Branch Code From": row["BRANCH_CODE"],
                            "Branch Code To": target_branch,
                            "Movement Type": "TRANSFER",
                            "is_quick_com": "false",
                        })

        participants = pd.concat([donors, target_row]).drop_duplicates(subset=["BRANCH_CODE"])
        for _, row in participants.iterrows():
            store_units = _units_map(row)
            health.append({
                "BUCKET": bucket,
                "SKU_GROUP": sku,
                "CITY": city,
                "STATE": row["STATE"],
                "FIT": row["NORMALIZED_FIT"],
                "STORES_WITH_SKU": int(donors["BRANCH_CODE"].nunique()),
                "POOL_TOTAL_QTY": int(pool_total),
                "BRANCH_CODE": row["BRANCH_CODE"],
                "STORE_NAME": row["STORE_NAME"],
                "STORE_QTY": int(sum(store_units.values())),
                "STORE_CITY_SHARE_RANKING": round(float(row["CITY_SHARE"]), 6),
                "STORE_FIT_STRENGTH_INDEX": round(float(row["FIT_STRENGTH_INDEX"]), 4),
                "STORE_SALES_MIX_REPORTED_ONLY": round(float(row["SALES_MIX"]), 6),
                "LOW_CONFIDENCE_MIX": bool(row["LOW_CONFIDENCE_MIX"]),
                "STORE_SIZE_COUNT": int(sum(1 for s in SIZE_ORDER if store_units[s] > 0)),
                "STORE_SIZES": size_label(store_units),
                "IS_TARGET": row["BRANCH_CODE"] == target_branch,
                "TARGET_WAS_ALREADY_FULL_SIZE": bool(is_physically_full_size(target_own)),
                "TARGET_BRANCH_CODE": target_branch,
                "TARGET_STORE_NAME": target["STORE_NAME"],
                "TARGET_CITY_SHARE": round(float(target["CITY_SHARE"]), 6),
                "TARGET_FIT_STRENGTH_INDEX": round(float(target["FIT_STRENGTH_INDEX"]), 4),
                "TARGET_SALES_MIX_REPORTED_ONLY": round(float(target["SALES_MIX"]), 6),
                "TARGET_FINAL_QTY": int(sum(final.values())),
                "TARGET_FINAL_SIZE_COUNT": int(sum(1 for s in SIZE_ORDER if final[s] > 0)),
                "TARGET_FINAL_SIZES": size_label(final),
                "SIZES_SHORT": int(short),
                "OUTCOME_REASON": reason,
            })

    health_df = pd.DataFrame(health, columns=HEALTH_COLUMNS)
    lines_df = pd.DataFrame(ist_lines, columns=IST_LINE_COLUMNS)

    result = ISTResult(
        ist_lines=lines_df,
        eligible=health_df[health_df["BUCKET"].eq(SHEET_ELIGIBLE)].drop(columns=["BUCKET"]).reset_index(drop=True),
        near=health_df[health_df["BUCKET"].eq(SHEET_NEAR)].drop(columns=["BUCKET"]).reset_index(drop=True),
        not_possible=health_df[health_df["BUCKET"].eq(SHEET_NOT_POSSIBLE)].drop(columns=["BUCKET"]).reset_index(drop=True),
        coverage=build_coverage(universe),
        filter_audit=filter_audit,
        city_override_audit=override_audit,
        gates=pd.DataFrame(),
        run_id=run_id,
    )
    result.gates = validate_ist(result, universe)
    return result


def build_coverage(universe: pd.DataFrame) -> pd.DataFrame:
    stores = universe[["BRANCH_CODE", "CITY", "STATE"]].drop_duplicates()
    by_city = (stores.groupby(["STATE", "CITY"], as_index=False)["BRANCH_CODE"].nunique()
               .rename(columns={"BRANCH_CODE": "STORES"}))
    by_city["LEVEL"] = "CITY"
    by_city["IST_CAPABLE"] = by_city["STORES"] > 1
    by_state = (stores.groupby(["STATE"], as_index=False)["BRANCH_CODE"].nunique()
                .rename(columns={"BRANCH_CODE": "STORES"}))
    by_state["LEVEL"] = "STATE"
    by_state["CITY"] = ""
    by_state["IST_CAPABLE"] = by_state["STORES"] > 1
    total = pd.DataFrame([{"LEVEL": "TOTAL", "STATE": "", "CITY": "",
                           "STORES": int(stores["BRANCH_CODE"].nunique()), "IST_CAPABLE": True}])
    out = pd.concat([by_city, by_state, total], ignore_index=True)
    return out[["LEVEL", "STATE", "CITY", "STORES", "IST_CAPABLE"]].sort_values(
        ["LEVEL", "STORES"], ascending=[True, False]).reset_index(drop=True)


def validate_ist(result: ISTResult, universe: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []

    def add(check: str, ok: bool, detail: Any = "") -> None:
        rows.append({"CHECK": check, "STATUS": "PASS" if ok else "FAIL", "DETAIL": str(detail)})

    lines = result.ist_lines
    add("NO_SELF_TRANSFER",
        not len(lines) or not (lines["Branch Code From"] == lines["Branch Code To"]).any(),
        int((lines["Branch Code From"] == lines["Branch Code To"]).sum()) if len(lines) else 0)

    excluded = set(IST_STORE_EXCLUSIONS)
    bad_branch = 0 if not len(lines) else int(
        lines["Branch Code From"].isin(excluded).sum() + lines["Branch Code To"].isin(excluded).sum())
    add("NO_EXCLUDED_BRANCH", bad_branch == 0, bad_branch)

    city_by_branch = universe.drop_duplicates("BRANCH_CODE").set_index("BRANCH_CODE")["CITY"]
    if len(lines):
        src = lines["Branch Code From"].map(city_by_branch)
        dst = lines["Branch Code To"].map(city_by_branch)
        cross = int((src != dst).sum())
    else:
        cross = 0
    add("SAME_CITY_ONLY", cross == 0, cross)

    bad_format = 0 if not len(lines) else int(
        (~lines["SKU"].str.match(r"^.+-(28|30|32|34|36|38)$")).sum())
    add("SKU_CODE_FORMAT", bad_format == 0, bad_format)

    add("NO_PLUS_SIZE", not len(lines) or not lines["SKU"].map(is_plus_size_sku).any())
    add("NO_MP_SKU", not len(lines) or not lines["SKU"].str.startswith("MP").any())
    add("NO_INACTIVE_FIT",
        not len(result.eligible) or bool(result.eligible["FIT"].isin(ACTIVE_FIT_VALUES).all()))

    if len(result.eligible):
        short_bad = int((result.eligible["SIZES_SHORT"] != 0).sum())
    else:
        short_bad = 0
    add("TARGET_FULL_SIZE", short_bad == 0, short_bad)

    shipped_units = int(lines["Quantity"].sum()) if len(lines) else 0
    if len(result.eligible):
        expected = (result.eligible[~result.eligible["IS_TARGET"]]
                    .drop_duplicates(subset=["SKU_GROUP", "CITY", "BRANCH_CODE"])["STORE_QTY"].sum())
    else:
        expected = 0
    add("UNIT_CONSERVATION", shipped_units == int(expected), f"lines={shipped_units} donors={int(expected)}")

    multi_city = universe.groupby("BRANCH_CODE")[["CITY", "STATE"]].nunique()
    ambiguous = int(((multi_city["CITY"] > 1) | (multi_city["STATE"] > 1)).sum())
    blank_city = int(universe["CITY"].eq("").sum())
    add("CITY_INTEGRITY", ambiguous == 0 and blank_city == 0,
        f"ambiguous_branches={ambiguous} blank_city_rows={blank_city}")

    overridden = set(IST_CITY_OVERRIDES)
    audited = set(result.city_override_audit["BRANCH_CODE"]) if len(result.city_override_audit) else set()
    add("CITY_OVERRIDE_AUDITED", overridden <= audited, f"missing={sorted(overridden - audited)}")

    return pd.DataFrame(rows)


IST_LINE_COLUMNS = ["SKU", "Quantity", "Branch Code From", "Branch Code To", "Movement Type", "is_quick_com"]

HEALTH_COLUMNS = [
    "BUCKET", "SKU_GROUP", "CITY", "STATE", "FIT", "STORES_WITH_SKU", "POOL_TOTAL_QTY",
    "BRANCH_CODE", "STORE_NAME", "STORE_QTY",
    "STORE_CITY_SHARE_RANKING", "STORE_FIT_STRENGTH_INDEX", "STORE_SALES_MIX_REPORTED_ONLY",
    "LOW_CONFIDENCE_MIX", "STORE_SIZE_COUNT", "STORE_SIZES",
    "IS_TARGET", "TARGET_WAS_ALREADY_FULL_SIZE", "TARGET_BRANCH_CODE", "TARGET_STORE_NAME",
    "TARGET_CITY_SHARE", "TARGET_FIT_STRENGTH_INDEX", "TARGET_SALES_MIX_REPORTED_ONLY",
    "TARGET_FINAL_QTY", "TARGET_FINAL_SIZE_COUNT", "TARGET_FINAL_SIZES",
    "SIZES_SHORT", "OUTCOME_REASON",
]
