"""Generate the two approved V2 notebooks from reviewed, version-controlled cells."""
from __future__ import annotations

import json
from pathlib import Path


def md(text):
    return {"cell_type": "markdown", "metadata": {}, "source": [line + "\n" for line in text.strip().splitlines()]}


def code(text):
    return {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [], "source": [line + "\n" for line in text.strip().splitlines()]}


def section(number, title, purpose, inputs, outputs, invariants, stop):
    return md(f"""## Section {number:02d} — {title}

**Purpose:** {purpose}  
**Inputs:** {inputs}  
**Outputs:** {outputs}  
**Invariants:** {invariants}  
**Stop conditions:** {stop}""")


COMMON_IMPORTS = r'''
from copy import deepcopy
from datetime import datetime
import json, os, subprocess, sys, uuid
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd

from bottomwear_v2_engine import (COLOUR_RULES, RULE_VERSION, RunConfig, build_controlled_legacy_need,
                                  enrich_result, freeze_sources, map_wms_feasibility, normalize_fit, run_v2_heuristic)
from bottomwear_v2_io import (create_snowflake_connection_from_env, extract_sources, export_dataset_bundle,
                              load_frozen_snapshot, save_frozen_snapshot, validate_legacy_contracts, write_legacy_outputs,
                              PUBLISH_EXCLUDE, PUBLISH_BUNDLE_FILENAME, build_run_metadata, prepare_output_directory)

IST = ZoneInfo("Asia/Kolkata")
# One clock reading for the whole run. These were three separate datetime.now() calls, so
# the run id, the as-of stamp and the operational filenames could straddle a second -- or
# a midnight.
RUN_TS = datetime.now(IST)
RUN_AS_OF_TS = RUN_TS.isoformat()
RUN_ID = f"BWV2-{RUN_TS:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"
'''

# S4.2: the production notebook is ONE notebook parameterised by category, not a fork --
# the same reasoning that kept the engine from being forked. Everything category-specific
# is reached through SPEC, which is resolved once in section 1 from RUN_CONFIG.category.
PRODUCTION_IMPORTS = COMMON_IMPORTS + '''
from bottomwear_v2_engine import get_category_spec, normalize_fit
from bottomwear_v2_io import build_legacy_frames
'''


def acquire_cell(default_mode, include_v1_comparison=True, spec_var=None):
    """``spec_var`` names an in-notebook CategorySpec variable.

    The validation notebook passes None and keeps the jeans defaults: it runs the V1
    baseline, which exists only for jeans, so a category-parameterised extraction there
    would offer a choice that cannot be honoured. Production passes "SPEC".
    """
    spec_kw = f", spec={spec_var}" if spec_var else ""
    spec_meta = ('''"category": SPEC.category, "spec_key": SPEC.key,
                                         "ideal_table": SPEC.ideal_table,
                                         "warehouse_category": SPEC.warehouse_category,
                                         ''' if spec_var else "")
    return r'''
# The V1 ideal feeds only the validation notebook's baseline comparison, so a
# production extraction skips it rather than freezing an unused frame.
INCLUDE_V1_COMPARISON_SOURCES = __INCLUDE_V1__
INPUT_MODE = os.getenv("BOTTOMWEAR_INPUT_MODE", "__DEFAULT_MODE__").upper()
SNAPSHOT_DIR = Path(os.getenv("BOTTOMWEAR_SNAPSHOT_DIR", f"frozen_snapshots/{RUN_ID}"))
extraction_audit = pd.DataFrame()
if INPUT_MODE == "SNAPSHOT":
    sources, snapshot_manifest = load_frozen_snapshot(SNAPSHOT_DIR)
    extraction_audit = pd.DataFrame(snapshot_manifest.get("metadata",{}).get("source_query_audit",[]))
elif INPUT_MODE == "SNOWFLAKE":
    conn = create_snowflake_connection_from_env()
    try:
        sources, extraction_audit = extract_sources(conn, INCLUDE_V1_COMPARISON_SOURCES__SPEC_KW__)
    finally:
        conn.close()
    manifest_path = save_frozen_snapshot(sources, SNAPSHOT_DIR, {"run_id": RUN_ID, "run_as_of_ts": RUN_AS_OF_TS,
                                         __SPEC_META__"source_query_audit":extraction_audit.to_dict("records")})
    snapshot_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
elif INPUT_MODE == "SYNTHETIC":
    from test_bottomwear_v2 import synthetic_sources
    sources, snapshot_hash = freeze_sources(synthetic_sources())
    manifest_path = save_frozen_snapshot(sources, SNAPSHOT_DIR, {"run_id": RUN_ID, "synthetic": True})
    snapshot_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
else:
    raise ValueError("BOTTOMWEAR_INPUT_MODE must be SNAPSHOT, SNOWFLAKE, or SYNTHETIC")
print({"run_id": RUN_ID, "input_mode": INPUT_MODE, "snapshot_hash": snapshot_manifest["snapshot_hash"]})
'''.replace("__DEFAULT_MODE__", default_mode).replace("__INCLUDE_V1__", str(bool(include_v1_comparison))
    ).replace("__SPEC_KW__", spec_kw).replace("__SPEC_META__", spec_meta)


def validation_cells():
    cells = [md("""# Bottomwear Allocation V2 — Validation Harness

Temporary shadow-run notebook. It freezes one input snapshot, runs isolated V1, V2 deterministic heuristic, a controlled same-demand V2 comparison, and validation-only global optimizer states. Only the V1 adapter may produce official outputs during pre-cutover shadow testing.""")]
    cells += [section(0, "Run contract", "Declare shadow-only responsibilities and rule version.", "Approved plan and governed modules.", "Run identity and comparison contract.", "One frozen source snapshot; no live external writes.", "Stop if rule version or input mode is ambiguous."), code(COMMON_IMPORTS + "\nfrom bottomwear_v1_baseline import run_v1_baseline\nfrom bottomwear_optimizer_shadow import run_global_optimizer_shadow")]
    cells += [section(1, "Typed configuration", "Resolve one auditable configuration.", "Environment overrides.", "RUN_CONFIG.", "Default Pan-India, delivery disabled, all warehouses/facilities.", "Invalid selectors or explicit SOUTH without a facility."), code('''RUN_CONFIG = RunConfig(
    category=os.getenv("BOTTOMWEAR_CATEGORY", "JEANS"), run_day=os.getenv("BOTTOMWEAR_RUN_DAY") or None,
    delivery_filter_enabled=os.getenv("BOTTOMWEAR_DELIVERY_FILTER","false").lower()=="true",
    include=json.loads(os.getenv("BOTTOMWEAR_INCLUDE_JSON","{}")), exclude=json.loads(os.getenv("BOTTOMWEAR_EXCLUDE_JSON","{}")),
    # Both default to "true", so an unset environment reproduces today's behaviour
    # exactly. They were hardcoded, which meant the one pair of knobs most worth varying
    # in a comparison could only be changed by editing the generator.
    enable_colour_guardrail=os.getenv("BOTTOMWEAR_COLOUR_GUARDRAIL","true").lower()=="true",
    enable_depth_fallback=os.getenv("BOTTOMWEAR_DEPTH_FALLBACK","true").lower()=="true",
    output_directory=os.getenv("BOTTOMWEAR_OUTPUT_DIR", f"outputs/{RUN_ID}"), rule_version=RULE_VERSION,
).normalized()
RUN_CONFIG''')]
    cells += [section(2, "Extract once and freeze", "Load one immutable snapshot for all comparison runs.", "Approved Snowflake env, frozen directory, or explicit synthetic fixture.", "sources and snapshot manifest, including both V1 and V2 ideal-mix tables.", "No strategy shares mutable dataframes or ledgers.", "Schema/hash mismatch or missing approved credentials."), code(acquire_cell("SYNTHETIC"))]
    cells += [section(3, "Independent strategy runs", "Run isolated V1, V2 heuristic, controlled same-demand V2, and optional optimizer shadow.", "Deep copies of the same frozen sources.", "EngineResult objects for each requested strategy.", "The controlled V2 run receives V1's exact six-fit demand slots; no strategy shares mutable inventory or decision state.", "Any strategy exception, source-hash divergence, or controlled-demand mismatch."), code('''RUN_OPTIMIZER_SHADOW = os.getenv("BOTTOMWEAR_RUN_OPTIMIZER_SHADOW", "false").lower() == "true"
print({"run_optimizer_shadow": RUN_OPTIMIZER_SHADOW})

v1_sources = deepcopy(sources)
v1_sources["offline_ideal"] = v1_sources["offline_ideal_v1"].copy(deep=True)
v2_sources = deepcopy(sources)
controlled_sources = deepcopy(sources)
optimizer_result = None''')]
    cells += [code('''print("START V1_BASELINE")
v1_started = datetime.now(IST)
v1_result = run_v1_baseline(v1_sources, config=RUN_CONFIG)
v1_wms, v1_blocked, v1_wms_flags = map_wms_feasibility(v1_result, v1_sources, RUN_CONFIG, RUN_ID + "-V1")
v1_result.datasets["wms_mapping"] = v1_wms
v1_result.datasets["wms_blocked"] = v1_blocked
v1_result.metrics["wms_feasible_units"] = int(v1_wms["WMS_FEASIBLE_QTY"].sum()) if len(v1_wms) else 0
v1_result.metrics["wms_blocked_units"] = int(v1_blocked["BLOCKED_QTY"].sum()) if len(v1_blocked) else 0
print({"DONE": "V1_BASELINE", "wall_seconds": (datetime.now(IST)-v1_started).total_seconds(), "metrics": v1_result.metrics})''')]
    cells += [code('''print("START V2_HEURISTIC")
v2_started = datetime.now(IST)
v2_result = enrich_result(run_v2_heuristic(v2_sources, RUN_CONFIG, RUN_ID), v2_sources, RUN_CONFIG, RUN_ID, RUN_AS_OF_TS, extraction_audit)
print({"DONE": "V2_HEURISTIC", "wall_seconds": (datetime.now(IST)-v2_started).total_seconds(), "metrics": v2_result.metrics})''')]
    cells += [code('''print("START V2_CONTROLLED_SAME_DEMAND")
controlled_started = datetime.now(IST)
shared_legacy_need = build_controlled_legacy_need(v1_result.datasets["need_components"])
controlled_result = enrich_result(run_v2_heuristic(controlled_sources, RUN_CONFIG, RUN_ID + "-CONTROLLED",
    controlled_need=shared_legacy_need, legacy_six_fit_comparison=True), controlled_sources, RUN_CONFIG,
    RUN_ID + "-CONTROLLED", RUN_AS_OF_TS, extraction_audit)
print({"DONE": "V2_CONTROLLED_SAME_DEMAND", "wall_seconds": (datetime.now(IST)-controlled_started).total_seconds(), "metrics": controlled_result.metrics})''')]
    cells += [code('''if RUN_OPTIMIZER_SHADOW:
    print("START GLOBAL_OPTIMIZER_SHADOW")
    optimizer_started = datetime.now(IST)
    optimizer_sources = deepcopy(sources)
    optimizer_result = enrich_result(run_global_optimizer_shadow(optimizer_sources, RUN_CONFIG, RUN_ID + "-OPT"), optimizer_sources, RUN_CONFIG, RUN_ID + "-OPT", RUN_AS_OF_TS, extraction_audit)
    print({"DONE": "GLOBAL_OPTIMIZER_SHADOW", "wall_seconds": (datetime.now(IST)-optimizer_started).total_seconds(), "metrics": optimizer_result.metrics})
else:
    print("SKIP GLOBAL_OPTIMIZER_SHADOW; set BOTTOMWEAR_RUN_OPTIMIZER_SHADOW=true to include it.")''')]
    cells += [section(4, "V1 frozen parity gate", "Compare the isolated V1 adapter with supplied frozen expected outputs.", "Optional V1_EXPECTED_METRICS_JSON.", "v1_parity_results.", "No parity claim without a matching frozen source/output fixture.", "Expected fixture missing or any baseline metric differs."), code('''expected_path = os.getenv("V1_EXPECTED_METRICS_JSON", "")
if expected_path:
    expected = json.loads(Path(expected_path).read_text(encoding="utf-8"))
    hash_match = expected.get("snapshot_hash") == snapshot_manifest["snapshot_hash"]
    parity_keys = ("need_options", "allocated_options", "unfilled_options", "allocated_units")
    rows = [{"METRIC":"SNAPSHOT_HASH","EXPECTED":expected.get("snapshot_hash"),"ACTUAL":snapshot_manifest["snapshot_hash"],"STATUS":"PASS" if hash_match else "FAIL"}]
    rows += [{"METRIC": k, "EXPECTED": expected.get(k), "ACTUAL": v1_result.metrics.get(k), "STATUS": "PASS" if hash_match and expected.get(k) == v1_result.metrics.get(k) else "FAIL"}
            for k in parity_keys]
else:
    rows = [{"METRIC": "FROZEN_V1_PARITY_FIXTURE", "EXPECTED": "SUPPLIED", "ACTUAL": "NOT_SUPPLIED", "STATUS": "FAIL"}]
v1_parity_results = pd.DataFrame(rows)
v1_parity_results''')]
    cells += [section(5, "Comparisons and acceptance gates", "Separate demand-model differences from allocation-algorithm differences.", "V1, V2, controlled same-demand V2, optimizer shadow, and V2 hard gates.", "need_comparison, strategy_comparison, controlled-demand checks, feature_comparison, acceptance_summary.", "The V1 baseline reads only the V1 ideal table; V2 reads only the V2 ideal table; the controlled run receives V1's exact six-fit demand.", "Any unexplained reconciliation failure or controlled-demand mismatch."), code('''v1_need_detail = v1_result.datasets["need_components"].copy()
v1_need_detail["FIT"] = v1_need_detail["FIT"].map(normalize_fit)
v1_need = v1_need_detail.groupby(["BRANCH_CODE", "FIT"], as_index=False).agg(V1_NEED=("NEED","sum"), V1_INV_MIX=("INV_MIX","max"), V1_NEED_RAW=("NEED_RAW","sum"))
v2_need = v2_result.datasets["need_components"].groupby(["BRANCH_CODE", "NORMALIZED_FIT"], as_index=False).agg(V2_NEED=("NEED","sum"), V2_FULL_OPTION_INV_MIX=("FULL_OPTION_INV_MIX","max"), V2_NEED_RAW=("NEED_RAW","sum")).rename(columns={"NORMALIZED_FIT":"FIT"})
need_comparison = v1_need.merge(v2_need, on=["BRANCH_CODE","FIT"], how="outer").fillna(0)
need_comparison["NEED_DELTA"] = need_comparison["V2_NEED"] - need_comparison["V1_NEED"]
need_comparison["MIX_DELTA"] = need_comparison["V2_FULL_OPTION_INV_MIX"] - need_comparison["V1_INV_MIX"]
need_comparison["ATTRIBUTION_CODE"] = need_comparison["NEED_DELTA"].map(lambda x: "NO_NEED_CHANGE" if x == 0 else "V2_APPROVED_FIT_PLUS_FULL_OPTION_MIX_AND_BASE_STOCK_RULES")

store_meta = v2_result.datasets["store_dim"][["BRANCH_CODE","CLUSTER"]].merge(
    v2_result.datasets["priority"][["BRANCH_CODE","TARGET_RANK","VALID_TARGET"]], on="BRANCH_CODE", how="left")
store_meta["PRIORITY_BAND"] = store_meta["VALID_TARGET"].map({True:"VALID_TARGET_PRIORITY",False:"FALLBACK_TARGET_PRIORITY"}).fillna("NO_PRIORITY")
sku_colours = v2_result.datasets["sku_dim"].set_index("SKU_GROUP")["NORMALIZED_COLOUR"].to_dict()
start_colour = v2_result.datasets["colour_scorecard"].pivot_table(index="BRANCH_CODE", columns="NORMALIZED_COLOUR", values="START_UNITS", aggfunc="max", fill_value=0)

def strategy_store_fit(result, strategy):
    n = result.datasets["need_components"].copy()
    fit_col = "NORMALIZED_FIT" if "NORMALIZED_FIT" in n else "FIT"
    n["FIT"] = n[fit_col].map(normalize_fit)
    n = n.groupby(["BRANCH_CODE","FIT"], as_index=False)["NEED"].sum().rename(columns={"NEED":"NEED_OPTIONS"})
    a = result.datasets["allocation_options"].copy()
    if len(a):
        a["FIT"] = a["FIT"].map(normalize_fit)
        if "EFFECTIVE_DEPTH" not in a: a["EFFECTIVE_DEPTH"] = a.get("TOTAL_UNITS", 0)
        if "DEPTH_FALLBACK_USED" not in a: a["DEPTH_FALLBACK_USED"] = False
        ag = a.groupby(["BRANCH_CODE","FIT"], as_index=False).agg(ALLOCATED_OPTIONS=("SKU_GROUP","size"), ALLOCATED_UNITS=("EFFECTIVE_DEPTH","sum"), FALLBACK_OPTIONS=("DEPTH_FALLBACK_USED","sum"))
    else:
        ag = pd.DataFrame(columns=["BRANCH_CODE","FIT","ALLOCATED_OPTIONS","ALLOCATED_UNITS","FALLBACK_OPTIONS"])
    out = n.merge(ag, on=["BRANCH_CODE","FIT"], how="outer").fillna(0)
    out["UNFILLED_OPTIONS"] = out["NEED_OPTIONS"] - out["ALLOCATED_OPTIONS"]
    u = result.datasets["allocation_units"].copy()
    if len(u):
        u = u.merge(v2_result.datasets["store_dim"][["BRANCH_CODE","ZONE"]], on="BRANCH_CODE", how="left")
        u["FIT"] = u["FIT"].map(normalize_fit)
        u["SAME_REGION_UNITS"] = u["ALLOCATED_QTY"].where(u["WAREHOUSE_LOCATION"].eq(u["ZONE"]), 0)
        ug = u.groupby(["BRANCH_CODE","FIT"], as_index=False).agg(SAME_REGION_UNITS=("SAME_REGION_UNITS","sum"), WAREHOUSES_USED=("WAREHOUSE_LOCATION","nunique"))
        out = out.merge(ug, on=["BRANCH_CODE","FIT"], how="left")
    out[["SAME_REGION_UNITS","WAREHOUSES_USED"]] = out.reindex(columns=["SAME_REGION_UNITS","WAREHOUSES_USED"]).fillna(0)
    mapped = result.datasets.get("wms_mapping", pd.DataFrame())
    feasible_by_store = mapped.groupby("BRANCH_CODE")["WMS_FEASIBLE_QTY"].sum().to_dict() if len(mapped) else {}
    out["WMS_FEASIBLE_UNITS"] = out["BRANCH_CODE"].map(feasible_by_store).fillna(0)
    out["WMS_FEASIBLE_PCT"] = out["WMS_FEASIBLE_UNITS"].div(out.groupby("BRANCH_CODE")["ALLOCATED_UNITS"].transform("sum").replace(0, pd.NA)).fillna(1.0)
    colour_alloc = {b:{} for b in out["BRANCH_CODE"].unique()}
    for row in a.to_dict("records") if len(a) else []:
        colour = row.get("NORMALIZED_COLOUR") or sku_colours.get(row.get("SKU_GROUP"), "Others")
        colour_alloc.setdefault(row["BRANCH_CODE"], {})[colour] = colour_alloc.setdefault(row["BRANCH_CODE"], {}).get(colour, 0) + int(row.get("EFFECTIVE_DEPTH", row.get("TOTAL_UNITS", 0)))
    colour_metrics = {}
    for branch in out["BRANCH_CODE"].unique():
        values = {c:int(start_colour.loc[branch,c]) if branch in start_colour.index and c in start_colour.columns else 0 for c in COLOUR_RULES}
        for c,q in colour_alloc.get(branch,{}).items(): values[c if c in COLOUR_RULES else "Others"] += q
        total = sum(values.values())
        within = 0; distance = 0.0
        for c,rule in COLOUR_RULES.items():
            share = values[c]/total if total else 0
            within += int(rule["lower"] <= share <= rule["upper"])
            distance += abs(share-rule["target"])
        colour_metrics[branch] = (within, distance)
    out["COLOUR_FAMILIES_WITHIN_RANGE"] = out["BRANCH_CODE"].map(lambda b: colour_metrics[b][0])
    out["COLOUR_DISTANCE_TO_TARGET"] = out["BRANCH_CODE"].map(lambda b: colour_metrics[b][1])
    out = out.merge(store_meta[["BRANCH_CODE","CLUSTER","TARGET_RANK","PRIORITY_BAND"]], on="BRANCH_CODE", how="left")
    out.insert(0,"STRATEGY",strategy)
    return out

strategy_frames = [
    strategy_store_fit(v1_result,"V1_BASELINE"),
    strategy_store_fit(v2_result,"V2_HEURISTIC"),
    strategy_store_fit(controlled_result,"V2_CONTROLLED_SAME_DEMAND"),
]
if optimizer_result is not None:
    strategy_frames.append(strategy_store_fit(optimizer_result,"GLOBAL_OPTIMIZER_SHADOW"))
strategy_comparison = pd.concat(strategy_frames, ignore_index=True)
v1_alloc = int(v1_result.metrics["allocated_options"]); controlled_alloc = int(controlled_result.metrics["allocated_options"])
v1_dispatch = int(v1_result.metrics["wms_feasible_units"]); controlled_dispatch = int(controlled_result.metrics["wms_feasible_units"])
shared_need_total = int(shared_legacy_need["NEED"].sum())
comparative_acceptance = pd.DataFrame([
    {"RUN_ID":RUN_ID,"CHECK":"CONTROLLED_SHARED_DEMAND_EQUALS_V1","STATUS":"PASS" if controlled_result.metrics["need_options"] == shared_need_total == v1_result.metrics["need_options"] else "FAIL","OBSERVED":f"V1={v1_result.metrics['need_options']}; SHARED={shared_need_total}; V2={controlled_result.metrics['need_options']}","DETAIL":"Identical V1 six-fit demand is supplied to controlled V2"},
    {"RUN_ID":RUN_ID,"CHECK":"CONTROLLED_V2_OPTION_FULFILMENT_GTE_V1","STATUS":"PASS" if controlled_alloc >= v1_alloc else "FAIL","OBSERVED":f"{controlled_alloc}>={v1_alloc}","DETAIL":"Same frozen snapshot, same six-fit demand, independent ledgers"},
    {"RUN_ID":RUN_ID,"CHECK":"CONTROLLED_V2_DISPATCHABLE_UNITS_GTE_V1","STATUS":"PASS" if controlled_dispatch >= v1_dispatch else "FAIL","OBSERVED":f"{controlled_dispatch}>={v1_dispatch}","DETAIL":"Same demand; authoritative WMS-feasible units"},
])
feature_comparison = pd.DataFrame([
    {"FEATURE":"FIT_NORMALIZATION","OBSERVED":len(v2_result.datasets["unmapped_fit_corrections"]),"EVIDENCE":"Unmapped raw fits quarantined to OTHERS"},
    {"FEATURE":"PLUS_SIZE_EXCLUSION","OBSERVED":int(v2_result.datasets["sku_dim"]["IS_PLUS_SIZE"].sum()),"EVIDENCE":"Permanent prefix exclusions audited"},
    {"FEATURE":"FULL_OPTION_UNIT_MIX","OBSERVED":float(need_comparison["MIX_DELTA"].abs().sum()),"EVIDENCE":"V1 all-inventory versus V2 qualifying-unit mix delta"},
    {"FEATURE":"CORE_SIZE_CORRECTION","OBSERVED":int(v2_result.datasets["allocation_options"]["CORE_CORRECTIONS"].ne("{}").sum()) if len(v2_result.datasets["allocation_options"]) else 0,"EVIDENCE":"Accepted options with audited correction"},
    {"FEATURE":"COLOUR_GUARDRAIL","OBSERVED":float(strategy_comparison.loc[strategy_comparison["STRATEGY"].eq("V2_HEURISTIC"),"COLOUR_DISTANCE_TO_TARGET"].sum()),"EVIDENCE":"Post-allocation distance to target"},
    {"FEATURE":"WAREHOUSE_FILTERS","OBSERVED":int((~v2_result.datasets["warehouse_dim"]["IN_SCOPE"]).sum()),"EVIDENCE":"Excluded warehouse/facility rows"},
    {"FEATURE":"DEPTH_FALLBACK","OBSERVED":int(v2_result.datasets["allocation_options"]["DEPTH_FALLBACK_USED"].sum()) if len(v2_result.datasets["allocation_options"]) else 0,"EVIDENCE":"Fallback allocation count"},
])
strategy_rows = [
    {"STRATEGY":"V1_BASELINE",**v1_result.metrics},
    {"STRATEGY":"V2_HEURISTIC",**v2_result.metrics},
    {"STRATEGY":"V2_CONTROLLED_SAME_DEMAND",**controlled_result.metrics},
]
if optimizer_result is not None:
    strategy_rows.append({"STRATEGY":"GLOBAL_OPTIMIZER_SHADOW",**optimizer_result.metrics})
strategy_run_summary = pd.DataFrame(strategy_rows)
legacy_contract_results = validate_legacy_contracts(v2_result, RUN_ID)
acceptance_summary = pd.concat([v2_result.datasets["validation_results"], legacy_contract_results, comparative_acceptance, v1_parity_results.rename(columns={"METRIC":"CHECK","ACTUAL":"OBSERVED"}).assign(RUN_ID=RUN_ID, DETAIL="V1 parity requires matching frozen inputs and outputs")], ignore_index=True)
v2_result.datasets["validation_summary"] = acceptance_summary.groupby("STATUS", as_index=False).size().rename(columns={"size":"CHECK_COUNT"})
strategy_comparison''')]
    cells += [section(6, "Governed outputs", "Write V1 official shadow outputs and the consolidated V2 comparison workbook bundle.", "Validated datasets only.", "Legacy files, workbook bundle, consolidated workbook.", "V2 never emits official WMS output during shadow mode.", "Output-contract or workbook-build failure."), code('''output_dir = Path(RUN_CONFIG.output_directory); output_dir.mkdir(parents=True, exist_ok=True)
v2_result.datasets["run_metadata"] = pd.DataFrame([{"RUN_ID":RUN_ID,"RUN_AS_OF_TS":RUN_AS_OF_TS,"RULE_VERSION":RULE_VERSION,"RUN_STATUS":"SHADOW","INPUT_MODE":INPUT_MODE,"SNAPSHOT_HASH":snapshot_manifest["snapshot_hash"],"CONFIG_JSON":json.dumps(RUN_CONFIG.__dict__,default=list,sort_keys=True),"MANUAL_FRESHNESS_VERIFIED":os.getenv("BOTTOMWEAR_FRESHNESS_VERIFIED","false").lower()=="true"}])
v2_result.datasets["need_comparison"] = need_comparison
v2_result.datasets["controlled_comparison_demand"] = shared_legacy_need
v2_result.datasets["controlled_strategy_comparison"] = strategy_store_fit(controlled_result,"V2_CONTROLLED_SAME_DEMAND")
v2_result.datasets["strategy_comparison"] = strategy_comparison
v2_result.datasets["strategy_run_summary"] = strategy_run_summary
v2_result.datasets["feature_comparison"] = feature_comparison
v2_result.datasets["validation_results"] = acceptance_summary
if INPUT_MODE != "SYNTHETIC":
    # During pre-cutover shadow testing only V1 may create official operational output.
    print("V1 official output must be produced by the approved V1 operating notebook/adapter after parity passes.")
node = os.getenv("CODEX_BUNDLED_NODE", "node")
output_started = datetime.now(IST)
bundle_path = export_dataset_bundle(v2_result, output_dir)
if os.getenv("BOTTOMWEAR_BUILD_WORKBOOK", "false").lower() == "true":
    subprocess.run([node, "build_v2_workbooks.mjs", str(bundle_path), str(output_dir)], check=True)
    output_seconds = (datetime.now(IST)-output_started).total_seconds()
    v2_result.datasets["strategy_run_summary"]["OUTPUT_SECONDS_FIRST_PASS"] = output_seconds
    v2_result.datasets["performance_metrics"] = v2_result.datasets["strategy_run_summary"].copy()
    bundle_path = export_dataset_bundle(v2_result, output_dir)
    subprocess.run([node, "build_v2_workbooks.mjs", str(bundle_path), str(output_dir)], check=True)
    print(output_dir / "Bottomwear_Allocation_V2_Audit.xlsx")
else:
    v2_result.datasets["strategy_run_summary"]["OUTPUT_SECONDS_FIRST_PASS"] = 0.0
    v2_result.datasets["performance_metrics"] = v2_result.datasets["strategy_run_summary"].copy()
    bundle_path = export_dataset_bundle(v2_result, output_dir)
    print({"workbook_build": "SKIPPED", "bundle_path": str(bundle_path)})''')]
    cells += [section(7, "Run close", "Expose failures and close the shadow checkpoint.", "Acceptance results.", "Final status.", "No COMPLETE status when parity or hard gates fail.", "Any FAIL result."), code('''failed = acceptance_summary[acceptance_summary["STATUS"].eq("FAIL")]
RUN_STATUS = "PASS" if failed.empty else "BLOCKED_BY_VALIDATION"
print({"RUN_STATUS": RUN_STATUS, "FAILED_CHECKS": failed.get("CHECK", pd.Series(dtype=str)).tolist()})
RUN_STATUS''')]
    return cells


def production_cells():
    cells=[md("""# Bottomwear Allocation Engine V2 — Production

Clean operational notebook for the approved deterministic colour-aware heuristic only. It contains no V1 allocation implementation and no optimizer execution path.

**One notebook, every category (S4.2).** Set `BOTTOMWEAR_CATEGORY` to `JEANS` (default) or `TROUSERS`. The category resolves to a `CategorySpec` in section 1 and nothing below reads a category literal — the same reasoning that kept the engine from being forked. Jeans behaviour with the variable unset is unchanged.""")]
    cells += [section(0,"Run contract","Declare the production-only heuristic contract.","Approved rule version.","Run identifiers.","No optimizer or baseline path; read-only extraction; no live WMS submission.","Stop on invalid configuration or hard-gate failure."),code(PRODUCTION_IMPORTS)]
    cells += [section(1,"Typed configuration","Resolve governed production scope and the category spec that drives it.","Environment-backed run settings.","RUN_CONFIG and SPEC.","Default Pan-India, delivery disabled, category JEANS.","Unmatched/invalid filters, or a category with no registered CategorySpec."),code('''RUN_CONFIG = RunConfig(
    category=os.getenv("BOTTOMWEAR_CATEGORY", "JEANS"), run_day=os.getenv("BOTTOMWEAR_RUN_DAY") or None,
    delivery_filter_enabled=os.getenv("BOTTOMWEAR_DELIVERY_FILTER","false").lower()=="true",
    include=json.loads(os.getenv("BOTTOMWEAR_INCLUDE_JSON","{}")), exclude=json.loads(os.getenv("BOTTOMWEAR_EXCLUDE_JSON","{}")),
    # Both default to "true", so an unset environment reproduces today's behaviour
    # exactly. They were hardcoded, which meant the one pair of knobs most worth varying
    # in a comparison could only be changed by editing the generator.
    enable_colour_guardrail=os.getenv("BOTTOMWEAR_COLOUR_GUARDRAIL","true").lower()=="true",
    enable_depth_fallback=os.getenv("BOTTOMWEAR_DEPTH_FALLBACK","true").lower()=="true",
    # Sale stock (BDAY SALE / EOSS) is ALLOCATED by default since 2026-10-08. Set
    # BOTTOMWEAR_EXCLUDE_SALE_STOCK=true to hold it back again.
    exclude_sale_stock=os.getenv("BOTTOMWEAR_EXCLUDE_SALE_STOCK","false").lower()=="true",
    output_directory=os.getenv("BOTTOMWEAR_OUTPUT_DIR", f"outputs/{RUN_ID}"), rule_version=RULE_VERSION,
).normalized()

# get_category_spec RAISES for an unregistered category rather than falling back to
# jeans. A typo in BOTTOMWEAR_CATEGORY must stop the run here, not silently allocate
# one category's stock against another category's ideal table.
SPEC = get_category_spec(RUN_CONFIG.category)

# Jeans' operational filenames are the frozen V1 contract and must stay "Denims_".
# Every other category takes its own output_prefix, so a trousers run cannot overwrite
# a jeans run that shares an output directory.
LEGACY_LABEL = os.getenv("BOTTOMWEAR_LEGACY_LABEL") or ("Denims_" if SPEC.key == "jeans" else SPEC.output_prefix)

print({"category": SPEC.category, "spec_key": SPEC.key, "ideal_table": SPEC.ideal_table,
       "warehouse_category": SPEC.warehouse_category, "active_fits": sorted(SPEC.active_fit_values),
       "held_fits": sorted(SPEC.inactive_fits), "family_policy": SPEC.family_policy,
       "excluded_sku_prefixes": SPEC.excluded_sku_prefixes, "output_prefix": SPEC.output_prefix,
       "dashboard_key": SPEC.dashboard_key, "legacy_label": LEGACY_LABEL,
       "supports_v1_comparison": SPEC.supports_v1_comparison})
RUN_CONFIG''')]
    cells += [section(2,"Secure extraction and frozen snapshot","Extract this category's sources once, or load an approved snapshot.","Approved env credentials or snapshot directory.","Immutable sources.","Extraction is read-only, one connection attempt, no retry, externalbrowser SSO; the two category-filtered queries point at SPEC's tables. Production defaults to SNAPSHOT and rejects synthetic input unless explicitly enabled for a test run.","Missing credentials, hash mismatch, snapshot/category mismatch, or synthetic mode without explicit test flag."),code(acquire_cell("SNAPSHOT", include_v1_comparison=False, spec_var="SPEC") + '''
if INPUT_MODE == "SYNTHETIC" and os.getenv("BOTTOMWEAR_ALLOW_SYNTHETIC_PRODUCTION_TEST","false").lower() != "true":
    raise RuntimeError("Synthetic mode is test-only; set BOTTOMWEAR_ALLOW_SYNTHETIC_PRODUCTION_TEST=true explicitly.")

# S4.3. A snapshot carries the category it was extracted for. Loading a jeans snapshot
# under BOTTOMWEAR_CATEGORY=TROUSERS would run the trousers spec against the jeans ideal
# table and the jeans warehouse filter -- a silently wrong answer, not an error, because
# every frame has the right SHAPE. Snapshots written before S4.2 carry no category key;
# those are accepted with a warning rather than failed, since the jeans production path
# predates the field.
snapshot_category = (snapshot_manifest.get("metadata", {}) or {}).get("category")
if snapshot_category and snapshot_category != SPEC.category:
    raise RuntimeError(f"Snapshot was extracted for {snapshot_category}; this run is configured "
                       f"for {SPEC.category}. Snapshots are category-specific -- extract one for "
                       f"{SPEC.category} rather than reusing this directory.")
if not snapshot_category and INPUT_MODE == "SNAPSHOT":
    print(f"NOTE: snapshot carries no category key (written before S4.2); assuming {SPEC.category}.")''')]
    cells += [section(3,"Deterministic V2 heuristic","Run need, allocation, colour, fallback, reasons, and transactional ledgers.","Deep copy of frozen sources, RUN_CONFIG and SPEC.","Enriched V2 EngineResult.","Source frames remain immutable; all allocated options have core sizes and exact effective depth; every active fit has ideal-table coverage.","Schema, configuration, or ledger failure."),code('''# A fit with no row in the ideal table generates ZERO need however active the spec says
# it is, so a run can look healthy while one fit is silently absent. This is exactly how
# the trousers BELLBOTTOM hold stayed invisible until 2026-09-30. Reported, not raised:
# it is a data question, and the rest of the run is still valid output.
ideal_fits = {normalize_fit(v, SPEC) for v in sources["offline_ideal"]["META1"]}
missing_ideal_fits = sorted(f for f in SPEC.active_fit_values if f not in ideal_fits)
print({"ideal_table_fits": sorted(ideal_fits), "active_fits_with_no_ideal_row": missing_ideal_fits})
if missing_ideal_fits:
    print(f"*** WARNING: {missing_ideal_fits} are active in {SPEC.category} but have no row in "
          f"{SPEC.ideal_table}. They will generate zero need. Investigate the source table.")

engine_sources = deepcopy(sources)
result = enrich_result(run_v2_heuristic(engine_sources, RUN_CONFIG, RUN_ID, spec=SPEC),
                       engine_sources, RUN_CONFIG, RUN_ID, RUN_AS_OF_TS, extraction_audit, spec=SPEC)
result.metrics''')]
    cells += [section(4,"Acceptance gates","Require reconciled, WMS-feasible output before official export.","validation_results.","run_status.","Every hard production gate passes.","Any FAIL blocks official files but preserves audit evidence."),code('''validation_results = pd.concat([result.datasets["validation_results"], validate_legacy_contracts(result, RUN_ID)], ignore_index=True)
result.datasets["validation_results"] = validation_results
result.datasets["validation_summary"] = validation_results.groupby("STATUS", as_index=False).size().rename(columns={"size":"CHECK_COUNT"})
failed = validation_results[validation_results["STATUS"].eq("FAIL")]
run_status = "PASS" if failed.empty else "BLOCKED_BY_VALIDATION"
display(validation_results) if "display" in globals() else print(validation_results.to_string(index=False))
print(run_status)''')]
    cells += [section(5,"Legacy operational outputs","Write this category's compatibility files only after hard gates pass.","Validated heuristic result and SPEC.","Legacy CSV, WMS order, and dashboard object, named for the category.","No infeasible row enters the WMS order; the order's units reconcile exactly against the engine's; jeans filenames are unchanged.","Any validation failure, contract-write error, or WMS reconciliation mismatch."),code('''# A run id makes this unique, so the guard only fires when BOTTOMWEAR_OUTPUT_DIR points at
# a directory a previous run already filled -- which is exactly the case where the
# previous run's numbers may already have been read and quoted.
output_dir = prepare_output_directory(
    RUN_CONFIG.output_directory,
    allow_overwrite=os.getenv("BOTTOMWEAR_ALLOW_OVERWRITE", "false").lower() == "true")
legacy_paths = {}
if run_status != "PASS":
    # Hard rule 4. A failing gate blocks operational output; the audit workbook below
    # is still generated so the evidence for the failure survives.
    print("Official operational outputs blocked; audit workbook will still be generated.")
else:
    legacy_paths = write_legacy_outputs(result, output_dir, RUN_TS,
                                        label=LEGACY_LABEL, spec=SPEC)
    print({k:str(v) for k,v in legacy_paths.items()})

    # The WMS order moves real stock, so its units must equal the engine's exactly. A
    # silent shortfall here would dispatch less than was allocated and leave the
    # difference invisible in every other artefact.
    legacy = build_legacy_frames(result)
    units = result.datasets["allocation_units"]
    engine_units = int(units["ALLOCATED_QTY"].sum()) if len(units) else 0
    wms = legacy["legacy_wms_order"]
    qty_col = next((c for c in wms.columns if "QTY" in c.upper()), None)
    wms_units = int(pd.to_numeric(wms[qty_col], errors="coerce").fillna(0).sum()) if qty_col else -1
    combined_units = int(pd.to_numeric(legacy["legacy_combined"]["TOTAL_UNITS"], errors="coerce").fillna(0).sum())
    split_units = int(pd.to_numeric(legacy["legacy_store_splits"]["TOTAL_UNITS"], errors="coerce").fillna(0).sum())
    store_col = next((c for c in wms.columns if "STORE" in c.upper()), None)
    print({"engine_units": engine_units, "combined_units": combined_units, "split_units": split_units,
           "wms_units": wms_units,
           "engine_stores": int(result.datasets["allocation_options"]["BRANCH_CODE"].nunique()) if len(result.datasets["allocation_options"]) else 0,
           "wms_stores": int(wms[store_col].nunique()) if store_col else -1})
    if not (engine_units == combined_units == split_units == wms_units):
        # This failure used to raise HERE, which skipped section 6 entirely -- no
        # run_metadata, no dataset bundle. So the single most dangerous outcome the
        # notebook can reach was also the only one that left nothing to diagnose from,
        # directly contradicting section 6's own stated contract. It is now recorded as
        # a gate like every other gate, section 6 writes the evidence, and section 7
        # raises. The run still fails; it fails *after* the evidence exists.
        run_status = "BLOCKED_BY_WMS_RECONCILIATION"
        validation_results = pd.concat([validation_results, pd.DataFrame([{
            "RUN_ID": RUN_ID, "CHECK": "WMS_UNIT_RECONCILIATION", "STATUS": "FAIL",
            "OBSERVED": f"engine={engine_units} combined={combined_units} splits={split_units} wms={wms_units}",
            "DETAIL": "Operational files disagree on allocated units. DO NOT DISPATCH."}])],
            ignore_index=True)
        print(f"BLOCKED_BY_WMS_RECONCILIATION for {SPEC.category}: engine {engine_units:,}, "
              f"combined {combined_units:,}, splits {split_units:,}, wms {wms_units:,}. "
              f"Files were written before the mismatch was detected -- DO NOT DISPATCH THEM.")
    else:
        print(f"Reconciled: {engine_units:,} units across every operational file.")''')]
    cells += [section(6,"Consolidated V2 audit workbook","Generate every operational-control and audit worksheet.","All governed datasets.","Bottomwear_Allocation_V2_Audit.xlsx.","Workbook is generated even for a blocked run so evidence is durable; run_metadata stamps the category that produced it.","Workbook export or inspection failure."),code('''# CATEGORY/SPEC_KEY/IDEAL_TABLE are stamped here because one notebook now produces
# both categories: without them an audit workbook is indistinguishable from the other
# category's, and the workbook filename itself does not carry the category.
result.datasets["run_metadata"] = build_run_metadata(
    run_id=RUN_ID, run_as_of_ts=RUN_AS_OF_TS, run_status=run_status, input_mode=INPUT_MODE,
    spec=SPEC, config=RUN_CONFIG, snapshot_hash=snapshot_manifest["snapshot_hash"],
    legacy_label=LEGACY_LABEL, entry_point="notebook", rule_version=RULE_VERSION,
    duration_seconds=result.metrics.get("runtime_seconds"))
build_workbook = os.getenv("BOTTOMWEAR_BUILD_WORKBOOK", "true").lower() == "true"
if build_workbook:
    node = os.getenv("CODEX_BUNDLED_NODE", "node")
    output_started = datetime.now(IST)
    bundle_path = export_dataset_bundle(result, output_dir)
    subprocess.run([node, "build_v2_workbooks.mjs", str(bundle_path), str(output_dir)], check=True)
    result.metrics["output_seconds_first_pass"] = (datetime.now(IST)-output_started).total_seconds()
    result.datasets["performance_metrics"] = pd.DataFrame([result.metrics])
    bundle_path = export_dataset_bundle(result, output_dir)
    subprocess.run([node, "build_v2_workbooks.mjs", str(bundle_path), str(output_dir)], check=True)
    print(output_dir / "Bottomwear_Allocation_V2_Audit.xlsx")
else:
    # The bundle is written even when the XLSX build is skipped. It is a cheap JSON dump
    # and it is the ONLY place colour_scorecard, wms_minimum_order_audit, family_* and
    # need_components survive -- the legacy CSVs carry none of them. Without it a run
    # summary (colour mix, minimum-order audit, fit-wise fill) can only be produced by
    # re-running the whole engine, which is what used to happen.
    bundle_path = export_dataset_bundle(result, output_dir)
    print({"workbook_build": "SKIPPED", "dataset_bundle": str(bundle_path)})

# The PUBLISH bundle is separate from the workbook bundle on purpose. The workbook wants
# every decision trace and reaches 300-560 MB; a dashboard needs neither that size nor
# candidate_evaluations, and cannot json.load() a file that big. This writes the slim one
# as well, whatever BOTTOMWEAR_BUILD_WORKBOOK was set to.
#
# NOTE: the workbook bundle written just above is KEPT so nothing that reads it changes.
# It is now redundant -- the publish bundle carries colour_scorecard,
# wms_minimum_order_audit, family_* and need_components too, at roughly a quarter the
# size -- so that write can be dropped whenever you want to reclaim the disk.
if "performance_metrics" not in result.datasets:
    result.datasets["performance_metrics"] = pd.DataFrame([result.metrics])
if os.getenv("BOTTOMWEAR_EXPORT_BUNDLE", "true").lower() == "true":
    publish_path = export_dataset_bundle(result, output_dir, exclude=PUBLISH_EXCLUDE,
                                         filename=PUBLISH_BUNDLE_FILENAME)
    print({"publish_bundle": str(publish_path),
           "mb": round(publish_path.stat().st_size / (1024*1024), 1),
           "excluded": list(PUBLISH_EXCLUDE)})
else:
    print("Publish bundle skipped; nothing downstream can read this run.")''')]
    cells += [section(7,"Run close","Publish concise reconciliation and close resources.","Result metrics and validation gates.","Final production status.","No database connection remains open; no external WMS submission occurs.","Any hard-gate failure remains BLOCKED_BY_VALIDATION."),code('''print({"RUN_ID":RUN_ID,"CATEGORY":SPEC.category,"RUN_STATUS":run_status,
       "LEGACY_FILES":{k:str(v) for k,v in legacy_paths.items()} or "BLOCKED",**result.metrics})
run_status

# A WMS mismatch is still fatal -- it was fatal before this check moved. The raise sits
# here rather than in section 5 so run_metadata and the bundles exist first. A validation
# block is NOT raised, exactly as before: it writes no operational files, so there is
# nothing to mis-dispatch and the run is allowed to close cleanly for inspection.
if run_status == "BLOCKED_BY_WMS_RECONCILIATION":
    raise RuntimeError(f"WMS reconciliation failed for {SPEC.category}. Evidence written to "
                       f"{output_dir}; the operational files there MUST NOT be dispatched.")
''')]
    return cells


def write_notebook(path, cells):
    nb={"cells":cells,"metadata":{"kernelspec":{"display_name":"Python 3","language":"python","name":"python3"},"language_info":{"name":"python","version":"3.12"}},"nbformat":4,"nbformat_minor":5}
    Path(path).write_text(json.dumps(nb,indent=1),encoding="utf-8")


if __name__ == "__main__":
    write_notebook("Bottomwear_Allocation_V2_Validation.ipynb", validation_cells())
    write_notebook("Bottomwear_Allocation_Engine_V2.ipynb", production_cells())
