#!/usr/bin/env python
"""Turn one run's dataset bundle into browser-sized payloads for the V2 dashboard.

    python publish_run.py --run-dir outputs/<RUN_ID> [--out published/<RUN_ID>] [--no-gzip]

Reads `v2_publish_bundle.json` (written by the engine since P0a), falling back to
`v2_workbook_bundle.json` when that is all a run kept, and emits one small JSON
object per screen. Today's dashboard downloads a single 6.5 MB file before it can render
anything; the landing set here is ~400 KB and everything else loads when a tab is opened.

Three rules this script exists to enforce, all of them learned the hard way on this project:

1. **Nothing is computed twice.** Every join, groupby and KPI happens here, once, at publish
   time. The browser filters and sorts; it does not aggregate. A published run is immutable,
   so an answer computed here is correct forever.
2. **Nothing is fabricated.** A value the engine did not produce is published as null and
   renders as an em dash. No zero-fill of a measurement, no estimate, no default. The one
   deliberate exception is the metric *key set* (see KNOWN_METRICS), where a metric that did
   not occur genuinely means zero and must not read as "missing" in a run comparison.
3. **Nothing exceeds its budget.** Each payload has a stated size ceiling and the script
   exits non-zero if one is breached. A payload that quietly grows is how the 6.5 MB
   monolith happened in the first place.

Output is deterministic: dictionaries and rows are sorted, no timestamps are embedded
outside meta.json, so republishing the same bundle produces byte-identical files. That is
what makes "this payload did not change between runs" a cheap and checkable claim.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import SIZE_ORDER, SIZE_WINDOWS

PUBLISH_SCHEMA_VERSION = 1

# Gzipped wire size. Breaching one is an error, not a warning: see rule 3 above.
BUDGETS_KB = {
    "meta": 16, "summary": 96, "stores": 400, "store_fits": 400, "validation": 48,
    "rules": 64, "options": 3072, "unfulfilled": 1536, "colour": 400,
    "warehouses": 1280, "residual": 800, "wms_blocked": 400, "flagged": 200,
    "diagnosis": 128,
}

# `allocation_overview` is sparse: a fulfilment status or issue code that did not occur
# emits no row at all. In a run-vs-run comparison "did not occur" must read as 0, not as
# "missing", or every comparison silently drops the categories that improved to zero.
KNOWN_METRICS = (
    "NEED_OPTIONS", "ALLOCATED_OPTIONS", "UNFILLED_OPTIONS", "ALLOCATED_UNITS",
    "TOTAL_STORE_UNIVERSE", "HARDCODED_EXCLUDED_STORES", "ACTIVE_IN_SCOPE_STORES",
    "ZERO_NEED_STORES", "POSITIVE_NEED_STORES", "STORES_WITH_ALLOCATION",
    "STORES_ALL_WMS_ROWS_FEASIBLE", "DUPLICATE_BRANCH_ROWS", "STORE_NAME_CONFLICTS",
    "TARGET_FALLBACK_RANK_STORES",
    "STORES_MISSING_OFFLINE_MASTER", "STORES_MISSING_IDEAL", "STORES_MISSING_TARGET",
    "STORES_MISSING_STORE_CATEGORY_DELTA", "STORES_MISSING_UC_MAPPING",
    "FULFILMENT_ZERO_NEED_STORES", "FULFILMENT_FULLY_FULFILLED_STORES",
    "FULFILMENT_PARTIALLY_FULFILLED_STORES", "FULFILMENT_COMPLETELY_UNFULFILLED_STORES",
    # DROPPED_REASON_* is the work-queue exit vocabulary; a reason that did not occur on
    # this run must read as 0 in a comparison, not as absent.
    "DROPPED_REASON_IN_WORK_QUEUE", "DROPPED_REASON_ZERO_NEED",
    "DROPPED_REASON_STORE_IDEAL_MISSING", "DROPPED_REASON_STORE_BASE_STOCK_MISSING_OR_ZERO",
    "DROPPED_REASON_STORE_ZONE_MISSING_OR_INVALID",
)

# FLAGGED_<ISSUE_CODE> is open-ended by design -- a new data defect should appear without
# anyone editing this file. Those keys are published as they arrive and simply are not
# zero-filled, which is the honest behaviour: a code nobody has ever seen is not "zero".
METRIC_PREFIX_ALLOWLIST = ("FLAGGED_", "DROPPED_REASON_")

# ---------------------------------------------------------------------------
# WHAT THE ENGINE ALREADY TAGS, AND WHY THIS FILE STILL DERIVES ANYTHING
#
# The engine tags unfilled slots thoroughly. Every slot carries PRIMARY_REASON (a terminal
# code chosen by a documented precedence ladder) and CONTRIBUTING_REASONS (the sub-reasons).
# Four of the six lanes below are read straight off PRIMARY_REASON and are NOT derived.
#
# The SUPPLY/CURVE split is derived, and it has to be. CONTRIBUTING_REASONS is built at
# engine.py:2583 by adding the rejection reason of EVERY candidate evaluated for the slot --
# it is a union over hundreds of candidates, not a diagnosis of the slot. With that many
# candidates every failure mode gets observed, so the tags do not discriminate. Measured on
# the 2026-10-01 trousers snapshot, three fits needing three different business responses
# are tag-identical:
#
#   CARROT      147 unfilled  100% WINDOW_SIZE_STOCK_SHORTAGE  MISSING_MANDATORY_SIZE 147/147
#   LOOSE       149 unfilled  100% WINDOW_SIZE_STOCK_SHORTAGE  MISSING_MANDATORY_SIZE 149/149
#   BELLBOTTOM  113 unfilled  ~97% WINDOW_SIZE_STOCK_SHORTAGE  MISSING_MANDATORY_SIZE 110/110
#
# ...yet CARROT needs a buy, LOOSE is fragmented stock we already own, and BELLBOTTOM is
# structurally capped by zero XXL. The engine's tags are correct for AUDIT ("what did each
# candidate fail on"); they are not a business diagnosis ("what should anyone do").
#
# The honest fix is engine-side, not here: candidate_evaluations already records
# STOCK_BEFORE_BY_SIZE and REQUIRED_BY_SIZE per candidate, so the engine can emit a small
# (fit x size) shortfall aggregate at run time, where the data lives and is authoritative.
# Until it does, this file derives the split from national residual and every lane carries
# its provenance in LANE_SOURCE so no screen can present a derivation as an engine fact.
# ---------------------------------------------------------------------------

# Lanes read directly off the engine's PRIMARY_REASON. Not derived.
POLICY_REASONS = {
    "STORE_HARDCODED_EXCLUSION", "STORE_USER_EXCLUSION", "STORE_DELIVERY_FILTER_EXCLUDED",
    "STORE_NOT_INCLUDED", "STORE_NOT_IN_SCOPE", "FIT_BUSINESS_HOLD", "FIT_USER_EXCLUSION",
    "FIT_NOT_INCLUDED", "FIT_NOT_ACTIVE", "SKU_ALREADY_AT_STORE",
    "SKU_PREFIX_BUSINESS_HOLD", "SKU_L1_CATEGORY_FILTER",
}
DATA_REASONS = {
    "STORE_ZONE_MISSING", "STORE_ZONE_UNRECOGNISED", "STORE_FIT_DEPTH_MISSING_OR_INVALID",
    "STORE_BASE_STOCK_MISSING_OR_ZERO", "STORE_MISSING_DELIVERY_RULE",
    "FIT_UNMAPPED_QUARANTINED",
}
DEPTH_REASONS = {"INSUFFICIENT_TOTAL_DEPTH", "RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE"}
SHORTAGE_REASONS = {
    "WINDOW_SIZE_STOCK_SHORTAGE", "MISSING_MANDATORY_SIZE", "FIT_NO_CANDIDATE",
    "NO_ELIGIBLE_FEASIBLE_CANDIDATE",
}


# ---------------------------------------------------------------- bundle access

#: Bundle filenames tried in order when --bundle is not given. The slim publish bundle
#: is preferred; the workbook bundle is the same export plus two heavy diagnostic
#: datasets the publisher ignores, and is what every archived run before P0a kept.
BUNDLE_FILENAMES = ("v2_publish_bundle.json", "v2_workbook_bundle.json")


def resolve_bundle(run_dir: Path, explicit=None) -> Path:
    """The bundle file to publish from. Raises FileNotFoundError if there is none.

    Default behaviour is unchanged: the slim publish bundle wins whenever it exists.
    The workbook bundle is only a fallback -- it is the same export carrying two extra
    diagnostic datasets, so the payloads built from it are identical.
    """
    if explicit:
        path = Path(explicit)
        if not path.exists():
            raise FileNotFoundError(f"bundle not found: {path}")
        return path
    for name in BUNDLE_FILENAMES:
        candidate = run_dir / name
        if candidate.exists():
            return candidate
    tried = ", ".join(BUNDLE_FILENAMES)
    raise FileNotFoundError(
        f"no bundle in {run_dir} (looked for {tried}).\n"
        f"      Re-run the engine with BOTTOMWEAR_EXPORT_BUNDLE=true (default since P0a).")


class Bundle:
    """A loaded publish bundle. `.frame(name)` is the only way datasets are read."""

    def __init__(self, path: Path):
        self.path = path
        raw = json.loads(path.read_text(encoding="utf-8"))
        self._raw = raw
        self.names = sorted(raw)

    def frame(self, name: str) -> pd.DataFrame:
        block = self._raw.get(name)
        if not block:
            return pd.DataFrame()
        return pd.DataFrame(block["rows"], columns=block["columns"])

    def first_row(self, name: str) -> dict:
        frame = self.frame(name)
        return {} if not len(frame) else frame.iloc[0].to_dict()


# ---------------------------------------------------------------- encoding

def _clean(value):
    """None for anything absent. Never a substituted zero -- see rule 2."""
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return value


def column_type(series: pd.Series) -> str:
    """The declared type of a published column: int | float | bool | str | null.

    Declared here rather than inferred in the browser, because the browser can only
    inspect the values one run happened to produce. TARGET_RANK is wholly integral on
    most runs and would be read as an integer column; a run with one tied, averaged rank
    would then be silently truncated on arrival. The dtype knows; the values only hint.

    Object dtype is the one case that still needs the values -- pandas uses it for
    strings and for anything mixed -- so it is scanned in full and promoted to float the
    moment a single non-integral number appears.
    """
    dtype = series.dtype
    if pd.api.types.is_bool_dtype(dtype):
        return "bool"
    if pd.api.types.is_float_dtype(dtype):
        return "float"
    if pd.api.types.is_integer_dtype(dtype):
        return "int"
    if pd.api.types.is_string_dtype(dtype) and not pd.api.types.is_object_dtype(dtype):
        return "str"

    seen = None
    for value in series:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            continue
        if isinstance(value, bool):
            return "bool"
        if isinstance(value, str):
            return "str"
        if isinstance(value, (int, float)):
            if isinstance(value, float) and not float(value).is_integer():
                return "float"
            seen = "int"
            continue
        return "str"
    return seen or "null"


def encode(frame: pd.DataFrame, *, dict_cols: tuple[str, ...] = (),
           sort_by: tuple[str, ...] = ()) -> dict:
    """Struct-of-arrays with string dictionaries and a declared type per column.

    Array-of-objects repeats every key name on every row; at 20 columns and 20k rows that
    is where a payload's bulk actually goes. Columns listed in `dict_cols` are replaced by
    an index into a sorted vocabulary, which also makes the output deterministic.

    `types` is the contract that lets the browser pack each column into a typed array
    without guessing -- see `column_type`. It costs a few hundred bytes per payload and
    removes a whole class of silently-wrong number.
    """
    if not len(frame):
        return {"row_count": 0, "dict": {}, "col": {c: [] for c in frame.columns},
                "types": {c: "null" for c in frame.columns}}
    frame = frame.copy()
    if sort_by:
        keys = [c for c in sort_by if c in frame.columns]
        if keys:
            frame = frame.sort_values(keys, kind="mergesort").reset_index(drop=True)
    vocab, cols, types = {}, {}, {}
    for column in frame.columns:
        series = frame[column]
        if column in dict_cols:
            values = sorted({str(v) for v in series.dropna().tolist()})
            index = {v: i for i, v in enumerate(values)}
            vocab[column] = values
            cols[f"{column}_i"] = [None if pd.isna(v) else index[str(v)] for v in series]
            # The code column is an index into the vocabulary, which is always integral;
            # the strings it points at are described by the dictionary, not by a type.
            types[f"{column}_i"] = "int"
        else:
            cols[column] = [_clean(v) for v in series]
            types[column] = column_type(series)
    return {"row_count": int(len(frame)), "dict": vocab, "col": cols, "types": types}


def _numeric(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame.columns:
        return pd.Series([0] * len(frame), index=frame.index, dtype="int64")
    return pd.to_numeric(frame[column], errors="coerce").fillna(0)


# ---------------------------------------------------------------- diagnosis

def national_residual_by_fit_size(bundle: Bundle) -> pd.DataFrame:
    """Units left in every warehouse after the run, by fit and size.

    This is the measurement that separates "we do not own this" from "we own it but not
    in a complete size curve" -- the split that turns one reason code carrying 95% of the
    shortfall into something a buyer can act on.
    """
    ledger = bundle.frame("stock_ledger_end")
    sku_dim = bundle.frame("sku_dim")
    if not len(ledger) or not len(sku_dim) or "NORMALIZED_FIT" not in sku_dim.columns:
        return pd.DataFrame(columns=["NORMALIZED_FIT", "SIZE", "RESIDUAL"])
    fits = sku_dim[["SKU_GROUP", "NORMALIZED_FIT"]].drop_duplicates("SKU_GROUP")
    joined = ledger.merge(fits, on="SKU_GROUP", how="left")
    joined["RESIDUAL"] = _numeric(joined, "END_QTY")
    out = (joined.groupby(["NORMALIZED_FIT", "SIZE"], dropna=True)["RESIDUAL"]
           .sum().reset_index())
    return out[out["NORMALIZED_FIT"].notna()]


def fit_size_profile(residual: pd.DataFrame) -> dict[str, dict]:
    """Per fit: residual by size, which sizes are at zero, which windows still work."""
    profile = {}
    for fit, group in residual.groupby("NORMALIZED_FIT"):
        by_size = {s: int(group.loc[group["SIZE"].eq(s), "RESIDUAL"].sum()) for s in SIZE_ORDER}
        choke = [s for s in SIZE_ORDER if by_size.get(s, 0) <= 0]
        viable = [list(w) for w in SIZE_WINDOWS if all(by_size.get(s, 0) > 0 for s in w)]
        profile[str(fit)] = {
            "by_size": by_size,
            "total": int(sum(by_size.values())),
            "choke_sizes": choke,
            "viable_windows": viable,
            "viable_window_count": len(viable),
            "window_count": len(SIZE_WINDOWS),
            # Passes 1-2 demand the complete XS-XXL curve, so a fit missing any size can
            # only ever be reached by the pooled pass. That is a structural ceiling, not
            # a bad run, and it is the single most useful thing this file can say.
            "structurally_capped": len(viable) == 0,
            "complete_curve_available": not choke,
        }
    return profile


def unfilled_units_by_fit(unfulfilled: pd.DataFrame) -> dict[str, int]:
    """Units the unfilled slots would have consumed, from their own requested depth.

    This is the denominator that separates "we do not own enough" from "we own enough but
    not in a shippable shape". Without it the split is a guess: on the 2026-10-01 trousers
    snapshot LOOSE has 3,703 units of residual and no size at zero, yet filled 12% -- so
    calling it a supply gap and telling a buyer to purchase more would be wrong.
    """
    if not len(unfulfilled) or "NORMALIZED_FIT" not in unfulfilled.columns:
        return {}
    depth = _numeric(unfulfilled, "ORIGINAL_DEPTH")
    return {str(k): int(v) for k, v in depth.groupby(unfulfilled["NORMALIZED_FIT"]).sum().items()}


def classify_fit(info: dict, required_units: int) -> tuple[str, str]:
    """(lane, why) for a fit whose slots failed on a stock-shortage code.

    Three distinguishable situations, and they have different owners:
      - a size at zero        -> no approved window containing it can ever be built
      - enough units, no shape-> the stock is scattered across SKUs that cannot each form
                                 a complete window at depth; buying more of the same does
                                 not fix it
      - not enough units      -> a genuine buying gap
    """
    if info is None or info.get("total", 0) <= 0:
        return "SUPPLY", "nothing of this fit remains in any warehouse"
    if info.get("choke_sizes"):
        sizes = ", ".join(info["choke_sizes"])
        return "CURVE", f"{sizes} at zero nationally, so every window containing it is dead"
    if required_units and info["total"] >= required_units:
        return "CURVE", (f"{info['total']:,} units remain against {required_units:,} needed, but they do "
                         f"not form complete windows at depth -- fragmentation, not a buying gap")
    return "SUPPLY", f"{info['total']:,} units remain against {required_units:,} needed"


def assign_lanes(unfulfilled: pd.DataFrame, profile: dict[str, dict],
                 required_by_fit: dict[str, int] | None = None) -> pd.Series:
    """One lane per unfilled slot. Unknown reasons fall to SUPPLY rather than vanishing."""
    required_by_fit = required_by_fit or {}
    if not len(unfulfilled):
        return pd.Series(dtype=object)
    reason = unfulfilled.get("PRIMARY_REASON", pd.Series(dtype=object)).fillna("")
    fit = unfulfilled.get("NORMALIZED_FIT", pd.Series(dtype=object)).fillna("")
    depth_only = unfulfilled.get("DEPTH_ONLY_FAILURE", pd.Series([False] * len(unfulfilled)))
    depth_only = depth_only.astype(str).str.upper().isin(("TRUE", "1"))

    lanes, sources = [], []
    for r, f, d in zip(reason, fit, depth_only):
        if r in POLICY_REASONS:
            lanes.append("POLICY"); sources.append("engine")
        elif r in DATA_REASONS:
            lanes.append("DATA"); sources.append("engine")
        elif r in DEPTH_REASONS or d:
            lanes.append("DEPTH"); sources.append("engine")
        elif r in SHORTAGE_REASONS or r == "":
            lane, _ = classify_fit(profile.get(str(f)), required_by_fit.get(str(f), 0))
            lanes.append(lane); sources.append("derived")
        else:
            lanes.append("SUPPLY"); sources.append("derived")
    return pd.DataFrame({"LANE": lanes, "LANE_SOURCE": sources}, index=unfulfilled.index)


def starved_branches(stores: pd.DataFrame) -> set[str]:
    """Stores that needed stock, got none, and sit low in the priority order.

    Reported as a derived effect, never as a reason code -- no slot carries it. Since
    FIT_NEED became the default this is how you measure whether that change helped.
    """
    if not len(stores) or "TARGET_RANK" not in stores.columns:
        return set()
    need = _numeric(stores, "NEED_OPTIONS")
    got = _numeric(stores, "ALLOCATED_OPTIONS")
    rank = pd.to_numeric(stores["TARGET_RANK"], errors="coerce")
    ranked = rank.dropna()
    if ranked.empty:
        return set()
    cutoff = ranked.quantile(0.75)
    hit = stores.loc[(need > 0) & (got <= 0) & (rank >= cutoff), "BRANCH_CODE"]
    return {str(b) for b in hit}


# ---------------------------------------------------------------- payloads

def build_payloads(bundle: Bundle) -> dict[str, dict]:
    meta_row = bundle.first_row("run_metadata")
    overview = bundle.frame("allocation_overview")
    stores = bundle.frame("store_reconciliation")
    options = bundle.frame("allocation_options")
    unfulfilled = bundle.frame("unfulfilled_need")
    need = bundle.frame("need_components")
    units = bundle.frame("allocation_units")

    residual = national_residual_by_fit_size(bundle)
    profile = fit_size_profile(residual)
    required = unfilled_units_by_fit(unfulfilled)
    for fit, info in profile.items():
        lane, why = classify_fit(info, required.get(fit, 0))
        info["units_required_for_unfilled"] = required.get(fit, 0)
        info["lane"] = lane
        info["why"] = why
    starved = starved_branches(stores)

    # ---- metrics, zero-filled against the known key set (rule 2's one exception)
    metrics = {k: 0 for k in KNOWN_METRICS}
    extra = []
    for _, row in overview.iterrows():
        key = str(row.get("METRIC"))
        value = pd.to_numeric(pd.Series([row.get("VALUE")]), errors="coerce").iloc[0]
        metrics[key] = None if pd.isna(value) else int(value)
        if key not in KNOWN_METRICS and not key.startswith(METRIC_PREFIX_ALLOWLIST):
            extra.append(key)
    if extra:
        print(f"  note: {len(extra)} metrics not in KNOWN_METRICS (published, but add them "
              f"so run comparison zero-fills correctly): {sorted(set(extra))[:8]}")

    # ---- per-fit rollup, straight from the slot grain the gate reconciles
    fit_need = (_numeric(need, "NEED").groupby(need["NORMALIZED_FIT"]).sum()
                if len(need) and "NORMALIZED_FIT" in need.columns else pd.Series(dtype=float))
    fit_alloc = options.groupby("FIT").size() if len(options) and "FIT" in options.columns else pd.Series(dtype=int)
    fit_unf = (unfulfilled.groupby("NORMALIZED_FIT").size()
               if len(unfulfilled) and "NORMALIZED_FIT" in unfulfilled.columns else pd.Series(dtype=int))
    fit_units = (_numeric(options, "TOTAL_UNITS").groupby(options["FIT"]).sum()
                 if len(options) and "FIT" in options.columns else pd.Series(dtype=float))
    # Need at unit grain = slots x their INTENDED depth, which is what DEPTH on the need
    # frame is. Unlike allocated units, there is no effective-depth correction to make:
    # need is a target, and nothing has been given up yet. (Allocated units come from
    # TOTAL_UNITS instead -- see _store_fit_frame for why the two differ.)
    fit_need_units = (
        (_numeric(need, "NEED") * _numeric(need, "DEPTH")).groupby(need["NORMALIZED_FIT"]).sum()
        if len(need) and {"NORMALIZED_FIT", "DEPTH"} <= set(need.columns) else pd.Series(dtype=float))
    by_fit = {}
    for fit in sorted(set(fit_need.index) | set(fit_alloc.index) | set(fit_unf.index)):
        n, a, u = int(fit_need.get(fit, 0)), int(fit_alloc.get(fit, 0)), int(fit_unf.get(fit, 0))
        info = profile.get(str(fit), {})
        by_fit[str(fit)] = {
            "need": n, "allocated": a, "unfilled": u,
            "units": int(fit_units.get(fit, 0)),
            "need_units": int(fit_need_units.get(fit, 0)),
            # 0/0 has no value: a fit with no need gets null, never 0% and never 100%.
            "fill_pct": None if n <= 0 else round(a / n * 100, 1),
            "choke_sizes": info.get("choke_sizes", []),
            "viable_windows": info.get("viable_window_count"),
            "structurally_capped": info.get("structurally_capped"),
        }

    lane_frame = assign_lanes(unfulfilled, profile, required)
    lanes = lane_frame["LANE"] if len(lane_frame) else pd.Series(dtype=object)
    by_lane = {k: int(v) for k, v in lanes.value_counts().items()} if len(lanes) else {}
    for lane in ("SUPPLY", "CURVE", "DEPTH", "POLICY", "DATA"):
        by_lane.setdefault(lane, 0)

    need_opts = int(metrics.get("NEED_OPTIONS") or 0)
    alloc_opts = int(metrics.get("ALLOCATED_OPTIONS") or 0)
    unf_opts = int(metrics.get("UNFILLED_OPTIONS") or 0)
    alloc_units = int(metrics.get("ALLOCATED_UNITS") or 0)
    # Units shipped inside prepacks (a PP code is its own inventory row, so they are NOT in
    # ALLOCATED_UNITS, which counts loose units). allocation_options.TOTAL_UNITS counts
    # them, so every store/fit unit total is loose + packs. 0 on a run without the swap.
    prepack_units = int(_numeric(options, "PREPACK_UNITS").sum()) if "PREPACK_UNITS" in options.columns else 0
    need_units = int(fit_need_units.sum()) if len(fit_need_units) else 0

    summary = {
        "metrics": metrics,
        "headline": {
            "need_options": need_opts, "allocated_options": alloc_opts,
            "unfilled_options": unf_opts,
            "allocated_units": alloc_units,
            "prepack_units": prepack_units,
            "need_units": need_units,
            # Two different depths, both worth seeing: what the curve asked for, and
            # what actually shipped. They diverge exactly when depth fallback fires.
            "avg_need_depth": None if need_opts <= 0 else round(need_units / need_opts, 2),
            "avg_allocated_depth": None if alloc_opts <= 0 else round(alloc_units / alloc_opts, 2),
            "fill_pct": None if need_opts <= 0 else round(alloc_opts / need_opts * 100, 1),
            # The identity the engine gates on. Published so the UI can assert rather
            # than trust, and so a broken run is visible instead of merely wrong.
            "identity_holds": need_opts == alloc_opts + unf_opts,
        },
        "by_fit": by_fit,
        "by_zone": _group_counts(stores, "ZONE"),
        "by_cluster": _group_counts(stores, "CLUSTER"),
        "by_fulfilment_status": _value_counts(stores, "FULFILMENT_STATUS"),
        "by_reason": _value_counts(unfulfilled, "PRIMARY_REASON"),
        "by_lane": by_lane,
        # Which lanes the engine itself tagged, and which this script derived.
        # No screen may present a derivation as an engine fact.
        "by_lane_source": ({k: int(v) for k, v in lane_frame["LANE_SOURCE"].value_counts().items()}
                           if len(lane_frame) else {}),
        "by_pass": _value_counts(options, "PASS"),
        # Per physical facility. See facility_rollup for why this is published rather
        # than summed in the browser, and why it uses WMS_FEASIBLE_QTY.
        "by_facility": facility_rollup(bundle.frame("wms_mapping")),
        "starved_store_count": len(starved),
        # Published here, not in `colour`, so Trends can read one number per run without
        # pulling 21 detail payloads. See colour_guardrail_summary.
        "colour_guardrail": colour_guardrail_summary(bundle),
    }

    payloads = {
        "meta": {
            "schema": PUBLISH_SCHEMA_VERSION,
            "run": {k: _clean(v) for k, v in meta_row.items()},
            "payloads": sorted(BUDGETS_KB),
            "gates": _gate_summary(bundle.frame("validation_results")),
            "datasets_in_bundle": bundle.names,
        },
        "summary": summary,
        "diagnosis": {
            "by_fit": profile,
            "starved_branches": sorted(starved),
            # The approved windows, in the engine's own search order, published so the
            # window ladder can show which ones DIED rather than only which survived.
            # `viable_windows` on each fit lists survivors; without the full set a
            # screen cannot say "3 of these 6 are dead and here is which", which is the
            # whole point of the ladder.
            "windows": [list(w) for w in SIZE_WINDOWS],
            "size_order": list(SIZE_ORDER),
        },
        "stores": encode(_store_frame(stores, starved), dict_cols=("ZONE", "CLUSTER", "CLUSTER_POC", "FULFILMENT_STATUS", "WMS_STATUS"), sort_by=("BRANCH_CODE",)),
        "store_fits": encode(_store_fit_frame(need, options, unfulfilled), dict_cols=("NORMALIZED_FIT",), sort_by=("BRANCH_CODE", "NORMALIZED_FIT")),
        "validation": encode(bundle.frame("validation_results"), dict_cols=("STATUS",), sort_by=("CHECK",)),
        "rules": encode(bundle.frame("governed_rules"), dict_cols=("RULE_TYPE",), sort_by=("RULE_TYPE", "RULE_KEY")),
        "options": encode(_option_frame(options), dict_cols=("FIT", "SKU_GROUP", "PASS", "WINDOW", "NORMALIZED_COLOUR", "ALLOCATION_STATUS", "RATIO_SOURCE"), sort_by=("BRANCH_CODE", "FIT", "NEED_SLOT")),
        "unfulfilled": encode(_unfulfilled_frame(unfulfilled, lane_frame, profile), dict_cols=("NORMALIZED_FIT", "PRIMARY_REASON", "LANE", "LANE_SOURCE", "CHOKE_SIZES"), sort_by=("BRANCH_CODE", "NORMALIZED_FIT", "NEED_SLOT")),
        "colour": _colour_payload(bundle),
        "warehouses": encode(_warehouse_frame(bundle.frame("wms_mapping")),
                             dict_cols=("FACILITY", "WAREHOUSE_LOCATION", "FIT", "SKU_GROUP", "SIZE"),
                             sort_by=("FACILITY", "WAREHOUSE_LOCATION", "FIT", "SKU_GROUP", "SIZE")),
        "residual": encode(_residual_frame(bundle), dict_cols=("SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE"), sort_by=("SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE")),
        "wms_blocked": encode(bundle.frame("wms_blocked"), dict_cols=("FIT", "SKU_GROUP", "FACILITY", "WMS_REASON_CODES"), sort_by=("BRANCH_CODE", "SKU_GROUP")),
        "flagged": _flagged_payload(bundle.frame("flagged_issues")),
    }
    return payloads


def _group_counts(frame: pd.DataFrame, column: str) -> dict:
    if not len(frame) or column not in frame.columns:
        return {}
    out = {}
    for key, group in frame.groupby(column, dropna=True):
        n = int(_numeric(group, "NEED_OPTIONS").sum())
        a = int(_numeric(group, "ALLOCATED_OPTIONS").sum())
        out[str(key)] = {"need": n, "allocated": a, "unfilled": int(_numeric(group, "UNFILLED_OPTIONS").sum()),
                         "units": int(_numeric(group, "PLANNED_UNITS").sum()), "stores": int(len(group)),
                         "fill_pct": None if n <= 0 else round(a / n * 100, 1)}
    return out


def _value_counts(frame: pd.DataFrame, column: str) -> dict:
    if not len(frame) or column not in frame.columns:
        return {}
    return {str(k): int(v) for k, v in frame[column].value_counts().items()}


def _gate_summary(validation: pd.DataFrame) -> dict:
    if not len(validation):
        return {"total": 0, "passed": 0, "failed": 0, "failed_checks": []}
    failed = validation[validation["STATUS"].eq("FAIL")]
    return {"total": int(len(validation)), "passed": int(validation["STATUS"].eq("PASS").sum()),
            "failed": int(len(failed)), "failed_checks": sorted(failed["CHECK"].astype(str).tolist())}


def _store_frame(stores: pd.DataFrame, starved: set[str]) -> pd.DataFrame:
    if not len(stores):
        return pd.DataFrame()
    keep = ["BRANCH_CODE", "STORE_NAME", "ZONE", "CLUSTER", "CLUSTER_POC", "TARGET_RANK",
            "NEED_OPTIONS", "ALLOCATED_OPTIONS", "UNFILLED_OPTIONS", "PLANNED_UNITS",
            "WMS_FEASIBLE_QTY", "BLOCKED_QTY", "FULFILMENT_STATUS", "WMS_STATUS"]
    out = stores[[c for c in keep if c in stores.columns]].copy()
    out["STARVED"] = out["BRANCH_CODE"].astype(str).isin(starved)
    return out


def _store_fit_frame(need: pd.DataFrame, options: pd.DataFrame, unfulfilled: pd.DataFrame) -> pd.DataFrame:
    if not len(need):
        return pd.DataFrame()
    keep = ["BRANCH_CODE", "NORMALIZED_FIT", "NEED", "DEPTH", "META_MIX", "CAT_MIX",
            "OPP_SALES_MIX", "FULL_OPTION_INV_MIX", "TARGET_MIX", "ESTATE_NEED", "IN_SCOPE"]
    out = need[[c for c in keep if c in need.columns]].copy()
    if len(options) and {"BRANCH_CODE", "FIT"} <= set(options.columns):
        grouped = options.groupby(["BRANCH_CODE", "FIT"])
        alloc = grouped.size().rename("ALLOCATED")
        out = out.merge(alloc, left_on=["BRANCH_CODE", "NORMALIZED_FIT"], right_index=True, how="left")
        # Unit grain at store x fit, from the same column `by_fit` already sums.
        #
        # Published because the browser cannot derive it: DEPTH on the need frame is the
        # INTENDED depth, so ALLOCATED x DEPTH overstates by every unit the depth-fallback
        # pass gave up. Measured on the 2026-10-07 trousers run, that is 21,270 against a
        # true 21,186 -- 84 units across 27 DEPTH_FALLBACK_GLOBAL options. Without this
        # column a screen either shows nothing at this grain or shows a plausible wrong
        # number, and the second is worse.
        #
        # TOTAL_UNITS is the authoritative source: it sums to ALLOCATED_UNITS in
        # allocation_overview, and equals both EFFECTIVE_DEPTH and allocation_units'
        # ALLOCATED_QTY on that run. If it is absent the column is OMITTED rather than
        # zero-filled, so the UI renders an em dash instead of inventing zero units.
        if "TOTAL_UNITS" in options.columns:
            units = (_numeric(options, "TOTAL_UNITS").groupby([options["BRANCH_CODE"], options["FIT"]])
                     .sum().rename("ALLOCATED_UNITS"))
            out = out.merge(units, left_on=["BRANCH_CODE", "NORMALIZED_FIT"], right_index=True, how="left")
    if len(unfulfilled) and {"BRANCH_CODE", "NORMALIZED_FIT"} <= set(unfulfilled.columns):
        unf = unfulfilled.groupby(["BRANCH_CODE", "NORMALIZED_FIT"]).size().rename("UNFILLED")
        out = out.merge(unf, on=["BRANCH_CODE", "NORMALIZED_FIT"], how="left")
    # A store-fit with no allocated options genuinely allocated zero options and zero
    # units -- that is a measured zero, not an absent value, so filling it is correct.
    for column in ("ALLOCATED", "ALLOCATED_UNITS", "UNFILLED"):
        if column in out.columns:
            out[column] = out[column].fillna(0).astype(int)
    return out


def _option_frame(options: pd.DataFrame) -> pd.DataFrame:
    if not len(options):
        return pd.DataFrame()
    keep = ["BRANCH_CODE", "FIT", "NEED_SLOT", "SKU_GROUP", "PASS", "ORIGINAL_DEPTH",
            "EFFECTIVE_DEPTH", "ALLOCATION_STATUS", "NORMALIZED_COLOUR", "WINDOW",
            "RATIO_SOURCE", "TOTAL_UNITS", "UNITS_XS", "UNITS_S", "UNITS_M", "UNITS_L",
            "UNITS_XL", "UNITS_XXL"]
    return options[[c for c in keep if c in options.columns]].copy()


def _unfulfilled_frame(unfulfilled: pd.DataFrame, lanes: pd.DataFrame, profile: dict) -> pd.DataFrame:
    if not len(unfulfilled):
        return pd.DataFrame()
    keep = ["BRANCH_CODE", "STORE_NAME", "NORMALIZED_FIT", "NEED_SLOT", "ORIGINAL_DEPTH",
            "PRIMARY_REASON", "DEPTH_ONLY_FAILURE", "ZONE", "TARGET_RANK"]
    out = unfulfilled[[c for c in keep if c in unfulfilled.columns]].copy()
    out["LANE"] = lanes["LANE"].values
    out["LANE_SOURCE"] = lanes["LANE_SOURCE"].values
    out["CHOKE_SIZES"] = [",".join(profile.get(str(f), {}).get("choke_sizes", []))
                          for f in out.get("NORMALIZED_FIT", pd.Series([""] * len(out)))]
    return out


def facility_rollup(mapping: pd.DataFrame) -> dict:
    """Dispatch units, lines and stores per physical facility.

    Published rather than derived in the browser for two reasons. FACILITY exists only
    on `wms_mapping`, which is sharded per branch, so a browser-side total would mean
    fetching all 123 shards -- exactly what the sharding avoids. And the obvious column
    is the wrong one:

    ON A MULTI-FACILITY SPLIT, `wms_mapping` REPEATS THE PARENT ALLOCATION ON EVERY
    SPLIT ROW. One allocation of 2 units served half from WH1 and half from WH2 appears
    as two rows, each with ALLOCATED_QTY 2 and WMS_FEASIBLE_QTY 1. `ALLOCATED_QTY` and
    `PLANNED_QTY` therefore both sum to 21,623 on the 2026-10-07 trousers run against a
    true 21,186 -- 437 units over 298 of 7,035 allocations. `WMS_FEASIBLE_QTY` is the
    per-facility quantity and reconciles to `allocation_overview.ALLOCATED_UNITS`
    exactly. A Dispatch screen built on the obvious column would have disagreed with the
    Allocation Run screen by 437 units with nothing to say why.
    """
    if not len(mapping) or "FACILITY" not in mapping.columns:
        return {}
    feasible = _numeric(mapping, "WMS_FEASIBLE_QTY")
    blocked = _numeric(mapping, "BLOCKED_QTY")
    out = {}
    for facility, idx in mapping.groupby("FACILITY").groups.items():
        rows = mapping.loc[idx]
        out[str(facility)] = {
            "units": int(feasible.loc[idx].sum()),
            "blocked": int(blocked.loc[idx].sum()),
            "lines": int(len(rows)),
            "stores": int(rows["BRANCH_CODE"].nunique()) if "BRANCH_CODE" in rows.columns else None,
        }
    return out


def _warehouse_frame(mapping: pd.DataFrame) -> pd.DataFrame:
    """The dispatch matrix grain: facility x warehouse x fit x SKU x size.

    Built from `wms_mapping` rather than `allocation_units` because FACILITY -- the
    physical building a box leaves from, which is what Warehouse Dispatch is about --
    exists only here. `allocation_units` knows the WAREHOUSE_LOCATION a unit was drawn
    against (NORTH / SOUTH) but not which of the three facilities fulfils it.

    The measure is WMS_FEASIBLE_QTY. ALLOCATED_QTY on this frame is the PARENT
    allocation repeated on every facility split row and double-counts -- see
    `facility_rollup`.
    """
    if not len(mapping) or "WMS_FEASIBLE_QTY" not in mapping.columns:
        return pd.DataFrame()
    cols = [c for c in ("FACILITY", "WAREHOUSE_LOCATION", "FIT", "SKU_GROUP", "SIZE")
            if c in mapping.columns]
    if not cols:
        return pd.DataFrame()
    frame = mapping.copy()
    frame["DISPATCH_QTY"] = _numeric(frame, "WMS_FEASIBLE_QTY")
    frame["BLOCKED_QTY"] = _numeric(frame, "BLOCKED_QTY")
    grouped = frame.groupby(cols)[["DISPATCH_QTY", "BLOCKED_QTY"]].sum().reset_index()
    stores = frame.groupby(cols)["BRANCH_CODE"].nunique().reset_index(name="STORES")
    out = grouped.merge(stores, on=cols, how="left")
    # Rows that dispatch nothing and block nothing are a split that resolved elsewhere;
    # they would pad the matrix with lines a picker can do nothing about.
    return out[(out["DISPATCH_QTY"] > 0) | (out["BLOCKED_QTY"] > 0)]


def _residual_frame(bundle: Bundle) -> pd.DataFrame:
    ledger = bundle.frame("stock_ledger_end")
    if not len(ledger):
        return pd.DataFrame()
    out = ledger[[c for c in ("SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE", "END_QTY") if c in ledger.columns]].copy()
    return out[_numeric(out, "END_QTY") > 0]


def _flagged_payload(flagged: pd.DataFrame) -> dict:
    """Aggregated, not shipped row by row.

    A real run produces ~55,000 flag rows -- mostly one per store-SKU with a missing
    colour or an unmapped fit. Nobody reads 55,000 rows; the question is "which defect,
    how big, whose data". Shipping the detail would also cost more than every other
    payload combined, for a tab that only ever renders the rollup.
    """
    if not len(flagged):
        return {"by_code": {}, "by_code_entity": {"row_count": 0, "dict": {}, "col": {}}, "total_rows": 0}
    by_code = {}
    for code, group in flagged.groupby("ISSUE_CODE", dropna=False):
        severities = sorted({str(s) for s in group.get("SEVERITY", pd.Series(dtype=str)).dropna()})
        outcomes = sorted({str(o) for o in group.get("PROCESSING_OUTCOME", pd.Series(dtype=str)).dropna()})
        by_code[str(code)] = {
            "rows": int(len(group)),
            "entities": int(group["ENTITY_KEY"].nunique()) if "ENTITY_KEY" in group.columns else None,
            "severities": severities, "outcomes": outcomes,
            "blocked_rows": int((group.get("SEVERITY", pd.Series(dtype=str)) == "BLOCKED_ROW").sum()),
        }
    cols = [c for c in ("ISSUE_CODE", "ENTITY_TYPE", "SEVERITY", "PROCESSING_OUTCOME") if c in flagged.columns]
    detail = flagged.groupby(cols, dropna=False).size().reset_index(name="ROWS")
    return {"by_code": by_code,
            "by_code_entity": encode(detail, dict_cols=tuple(cols), sort_by=("ISSUE_CODE",)),
            "total_rows": int(len(flagged))}


def colour_available_mix(bundle: Bundle) -> dict:
    """The warehouse's AVAILABLE colour mix: what the run could have drawn on.

    Published because the colour guardrail is unreadable without it. The scorecard gives
    the store's post-allocation share against a band; on its own that says a colour
    missed, not whose problem it is. Beside the warehouse share it resolves:

      outside the band, warehouse on the SAME side  -> CAPPED BY WAREHOUSE  (buyer)
      outside the band, warehouse INSIDE it         -> ENGINE DRIFT         (engineering)

    Without the second bullet every miss looks like an engine failure, and the
    documented, expected case -- persistently BELOW on Beige, ABOVE on Olive and Blue --
    would be reported as a defect every single run.

    Measured from `candidate_base` IN_SCOPE, which is stock the run could actually
    allocate rather than everything in the building. On the 2026-10-07 trousers run that
    is indistinguishable from the physical `stock_ledger_start` mix to one decimal in
    every colour, so the choice is a semantic one, not a numeric one.
    """
    candidates = bundle.frame("candidate_base")
    if not len(candidates) or "NORMALIZED_COLOUR" not in candidates.columns:
        return {}
    frame = candidates
    if "IN_SCOPE" in frame.columns:
        frame = frame[frame["IN_SCOPE"] == True]  # noqa: E712 -- a pandas mask, not a bool test
    if not len(frame):
        return {}
    units = _numeric(frame, "TOTAL_UNITS")
    by_colour = units.groupby(frame["NORMALIZED_COLOUR"]).sum()
    total = float(by_colour.sum())
    if total <= 0:
        return {}
    # Shares as fractions, matching POST_ALLOCATION_PCT / TARGET_PCT on the scorecard so
    # the two bullets are plotted on one axis without the UI rescaling either.
    return {str(colour): {"units": int(value), "share": round(float(value) / total, 6)}
            for colour, value in by_colour.items()}


COLOUR_STATUSES = ("WITHIN_RANGE", "ABOVE_RANGE", "BELOW_RANGE")


def colour_guardrail_summary(bundle: Bundle) -> dict:
    """Within-range share per grain, small enough to live in `summary`.

    Trends needs one number per run across 21 runs. Reading it from the `colour` payload
    would mean 21 detail fetches on tab entry -- which is how the 6.5 MB monolith
    happened -- so the roll-up happens here, once, like every other published aggregate.

    STORE grain comes from `colour_scorecard` and the rest from
    `colour_scorecard_rollups`, because the guardrail targets the POST-ALLOCATION STORE
    mix: the store rows are the thing the rule is actually about, and the company row is
    a summary of it, not a substitute for it.

    A grain the run did not record is absent, not zero -- a run from an engine that had
    no cluster roll-up must not read as "nothing was within range".
    """
    out = {}

    def tally(frame, grain):
        if not len(frame) or "STATUS" not in frame.columns:
            return
        counts = {status: int((frame["STATUS"] == status).sum()) for status in COLOUR_STATUSES}
        total = sum(counts.values())
        if not total:
            return
        # Rows carrying a status outside the three known ones would silently vanish from
        # the denominator, so the share is stated against the rows it actually counted.
        out[grain] = {**counts, "rows": total,
                      "within_pct": round(100.0 * counts["WITHIN_RANGE"] / total, 2)}

    tally(bundle.frame("colour_scorecard"), "store")
    rollups = bundle.frame("colour_scorecard_rollups")
    if len(rollups) and "ROLLUP_GRAIN" in rollups.columns:
        for grain, group in rollups.groupby("ROLLUP_GRAIN"):
            tally(group, str(grain).lower())
    return out


def _colour_payload(bundle: Bundle) -> dict:
    scorecard = bundle.frame("colour_scorecard")
    rollups = bundle.frame("colour_scorecard_rollups")
    return {
        "branch": encode(scorecard, dict_cols=("NORMALIZED_COLOUR", "STATUS", "MISS_REASON"), sort_by=("BRANCH_CODE", "NORMALIZED_COLOUR")),
        "rollups": encode(rollups, dict_cols=("ROLLUP_GRAIN", "ROLLUP_KEY", "NORMALIZED_COLOUR", "STATUS"), sort_by=("ROLLUP_GRAIN", "ROLLUP_KEY", "NORMALIZED_COLOUR")),
        # The second bullet. See colour_available_mix -- without it every colour miss
        # reads as an engine failure, including the expected ones.
        "available": colour_available_mix(bundle),
        # Not a disclaimer: it is the reason this section reports a buying signal rather
        # than a bug. Gate COLOUR_NEVER_HARD_BLOCKS proves it every run.
        "note": ("Colour is a sort preference, third in the candidate sort key. "
                 "No candidate is ever rejected for colour — gate COLOUR_NEVER_HARD_BLOCKS."),
    }


# ---------------------------------------------------------------- write + verify

def write_mapping_shards(bundle: Bundle, out_dir: Path, *, gzip_output: bool = True) -> dict:
    """One file per branch, because every real use is "show me this store's pick list".

    `wms_mapping` is the single biggest thing a run produces -- it is most of the 6.5 MB
    the current dashboard downloads before it can render anything, and nobody has ever
    wanted all of it at once. Sharded, a drawer costs one ~20 KB fetch and the other 250
    stores cost nothing.
    """
    mapping = bundle.frame("wms_mapping")
    shard_dir = out_dir / "mapping"
    shard_dir.mkdir(parents=True, exist_ok=True)
    if not len(mapping) or "BRANCH_CODE" not in mapping.columns:
        (shard_dir / "_index.json").write_text(json.dumps({"branches": []}), encoding="utf-8")
        return {"branches": 0, "bytes": 0, "largest_kb": 0.0}

    keep = [c for c in ("SKU_GROUP", "FIT", "NEED_SLOT", "PASS", "SIZE", "ITEM_SKUCODE",
                        "ALLOCATED_QTY", "PLANNED_QTY", "WMS_FEASIBLE_QTY", "BLOCKED_QTY",
                        "FACILITY", "WAREHOUSE_LOCATION", "WMS_STATUS", "SP")
            if c in mapping.columns]
    index, total, largest = [], 0, 0.0
    for branch, group in mapping.groupby("BRANCH_CODE", dropna=True):
        payload = encode(group[keep], dict_cols=tuple(c for c in ("SKU_GROUP", "FIT", "PASS", "SIZE", "ITEM_SKUCODE", "FACILITY", "WAREHOUSE_LOCATION", "WMS_STATUS") if c in keep),
                         sort_by=("SKU_GROUP", "SIZE"))
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        blob = gzip.compress(text.encode("utf-8"), 9, mtime=0) if gzip_output else text.encode("utf-8")
        name = f"{branch}.json.gz" if gzip_output else f"{branch}.json"
        (shard_dir / name).write_bytes(blob)
        total += len(blob)
        largest = max(largest, len(blob) / 1024)
        # WMS_FEASIBLE_QTY, not ALLOCATED_QTY. On a multi-facility split wms_mapping
        # repeats the PARENT allocation on every split row -- branch 100 / 4TR013-04 / S
        # is one allocation of 2 units written as two rows of ALLOCATED_QTY 2, one per
        # facility, with WMS_FEASIBLE_QTY 1 and 1. Summing ALLOCATED_QTY therefore
        # double-counts: 21,623 against a true 21,186 on the 2026-10-07 trousers run,
        # across 298 of 7,035 allocations. See `facility_rollup`.
        index.append({"branch": str(branch), "rows": int(len(group)),
                      "units": int(_numeric(group, "WMS_FEASIBLE_QTY").sum()),
                      "blocked": int(_numeric(group, "BLOCKED_QTY").sum()),
                      "kb": round(len(blob) / 1024, 1)})
    index.sort(key=lambda r: r["branch"])
    (shard_dir / "_index.json").write_text(
        json.dumps({"branches": index}, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return {"branches": len(index), "bytes": total, "largest_kb": round(largest, 1)}


def write_payloads(payloads: dict, out_dir: Path, *, gzip_output: bool = True) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, payload in payloads.items():
        text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        blob = text.encode("utf-8")
        if gzip_output:
            # mtime=0 so the same payload gzips to the same bytes every time.
            blob = gzip.compress(blob, 9, mtime=0)
        path = out_dir / (f"{name}.json.gz" if gzip_output else f"{name}.json")
        path.write_bytes(blob)
        report[name] = {"bytes": len(blob), "kb": round(len(blob) / 1024, 1),
                        "raw_kb": round(len(text) / 1024, 1),
                        "sha256": hashlib.sha256(blob).hexdigest()[:16],
                        "budget_kb": BUDGETS_KB.get(name)}
    return report


def check(payloads: dict, report: dict) -> list[str]:
    """Every published run is checked before it is called published."""
    problems = []
    for name, info in sorted(report.items()):
        budget = info["budget_kb"]
        if budget is not None and info["kb"] > budget:
            problems.append(f"{name}: {info['kb']} KB exceeds its {budget} KB budget")

    head = payloads["summary"]["headline"]
    if not head["identity_holds"]:
        problems.append(f"NEED != ALLOCATED + UNFILLED at company grain "
                        f"({head['need_options']} vs {head['allocated_options']}+{head['unfilled_options']})")

    for fit, row in payloads["summary"]["by_fit"].items():
        if row["need"] != row["allocated"] + row["unfilled"]:
            problems.append(f"fit {fit}: {row['need']} != {row['allocated']}+{row['unfilled']}")

    lane_total = sum(payloads["summary"]["by_lane"].values())
    if lane_total != head["unfilled_options"]:
        problems.append(f"diagnosis lanes sum to {lane_total}, unfilled is {head['unfilled_options']}")

    # Unit grain reconciles too, not just option grain. This is the gate that would have
    # caught the ALLOCATED x DEPTH overstatement: that derivation gives 21,270 against a
    # headline of 21,186, and nothing in the old checks looked at units at all.
    fit_units = payloads["store_fits"]["col"].get("ALLOCATED_UNITS")
    if fit_units is not None:
        total = sum(v or 0 for v in fit_units)
        # store_fits counts pack units too; the headline keeps loose units (which is what
        # by_facility and the WMS file carry), so compare against loose + packs.
        expected = head["allocated_units"] + int(head.get("prepack_units") or 0)
        if total != expected:
            problems.append(f"store_fits ALLOCATED_UNITS sums to {total}, "
                            f"headline allocated_units is {head['allocated_units']}"
                            f" + prepack_units {int(head.get('prepack_units') or 0)}")

    # Dispatch must agree with allocation. These are two screens reading two datasets,
    # and the obvious column on the dispatch side double-counts multi-facility splits --
    # so without this gate the two tabs would simply disagree, by 437 units on the
    # 2026-10-07 trousers run, with nothing on either screen to explain it.
    by_facility = payloads["summary"].get("by_facility") or {}
    if by_facility:
        facility_units = sum(f["units"] for f in by_facility.values())
        if facility_units != head["allocated_units"]:
            problems.append(f"by_facility units sum to {facility_units}, "
                            f"headline allocated_units is {head['allocated_units']}")

    # A column published without a declared type is a column the browser has to guess at.
    for name, payload in sorted(payloads.items()):
        if not isinstance(payload, dict) or "col" not in payload:
            continue
        undeclared = sorted(set(payload["col"]) - set(payload.get("types", {})))
        if undeclared:
            problems.append(f"{name}: no declared type for {', '.join(undeclared)}")
    return problems


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--out", default=None, help="default: <run-dir>/published")
    ap.add_argument("--no-gzip", action="store_true")
    ap.add_argument("--bundle", default=None,
                    help="explicit bundle file; default: v2_publish_bundle.json, "
                         "falling back to v2_workbook_bundle.json")
    args = ap.parse_args(argv)

    run_dir = Path(args.run_dir)
    try:
        bundle_path = resolve_bundle(run_dir, args.bundle)
    except FileNotFoundError as exc:
        print(f"FAIL: {exc}")
        return 1
    out_dir = Path(args.out) if args.out else run_dir / "published"

    print(f"reading  {bundle_path}  ({bundle_path.stat().st_size/(1024*1024):.1f} MB)")
    bundle = Bundle(bundle_path)
    print(f"         {len(bundle.names)} datasets")

    payloads = build_payloads(bundle)
    report = write_payloads(payloads, out_dir, gzip_output=not args.no_gzip)
    shards = write_mapping_shards(bundle, out_dir, gzip_output=not args.no_gzip)

    print(f"\nwrote    {out_dir}")
    print(f"  {'payload':14s} {'wire KB':>9s} {'raw KB':>9s} {'budget':>8s}")
    landing = ("meta", "summary", "stores", "validation")
    for name in sorted(report):
        info = report[name]
        flag = "  <- over budget" if info["budget_kb"] and info["kb"] > info["budget_kb"] else ""
        print(f"  {name:14s} {info['kb']:>9.1f} {info['raw_kb']:>9.1f} {str(info['budget_kb'] or '-'):>8s}{flag}")
    total = sum(report[n]["kb"] for n in report)
    first = sum(report[n]["kb"] for n in landing if n in report)
    print(f"  {'TOTAL':14s} {total:>9.1f}")
    print(f"  {'landing set':14s} {first:>9.1f}   (meta + summary + stores + validation)")
    print(f"  {'mapping/':14s} {shards['bytes']/1024:>9.1f}   "
          f"({shards['branches']} branch shards, largest {shards['largest_kb']} KB -- fetched one at a time)")

    problems = check(payloads, report)
    if problems:
        print("\nFAILED:")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("\nOK: budgets, need identity at company and fit grain, lane totals.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
