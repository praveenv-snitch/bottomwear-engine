"""Store Health data builder — generates data.js (denims) and trousers_data.js (trousers).

Replaces the previous server.py, in which build_data and build_data_trousers were fully
copy-pasted, the full-size size predicate was hand-pasted ~18 times per builder, and the
store scope was hard-coded in four places. Every constant and every SQL fragment is now
defined once and parametrised by CategorySpec, so adding a depth tier is a one-element
change to DEPTH_TIERS rather than eight pasted SQL blocks per category.

Behaviour is intended to match the previous script exactly, with three deliberate changes:

1. Depth tiers now include >16, and every tier is measured on the SAME unit base as the
   full-size test itself -- the sum of the per-size columns -- instead of the aggregate
   INVENTORY + JIT_QTY columns. A diagnostic over all 68,898 in-scope OFFLINE_MASTER jeans
   rows found the two bases identical (180,277 units each, zero mismatched rows), so this
   changes no value today; it removes a definitional inconsistency that could diverge later
   and make a tier exceed the total it is a subset of.
2. A column that cannot be read emits None (rendered as an em dash), never a substitute
   value. The old code defaulted a missing depth tier to the total -- i.e. "100% of options
   are this deep" -- and a missing DEPTH to 1.0, which maximised ideal options.
3. Trousers now carries a minimum option count, read from offline_ideal_TROUSERS_v1.
4. Trousers now uses the same STORE_SCOPE / STORE_FIT_GRID as denims. The old trousers
   builder instead FULL OUTER JOINed FIT_TOTALS to the ideal table, so its store set was
   "whatever branch x fit pairs happened to exist" rather than the allocation estate.
   CONSEQUENCE: the trousers store count will change (the old build produced 123 stores,
   denims 126 on the same scope rule), because stores with BASE_STOCK = 0 are now excluded
   and every in-scope store now gets a complete set of fit rows. This is deliberate -- the
   two categories feeding one tab should not disagree about which stores exist -- but it is
   a real change in output, so diff the regenerated trousers_data.js before trusting it.

Credentials are read from snowflake_config.json (git-ignored), never inlined. Snowflake
access is read-only and uses a single connection attempt with no retry.
"""

import json
import math
import os
import warnings
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional

import numpy as np
import pandas as pd

# pandas warns that a raw DBAPI2 connection is "not tested" with read_sql. The Snowflake
# connector is a standard DBAPI2 object and this usage is what the previous builder used
# too; the warning is noise that buries real output, so it is silenced narrowly by message.
warnings.filterwarnings(
    "ignore",
    message="pandas only supports SQLAlchemy connectable",
    category=UserWarning,
)

HERE = os.path.dirname(os.path.abspath(__file__))

# ─────────────────────────── Configuration ───────────────────────────

# Depth tiers for full-size options, in units. Adding a tier here propagates to the SQL,
# the emitted JSON and the dashboard column set.
DEPTH_TIERS = (4, 8, 12, 16)

SIZES = ("XS", "S", "M", "L", "XL", "XXL")
CORE_SIZES = ("S", "M", "L", "XL")

# XXL's JIT counterpart is named 2XL in OFFLINE_MASTER.
JIT_COLUMN = {s: f"JIT_{'2XL' if s == 'XXL' else s}_UNITS" for s in SIZES}
PHYS_COLUMN = {s: f"{s}_UNITS" for s in SIZES}

# A full size option: at least 3 of the 4 core sizes AND at least 4 of the 6 total sizes.
MIN_CORE_SIZES = 3
MIN_TOTAL_SIZES = 4

# SKU groups excluded from every jeans/trousers metric (other categories sharing the table).
SKU_EXCLUSION_PREFIXES = (
    "4MBG", "4BRN", "4BPL", "4BTR", "4BCH", "4BJE", "4BJK", "4BSW", "4BHD",
    "4BOS", "4BSHS", "4BSFS", "4BSH", "4BBL", "4BCA", "4BSWT", "4BCD", "4BJO",
)
# Marketplace SKUs are excluded from jeans only, matching the previous script.
MARKETPLACE_PREFIX = "MP"

# Warehouses -- not stores at all, excluded outright at every layer (SQL, pandas, filters).
EXCLUDED_BRANCH_CODES = ("98", "76", "94", "133")

# "A+B" stores: a real store type, not excluded -- previously lumped into
# EXCLUDED_BRANCH_CODES alongside the warehouses above, which hid them from the dashboard
# entirely. They now appear like any other store, tagged via STORE_TYPE so they can be
# filtered on. 152 was never in the old exclusion list; it is included here because it is
# already a known A+B store (see STATE.md open decision 6 for its separate MOC-null gap).
AB_STORE_CODES = ("120", "123", "139", "157", "155", "154", "146", "104", "152")

SALES_WINDOWS = (7, 15, 30)
# Opportunity sales mix weights: recency-weighted 7/15/30 day blend. A business rule.
OPP_SALES_WEIGHTS = {7: 0.60, 15: 0.25, 30: 0.15}

# Long-tail categories: carried in the store, but not part of the apparel assortment the
# category mix plans against, so they are removed from every STORE-LEVEL denominator (total
# inventory and total sales). Leaving them in would dilute both the category's realised sales
# share and its realised inventory share -- Perfumes alone is ~5% of a store's L30 sales.
# Business decision (Kanishk, 2026-09-25): the seven named long-tail categories plus BELTS,
# which carries more inventory than SUNGLASSES. Small residual categories (Boxers, Pyjamas,
# Co-ords, Blazers, Chinos, blank) deliberately stay IN the store total.
# Kept byte-identical to bottomwear_v2_engine.LONGTAIL_CATEGORIES -- the engine and this
# builder must divide by the same store total or the dashboard stops previewing the engine.
# OFFLINE_MASTER.NEW_CATEGORY is free text and Title Cased, hence UPPER(TRIM(...)).
LONGTAIL_CATEGORIES = (
    "SUNGLASSES", "BAGS", "SHOES", "PERFUMES", "LUGGAGE", "INNER WEAR", "ACCESSORIES", "BELTS",
)

# Jeans fit taxonomy. BARREL is normalised but held out of every metric (business hold).
JEANS_FITS = (
    "BAGGY", "LOOSE", "FLARED", "CARROT", "SLIM",
    "BOOTCUT", "BALLOON", "SKINNY", "REGULAR", "STRAIGHT",
)
JEANS_EXCLUDED_FITS = ("BARREL", "OTHERS")
JEANS_CANONICAL_TOKENS = JEANS_FITS + ("BARREL",)

# Ordered: the first matching pattern wins, so more specific phrases come first.
JEANS_FIT_PATTERNS = (
    ("BAGGY",    ("SUPER BAGGY", "WIDE LEG", "BAGGY")),
    ("BARREL",   ("BARREL",)),
    ("LOOSE",    ("STRAIGHT LOOSE", "LOOSE")),
    ("FLARED",   ("FLARED",)),
    ("CARROT",   ("CARROT", "TAPERED", "TAPPERED")),
    ("SLIM",     ("CUSTOM SLIM", "SLIM")),
    ("BOOTCUT",  ("BOOTCUT",)),
    ("BALLOON",  ("SLOUCHY", "BALLOON")),
    ("SKINNY",   ("SKINNY",)),
    ("REGULAR",  ("REGULAR",)),
    ("STRAIGHT", ("STRAIGHT", "RELAXED", "COMFORT")),
)

# Trousers fit taxonomy -- aligned to the allocation engine's 7 fits (S2.5 item 3,
# Kanishk 2026-09-29). The engine is the source of truth; this is a SQL port of
# bottomwear_v2_engine.TROUSERS_FIT_PATTERNS, not an import.
#
# What this replaced, and why: TROUSERS_FIT_MAP was a 6-fit EXACT-value lookup ending in
# ELSE 'STRAIGHT FIT'. It folded BELLBOTTOM into BAGGY, sent BALLOON to CARROT, and had no
# entry at all for "Tapered Fit" (7 SKUs / 642 units) or "Custom Relaxed Fit" (7 SKUs /
# 510 units) -- both fell through to STRAIGHT. That ELSE was the real defect: silently
# absorbing an unmapped value into the largest fit is exactly what the engine forbids
# (its unmapped_fit_fallback is OTHERS, quarantined), and it made every future unlisted
# value invisible.
#
# Matching is padded LIKE '% WORD %' on the tokenised value, NOT REGEXP_LIKE: Snowflake's
# REGEXP_LIKE is full-match only and \b there is a backspace character, not a word
# boundary. The engine's bounded fuzzy pass is deliberately NOT ported -- it exists for
# free-text source typos and is last-resort; the dashboard showing a typo as OTHERS is
# correct and visible.
TROUSERS_FITS = (
    "BELLBOTTOM FIT", "CUSTOM FIT", "BAGGY FIT", "CARROT FIT",
    "LOOSE FIT", "SLIM FIT", "STRAIGHT FIT",
)
TROUSERS_EXCLUDED_FITS = ("OTHERS",)
TROUSERS_CANONICAL_TOKENS = TROUSERS_FITS

# Ordered; first match wins. The order is load-bearing and mirrors the engine exactly:
#   BELLBOTTOM before BAGGY -- "BELL BOTTOM BAGGY" is a bellbottom.
#   CUSTOM before everything -- CUSTOM STRAIGHT / CUSTOM REGULAR are CUSTOM, not STRAIGHT.
#   LOOSE takes WIDE LEG for trousers; jeans sends WIDE LEG to BAGGY. Same raw string,
#   different destination per category.
TROUSERS_FIT_PATTERNS = (
    ("BELLBOTTOM FIT", ("BELL BOTTOM", "BELLBOTTOM")),
    ("CUSTOM FIT",     ("CUSTOM",)),
    ("BAGGY FIT",      ("BAGGY", "BALLOON")),
    ("CARROT FIT",     ("CARROT", "TAPERED", "TAPPERED")),
    ("LOOSE FIT",      ("WIDE LEG", "LOOSE", "WIDE")),
    ("SLIM FIT",       ("SLIM",)),
    ("STRAIGHT FIT",   ("STRAIGHT", "RELAXED", "REGULAR", "COMFORT")),
)


# ─────────────────────────── SQL fragment builders ───────────────────────────


def _quote_list(values) -> str:
    return ", ".join("'" + str(v).replace("'", "''") + "'" for v in values)


def sku_exclusion_clause(alias: str = "OM", include_marketplace: bool = True) -> str:
    """The SKU groups excluded from every metric, as a single boolean expression.

    Previously re-pasted at ~18 call sites per builder, which is how the duplicated OR
    clause at old server.py:363 crept in.
    """
    prefixes = list(SKU_EXCLUSION_PREFIXES)
    if include_marketplace:
        prefixes.append(MARKETPLACE_PREFIX)
    return " OR ".join(f"UPPER({alias}.SKU_GROUP) LIKE '{p}%'" for p in prefixes)


def _size_present(size: str, alias: str, include_jit: bool) -> str:
    phys = f"COALESCE({alias}.{PHYS_COLUMN[size]},0)"
    if not include_jit:
        return f"({phys} > 0)"
    return f"({phys} + COALESCE({alias}.{JIT_COLUMN[size]},0) > 0)"


def full_size_predicate(alias: str = "OM", include_jit: bool = True) -> str:
    """At least 3 of 4 core sizes and 4 of 6 total sizes carry stock.

    include_jit=True counts physical + JIT units (a size JIT will deliver counts as present);
    include_jit=False is the physical-only variant used for the in-hand bucket.
    """
    core = " + ".join(f"IFF({_size_present(s, alias, include_jit)}, 1, 0)" for s in CORE_SIZES)
    total = " + ".join(f"IFF({_size_present(s, alias, include_jit)}, 1, 0)" for s in SIZES)
    return f"(({core}) >= {MIN_CORE_SIZES} AND ({total}) >= {MIN_TOTAL_SIZES})"


def size_units_expr(alias: str = "OM", include_jit: bool = True, physical: bool = True) -> str:
    """Units summed from the per-size columns.

    This is the unit base for every depth tier, matching the base the full-size test uses.
    The previous script measured tiers on the aggregate INVENTORY / JIT_QTY columns instead.
    """
    parts = []
    if physical:
        parts += [f"COALESCE({alias}.{PHYS_COLUMN[s]},0)" for s in SIZES]
    if include_jit:
        parts += [f"COALESCE({alias}.{JIT_COLUMN[s]},0)" for s in SIZES]
    return " + ".join(parts)


def _guard(expr: str, condition: str) -> str:
    return f"CASE WHEN {condition} THEN {expr} ELSE 0 END"


def fit_totals_metrics(spec: "CategorySpec") -> str:
    """Every per store-fit aggregate, generated once per metric instead of hand-pasted.

    Plus-size and marketplace SKUs are excluded here unconditionally, for both categories --
    every fit/category-scoped metric this builder emits is fit-level (numerator AND
    denominator category-scoped), so both sides must exclude them. `spec.exclude_marketplace`
    is deliberately NOT read here any more: it still exists on CategorySpec purely for
    build_warehouse_query's own, unrelated Warehouse Totals panel filter.
    """
    excl = sku_exclusion_clause("OM", include_marketplace=True)
    not_excluded = f"NOT ({excl})"

    fs_jit = full_size_predicate("OM", include_jit=True)
    fs_phys = full_size_predicate("OM", include_jit=False)
    units_all = size_units_expr("OM", include_jit=True, physical=True)
    units_phys = size_units_expr("OM", include_jit=False, physical=True)

    lines: List[str] = []

    for window in SALES_WINDOWS:
        lines.append(
            f"SUM({_guard(f'COALESCE(OM.SALES_LAST_{window}_DAYS,0)', not_excluded)}) AS FIT_SALES_{window}D"
        )

    # An option counts as present when it holds any stock. No size test here.
    lines.append(
        f"COUNT_IF((COALESCE(OM.INVENTORY,0)+COALESCE(OM.JIT_QTY,0) > 0) AND {not_excluded})"
        " AS CURRENT_OPTIONS"
    )

    # Inventory in units.
    lines.append(f"SUM({_guard(units_all, not_excluded)}) AS FIT_CURRENT_INV_STD")
    lines.append(
        f"SUM({_guard(units_all, f'{not_excluded} AND {fs_jit}')}) AS FIT_FULL_SIZE_INV_STD"
    )
    for tier in DEPTH_TIERS:
        cond = f"{not_excluded} AND {fs_jit} AND ({units_all}) > {tier}"
        lines.append(f"SUM({_guard(units_all, cond)}) AS FIT_FULL_SIZE_INV_STD_GT{tier}")

    # In-hand inventory counts physical units only, over the JIT-inclusive full-size set.
    lines.append(
        f"SUM({_guard(units_phys, f'{not_excluded} AND {fs_jit}')}) AS FIT_ATHOME_FULL_SIZE_INV_STD"
    )
    # Fresh: full size, but nothing physically in store yet.
    lines.append(
        f"SUM({_guard(units_all, f'{not_excluded} AND {fs_jit} AND COALESCE(OM.INVENTORY,0) = 0')})"
        " AS FIT_FRESH_FULL_SIZE_INV_STD"
    )

    # Option counts, per bucket and per depth tier.
    buckets = (
        ("ACTUAL", fs_jit, units_all, None),
        ("PHYSICAL", fs_phys, units_phys, None),
        ("FRESH", fs_jit, units_all, "COALESCE(OM.INVENTORY,0) = 0"),
    )
    for name, predicate, units, extra in buckets:
        base = f"{not_excluded} AND {predicate}"
        if extra:
            base = f"{base} AND {extra}"
        lines.append(f"COUNT_IF({base}) AS {name}_FULL_OPTIONS")
        for tier in DEPTH_TIERS:
            lines.append(
                f"COUNT_IF({base} AND ({units}) > {tier}) AS {name}_FULL_OPTIONS_GT{tier}"
            )

    return ",\n            ".join(lines)


def outer_select_metrics() -> str:
    """The metric columns on the outer SELECT, COALESCEd to 0 where a zero is meaningful.

    A store-fit with no rows genuinely has zero options, so 0 is correct here. This is
    distinct from a missing COLUMN, which is handled in Python by _opt_int.
    """
    names = [
        "CURRENT_OPTIONS",
        "FIT_CURRENT_INV_STD",
        "FIT_FULL_SIZE_INV_STD",
        "FIT_ATHOME_FULL_SIZE_INV_STD",
        "FIT_FRESH_FULL_SIZE_INV_STD",
    ]
    names += [f"FIT_FULL_SIZE_INV_STD_GT{t}" for t in DEPTH_TIERS]
    for bucket in ("ACTUAL", "PHYSICAL", "FRESH"):
        names.append(f"{bucket}_FULL_OPTIONS")
        names += [f"{bucket}_FULL_OPTIONS_GT{t}" for t in DEPTH_TIERS]
    for window in SALES_WINDOWS:
        names.append(f"FIT_SALES_{window}D")
    return ",\n        ".join(f"COALESCE(F.{n}, 0) AS {n}" for n in names)


def fit_case(canonical_tokens, patterns, token_col: str = "FIT_TOKEN",
             padded_col: str = "PADDED_TOKEN") -> str:
    """Normalise a free-text fit into a category's canonical taxonomy.

    One builder for both categories. An already-canonical token passes through; otherwise
    the first matching pattern wins; anything unmatched becomes OTHERS and is quarantined.
    OTHERS is never silently folded into a real fit.
    """
    lines = [f"WHEN {token_col} IN ({_quote_list(canonical_tokens)}) THEN {token_col}"]
    for canonical, phrases in patterns:
        tests = " OR ".join(f"{padded_col} LIKE '% {p} %'" for p in phrases)
        lines.append(f"WHEN {tests} THEN '{canonical}'")
    body = "\n                    ".join(lines)
    return f"CASE\n                    {body}\n                    ELSE 'OTHERS'\n                END"


def jeans_fit_case(token_col: str = "FIT_TOKEN", padded_col: str = "PADDED_TOKEN") -> str:
    """Normalises a free-text jeans fit into the canonical taxonomy."""
    return fit_case(JEANS_CANONICAL_TOKENS, JEANS_FIT_PATTERNS, token_col, padded_col)


def trousers_fit_case(token_col: str = "FIT_TOKEN", padded_col: str = "PADDED_TOKEN") -> str:
    """Normalises a free-text trousers fit into the engine's 7-fit taxonomy."""
    return fit_case(TROUSERS_CANONICAL_TOKENS, TROUSERS_FIT_PATTERNS, token_col, padded_col)


def _tokenise(expr: str) -> str:
    return f"REGEXP_REPLACE(UPPER(TRIM({expr})), '[^A-Z0-9]+', ' ')"


# ─────────────────────────── Category specification ───────────────────────────


@dataclass
class CategorySpec:
    key: str                      # 'denims' | 'trousers'
    category: str                 # OFFLINE_MASTER NEW_CATEGORY value
    ideal_table: str
    fits: tuple
    output_file: str
    global_name: str              # the const emitted into the .js file
    exclude_marketplace: bool = True
    excluded_fits: tuple = ()
    # Fits normalised and counted but held out of store-facing rows (jeans: BARREL).
    # OTHERS must still flow into FIT_TOTALS so the category total is the true total.
    held_fits: tuple = ()
    # The category's canonical tokens and ordered patterns, used by fit_case.
    canonical_tokens: tuple = ()
    fit_patterns: tuple = ()
    # Jeans normalises free text; trousers maps exact values.
    tokenise_fits: bool = True
    ideal_has_options_column: bool = True
    ideal_options_column: str = '"JEANS OPTIONS"'
    warehouse_category: Optional[str] = None


DENIMS = CategorySpec(
    key="denims",
    category="JEANS",
    ideal_table="SNITCH_DB.MAPLEMONK.GS__IDEAL_JEANS_V2",
    fits=JEANS_FITS,
    output_file="data.js",
    global_name="STORE_HEALTH_DATA_DENIMS",
    exclude_marketplace=True,
    excluded_fits=JEANS_EXCLUDED_FITS,
    held_fits=("BARREL",),
    canonical_tokens=JEANS_CANONICAL_TOKENS,
    fit_patterns=JEANS_FIT_PATTERNS,
    tokenise_fits=True,
    ideal_has_options_column=True,
    warehouse_category="JEANS",
)

TROUSERS = CategorySpec(
    key="trousers",
    category="TROUSERS",
    ideal_table="SNITCH_DB.MAPLEMONK.OFFLINE_IDEAL_TROUSERS_V1",
    fits=TROUSERS_FITS,
    output_file="trousers_data.js",
    global_name="STORE_HEALTH_DATA_TROUSERS",
    # S2.5 item 1 (2026-09-29): was False, preserving the previous trousers builder. The
    # divergence was never intentional -- jeans has always excluded MP here. This field is
    # read ONLY by build_warehouse_query's Warehouse Totals panel; fit_totals_metrics
    # excludes MP unconditionally for both categories, so nothing else moves.
    exclude_marketplace=True,
    excluded_fits=TROUSERS_EXCLUDED_FITS,
    # No trousers fit is held: all 7 are active (engine decision D14).
    held_fits=(),
    canonical_tokens=TROUSERS_CANONICAL_TOKENS,
    fit_patterns=TROUSERS_FIT_PATTERNS,
    # S2.5 item 3: trousers now tokenises and pattern-matches like jeans, instead of the
    # old exact-value lookup with its ELSE 'STRAIGHT FIT' fallback.
    tokenise_fits=True,
    # Added: the trousers ideal table carries a "JEANS OPTIONS" column despite the name.
    ideal_has_options_column=True,
    warehouse_category="TROUSERS",
)


# ─────────────────────────── Query assembly ───────────────────────────


def build_store_query(spec: CategorySpec) -> str:
    excl_branches = _quote_list(EXCLUDED_BRANCH_CODES)
    longtail_categories = _quote_list(LONGTAIL_CATEGORIES)
    # Rendered as the last column of the ideal SELECT, so it carries its own leading comma
    # rather than a trailing one (which would leave a dangling comma before FROM).
    options_col = (
        f",\n            {spec.ideal_options_column} AS IDEAL_OPTIONS"
        if spec.ideal_has_options_column else ""
    )
    options_passthrough = ", IDEAL_OPTIONS" if spec.ideal_has_options_column else ""

    if spec.tokenise_fits:
        ideal_cte = f"""
    ideal_tok AS (
        SELECT
            "BRANCH CODE" AS BRANCH_CODE,
            STORE,
            "CAT MIX" AS CAT_MIX,
            {_tokenise('META1')} AS FIT_TOKEN,
            ' ' || {_tokenise('META1')} || ' ' AS PADDED_TOKEN,
            "META MIX" AS META_MIX,
            DEPTH{options_col}
        FROM {spec.ideal_table}
    ),
    ideal_raw AS (
        SELECT DISTINCT
            BRANCH_CODE, STORE, CAT_MIX,
            {fit_case(spec.canonical_tokens, spec.fit_patterns)} AS META1,
            META_MIX, DEPTH{options_passthrough}
        FROM ideal_tok
    ),
    ideal AS (
        SELECT * FROM ideal_raw
        WHERE META1 NOT IN ({_quote_list(spec.excluded_fits)})
    ),"""
        metafields_cte = f"""
    METAFIELDS_TOK AS (
        SELECT SKU_GROUP,
            {_tokenise('FIT')} AS FIT_TOKEN,
            ' ' || {_tokenise('FIT')} || ' ' AS PADDED_TOKEN
        FROM SNITCH_DB.MAPLEMONK.METAFIELDS_DATA
        WHERE UPPER(CATEGORY) = '{spec.category}'
    ),
    METAFIELDS_RAW AS (
        SELECT SKU_GROUP, MAX({fit_case(spec.canonical_tokens, spec.fit_patterns)}) AS META1
        FROM METAFIELDS_TOK
        GROUP BY SKU_GROUP
    ),
    METAFIELDS_STD AS (
        SELECT SKU_GROUP, META1 FROM METAFIELDS_RAW
        -- Deliberately spec.held_fits, NOT spec.excluded_fits -- OTHERS must flow into
        -- FIT_TOTALS so CATEGORY_FIT_TOTALS' sum is the true category total. OTHERS is
        -- never surfaced as a store-facing fit row (see OTHERS_TOTALS below). This branch
        -- used to run for jeans only and hardcoded 'BARREL'; trousers tokenises too as of
        -- S2.5, and holds nothing, so the filter is now spec-driven.
        WHERE META1 NOT IN ({_quote_list(spec.held_fits) if spec.held_fits else "''"})
    ),"""
    else:
        ideal_cte = f"""
    ideal AS (
        SELECT DISTINCT
            "BRANCH CODE" AS BRANCH_CODE,
            STORE,
            "CAT MIX" AS CAT_MIX,
            META1,
            "META MIX" AS META_MIX,
            DEPTH{options_col}
        FROM {spec.ideal_table}
    ),"""
        metafields_cte = f"""
    METAFIELDS_STD AS (
        SELECT SKU_GROUP, MAX({trousers_fit_case('FIT')}) AS META1
        FROM SNITCH_DB.MAPLEMONK.METAFIELDS_DATA
        WHERE UPPER(CATEGORY) = '{spec.category}'
        GROUP BY SKU_GROUP
    ),"""

    moc_cte = ""
    moc_select = "NULL AS MOC"
    moc_join = ""
    if spec.ideal_has_options_column:
        moc_cte = """
    MOC_MAP AS (
        SELECT BRANCH_CODE, MAX(IDEAL_OPTIONS) AS MOC FROM ideal GROUP BY 1
    ),"""
        moc_select = "MM.MOC AS MOC"
        moc_join = "    LEFT JOIN MOC_MAP MM ON G.BRANCH_CODE = MM.BRANCH_CODE"

    # DEPTH is a store-level constant repeated on every fit row in the ideal table (same
    # reasoning as MOC_MAP above), pulled out once per branch rather than read per fit.
    depth_cte = """
    DEPTH_MAP AS (
        SELECT BRANCH_CODE, MAX(DEPTH) AS STORE_DEPTH FROM ideal GROUP BY 1
    ),"""
    depth_join = "    LEFT JOIN DEPTH_MAP DM ON G.BRANCH_CODE = DM.BRANCH_CODE"

    sales_store = ",\n            ".join(
        f"SUM(COALESCE(SALES_LAST_{w}_DAYS, 0)) AS STORE_TOTAL_SALES_{w}D" for w in SALES_WINDOWS
    )
    # Store-level denominator: whole store, every category, never SKU-excluded (rule: a
    # store-level metric's denominator is a genuine store total).
    sales_passthrough = "\n        ".join(
        f"COALESCE(ST.STORE_TOTAL_SALES_{w}D, 0) AS STORE_TOTAL_SALES_{w}D,"
        for w in SALES_WINDOWS
    )
    cat_fit_totals_sums = ",\n            ".join(
        f"SUM(FIT_SALES_{w}D) AS CAT_SALES_{w}D_GUARDED" for w in SALES_WINDOWS
    )
    cat_fit_totals_passthrough = ",\n        ".join(
        f"COALESCE(CFT.CAT_SALES_{w}D_GUARDED, 0) AS CAT_SALES_{w}D_GUARDED" for w in SALES_WINDOWS
    )

    return f"""
    WITH{ideal_cte}
    STORE_MAP AS (
        SELECT DISTINCT
            BRANCH_CODE,
            BRANCH_NAME AS STORE_NAME,
            CLUSTER AS CLUSTER_NAME,
            CLUSTER_POC
        FROM SNITCH_DB.MAPLEMONK.STORE_CATEGORY_DELTA
    ),
    BASE_STOCK_MAP AS (
        SELECT BRANCH_CODE, MAX(BASE_STOCK) AS BASE_STOCK
        FROM SNITCH_DB.MAPLEMONK.OFFLINE_MASTER GROUP BY 1
    ),{moc_cte}{depth_cte}
    ACTIVE_FITS AS (
        SELECT COLUMN1 AS FIT_NAME FROM VALUES {_quote_list_rows(spec.fits)}
    ),
    STORE_SCOPE AS (
        SELECT BRANCH_CODE FROM BASE_STOCK_MAP
        WHERE BASE_STOCK > 0 AND BRANCH_CODE NOT IN ({excl_branches})
    ),
    STORE_FIT_GRID AS (
        SELECT S.BRANCH_CODE, AF.FIT_NAME
        FROM STORE_SCOPE S CROSS JOIN ACTIVE_FITS AF
    ),{metafields_cte}
    -- Store-level denominators. Every category the store carries EXCEPT long tail (see
    -- LONGTAIL_CATEGORIES), and deliberately no SKU exclusion: the standing rule is that a
    -- store-level denominator is a genuine store total, so plus-size and MP stay in here even
    -- though they are excluded from every numerator. Only long tail is removed, because it is
    -- not part of the assortment the category mix plans against.
    STORE_TOTALS AS (
        SELECT
            BRANCH_CODE,
            {sales_store},
            SUM(COALESCE(INVENTORY, 0) + COALESCE(JIT_QTY, 0)) AS STORE_TOTAL_INV
        FROM SNITCH_DB.MAPLEMONK.OFFLINE_MASTER
        WHERE UPPER(TRIM(NEW_CATEGORY)) NOT IN ({longtail_categories})
        GROUP BY 1
    ),
    FIT_TOTALS AS (
        SELECT
            OM.BRANCH_CODE,
            COALESCE(UPPER(TRIM(MS.META1)),'N/A') AS FIT,
            {fit_totals_metrics(spec)}
        FROM SNITCH_DB.MAPLEMONK.OFFLINE_MASTER OM
        INNER JOIN METAFIELDS_STD MS ON UPPER(OM.SKU_GROUP) = UPPER(MS.SKU_GROUP)
        WHERE UPPER(OM.NEW_CATEGORY) = '{spec.category}'
        GROUP BY 1, 2
    ),
    -- The true category total: every fit FIT_TOTALS produced for this branch, including
    -- OTHERS (jeans -- see METAFIELDS_STD above). Already plus+MP excluded, since every
    -- FIT_TOTALS column is. This is what makes the fit-level %s and Delta/Gap Mix reconcile.
    CATEGORY_FIT_TOTALS AS (
        SELECT
            BRANCH_CODE,
            SUM(FIT_CURRENT_INV_STD)   AS CAT_CURRENT_INV_GUARDED,
            SUM(FIT_FULL_SIZE_INV_STD) AS CAT_FULL_SIZE_INV_GUARDED,
            {cat_fit_totals_sums}
        FROM FIT_TOTALS
        GROUP BY 1
    ),
    -- OTHERS is never a displayed fit row -- read only for the Data Quality drawer, to
    -- surface stores with real unmapped-fit inventory/sales without adding an always-zero
    -- 11th row to every store's fit list.
    OTHERS_TOTALS AS (
        SELECT
            BRANCH_CODE,
            FIT_CURRENT_INV_STD AS OTHERS_CURRENT_INV,
            FIT_FULL_SIZE_INV_STD AS OTHERS_FULL_SIZE_INV,
            FIT_SALES_30D AS OTHERS_SALES_30D
        FROM FIT_TOTALS
        WHERE FIT = 'OTHERS'
    )
    SELECT
        G.BRANCH_CODE,
        SM.STORE_NAME,
        SM.CLUSTER_NAME,
        SM.CLUSTER_POC AS POC,
        G.FIT_NAME AS FIT,
        {outer_select_metrics()},
        I.CAT_MIX, I.META_MIX, I.DEPTH,
        COALESCE(BST.BASE_STOCK, 0) AS BASE_STOCK,
        {moc_select},
        DM.STORE_DEPTH,
        {sales_passthrough}
        COALESCE(ST.STORE_TOTAL_INV, 0) AS STORE_TOTAL_INV,
        COALESCE(CFT.CAT_CURRENT_INV_GUARDED, 0) AS CAT_CURRENT_INV_GUARDED,
        COALESCE(CFT.CAT_FULL_SIZE_INV_GUARDED, 0) AS CAT_FULL_SIZE_INV_GUARDED,
        {cat_fit_totals_passthrough},
        OT.OTHERS_CURRENT_INV, OT.OTHERS_FULL_SIZE_INV, OT.OTHERS_SALES_30D
    FROM STORE_FIT_GRID G
    LEFT JOIN FIT_TOTALS F
        ON G.BRANCH_CODE = F.BRANCH_CODE AND G.FIT_NAME = UPPER(F.FIT)
    LEFT JOIN ideal I
        ON G.BRANCH_CODE = I.BRANCH_CODE AND G.FIT_NAME = UPPER(I.META1)
    LEFT JOIN STORE_TOTALS ST ON G.BRANCH_CODE = ST.BRANCH_CODE
    LEFT JOIN CATEGORY_FIT_TOTALS CFT ON G.BRANCH_CODE = CFT.BRANCH_CODE
    LEFT JOIN OTHERS_TOTALS OT ON G.BRANCH_CODE = OT.BRANCH_CODE
    LEFT JOIN STORE_MAP SM ON G.BRANCH_CODE = SM.BRANCH_CODE
    LEFT JOIN BASE_STOCK_MAP BST ON G.BRANCH_CODE = BST.BRANCH_CODE
{depth_join}
{moc_join}
    """


def _quote_list_rows(values) -> str:
    return ", ".join(f"('{v}')" for v in values)


def build_warehouse_query(spec: CategorySpec) -> str:
    if spec.tokenise_fits:
        classify = fit_case(spec.canonical_tokens, spec.fit_patterns)
        where_fit = f"WHERE STD_FIT NOT IN ({_quote_list(spec.excluded_fits)})"
        tok = f"""
            {_tokenise('FIT')} AS FIT_TOKEN,
            ' ' || {_tokenise('FIT')} || ' ' AS PADDED_TOKEN,"""
    else:
        classify = trousers_fit_case("FIT")
        where_fit = ""
        tok = ""

    marketplace_filter = (
        f"AND NOT UPPER(SKU_GROUP) LIKE '{MARKETPLACE_PREFIX}%'"
        if spec.exclude_marketplace else ""
    )

    return f"""
    WITH RAW_WH_TOK AS (
        SELECT
            WAREHOUSE_LOCATION AS WAREHOUSE,{tok}
            FIT,
            SKU_GROUP,
            FULL_SIZE_OPTIONS
        FROM SNITCH_DB.MAPLEMONK.AV_MASTER_HTMBASE
        WHERE UPPER(CATEGORY) = '{spec.warehouse_category}'
          {marketplace_filter}
    ),
    RAW_WH_CLASSIFIED AS (
        SELECT WAREHOUSE, {classify} AS STD_FIT, SKU_GROUP, FULL_SIZE_OPTIONS
        FROM RAW_WH_TOK
    ),
    RAW_WH AS (
        SELECT WAREHOUSE, STD_FIT, SKU_GROUP, MAX(FULL_SIZE_OPTIONS) AS FULL_SIZE_OPTIONS
        FROM RAW_WH_CLASSIFIED
        {where_fit}
        GROUP BY 1, 2, SKU_GROUP
    )
    SELECT
        WAREHOUSE,
        STD_FIT AS FIT,
        COUNT(DISTINCT SKU_GROUP) AS TOTAL_STYLES,
        COUNT(DISTINCT CASE WHEN FULL_SIZE_OPTIONS > 5 THEN SKU_GROUP END) AS FULL_OPTS_GT_5,
        COUNT(DISTINCT CASE WHEN FULL_SIZE_OPTIONS BETWEEN 1 AND 5 THEN SKU_GROUP END) AS FULL_OPTS_1_5,
        COUNT(DISTINCT CASE WHEN FULL_SIZE_OPTIONS = 0 THEN SKU_GROUP END) AS CUT_STYLES
    FROM RAW_WH
    GROUP BY 1, 2
    """


FILTERS_QUERY = f"""
    SELECT DISTINCT BRANCH_NAME, CLUSTER, CLUSTER_POC
    FROM SNITCH_DB.MAPLEMONK.STORE_CATEGORY_DELTA
    WHERE CLUSTER IS NOT NULL AND BRANCH_NAME IS NOT NULL
      AND BRANCH_CODE NOT IN ({_quote_list(EXCLUDED_BRANCH_CODES)})
"""


# ─────────────────────────── Connection ───────────────────────────


# Vendored from bottomwear_v2_io.py's load_snowflake_settings/SNOWFLAKE_SETTING_ENV, because
# this repo (Cloudflare Workers deploy target) no longer sits next to the engine's Code files/
# directory in CI -- a GitHub Actions checkout only has this repo, not the sibling engine repo.
# Keep this in sync with bottomwear_v2_io.py if that loader's logic changes; do not let the two
# diverge on what counts as an "approved" Snowflake setting.
SNOWFLAKE_SETTING_ENV = {
    "user": "SNOWFLAKE_USER", "account": "SNOWFLAKE_ACCOUNT",
    "warehouse": "SNOWFLAKE_WAREHOUSE", "database": "SNOWFLAKE_DATABASE",
    "schema": "SNOWFLAKE_SCHEMA", "role": "SNOWFLAKE_ROLE",
    "password": "SNOWFLAKE_PASSWORD", "authenticator": "SNOWFLAKE_AUTHENTICATOR",
}


def _load_snowflake_settings(config_path):
    """Local JSON profile (if present), then environment-variable overrides.

    In CI there is no config file at all -- every setting comes from a GitHub Actions
    secret exported as an env var, which is exactly what this function already supports.
    """
    settings = {}
    if config_path and os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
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
            + ". Set them via snowflake_config.json (local) or environment variables (CI)."
        )
    allowed = set(SNOWFLAKE_SETTING_ENV) | {"login_timeout", "network_timeout"}
    return {key: value for key, value in settings.items() if key in allowed}


def _load_private_key_bytes():
    """DER-encoded PKCS8 bytes for key-pair auth, built from SNOWFLAKE_PRIVATE_KEY (the raw
    PEM text, optionally passphrase-protected via SNOWFLAKE_PRIVATE_KEY_PASSPHRASE).

    Returns None if that env var isn't set, so password/externalbrowser auth via
    _load_snowflake_settings above still works completely unchanged for local runs.
    snowflake.connector.connect() wants the key as decoded DER bytes, not raw PEM text, so
    this does the PEM-parse -> DER-serialize step the connector itself doesn't do for you.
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


def get_snowflake_conn():
    """One connection attempt, no retry, read-only.

    Locally: credentials come from snowflake_config.json (git-ignored), same shared file the
    engine uses, one directory above this repo -- unchanged from before.
    In CI: that path doesn't exist on the runner (only this repo is checked out), so every
    setting comes from environment variables (GitHub Actions secrets) instead -- see
    SNOWFLAKE_SETTING_ENV above. The CI service account uses key-pair auth (no Duo): if
    SNOWFLAKE_PRIVATE_KEY is set, it takes over from any password/authenticator setting.
    No path ever inlines a secret into this source file.
    """
    import snowflake.connector

    config_path = os.path.abspath(os.path.join(HERE, "..", "snowflake_config.json"))
    settings = _load_snowflake_settings(config_path)

    private_key_bytes = _load_private_key_bytes()
    if private_key_bytes:
        settings["private_key"] = private_key_bytes
        settings.pop("password", None)
        settings.pop("authenticator", None)

    # One attempt, no retry. A failure here is surfaced, not retried -- repeated attempts
    # mean repeated Duo pushes (not applicable to the CI service account, but still the rule).
    return snowflake.connector.connect(**settings)


# ─────────────────────────── Value coercion ───────────────────────────


def _opt_num(row, column):
    """float(row[column]) or None. A missing column is never given a stand-in value."""
    if column not in row.index:
        return None
    value = row[column]
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _opt_int(row, column):
    value = _opt_num(row, column)
    return None if value is None else int(value)


def _req_int(row, column):
    """For columns COALESCEd to 0 in SQL, where a zero is a real zero."""
    value = _opt_num(row, column)
    return 0 if value is None else int(value)


# ─────────────────────────── Build ───────────────────────────


def build_category(spec: CategorySpec, conn=None) -> Optional[dict]:
    should_close = False
    if conn is None:
        print(f"Connecting to Snowflake for {spec.key}... (may trigger a Duo push)")
        conn = get_snowflake_conn()
        should_close = True
    else:
        print(f"Fetching {spec.key} data using the active connection...")

    try:
        df = pd.read_sql(build_store_query(spec), conn)
        df_wh = pd.read_sql(build_warehouse_query(spec), conn)
        df_filters = pd.read_sql(FILTERS_QUERY, conn)
    finally:
        if should_close:
            try:
                conn.close()
            except Exception:
                pass

    duplicate_columns = df.columns[df.columns.duplicated()].unique().tolist()
    if duplicate_columns:
        raise RuntimeError(
            f"{spec.key}: the query returned duplicate column(s) {duplicate_columns}. "
            "A duplicated label makes df[col] a DataFrame, which silently breaks every "
            "mix calculation. Fix the SELECT rather than de-duplicating here."
        )

    print(f"Processing {spec.key} locally ({len(df)} store-fit rows)...")

    df = df[~df["BRANCH_CODE"].astype(str).str.strip().isin(EXCLUDED_BRANCH_CODES)].copy()

    for col in ("CAT_MIX", "META_MIX", "DEPTH", "BASE_STOCK", "MOC", "STORE_DEPTH"):
        if col in df.columns:
            if df[col].dtype == object:
                df[col] = (df[col].astype(str)
                           .str.replace("%", "", regex=False)
                           .str.replace(",", "", regex=False))
            df[col] = pd.to_numeric(df[col], errors="coerce")

    # CAT_MIX_RAW / META_MIX_RAW keep the genuine null vs. zero distinction for the
    # data-quality disclaimer: a store-fit with no matching row in the ideal table (no CAT
    # MIX / META MIX at all) is null here, while a fit the ideal table deliberately assigns
    # 0% (e.g. "we don't want this fit stocked here") stays a real 0 -- the two must not be
    # conflated. CAT_MIX and META_MIX are then filled to 0.0 as before, unchanged, because
    # every existing calculation (GAP_MIX, DELTA, the ideal-options ceiling formula) still
    # needs a number to compute with and must keep producing the same values it always has.
    df["CAT_MIX_RAW"] = df["CAT_MIX"]
    df["META_MIX_RAW"] = df["META_MIX"]

    # Only genuinely absent mix values fill to zero. DEPTH, MOC and STORE_DEPTH are
    # deliberately left as NaN so an unknown stays unknown rather than becoming a plausible
    # number.
    df.fillna({
        "CAT_MIX": 0.0, "META_MIX": 0.0, "BASE_STOCK": 0.0,
        "STORE_NAME": "Unknown", "CLUSTER_NAME": "Unknown", "POC": "Unknown",
    }, inplace=True)

    def _mix(numerator, denominator):
        return np.where(df[denominator] > 0, df[numerator] / df[denominator], 0)

    # CAT_SALES_{w}D_GUARDED (from CATEGORY_FIT_TOTALS) is already plus+MP excluded and
    # includes the OTHERS bucket -- the true category total. STORE_TOTAL_SALES_{w}D stays
    # unguarded (store-level denominator rule).
    for w in SALES_WINDOWS:
        df[f"FIT_SALES_MIX_{w}D"] = _mix(f"FIT_SALES_{w}D", f"CAT_SALES_{w}D_GUARDED")
        df[f"CAT_SALES_MIX_{w}D"] = _mix(f"CAT_SALES_{w}D_GUARDED", f"STORE_TOTAL_SALES_{w}D")

    df["OPP_SALES_MIX_FIT"] = sum(
        df[f"FIT_SALES_MIX_{w}D"] * OPP_SALES_WEIGHTS[w] for w in SALES_WINDOWS
    )
    df["OPP_SALES_MIX_CAT"] = sum(
        df[f"CAT_SALES_MIX_{w}D"] * OPP_SALES_WEIGHTS[w] for w in SALES_WINDOWS
    )

    # Delta/Gap Mix compare the ideal target against FULL-SIZE inventory share, not current
    # (raw) inventory share -- matches the allocation engine's FULL_OPTION_INV_MIX.
    #
    # CAT_FULL_SIZE_INV_MIX's denominator is STORE_TOTAL_INV -- the store's whole current
    # inventory, same denominator the dashboard's own displayed "Full Size Inv %" column uses
    # (script.js: m.fullSizeInvPct = fmtPct(m.fullSizeInv, m.storeTotalInv)). This used to
    # divide by a separate STORE_TOTAL_FULL_SIZE_INV instead (removed 2026-09-25) -- a
    # different, unexported, store-level full-size-only total that (a) didn't match what was
    # shown on screen at all, so Delta could never be sanity-checked against the row's own
    # Full Size Inv % next to it, and (b) had no plus+MP exclusion on it (unlike this
    # numerator, which does), an apples-to-oranges mismatch on top of being the wrong concept.
    df["FIT_FULL_SIZE_INV_MIX"] = _mix("FIT_FULL_SIZE_INV_STD", "CAT_FULL_SIZE_INV_GUARDED")
    df["CAT_FULL_SIZE_INV_MIX"] = _mix("CAT_FULL_SIZE_INV_GUARDED", "STORE_TOTAL_INV")

    # Percentage-point gap between the blended ideal share and the actual full-size share.
    #
    # DELTA is store-level and its formula is unchanged -- every term was already a share of
    # the store. It moves only because its denominators (STORE_TOTAL_*) now exclude long tail.
    #
    # GAP_MIX changed shape on 2026-09-25 (Kanishk): it used to be a within-category gap
    # (fit's share OF THE CATEGORY vs the category's own ideal). It is now a share OF THE
    # WHOLE STORE, so each of the three terms carries its own category share -- the planned
    # side uses the ideal table's CAT_MIX, the two realised sides use the store's own realised
    # category shares. This is the engine's TARGET_MIX, in percentage points:
    #
    #   GAP_MIX = ((META_MIX x CAT_MIX) + (OPP_FIT x OPP_CAT))/2 - (INV_FIT x INV_CAT)
    #
    # Consequence, deliberate and worth knowing when reading the column: the level of GAP_MIX
    # is now sensitive to the gap between planned CAT_MIX and realised category share, which
    # the old within-category form cancelled out. Also note GAP_MIX is now on the same basis
    # as DELTA -- the fit rows of a store sum toward the store's own DELTA rather than to a
    # separate category-scoped total.
    df["META_TARGET_MIX"] = df["META_MIX"] * df["CAT_MIX"]
    df["OPP_TARGET_MIX"] = df["OPP_SALES_MIX_FIT"] * df["OPP_SALES_MIX_CAT"]
    df["FIT_FULL_SIZE_INV_MIX_STORE"] = df["FIT_FULL_SIZE_INV_MIX"] * df["CAT_FULL_SIZE_INV_MIX"]
    df["GAP_MIX"] = (((df["META_TARGET_MIX"] + df["OPP_TARGET_MIX"]) / 2) - df["FIT_FULL_SIZE_INV_MIX_STORE"]) * 100
    df["DELTA"] = (((df["OPP_SALES_MIX_CAT"] + df["CAT_MIX"]) / 2) - df["CAT_FULL_SIZE_INV_MIX"]) * 100

    stores = []
    for branch_code, group in df.groupby("BRANCH_CODE"):
        first = group.iloc[0]
        fits_data = []

        for _, row in group.iterrows():
            depth = _opt_num(row, "DEPTH")
            if depth is None or depth <= 0:
                # A missing depth must not become 1, which would make ideal options equal
                # the entire base stock -- the maximum value, not a neutral one.
                ideal_options = None
            else:
                ideal_options = int(math.ceil(
                    (row["CAT_MIX"] * row["META_MIX"] * row["BASE_STOCK"]) / depth
                ))

            full_size = _req_int(row, "ACTUAL_FULL_OPTIONS")
            at_store = _req_int(row, "PHYSICAL_FULL_OPTIONS")
            fresh = _req_int(row, "FRESH_FULL_OPTIONS")
            full_size_inv = _req_int(row, "FIT_FULL_SIZE_INV_STD")
            at_store_inv = _req_int(row, "FIT_ATHOME_FULL_SIZE_INV_STD")
            fresh_inv = _req_int(row, "FIT_FRESH_FULL_SIZE_INV_STD")

            fit_entry = {
                "fit": row["FIT"],
                "idealOptions": ideal_options,
                "currentOptions": _req_int(row, "CURRENT_OPTIONS"),
                "actualFullSize": full_size,
                "atStore": at_store,
                "fresh": fresh,
                # In-hand, replenishment and fresh partition actualFullSize exactly.
                "replenishment": full_size - at_store - fresh,
                "gapMix": round(float(row["GAP_MIX"]), 1),
                # Nullable: null means no matching ideal-table row for this store+fit (a real
                # data gap); 0 means the ideal table has a row and explicitly assigns 0% (a
                # deliberate business decision, e.g. "we don't want this fit stocked here").
                # Every calculation above still uses the filled (0.0-defaulted) CAT_MIX/
                # META_MIX columns, so no existing number changes -- these are export-only.
                "catMix": _opt_num(row, "CAT_MIX_RAW"),
                "metaMix": _opt_num(row, "META_MIX_RAW"),
                # Fit's share of its category's last-30-day sales at this store
                # (FIT_SALES_30D / CAT_SALES_30D). Same fit-normalization taxonomy as the
                # allocation engine's normalize_fit (see jeans_fit_case/trousers_fit_case).
                "salesMixL30": _opt_num(row, "FIT_SALES_MIX_30D"),
                # Recency-weighted 60/25/15 blend of the fit's 7/15/30-day sales mix -- the
                # OPP_SALES_MIX_FIT term Gap Mix is built from. Same key name as the store dict's
                # oppSalesMixCat (like salesMixL30 above), different underlying source per grain.
                "oppSalesMixCat": _opt_num(row, "OPP_SALES_MIX_FIT"),
                "currentInvStd": _req_int(row, "FIT_CURRENT_INV_STD"),
                "fullSizeInvStd": full_size_inv,
                "atStoreInvStd": at_store_inv,
                "freshInvStd": fresh_inv,
                "replenishmentInvStd": full_size_inv - at_store_inv - fresh_inv,
            }
            for tier in DEPTH_TIERS:
                fit_entry[f"actualFullSizeGT{tier}"] = _opt_int(row, f"ACTUAL_FULL_OPTIONS_GT{tier}")
                fit_entry[f"atStoreGT{tier}"] = _opt_int(row, f"PHYSICAL_FULL_OPTIONS_GT{tier}")
                fit_entry[f"freshGT{tier}"] = _opt_int(row, f"FRESH_FULL_OPTIONS_GT{tier}")
                fit_entry[f"fullSizeInvStdGT{tier}"] = _opt_int(row, f"FIT_FULL_SIZE_INV_STD_GT{tier}")
            fits_data.append(fit_entry)

        if first["STORE_NAME"] == "Unknown":
            print(f"  WARNING: no store mapping for branch code {branch_code}")

        branch_code_str = str(branch_code)
        # BRANCH_CODE comes back from Snowflake as a float (e.g. 104.0), so branch_code_str is
        # "104.0" -- kept as-is for "branchCode" below to match this field's pre-existing
        # format everywhere else in this file, but AB_STORE_CODES is a clean-string tuple, so
        # comparing against branch_code_str directly would never match. Normalise separately,
        # only for this comparison.
        try:
            branch_code_norm = str(int(float(branch_code)))
        except (TypeError, ValueError):
            branch_code_norm = branch_code_str
        stores.append({
            "branchCode": branch_code_str,
            "storeName": first["STORE_NAME"],
            "cluster": first["CLUSTER_NAME"],
            "poc": first["POC"],
            "delta": round(float(first["DELTA"]), 1),
            "storeTotalBaseStock": _req_int(first, "BASE_STOCK"),
            "moc": _opt_int(first, "MOC"),
            # Store-level target from the ideal table's own DEPTH column (same value on every
            # fit row for this store -- see DEPTH_MAP). Distinct from DEPTH_TIERS, the
            # inventory-unit thresholds used for the >4/>8/>12/>16 columns elsewhere.
            "depth": _opt_num(first, "STORE_DEPTH"),
            # Category's share of the store's total last-30-day sales, across all categories
            # (CAT_SALES_30D / STORE_TOTAL_SALES_30D). Store-level, like CAT_MIX -- same value
            # repeated on every fit row, read once here.
            "salesMixL30": _opt_num(first, "CAT_SALES_MIX_30D"),
            # Recency-weighted 60/25/15 blend of the 7/15/30-day sales mix -- the exact
            # OPP_SALES_MIX_CAT term DELTA is built from (see the DELTA formula above).
            # Previously computed and discarded; exposed here so Delta's driver is visible,
            # not just its output. Store-level, like CAT_MIX/salesMixL30.
            "oppSalesMixCat": _opt_num(first, "OPP_SALES_MIX_CAT"),
            "storeTotalInv": _req_int(first, "STORE_TOTAL_INV"),
            # New denominators for the fit-row Current Inv %/Full Size Inv % (category share,
            # not store share) -- already plus+MP excluded, see CATEGORY_FIT_TOTALS.
            "catCurrentInvGuarded": _opt_num(first, "CAT_CURRENT_INV_GUARDED"),
            "catFullSizeInvGuarded": _opt_num(first, "CAT_FULL_SIZE_INV_GUARDED"),
            # Unmapped-fit ("Others") inventory/sales at this store -- never shown as a fit
            # row; only flagged in the Data Quality drawer when genuinely non-zero. None for
            # trousers (no Others bucket there).
            "othersCurrentInv": _opt_num(first, "OTHERS_CURRENT_INV"),
            "othersFullSizeInv": _opt_num(first, "OTHERS_FULL_SIZE_INV"),
            "othersSalesL30": _opt_num(first, "OTHERS_SALES_30D"),
            "storeType": "A+B" if branch_code_norm in AB_STORE_CODES else "Normal",
            "fits": fits_data,
        })

    warehouses = []
    for wh_name, group in df_wh.groupby("WAREHOUSE"):
        warehouses.append({
            "warehouse": wh_name,
            "totalStyles": int(group["TOTAL_STYLES"].sum()),
            "stylesWithFullOptions": int(group["FULL_OPTS_GT_5"].sum()),
            "stylesWith1FullOption": int(group["FULL_OPTS_1_5"].sum()),
            "cutStyles": int(group["CUT_STYLES"].sum()),
            "fits": [{
                "fit": row["FIT"],
                "totalStyles": int(row["TOTAL_STYLES"]),
                "stylesWithFullOptions": int(row["FULL_OPTS_GT_5"]),
                "stylesWith1FullOption": int(row["FULL_OPTS_1_5"]),
                "cutStyles": int(row["CUT_STYLES"]),
            } for _, row in group.iterrows()],
        })

    build_time = datetime.now()
    final_data = {
        "run_date": build_time.strftime("%Y-%m-%d"),
        "run_time": build_time.strftime("%H:%M"),
        "filters": {
            "stores": sorted(df_filters["BRANCH_NAME"].dropna().unique().tolist()),
            "clusters": sorted(df_filters["CLUSTER"].dropna().unique().tolist()),
            "pocs": sorted(df_filters["CLUSTER_POC"].dropna().unique().tolist()),
            # The fit taxonomy, in display order -- emitted here so the front end reads it
            # from the dataset instead of maintaining its own hardcoded copy that could drift.
            "fits": list(spec.fits),
        },
        "stores": stores,
        "warehouses": warehouses,
    }

    validate(final_data, spec)

    output_path = os.path.join(HERE, spec.output_file)
    with open(output_path, "w", encoding="utf-8") as fh:
        fh.write(f"const {spec.global_name} = " + json.dumps(final_data, indent=2) + ";")
    print(f"  wrote {spec.output_file} ({len(stores)} stores)")
    return final_data


def validate(data: dict, spec: CategorySpec) -> List[str]:
    """Assert the invariants the dashboard relies on, before the file is trusted."""
    problems = []
    for store in data["stores"]:
        for fit in store["fits"]:
            where = f"{store['branchCode']}/{fit['fit']}"
            if fit["atStore"] + fit["replenishment"] + fit["fresh"] != fit["actualFullSize"]:
                problems.append(f"{where}: in-hand + replenishment + fresh != actualFullSize")
            if fit["actualFullSize"] > fit["currentOptions"]:
                problems.append(f"{where}: actualFullSize exceeds currentOptions")
            if fit["replenishment"] < 0:
                problems.append(f"{where}: negative replenishment")
            prev = fit["actualFullSize"]
            for tier in DEPTH_TIERS:
                value = fit[f"actualFullSizeGT{tier}"]
                if value is not None and prev is not None and value > prev:
                    problems.append(f"{where}: GT{tier} exceeds the tier above it")
                if value is not None:
                    prev = value
            inv = fit["fullSizeInvStd"]
            for tier in DEPTH_TIERS:
                tier_inv = fit[f"fullSizeInvStdGT{tier}"]
                if tier_inv is not None and tier_inv > inv:
                    problems.append(f"{where}: fullSizeInvStdGT{tier} exceeds fullSizeInvStd")

    if problems:
        print(f"  {len(problems)} VALIDATION FAILURE(S) for {spec.key}:")
        for p in problems[:25]:
            print("    " + p)
        if len(problems) > 25:
            print(f"    ...and {len(problems) - 25} more.")
    else:
        print(f"  validation passed for {spec.key}")
    return problems


def main():
    # One shared connection across both categories: a single SSO/Duo prompt, no retry.
    conn = get_snowflake_conn()
    try:
        for spec in (DENIMS, TROUSERS):
            build_category(spec, conn)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    print("Build complete.")


if __name__ == "__main__":
    main()
