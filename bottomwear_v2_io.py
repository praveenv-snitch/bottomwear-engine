"""Secure extraction, frozen snapshots, and governed output preparation for V2."""
from __future__ import annotations

import json
import os
from pathlib import Path
from time import perf_counter
from typing import Any, Mapping, Sequence

import pandas as pd

from bottomwear_v2_engine import CategorySpec, EngineResult, JEANS, SIZE_ORDER, freeze_sources


SOURCE_QUERIES = {
    "offline_ideal_v1": '''SELECT "BRANCH CODE" AS BRANCH_CODE, STORE, "CAT MIX" AS CAT_MIX,
        META1, "META MIX" AS META_MIX, DEPTH FROM SNITCH_DB.MAPLEMONK.OFFLINE_IDEAL_JEANS_V1''',
    "offline_ideal": '''SELECT "BRANCH CODE" AS BRANCH_CODE, STORE, "CAT MIX" AS CAT_MIX,
        META1, "META MIX" AS META_MIX, DEPTH FROM SNITCH_DB.MAPLEMONK.GS__IDEAL_JEANS_V2''',
    # offline_ideal and warehouse_stock are the ONLY two category-filtered sources; the
    # other six, and the whole frozen-snapshot machinery, are category-neutral.
    "offline_master": "SELECT * FROM SNITCH_DB.MAPLEMONK.OFFLINE_MASTER",
    # COLOR is the governed colour source for sku_dim (S2.4b). METAFIELDS_DATA is one
    # row per SKU_GROUP with clean colour names; UNICOMMERCE.COLOR, the previous
    # source, holds a numeric colourway index for 44% of jeans and 60% of trousers
    # item rows, all of which normalised to "Others".
    "metafields": "SELECT SKU_GROUP, CATEGORY, FIT, COLOR FROM SNITCH_DB.MAPLEMONK.METAFIELDS_DATA",
    # L1_CATEGORY is the governed product-tier flag: luxe / plus / core / Snitch. It is
    # what makes a "luxe only" run possible, and it is a real flag rather than the
    # substring match over STYLE/PRODUCT_NAME/TITLE that was the only alternative --
    # those four text markers disagree with each other by up to 40% on which SKU is luxe,
    # while L1_CATEGORY is a strict superset of all of them with zero contradictions.
    # Deliberately NOT category-filtered: the join key is SKU_GROUP, which is unique per
    # product, so filtering here would only risk a category-literal mismatch for nothing.
    "base_product": "SELECT SKU_GROUP, L1_CATEGORY FROM SNITCH_DB.MAPLEMONK.BASE_PRODUCT",
    "store_category_delta": "SELECT * FROM SNITCH_DB.MAPLEMONK.STORE_CATEGORY_DELTA",
    "mtd_target": '''SELECT "Branch " AS BRANCH, "Target " AS TARGET, "Date " AS DATE
        FROM SNITCH_DB.MAPLEMONK.MTD_TARGET
        WHERE DATE_TRUNC('MONTH', COALESCE(TRY_TO_DATE("Date ", 'DD/MM/YYYY'), TRY_TO_DATE("Date ", 'DD-MM-YYYY')))
              = DATE_TRUNC('MONTH', CURRENT_DATE())''',
    "warehouse_stock": '''SELECT SKU_GROUP, FIT, ALLOCATION_STATUS, XS_UNITS, S_UNITS, M_UNITS,
        L_UNITS, XL_UNITS, XXL_UNITS, LIVE_DATE, IMAGE_LINK, WAREHOUSE_LOCATION,
        PREPACK_DEPTH, PREPACK_SETS
        FROM SNITCH_DB.MAPLEMONK.AV_MASTER_HTMBASE WHERE UPPER(CATEGORY) = 'JEANS' ''',
    "sales_history": "SELECT BRANCH_CODE, SKU_GROUP, SIZE, SHIPPING_QUANTITY FROM SNITCH_DB.MAPLEMONK.STORE_FACT_ITEMS_OFFLINE",
    "south_rulebook": '''SELECT "STORE NAME" AS STORE_NAME, "Fresh Order Day" AS FRESH_ORDER_DAY,
        "RPL Order Day" AS RPL_ORDER_DAY FROM SNITCH_DB.MAPLEMONK.FINAL_SOUTHRULEBOOK''',
    "north_rulebook": '''SELECT "STORE NAME" AS STORE_NAME, "Fresh Order Day" AS FRESH_ORDER_DAY,
        "RPL Order Day" AS RPL_ORDER_DAY FROM SNITCH_DB.MAPLEMONK.NORTH_RULE_MERCH''',
    "unicommerce": '''SELECT "Category Name" AS CATEGORY_NAME, FACILITY, "Item SkuCode" AS ITEM_SKUCODE,
        COLOR, INVENTORY, "Cost Price" AS COST_PRICE FROM SNITCH_DB.MAPLEMONK.UNICOMMERCE_LIVE_INVENTORY''',
    "uc_import": '''SELECT "STORE CODE" AS STORE_CODE, "Short Name" AS SHORT_NAME,
        "STORE NAME" AS STORE_NAME FROM SNITCH_DB.MAPLEMONK.UC_IMPORT''',
    # LATE JIT (2026-12-23): B2B orders placed AFTER the morning JIT snapshot. OFFLINE_MASTER's
    # JIT_QTY comes from JIT_OFFLINE_GOODS (refreshed ~08:30 IST, B2B rows up to its GIT_DATE), so
    # an RPL run later in the day could not see the orders already placed today -- 34k units on
    # 2026-12-23 -- and topped the same store x SKU up again. Only orders dated after the snapshot's
    # last B2B date, not INWARDED, not QC: they add to the morning JIT without double counting it,
    # and an order inwarded since the morning is not subtracted (the morning INVENTORY lacks it too).
    # Optional source: the replenishment engine adds it to the store's held units when present.
    "late_jit": '''WITH cut AS (SELECT MAX(GIT_DATE) d FROM SNITCH_DB.MAPLEMONK.JIT_OFFLINE_GOODS WHERE GIT_SOURCE = 'B2B'),
        b AS (SELECT FINAL_STORE, SKU, SUM(QTY) AS QTY FROM SNITCH_DB.MAPLEMONK.B2B_JOURNEY
              WHERE ORDER_DATE > (SELECT d FROM cut) AND COALESCE(FINAL_STATUS, '') <> 'INWARDED'
                AND ORDER_NAME NOT LIKE '%QC%'
              GROUP BY 1, 2),
        -- DISTINCT: the mapping repeats some names (SURAT-VRMALL twice on 2026-12-24), which
        -- doubled that store's late JIT through the join.
        m AS (SELECT DISTINCT STORE_NAME, STORE_CODE FROM SNITCH_DB.MAPLEMONK.OFFLINE_STORE_DETAILED_MAPPING
              WHERE STORE_NAME IS NOT NULL)
        SELECT m.STORE_CODE AS BRANCH_CODE, b.FINAL_STORE, b.SKU AS ITEM_SKUCODE, b.QTY,
               (SELECT d FROM cut) AS SNAPSHOT_DATE
        FROM b LEFT JOIN m ON b.FINAL_STORE::TEXT = m.STORE_NAME::TEXT''',
}

# Sources read only by the validation notebook's V1 baseline comparison. The
# production engine never touches them and validate_required_schema does not
# require them, so production extractions skip them.
V1_COMPARISON_SOURCES = frozenset({"offline_ideal_v1"})


def category_source_queries(spec: CategorySpec = JEANS) -> dict[str, str]:
    """SOURCE_QUERIES with the two category-filtered queries pointed at this category.

    SOURCE_QUERIES itself stays the jeans literal so the frozen-snapshot manifests and
    the existing schema tests keep referring to one stable object.
    """
    queries = dict(SOURCE_QUERIES)
    queries["offline_ideal"] = (
        'SELECT "BRANCH CODE" AS BRANCH_CODE, STORE, "CAT MIX" AS CAT_MIX,\n'
        '        META1, "META MIX" AS META_MIX, DEPTH FROM ' + spec.ideal_table
    )
    # AV_MASTER_HTMBASE.CATEGORY is free-text and mixed case ('Trousers'), so compare
    # UPPER() against the spec's value rather than trusting the stored literal. The
    # predicate is otherwise left exactly as the live jeans query has always been -- no
    # TRIM() was added, because nothing has demonstrated padded CATEGORY values and this
    # query runs in production. Verify padding when trousers data is first measured (S2).
    queries["warehouse_stock"] = (
        '''SELECT SKU_GROUP, FIT, ALLOCATION_STATUS, XS_UNITS, S_UNITS, M_UNITS,
        L_UNITS, XL_UNITS, XXL_UNITS, LIVE_DATE, IMAGE_LINK, WAREHOUSE_LOCATION,
        PREPACK_DEPTH, PREPACK_SETS
        FROM SNITCH_DB.MAPLEMONK.AV_MASTER_HTMBASE WHERE UPPER(CATEGORY) = '''
        + "'" + spec.warehouse_category.upper() + "' "
    )
    return queries


SNOWFLAKE_SETTING_ENV = {
    "user": "SNOWFLAKE_USER", "account": "SNOWFLAKE_ACCOUNT",
    "warehouse": "SNOWFLAKE_WAREHOUSE", "database": "SNOWFLAKE_DATABASE",
    "schema": "SNOWFLAKE_SCHEMA", "role": "SNOWFLAKE_ROLE",
    "password": "SNOWFLAKE_PASSWORD", "authenticator": "SNOWFLAKE_AUTHENTICATOR",
}


def load_snowflake_settings(config_path: str | Path | None = None) -> dict[str, Any]:
    """Load a local JSON profile, then apply environment overrides."""
    resolved = config_path or os.getenv("BOTTOMWEAR_SNOWFLAKE_CONFIG")
    settings: dict[str, Any] = {}
    if resolved:
        path = Path(resolved).expanduser().resolve()
        if not path.is_file():
            raise RuntimeError(f"Snowflake config file does not exist: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise RuntimeError("Snowflake config must contain one JSON object.")
        settings.update({str(k).lower(): v for k, v in raw.items() if v not in (None, "")})
    for key, env_name in SNOWFLAKE_SETTING_ENV.items():
        if os.getenv(env_name):
            settings[key] = os.environ[env_name]
    required = ("user", "account", "warehouse", "database", "schema")
    missing = [key for key in required if not settings.get(key)]
    if missing:
        raise RuntimeError(
            "Missing approved Snowflake settings: " + ", ".join(missing)
            + ". Set environment variables or BOTTOMWEAR_SNOWFLAKE_CONFIG."
        )
    allowed = set(SNOWFLAKE_SETTING_ENV) | {"login_timeout", "network_timeout"}
    return {key: value for key, value in settings.items() if key in allowed}


def load_private_key_bytes() -> bytes | None:
    """DER-encoded PKCS8 bytes for key-pair auth, or None when no key is configured.

    `SNOWFLAKE_PRIVATE_KEY` holds the raw PEM text (a GitHub Actions secret), optionally
    protected by `SNOWFLAKE_PRIVATE_KEY_PASSPHRASE`. The connector wants decoded DER, not
    PEM, so the parse/re-serialize step is done here -- it does not do it for you.

    Returning None when the variable is unset is what keeps every interactive path
    byte-for-byte unchanged: no key configured means nothing about this function runs.

    Lifted from `Bottomwear dashboard/server_build.py:_load_private_key_bytes`, which has
    been doing exactly this in the Store Health refresh job. It is deliberately the same
    code reading the same two variable names, so ONE key pair serves both workflows and
    there is no second thing to rotate.
    """
    pem_text = os.getenv("SNOWFLAKE_PRIVATE_KEY")
    if not pem_text:
        return None

    from cryptography.hazmat.primitives import serialization

    passphrase = os.getenv("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE") or None
    private_key = serialization.load_pem_private_key(
        pem_text.encode("utf-8"),
        password=passphrase.encode("utf-8") if passphrase else None,
    )
    return private_key.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def create_snowflake_connection_from_env(config_path: str | Path | None = None):
    """Create one connection attempt without embedded or printed secrets.

    TWO authentication paths, and which one is used is never guessed:

    * **Interactive (the default, unchanged).** `externalbrowser` SSO with a Duo push, one
      attempt, no retry. This is what every local extraction does.
    * **Unattended key-pair (P9).** When `SNOWFLAKE_PRIVATE_KEY` is set, the key takes over
      and any password/authenticator setting is dropped rather than left as a fallback.

    `BOTTOMWEAR_UNATTENDED=true` says "there is no human here to approve anything". It is
    a REFUSAL switch, not an enabling one: it cannot make a connection work, it can only
    stop one that would have silently done the wrong thing. Two failures it catches:

    1. **No key.** Without it, a CI run with no key would fall through to `externalbrowser`
       and hang on a browser that will never open, burning the 45-minute job timeout and
       reporting nothing useful.
    2. **A password in the environment.** A leftover `SNOWFLAKE_PASSWORD` secret means the
       credential set is not what whoever configured it believes. Hard rule 1 has never
       permitted password auth, and an unattended run is precisely where nobody would
       notice it being used. Refused loudly rather than quietly preferred against.
    """
    import snowflake.connector
    kwargs = load_snowflake_settings(config_path)

    unattended = os.getenv("BOTTOMWEAR_UNATTENDED", "").strip().lower() == "true"
    private_key = load_private_key_bytes()

    if unattended:
        if kwargs.get("password"):
            raise RuntimeError(
                "Refusing an unattended run with a Snowflake password configured. "
                "BOTTOMWEAR_UNATTENDED=true permits key-pair auth only (hard rule 1); "
                "unset SNOWFLAKE_PASSWORD."
            )
        if not private_key:
            raise RuntimeError(
                "Refusing an unattended run with no key pair. BOTTOMWEAR_UNATTENDED=true "
                "and SNOWFLAKE_PRIVATE_KEY is unset, so the only remaining path is an "
                "interactive Duo approval that nothing here can answer."
            )

    if private_key:
        kwargs["private_key"] = private_key
        # Dropped, not left beside the key: a fallback is how an unattended run quietly
        # authenticates by a route nobody approved.
        kwargs.pop("password", None)
        kwargs.pop("authenticator", None)
        # What build_run_metadata stamps on the run. setdefault, so an explicit value set
        # by a caller still wins.
        os.environ.setdefault("BOTTOMWEAR_AUTH_METHOD", "KEY_PAIR")

    kwargs.setdefault("login_timeout", 60)
    kwargs.setdefault("network_timeout", 60)
    kwargs["client_session_keep_alive"] = False
    kwargs["session_parameters"] = {"TIMEZONE": "Asia/Kolkata", "QUERY_TAG": "BOTTOMWEAR_V2_READ_ONLY_EXTRACT"}
    return snowflake.connector.connect(**kwargs)


def extract_sources(conn, include_v1_comparison: bool = True, spec: CategorySpec = JEANS) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    """Read every governed source once.

    ``include_v1_comparison`` is False on production runs: the V1 ideal feeds only
    the validation notebook's baseline comparison, so extracting it in production
    costs a query and puts an unused frame into the immutable snapshot.
    """
    sources, audit = {}, []
    if not spec.supports_v1_comparison:
        # No frozen V1 baseline for this category; extracting the V1 ideal would put an
        # unusable frame into the immutable snapshot and invite a false comparison.
        include_v1_comparison = False
    queries = {name: query for name, query in category_source_queries(spec).items()
               if include_v1_comparison or name not in V1_COMPARISON_SOURCES}
    for name, query in queries.items():
        started = perf_counter()
        sources[name] = pd.read_sql(query, conn)
        audit.append({"SOURCE": name, "QUERY_SECONDS": perf_counter() - started, "ROW_COUNT": len(sources[name]),
                      "EXTRACTION_TS_IST": pd.Timestamp.now(tz="Asia/Kolkata").isoformat()})
    frozen, snapshot_hash = freeze_sources(sources)
    audit_df = pd.DataFrame(audit); audit_df["SNAPSHOT_HASH"] = snapshot_hash
    return frozen, audit_df


def save_frozen_snapshot(sources: Mapping[str, pd.DataFrame], directory: str | Path, metadata: Mapping | None = None) -> Path:
    directory = Path(directory); directory.mkdir(parents=True, exist_ok=True)
    frozen, snapshot_hash = freeze_sources(sources)
    manifest = {"snapshot_hash": snapshot_hash, "source_snapshot_hash": snapshot_hash,
                "snapshot_format": "pickle", "sources": {}, "metadata": dict(metadata or {})}
    for name, frame in frozen.items():
        # Pickle preserves Snowflake/Pandas types. CSV cannot round-trip nullable
        # values and timestamps without changing the immutable snapshot hash.
        path = directory / f"{name}.pkl"
        frame.to_pickle(path)
        manifest["sources"][name] = {"file": path.name, "rows": len(frame), "columns": list(frame.columns)}
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return manifest_path


def load_frozen_snapshot(directory: str | Path) -> tuple[dict[str, pd.DataFrame], dict]:
    directory = Path(directory); manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    sources = {
        name: (pd.read_pickle(directory / info["file"]) if str(info["file"]).lower().endswith(".pkl")
               else pd.read_csv(directory / info["file"], dtype_backend="numpy_nullable"))
        for name, info in manifest["sources"].items()
    }
    _, actual_hash = freeze_sources(sources)
    if actual_hash != manifest["snapshot_hash"]:
        raise RuntimeError(f"Frozen snapshot hash mismatch: expected {manifest['snapshot_hash']}, got {actual_hash}")
    return sources, manifest


def _depth_remark(row, default: str) -> str:
    """REMARK text for a legacy line.

    EFFECTIVE_DEPTH is the depth AFTER the facility-minimum rule adjusted the option, so a
    bare "18->11" hides two steps: the engine's ladder fallback (18->15) and the trim (-4).
    FACILITY_MINIMUM_DEPTH_DELTA is that adjustment, so the depth before it is
    EFFECTIVE_DEPTH - delta. Negative is a trim, positive a top-up. With no adjustment the
    text is unchanged, and a non-fallback option that was adjusted keeps its default text
    with the adjustment appended.
    """
    delta = pd.to_numeric(row.get("FACILITY_MINIMUM_DEPTH_DELTA"), errors="coerce")
    adjusted = not (pd.isna(delta) or int(delta) == 0)
    effective = row["EFFECTIVE_DEPTH"]
    if adjusted:
        delta = int(delta)
        before = int(effective) - delta
        step = f"facility-minimum {'trim' if delta < 0 else 'top-up'} {delta:+d}"
    if row.get("DEPTH_FALLBACK_USED"):
        original = row["ORIGINAL_DEPTH"]
        if not adjusted:
            return f"V2 direct depth fallback {original}->{effective}"
        return f"V2 direct depth fallback {original}->{before}, then {step} = {effective}"
    if not adjusted:
        return default
    return f"{default}, then {step} ({before}->{effective})"


def build_legacy_frames(result: EngineResult) -> dict[str, pd.DataFrame]:
    """Adapt governed V2 datasets to the mandatory V1 operational schemas."""
    ds = result.datasets
    alloc = ds.get("allocation_options", pd.DataFrame()).copy()
    units = ds.get("allocation_units", pd.DataFrame()).copy()
    work = ds.get("work_queue", pd.DataFrame()).copy()
    meta_cols = [c for c in ("BRANCH_CODE", "NORMALIZED_FIT", "STORE_NAME", "ZONE", "TARGET_RANK") if c in work]
    meta = work[meta_cols].drop_duplicates() if meta_cols else pd.DataFrame()
    if len(meta): meta = meta.rename(columns={"NORMALIZED_FIT": "FIT"})
    live_map = {}
    candidate = ds.get("candidate_base", pd.DataFrame())
    if len(candidate) and "LIVE_DATE" in candidate:
        live_map = candidate.groupby("SKU_GROUP")["LIVE_DATE"].max().astype(str).to_dict()
    legacy_cols = ["TARGET_RANK","BRANCH_CODE","STORE_NAME","ZONE","FIT","SKU_GROUP","WAREHOUSE_LOCATION",
                   "ALLOCATION_STATUS","LIVE_DATE","PASS","WINDOW","DEPTH","UNITS_XS","UNITS_S","UNITS_M",
                   "UNITS_L","UNITS_XL","UNITS_XXL","REMARK","TOTAL_UNITS","SIZES_HIT"]
    combined = alloc.copy()
    if len(combined):
        combined = combined.merge(meta, on=["BRANCH_CODE","FIT"], how="left") if len(meta) else combined
        wh_by_option = (units.groupby(["BRANCH_CODE","FIT","NEED_SLOT","SKU_GROUP"])["WAREHOUSE_LOCATION"]
                        .agg(lambda s: " | ".join(sorted(set(s)))).to_dict()) if len(units) else {}
        combined["WAREHOUSE_LOCATION"] = combined.apply(
            lambda r: "MERGED_POOL" if r["PASS"] in ("LOOP2_GLOBAL","DEPTH_FALLBACK_GLOBAL") else wh_by_option.get((r["BRANCH_CODE"],r["FIT"],r["NEED_SLOT"],r["SKU_GROUP"]),""), axis=1)
        combined["LIVE_DATE"] = combined["SKU_GROUP"].map(live_map).fillna("")
        combined["DEPTH"] = combined["EFFECTIVE_DEPTH"]
        combined["REMARK"] = combined.apply(lambda r: _depth_remark(r, "V2 governed full-size allocation"), axis=1)
        combined["SIZES_HIT"] = combined[[f"UNITS_{s}" for s in SIZE_ORDER]].gt(0).sum(axis=1)
        combined = combined.reindex(columns=legacy_cols).sort_values(["TARGET_RANK","BRANCH_CODE","FIT","SKU_GROUP"], kind="mergesort")
    else:
        combined = pd.DataFrame(columns=legacy_cols)
    loop1 = combined[combined["PASS"].astype(str).str.startswith("LOOP1")].copy()

    split_keys = ["BRANCH_CODE","FIT","NEED_SLOT","SKU_GROUP","PASS","ORIGINAL_DEPTH","EFFECTIVE_DEPTH","WAREHOUSE_LOCATION"]
    if len(units):
        split = units.pivot_table(index=split_keys, columns="SIZE", values="ALLOCATED_QTY", aggfunc="sum", fill_value=0).reset_index()
        for size in SIZE_ORDER:
            if size not in split: split[size] = 0
            split[f"UNITS_{size}"] = split[size].astype(int)
        alloc_cols = ["BRANCH_CODE","FIT","NEED_SLOT","SKU_GROUP","PASS","ALLOCATION_STATUS","WINDOW","DEPTH_FALLBACK_USED"]
        if "FACILITY_MINIMUM_DEPTH_DELTA" in alloc: alloc_cols.append("FACILITY_MINIMUM_DEPTH_DELTA")
        split = split.merge(alloc[alloc_cols], on=["BRANCH_CODE","FIT","NEED_SLOT","SKU_GROUP","PASS"], how="left")
        split = split.merge(meta, on=["BRANCH_CODE","FIT"], how="left") if len(meta) else split
        split["LIVE_DATE"] = split["SKU_GROUP"].map(live_map).fillna("")
        split["DEPTH"] = split["EFFECTIVE_DEPTH"]
        split["REMARK"] = split.apply(lambda r: _depth_remark(r, "V2 governed physical split"), axis=1)
        split["TOTAL_UNITS"] = split[[f"UNITS_{s}" for s in SIZE_ORDER]].sum(axis=1)
        split["SIZES_HIT"] = split[[f"UNITS_{s}" for s in SIZE_ORDER]].gt(0).sum(axis=1)
        split = split.reindex(columns=legacy_cols).sort_values(["TARGET_RANK","BRANCH_CODE","FIT","SKU_GROUP","WAREHOUSE_LOCATION"], kind="mergesort")
    else:
        split = pd.DataFrame(columns=legacy_cols)

    ledger = ds.get("stock_ledger_end", pd.DataFrame())
    if len(ledger):
        residual = ledger.pivot_table(index="SKU_GROUP", columns="SIZE", values="END_QTY", aggfunc="sum", fill_value=0).reset_index()
        for size in SIZE_ORDER: residual[f"{size}_UNITS"] = residual.get(size, 0).astype(int) if hasattr(residual.get(size, 0), "astype") else 0
        residual = residual[["SKU_GROUP"] + [f"{s}_UNITS" for s in SIZE_ORDER]]
    else:
        residual = pd.DataFrame(columns=["SKU_GROUP"] + [f"{s}_UNITS" for s in SIZE_ORDER])
    rec = ds.get("store_reconciliation", pd.DataFrame())
    fulfilment = (rec[["BRANCH_CODE","STORE_NAME","NEED_OPTIONS","ALLOCATED_OPTIONS","UNFILLED_OPTIONS"]]
                   .rename(columns={"NEED_OPTIONS":"NEED","ALLOCATED_OPTIONS":"TOTAL_ALLOCATED_FINAL","UNFILLED_OPTIONS":"FINAL_UNFILLED"})) if len(rec) else pd.DataFrame(columns=["BRANCH_CODE","STORE_NAME","NEED","TOTAL_ALLOCATED_FINAL","FINAL_UNFILLED"])
    unfilled = ds.get("unfulfilled_need", pd.DataFrame())
    reasons = (unfilled.groupby(["BRANCH_CODE","STORE_NAME","NORMALIZED_FIT","ORIGINAL_DEPTH","PRIMARY_REASON"], dropna=False, as_index=False).size()
               .rename(columns={"NORMALIZED_FIT":"FIT","ORIGINAL_DEPTH":"DEPTH_REQUIRED","PRIMARY_REASON":"REASON","size":"UNFILLED_NEED"})) if len(unfilled) else pd.DataFrame(columns=["BRANCH_CODE","STORE_NAME","FIT","UNFILLED_NEED","DEPTH_REQUIRED","REASON"])
    reasons = reasons.reindex(columns=["BRANCH_CODE","STORE_NAME","FIT","UNFILLED_NEED","DEPTH_REQUIRED","REASON"])
    wms = ds.get("wms_mapping", pd.DataFrame()).copy()
    if len(wms):
        mapping = wms.merge(meta, on=["BRANCH_CODE","FIT"], how="left") if len(meta) else wms
        option_info = combined[["BRANCH_CODE","FIT","SKU_GROUP","PASS","DEPTH","TOTAL_UNITS","SIZES_HIT","REMARK"]].drop_duplicates(["BRANCH_CODE","FIT","SKU_GROUP","PASS"])
        mapping = mapping.merge(option_info, on=["BRANCH_CODE","FIT","SKU_GROUP","PASS"], how="left", suffixes=("","_OPTION"))
        mapping = mapping.rename(columns={"ITEM_SKUCODE":"Item SkuCode","WMS_FEASIBLE_QTY":"Allocated_Qty","LIVE_INVENTORY_BEFORE":"Live_Inventory","TOTAL_UNITS":"TOTAL_UNITS_ALLOCATED"})
        mapping = mapping.reindex(columns=["TARGET_RANK","BRANCH_CODE","STORE_NAME","ZONE","FIT","SKU_GROUP","PASS","DEPTH","TOTAL_UNITS_ALLOCATED","SIZES_HIT","SIZE","Item SkuCode","FACILITY","Allocated_Qty","Live_Inventory","REMARK"])
    else:
        mapping = pd.DataFrame(columns=["TARGET_RANK","BRANCH_CODE","STORE_NAME","ZONE","FIT","SKU_GROUP","PASS","DEPTH","TOTAL_UNITS_ALLOCATED","SIZES_HIT","SIZE","Item SkuCode","FACILITY","Allocated_Qty","Live_Inventory","REMARK"])
    order = pd.DataFrame({"SO Number":"","Store Name":wms.get("STORE_SHORT_NAME",pd.Series(dtype=str)),
        "SKU":wms.get("ITEM_SKUCODE",pd.Series(dtype=str)),"Qty":wms.get("WMS_FEASIBLE_QTY",pd.Series(dtype=int)),"SP":wms.get("SP",pd.Series(dtype=float)),
        "Warehouse":wms.get("FACILITY",pd.Series(dtype=str)),"ORDER_TYPE":"FRESH"})
    return {"legacy_combined":combined,"legacy_loop1":loop1,"legacy_store_splits":split,"legacy_residual":residual,
            "legacy_fulfilment":fulfilment,"legacy_unfulfilled":reasons,"legacy_mapping":mapping,"legacy_wms_order":order}


def validate_legacy_contracts(result: EngineResult, run_id: str) -> pd.DataFrame:
    frames = build_legacy_frames(result)
    expected = {
        "legacy_combined": ["TARGET_RANK","BRANCH_CODE","STORE_NAME","ZONE","FIT","SKU_GROUP","WAREHOUSE_LOCATION","ALLOCATION_STATUS","LIVE_DATE","PASS","WINDOW","DEPTH","UNITS_XS","UNITS_S","UNITS_M","UNITS_L","UNITS_XL","UNITS_XXL","REMARK","TOTAL_UNITS","SIZES_HIT"],
        "legacy_loop1": ["TARGET_RANK","BRANCH_CODE","STORE_NAME","ZONE","FIT","SKU_GROUP","WAREHOUSE_LOCATION","ALLOCATION_STATUS","LIVE_DATE","PASS","WINDOW","DEPTH","UNITS_XS","UNITS_S","UNITS_M","UNITS_L","UNITS_XL","UNITS_XXL","REMARK","TOTAL_UNITS","SIZES_HIT"],
        "legacy_store_splits": ["TARGET_RANK","BRANCH_CODE","STORE_NAME","ZONE","FIT","SKU_GROUP","WAREHOUSE_LOCATION","ALLOCATION_STATUS","LIVE_DATE","PASS","WINDOW","DEPTH","UNITS_XS","UNITS_S","UNITS_M","UNITS_L","UNITS_XL","UNITS_XXL","REMARK","TOTAL_UNITS","SIZES_HIT"],
        "legacy_residual": ["SKU_GROUP","XS_UNITS","S_UNITS","M_UNITS","L_UNITS","XL_UNITS","XXL_UNITS"],
        "legacy_fulfilment": ["BRANCH_CODE","STORE_NAME","NEED","TOTAL_ALLOCATED_FINAL","FINAL_UNFILLED"],
        "legacy_unfulfilled": ["BRANCH_CODE","STORE_NAME","FIT","UNFILLED_NEED","DEPTH_REQUIRED","REASON"],
        "legacy_mapping": ["TARGET_RANK","BRANCH_CODE","STORE_NAME","ZONE","FIT","SKU_GROUP","PASS","DEPTH","TOTAL_UNITS_ALLOCATED","SIZES_HIT","SIZE","Item SkuCode","FACILITY","Allocated_Qty","Live_Inventory","REMARK"],
        "legacy_wms_order": ["SO Number","Store Name","SKU","Qty","SP","Warehouse","ORDER_TYPE"],
    }
    rows = []
    for name, columns in expected.items():
        actual = list(frames[name].columns)
        rows.append({"RUN_ID":run_id,"CHECK":f"LEGACY_SCHEMA_{name.upper()}","STATUS":"PASS" if actual == columns else "FAIL",
                     "OBSERVED":len(actual),"DETAIL":"Exact ordered columns match V1 contract" if actual == columns else f"expected={columns}; actual={actual}"})
    allocated_units = int(result.datasets.get("allocation_units", pd.DataFrame()).get("ALLOCATED_QTY", pd.Series(dtype=int)).sum())
    legacy_units = int(frames["legacy_combined"].get("TOTAL_UNITS", pd.Series(dtype=int)).sum())
    rows.append({"RUN_ID":run_id,"CHECK":"LEGACY_COMBINED_UNIT_RECONCILIATION","STATUS":"PASS" if allocated_units == legacy_units else "FAIL",
                 "OBSERVED":f"{legacy_units}={allocated_units}","DETAIL":"Legacy combined option units equal governed allocation units"})
    feasible = int(result.datasets.get("wms_mapping", pd.DataFrame()).get("WMS_FEASIBLE_QTY", pd.Series(dtype=int)).sum())
    order_qty = int(frames["legacy_wms_order"].get("Qty", pd.Series(dtype=int)).sum())
    rows.append({"RUN_ID":run_id,"CHECK":"LEGACY_WMS_ORDER_RECONCILIATION","STATUS":"PASS" if feasible == order_qty else "FAIL",
                 "OBSERVED":f"{order_qty}={feasible}","DETAIL":"Emitted legacy WMS quantity equals feasible quantity"})
    return pd.DataFrame(rows)


# Datasets excluded from the PUBLISH bundle. candidate_evaluations is ~1.3M rows
# on a real run and stock_ledger_events is not far behind; together they are why
# the workbook bundle reaches 315-473 MB, which no publish step can json.load().
# The workbook bundle still contains everything -- it is a frozen contract.
PUBLISH_EXCLUDE: tuple[str, ...] = ("candidate_evaluations", "stock_ledger_events")

PUBLISH_BUNDLE_FILENAME = "v2_publish_bundle.json"
WORKBOOK_BUNDLE_FILENAME = "v2_workbook_bundle.json"


def export_dataset_bundle(result: EngineResult, output_directory: str | Path, *,
                          exclude: Sequence[str] = (),
                          filename: str = WORKBOOK_BUNDLE_FILENAME) -> Path:
    """Write workbook-ready JSON; the artifact-tool builder owns XLSX authoring."""
    output_directory = Path(output_directory); output_directory.mkdir(parents=True, exist_ok=True)
    excluded = set(exclude)
    bundle = {}
    metadata = result.datasets.get("run_metadata", pd.DataFrame())
    common = {}
    if len(metadata):
        first = metadata.iloc[0]
        for key in ("RUN_ID", "RUN_AS_OF_TS", "RULE_VERSION"):
            if key in metadata and pd.notna(first.get(key)):
                common[key] = first.get(key)
    frames = dict(result.datasets)
    frames.update(build_legacy_frames(result))
    for name, frame in frames.items():
        if frame is None or name in excluded: continue
        frame = frame.copy()
        for key, value in common.items():
            if key not in frame:
                frame.insert(0, key, value)
        def clean_cell(x):
            if x is None or (not isinstance(x, (list, dict, set, tuple)) and pd.isna(x)): return None
            if hasattr(x, "item"): return x.item()
            if isinstance(x, set): return "|".join(sorted(map(str, x)))
            return x
        rows = [[clean_cell(x) for x in row] for row in frame.itertuples(index=False, name=None)]
        bundle[name] = {"columns": list(frame.columns), "rows": rows}
    path = output_directory / filename
    path.write_text(json.dumps(bundle, default=str), encoding="utf-8")
    return path


def legacy_dashboard_payload(result: EngineResult, run_date: str, spec: CategorySpec = JEANS) -> dict:
    ds = result.datasets; work = ds["work_queue"].copy(); alloc = ds["allocation_options"].copy(); units = ds["allocation_units"].copy()
    allocated_sf = alloc.groupby(["BRANCH_CODE", "FIT"], as_index=False).size().rename(columns={"size": "ALLOCATED"}) if len(alloc) else pd.DataFrame(columns=["BRANCH_CODE", "FIT", "ALLOCATED"])
    need = work.rename(columns={"NORMALIZED_FIT": "FIT"}).merge(allocated_sf, on=["BRANCH_CODE", "FIT"], how="left")
    need["ALLOCATED"] = need["ALLOCATED"].fillna(0).astype(int); need["UNFILLED"] = need["NEED"] - need["ALLOCATED"]
    stores=[]
    for branch, grp in need.groupby("BRANCH_CODE"):
        first=grp.iloc[0]; a=alloc[alloc["BRANCH_CODE"].eq(branch)] if len(alloc) else alloc
        stores.append({"branch_code":str(branch),"store_name":str(first.get("STORE_NAME","")),"zone":str(first.get("ZONE","")),
                       "cluster":str(first.get("CLUSTER","")),"poc":str(first.get("CLUSTER_POC","")),"priority_rank":int(first.get("TARGET_RANK",999999)),
                       "need":int(grp["NEED"].sum()),"l1_allocated":int(a["PASS"].str.startswith("LOOP1").sum()) if len(a) else 0,
                       "l2_allocated":int(a["PASS"].eq("LOOP2_GLOBAL").sum()) if len(a) else 0,"total_allocated":int(grp["ALLOCATED"].sum()),
                       "unfilled":int(grp["UNFILLED"].sum()),"fits":[{"fit":str(r.FIT),"ideal_options":0,"actual_options":0,"need":int(r.NEED),
                       "l1_alloc":int(a[a["FIT"].eq(r.FIT)]["PASS"].str.startswith("LOOP1").sum()) if len(a) else 0,
                       "l2_alloc":int(a[(a["FIT"].eq(r.FIT)) & a["PASS"].eq("LOOP2_GLOBAL")].shape[0]) if len(a) else 0,
                       "window":"--","sizes_hit":"--","remark":"V2 deterministic heuristic"} for r in grp.itertuples()]})
    total_need=int(need["NEED"].sum()); total_alloc=int(need["ALLOCATED"].sum()); total_unfilled=int(need["UNFILLED"].sum())
    mapping=[]
    wms=ds.get("wms_mapping",pd.DataFrame())
    for r in wms.to_dict("records"):
        mapping.append({"priority_rank":0,"branch_code":str(r.get("BRANCH_CODE","")),"store_name":"","zone":"","cluster":"","poc":"",
                        "fit":str(r.get("FIT","")),"sku_group":str(r.get("SKU_GROUP","")),"pass":str(r.get("PASS","")),
                        "depth":int(r.get("EFFECTIVE_DEPTH",0)),"total_units":int(r.get("PLANNED_QTY",0)),"sizes_hit":0,"size":str(r.get("SIZE","")),
                        "item_skucode":str(r.get("ITEM_SKUCODE","")),"facility":str(r.get("FACILITY","")),"allocated_qty":int(r.get("WMS_FEASIBLE_QTY",0)),
                        "live_inventory":int(r.get("LIVE_INVENTORY_BEFORE",0)),"status":""})
    wh_dict={}
    if len(units):
        merged=units.merge(alloc[["BRANCH_CODE","FIT","NEED_SLOT","SKU_GROUP","NORMALIZED_COLOUR","ALLOCATION_STATUS"]],on=["BRANCH_CODE","FIT","NEED_SLOT","SKU_GROUP"],how="left")
        for wh,grp in merged.groupby("WAREHOUSE_LOCATION"):
            pivot=grp.pivot_table(index=["SKU_GROUP","FIT"],columns="SIZE",values="ALLOCATED_QTY",aggfunc="sum",fill_value=0).reset_index()
            wh_dict[wh]=[{"sku_group":str(r.SKU_GROUP),"fit":str(r.FIT),**{s.lower():int(getattr(r,s,0)) for s in SIZE_ORDER},
                          "total_units":int(sum(getattr(r,s,0) for s in SIZE_ORDER)),"stores_served":int(grp[grp["SKU_GROUP"].eq(r.SKU_GROUP)]["BRANCH_CODE"].nunique()),
                          "alloc_status":str(grp.loc[grp["SKU_GROUP"].eq(r.SKU_GROUP),"ALLOCATION_STATUS"].iloc[0])} for r in pivot.itertuples()]
    unfulfilled=[{"branch_code":str(r.get("BRANCH_CODE","")),"store_name":str(r.get("STORE_NAME","")),"fit":str(r.get("NORMALIZED_FIT","")),
                  "unfilled_need":1,"depth_required":int(r.get("ORIGINAL_DEPTH",0)),"reason":str(r.get("PRIMARY_REASON",""))} for r in ds["unfulfilled_need"].to_dict("records")]
    residual=[]
    ledger=ds.get("stock_ledger_end",pd.DataFrame())
    sku_fit=ds.get("sku_dim",pd.DataFrame())
    fit_map=sku_fit.drop_duplicates("SKU_GROUP").set_index("SKU_GROUP")["NORMALIZED_FIT"].to_dict() if len(sku_fit) else {}
    if len(ledger):
        pivot=ledger.pivot_table(index=["SKU_GROUP","WAREHOUSE_LOCATION"],columns="SIZE",values="END_QTY",aggfunc="sum",fill_value=0).reset_index()
        residual=[{"warehouse":str(r.WAREHOUSE_LOCATION),"sku_group":str(r.SKU_GROUP),"fit":str(fit_map.get(r.SKU_GROUP,"")),
                   **{s.lower():int(getattr(r,s,0)) for s in SIZE_ORDER},
                   "total_units":int(sum(getattr(r,s,0) for s in SIZE_ORDER))} for r in pivot.itertuples()]
    fulfilment_breakdown=[{"status":str(status),"stores":int(grp["BRANCH_CODE"].nunique())}
                           for status,grp in ds.get("store_reconciliation",pd.DataFrame()).groupby("FULFILMENT_STATUS")] if len(ds.get("store_reconciliation",pd.DataFrame())) else []
    eligible_stores=[str(x) for x in work.loc[work["ELIGIBLE"],"BRANCH_CODE"].drop_duplicates()]
    return {"category":spec.dashboard_key.upper(),"run_date":run_date,"summary":{"total_need":total_need,"total_allocated":total_alloc,"total_unfilled":total_unfilled,
            "loop1_total":int(alloc["PASS"].str.startswith("LOOP1").sum()) if len(alloc) else 0,"loop1_same":int(alloc["PASS"].eq("LOOP1_SAME").sum()) if len(alloc) else 0,
            "loop1_cross":int(alloc["PASS"].eq("LOOP1_CROSS").sum()) if len(alloc) else 0,"loop2_total":int(alloc["PASS"].eq("LOOP2_GLOBAL").sum()) if len(alloc) else 0,
            "loop2_6size":int(alloc["WINDOW"].str.count("-").eq(5).sum()) if len(alloc) else 0,"loop2_5size":int(alloc["WINDOW"].str.count("-").eq(4).sum()) if len(alloc) else 0,
            "loop2_4size":int(alloc["WINDOW"].str.count("-").eq(3).sum()) if len(alloc) else 0,"total_stores":int(need["BRANCH_CODE"].nunique()),
            "stores_unfilled":int(need.loc[need["UNFILLED"].gt(0),"BRANCH_CODE"].nunique())},
            "fit_requirements":[{"fit":str(f),"total_need":int(g.NEED.sum()),"allocated":int(g.ALLOCATED.sum()),"unfilled":int(g.UNFILLED.sum())} for f,g in need.groupby("FIT")],
            "stores":stores,"warehouses":wh_dict,"unfulfilled":unfulfilled,"mapping":mapping,"residual":residual,"eligible_stores":eligible_stores,
            "fulfillment_breakdown":fulfilment_breakdown}



def legacy_file_date(run_ts) -> str:
    """The date as it appears in an operational FILENAME.

    `wms_format - Denims_ - 07-10-26.csv` is the frozen V1 contract and the name
    operations recognise, so this format does not change. It is deliberately NOT the
    format used inside the data -- see canonical_run_date.
    """
    return pd.Timestamp(run_ts).strftime("%d-%m-%y")


def canonical_run_date(run_ts) -> str:
    """The date as it appears in DATA: ISO, sortable, unambiguous.

    `%d-%m-%y` is fine on a filename a human reads and fatal in a field something sorts:
    the two entry points used to emit different formats for the same field, so the
    dashboard received "25-09-26" from one pipeline and "2026-09-24" from the other.
    """
    return pd.Timestamp(run_ts).strftime("%Y-%m-%d")


def prepare_output_directory(path: str | Path, *, allow_overwrite: bool = False) -> Path:
    """Create the output directory, refusing to write over a previous run's artefacts.

    The notebook keys its directory on a unique RUN_ID so this never fires there except
    on a genuine collision. The CLI keys its directory on the SNAPSHOT, so re-running the
    same snapshot with the same flags silently overwrote the earlier run -- including the
    case where the first run was the one someone had already read numbers from.
    Refusing is recoverable (`--tag=` or `--force`); a silent overwrite is not.
    """
    out = Path(path)
    if out.exists() and any(out.iterdir()) and not allow_overwrite:
        existing = sorted(p.name for p in out.iterdir())[:6]
        raise FileExistsError(
            f"{out} already contains {len(list(out.iterdir()))} files ({', '.join(existing)}...). "
            f"Write beside it instead (CLI: --tag=<name>; notebook: BOTTOMWEAR_OUTPUT_DIR), or "
            f"overwrite it deliberately (CLI: --force; notebook: BOTTOMWEAR_ALLOW_OVERWRITE=true).")
    out.mkdir(parents=True, exist_ok=True)
    return out


def _engine_git_sha() -> str | None:
    """Best-effort provenance. Never fatal: the engine runs in trees with no git at all."""
    try:
        import subprocess
        sha = subprocess.run(["git", "-C", str(Path(__file__).parent), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=5)
        return sha.stdout.strip() or None if sha.returncode == 0 else None
    except Exception:
        return None


def build_run_metadata(*, run_id: str, run_as_of_ts: str, run_status: str, input_mode: str,
                       spec: CategorySpec, config: Any, snapshot_hash: str | None = None,
                       legacy_label: str | None = None, entry_point: str = "notebook",
                       rule_version: str | None = None,
                       duration_seconds: float | None = None) -> pd.DataFrame:
    """The one place `run_metadata` is built.

    It used to be a dict literal inside the notebook generator and absent entirely from
    the trousers CLI, which is exactly how two entry points of one engine drift: a column
    added for the notebook simply would not exist on a CLI run, and nothing would say so.
    Both entry points now call this, and a test asserts their column lists are identical.
    """
    return pd.DataFrame([{
        "RUN_ID": run_id,
        "RUN_AS_OF_TS": run_as_of_ts,
        "RUN_DATE": canonical_run_date(run_as_of_ts),
        "RULE_VERSION": rule_version or spec.rule_version,
        "RUN_STATUS": run_status,
        "INPUT_MODE": input_mode,
        "ENTRY_POINT": entry_point,
        "CATEGORY": spec.category,
        "SPEC_KEY": spec.key,
        "IDEAL_TABLE": spec.ideal_table,
        "FAMILY_POLICY": spec.family_policy,
        "LEGACY_LABEL": legacy_label,
        "SNAPSHOT_HASH": snapshot_hash,
        "CONFIG_JSON": json.dumps(getattr(config, "__dict__", config), default=list, sort_keys=True),
        "MANUAL_FRESHNESS_VERIFIED": os.getenv("BOTTOMWEAR_FRESHNESS_VERIFIED", "false").lower() == "true",
        # How this run reached Snowflake, if it did at all. Interactive runs are
        # externalbrowser SSO; an unattended CI run will be key-pair; a snapshot or
        # synthetic run authenticated against nothing and must not claim otherwise.
        "AUTH_METHOD": os.getenv("BOTTOMWEAR_AUTH_METHOD") or {
            "SNAPSHOT": "NONE_SNAPSHOT", "SYNTHETIC": "NONE_SYNTHETIC",
        }.get(input_mode, "EXTERNALBROWSER"),
        "ENGINE_GIT_SHA": _engine_git_sha(),
        "TRIGGER_SOURCE": os.getenv("BOTTOMWEAR_TRIGGER_SOURCE", "manual"),
        "CLIENT_RUN_TOKEN": os.getenv("CLIENT_RUN_TOKEN") or None,
        "DURATION_SECONDS": duration_seconds,
    }])

def write_legacy_outputs(result: EngineResult, output_directory: str | Path, run_ts,
                         label: str = "Denims_", spec: CategorySpec = JEANS) -> dict[str, Path]:
    """`run_ts` is a timestamp, not a preformatted string.

    Filenames take %d-%m-%y and the dashboard payload takes ISO, derived here from
    one value so the two can never disagree. Passing a string used to work and was
    ambiguous -- "03-09-26" is a date in two formats -- and the notebook and the CLI
    disagreed about which one it was.
    """
    if isinstance(run_ts, str):
        raise TypeError("write_legacy_outputs takes a timestamp, not a formatted date string: "
                        "pass pd.Timestamp.now(tz='Asia/Kolkata') so filename and data formats "
                        "are derived consistently.")
    file_date = legacy_file_date(run_ts)
    canonical = canonical_run_date(run_ts)
    out=Path(output_directory); out.mkdir(parents=True,exist_ok=True); paths={}
    legacy=build_legacy_frames(result)
    # global_ledger_remaining / store_level_fulfillment / unfulfilled_reasons carried no
    # category in their names and would have silently overwritten each other if a jeans
    # and a trousers run shared an output directory. spec.output_prefix is "" for jeans,
    # so every jeans filename below is byte-identical to what it has always been.
    # The two allocation files already carry the category word, so they take the prefix
    # in place of it rather than in front of it: jeans_allocation_* stays jeans_allocation_*,
    # trousers becomes Trousers_allocation_* -- never Trousers_jeans_allocation_*.
    p=spec.output_prefix; stem=p or "jeans_"
    paths["combined"]=out/f"{stem}allocation_loop1_and_loop2.csv"; legacy["legacy_combined"].to_csv(paths["combined"],index=False)
    paths["loop1"]=out/f"{stem}allocation_loop1_only.csv"; legacy["legacy_loop1"].to_csv(paths["loop1"],index=False)
    paths["residual"]=out/f"{p}global_ledger_remaining.csv"; legacy["legacy_residual"].to_csv(paths["residual"],index=False)
    paths["fulfilment"]=out/f"{p}store_level_fulfillment.csv"; legacy["legacy_fulfilment"].to_csv(paths["fulfilment"],index=False)
    paths["unfulfilled"]=out/f"{p}unfulfilled_reasons.csv"; legacy["legacy_unfulfilled"].to_csv(paths["unfulfilled"],index=False)
    paths["wms_order"]=out/f"wms_format - {label} - {file_date}.csv"; legacy["legacy_wms_order"].to_csv(paths["wms_order"],index=False)
    payload=legacy_dashboard_payload(result,canonical,spec); paths["dashboard"]=out/f"allocation_data_{spec.dashboard_key}.js"
    paths["dashboard"].write_text('window.ALLOCATION_DATA = window.ALLOCATION_DATA || {};\nwindow.ALLOCATION_DATA["'+spec.dashboard_key+'"] = '+json.dumps(payload,indent=2,default=str)+';\n',encoding="utf-8")
    paths["mapping_csv"]=out/f"Store wise mapping - {label} - {file_date}.csv"; legacy["legacy_mapping"].to_csv(paths["mapping_csv"],index=False)
    return paths
