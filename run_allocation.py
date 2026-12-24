#!/usr/bin/env python
"""Run one allocation from a dispatch request. The headless entry point CI calls.

    python run_allocation.py --request request.json --snapshot-dir DIR
                             --output-directory outputs/dispatch-<token>

Category-generic by construction: the spec comes from `get_category_spec`, never from a
module-level constant. `run_trousers_live.py` is the proven interactive CLI and stays as
it is; this is the same engine call driven by a request file instead of argv, so a
dispatched run and a hand-run produce the same artefacts.

What it guarantees, because the dashboard depends on all four:

* **`run_metadata` is always written**, through the same `build_run_metadata` the notebook
  uses, so a CLI run is not invisible to anything that reads a run's identity.
* **The publish bundle is always exported** (`PUBLISH_EXCLUDE`, slim), so `publish_run.py`
  has something to read without the 300-500 MB workbook.
* **A gate failure is a RUN_STATUS, not a crash.** `BLOCKED_BY_VALIDATION` is published in
  full and `promote_run.py` is what refuses to make it `latest` (plan E5).
* **`.run_id` is written into the output directory**, because the workflow needs the id
  and `workflow_dispatch` gave it no way to learn one.

TWO ENGINES, one entry point. `allocation_type` picks between them:

* **FRESH** - `run_v2_heuristic`. New allocation against ideal. Exports the publish
  bundle, so the run appears in the dashboard's run history.
* **RPL** - `run_replenishment` + `enrich_rpl_result`. Top-ups against the planning
  ledger. It produces its OWN datasets (`rpl_candidates`, `wms_order`, ...), NOT the
  store/store-fit payloads the read-only tabs are built on, so **no publish bundle is
  exported and an RPL run does not become a browsable run.** Its artefacts are the CSVs
  and the WMS file, which is what the manual `run_rpl.py` produces today.

RPL is NOT fresh with a flag flipped, and the settings do not carry over. It ignores
`enable_colour_guardrail`, `enable_depth_fallback` and `priority_method` entirely, and it
*raises* on `delivery_filter_enabled` because `RPL_ORDER_DAY` is not wired. Those are
refused in `validate_run_request.py` with a reason rather than reaching the engine, so a
request cannot ask for something the engine will silently drop.

Exit codes: 0 ran and all hard gates passed · 3 ran, hard gates failed (still published,
still evidence) · 1 did not run.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from copy import deepcopy
from pathlib import Path

import pandas as pd

from bottomwear_rpl_engine import (RPL_MAX_HELD, RPL_NEED_DAYS, RPL_PARETO_PCT, RPL_REQUIRE_FULL_SIZE,
                                   enrich_rpl_result, run_replenishment)
from bottomwear_v2_engine import RunConfig, enrich_result, get_category_spec, run_v2_heuristic
from bottomwear_v2_io import (PUBLISH_BUNDLE_FILENAME, PUBLISH_EXCLUDE, build_run_metadata,
                              export_dataset_bundle, load_frozen_snapshot,
                              prepare_output_directory)

IST = "Asia/Kolkata"


def config_from_request(request: dict) -> tuple[RunConfig, str]:
    """Build the RunConfig the engine will run, from the request's own config_json.

    Only fields `RunConfig` actually defines are passed through. `validate_run_request.py`
    has already refused anything else, loudly -- this is the belt to that braces, so a
    dispatch that skipped validation cannot inject an unknown keyword and crash the
    engine with a TypeError instead of a reason.
    """
    raw = request.get("config_json") or {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    import dataclasses
    allowed = {f.name for f in dataclasses.fields(RunConfig)}
    kwargs = {k: v for k, v in raw.items() if k in allowed}

    category = str(request.get("category") or kwargs.get("category") or "JEANS").upper()
    kwargs["category"] = category
    if request.get("run_day"):
        kwargs["run_day"] = request["run_day"]
    return RunConfig(**kwargs).normalized(), category


def allocation_type_of(request: dict) -> str:
    """FRESH unless the request says otherwise.

    Defaulting matters: every request written before `allocation_type` existed, and every
    hand-written one, must keep meaning what it meant. An unknown value is refused rather
    than silently treated as FRESH -- dispatching the wrong ENGINE is not a typo.
    """
    value = str(request.get("allocation_type") or "FRESH").strip().upper()
    if value not in ("FRESH", "RPL"):
        raise SystemExit(f"allocation_type must be FRESH or RPL, not {value!r}. "
                         "IST is a separate entry point (run_ist.py).")
    return value


def rpl_options(request: dict) -> dict:
    """The RPL-only knobs, which are arguments to the PASS and not RunConfig fields.

    They travel in their own block rather than in `config_json`, because `config_json` is
    the RunConfig tail and `run_allocation.py` filters it against RunConfig's own fields.
    A max_held smuggled in there would be dropped without a word.
    """
    raw = request.get("rpl") or {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    held = raw.get("max_held", RPL_MAX_HELD)
    # 'none' removes the bar entirely, as --max-held none does on the CLI.
    max_held = None if held is None or str(held).strip().lower() == "none" else int(held)
    windows = [str(w).strip().upper() for w in (raw.get("excluded_windows") or []) if str(w).strip()]
    # Eligibility rules (2026-12-23); null switches one off for the run.
    pareto = raw.get("pareto_pct", RPL_PARETO_PCT)
    need = raw.get("need_days", RPL_NEED_DAYS)
    return {"max_held": max_held, "excluded_windows": windows,
            # ON since 2026-11-02. Unlike FRESH, RPL can turn it off for ONE run.
            "facility_minimum": bool(raw.get("facility_minimum", True)),
            "pareto_pct": None if pareto is None else float(pareto),
            "need_days": None if need is None else int(need),
            "require_full_size": bool(raw.get("require_full_size", RPL_REQUIRE_FULL_SIZE))}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--request", required=True)
    ap.add_argument("--snapshot-dir", required=True)
    ap.add_argument("--output-directory", required=True)
    ap.add_argument("--force", action="store_true",
                    help="allow a non-empty output directory")
    args = ap.parse_args(argv)

    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    config, category = config_from_request(request)
    alloc_type = allocation_type_of(request)
    spec = get_category_spec(category)

    snapshot_dir = Path(args.snapshot_dir)
    sources, manifest = load_frozen_snapshot(snapshot_dir)
    # The snapshot knows how it was extracted; build_run_metadata reads this variable.
    # setdefault, so an explicit value from the environment still wins.
    if manifest.get("auth_method"):
        os.environ.setdefault("BOTTOMWEAR_AUTH_METHOD", str(manifest["auth_method"]))

    # Stock held by SAVED allocations (stock_blocks.py). Subtracted before either engine
    # sees the sources, so a second run today cannot hand out the same units again.
    # BOTTOMWEAR_APPLY_BLOCKS=false turns it off for a replay that must be byte-identical.
    block_summary = None
    if os.getenv("BOTTOMWEAR_APPLY_BLOCKS", "true").lower() == "true":
        from stock_blocks import apply_active_blocks
        block_summary = apply_active_blocks(sources, "jeans" if category == "JEANS" else "trousers")

    run_ts = pd.Timestamp.now(tz=IST)
    token = str(request.get("client_run_token") or "")
    # Time-sortable and unique. Two runs of one snapshot must be distinguishable, so the
    # id is NOT derived from the snapshot -- provenance lives in SNAPSHOT_HASH.
    # The prefix names the ENGINE. `run_rpl.py` writes RPL-<CAT>-<stamp>; keeping the
    # family here means a run id still says which engine produced it, which matters now
    # that two of them write into the same index.
    prefix = "BWV2" if alloc_type == "FRESH" else f"RPL-{category}"
    run_id = f"{prefix}-{run_ts:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"

    print(f"Category      : {category}")
    print(f"Allocation    : {alloc_type}")
    print(f"Snapshot      : {snapshot_dir.name}")
    # ASCII only, deliberately. This prints to a Windows cp1252 console and to a CI log;
    # the project has already lost a run's exit code to a UnicodeEncodeError on an emoji
    # (server.py, 2026-09-11). A status line is not worth a crash or a mojibake run id.
    print(f"Hash          : {manifest['snapshot_hash'][:16]}...  (SHA-256 validated on load)")
    print(f"Extracted     : {manifest.get('metadata', {}).get('run_as_of_ts')}")
    print(f"Run id        : {run_id}")
    print(f"Client token  : {token or '(none)'}")
    print(f"Cross-zone    : {'ALLOWED (own zone first)' if config.allow_cross_zone else 'OFF (own zone only)'}")
    rpl = rpl_options(request) if alloc_type == "RPL" else None
    if alloc_type == "FRESH":
        print(f"Guardrail     : {'ON' if config.enable_colour_guardrail else 'OFF'}")
        print(f"Depth fallback: {'ON' if config.enable_depth_fallback else 'OFF'}")
        print(f"Priority      : {config.priority_method}")
    else:
        # Printing the fresh settings on an RPL run would be a lie in the log: the RPL
        # engine never reads them.
        print(f"Max held      : {rpl['max_held'] if rpl['max_held'] is not None else 'none'}")
        print(f"Facility min  : {'ON' if rpl['facility_minimum'] else 'OFF'}")
        print(f"Excl. windows : {', '.join(rpl['excluded_windows']) or 'none'}")
        print(f"Pareto        : {'top ' + format(rpl['pareto_pct'], 'g') + '% by L30' if rpl['pareto_pct'] is not None else 'OFF'}")
        print(f"Need days     : {rpl['need_days'] or 'OFF'}")
        print(f"Full size post: {'ON' if rpl['require_full_size'] else 'OFF'}")
        print(f"Sale stock    : {'EXCLUDED' if config.exclude_sale_stock else 'included'}")
    for side in ("include", "exclude"):
        block = {k: len(v) for k, v in (getattr(config, side) or {}).items() if v}
        print(f"{side.capitalize():14s}: {block or 'none'}")
    print()

    if alloc_type == "FRESH":
        result = enrich_result(
            run_v2_heuristic(deepcopy(sources), config, run_id, spec=spec),
            deepcopy(sources), config, run_id, run_ts.isoformat(), spec=spec)
    else:
        result = enrich_rpl_result(
            run_replenishment(deepcopy(sources), config, run_id, spec=spec,
                              max_held=rpl["max_held"],
                              excluded_windows=rpl["excluded_windows"],
                              pareto_pct=rpl["pareto_pct"], need_days=rpl["need_days"],
                              require_full_size=rpl["require_full_size"]),
            deepcopy(sources), config, run_id,
            facility_minimum=rpl["facility_minimum"], spec=spec)
    datasets = result.datasets

    checks = datasets["validation_results"]
    failed = checks[checks["STATUS"].eq("FAIL")]
    run_status = "PASS" if not len(failed) else "BLOCKED_BY_VALIDATION"

    out = prepare_output_directory(Path(args.output_directory), allow_overwrite=args.force)
    for name, frame in datasets.items():
        if isinstance(frame, pd.DataFrame):
            frame.to_csv(out / f"{spec.output_prefix}{name}.csv", index=False)
    if block_summary:
        result.metrics["stock_blocks_applied"] = block_summary["blocks"]
        result.metrics["stock_blocked_live_units"] = block_summary["live_units_blocked"]
        result.metrics["stock_blocked_catalogue_units"] = block_summary["catalogue_units_blocked"]
    pd.Series(result.metrics).to_csv(out / f"{spec.output_prefix}metrics.csv")

    datasets["run_metadata"] = build_run_metadata(
        run_id=run_id, run_as_of_ts=run_ts.isoformat(), run_status=run_status,
        # What the OPERATOR asked for, not what this process happened to read. A
        # SNOWFLAKE run extracts live and then runs against the snapshot it just made --
        # recording that as "SNAPSHOT" would make a fresh run indistinguishable from a
        # replay of three-week-old data, which is the single most important thing a run
        # record has to get right.
        input_mode=str(request.get("input_mode") or "SNAPSHOT").upper(),
        spec=spec, config=config,
        snapshot_hash=manifest["snapshot_hash"],
        legacy_label=request.get("legacy_label") or None,
        entry_point="dispatch",
        duration_seconds=result.metrics.get("runtime_seconds"))
    datasets["run_metadata"].to_csv(out / f"{spec.output_prefix}run_metadata.csv", index=False)

    # The workflow has no other way to learn the id: workflow_dispatch returns 204.
    (out / ".run_id").write_text(run_id, encoding="utf-8")
    if token:
        (out / ".client_run_token").write_text(token, encoding="utf-8")

    # RPL's datasets are not the ones the read-only tabs are built on, so a bundle here
    # would publish a run that every tab renders empty. Said out loud rather than left
    # as an absence.
    if alloc_type != "FRESH":
        print("publish bundle: not exported - RPL artefacts are the CSVs and the WMS file")
    elif os.getenv("BOTTOMWEAR_EXPORT_BUNDLE", "true").lower() == "true":
        bundle = export_dataset_bundle(result, out, exclude=PUBLISH_EXCLUDE,
                                       filename=PUBLISH_BUNDLE_FILENAME)
        print(f"publish bundle: {bundle.name}  {bundle.stat().st_size / (1024 * 1024):.1f} MB")

    print(f"\n=== GATES === {dict(checks['STATUS'].value_counts())}")
    if len(failed):
        print(failed[["CHECK", "OBSERVED", "DETAIL"]].to_string(index=False))
    else:
        print("  No hard gate failed.")

    # The engine's metric keys are lowercase. Reading them as NEED_OPTIONS printed a
    # dash for every figure on a run that had them all -- a summary line that quietly
    # claims "no data" is worse than no summary line, because it looks like an answer.
    headline = result.metrics
    # RPL names its metrics `rpl_*` and publishes no `need_options`. Reading the fresh
    # keys on an RPL run would print a dash for every figure -- the same silent "no
    # data" that cost this script a readable summary once already. Different engine,
    # different keys, read deliberately.
    if alloc_type == "FRESH":
        need = headline.get("need_options")
        allocated = headline.get("allocated_options")
        unfilled = headline.get("unfilled_options")
    else:
        allocated = headline.get("rpl_allocated_options")
        unfilled = headline.get("rpl_unfilled_options")
        # RPL's need is what its candidates asked for: allocated + unfilled. The engine
        # gates the identity itself; this only restates it.
        need = None if None in (allocated, unfilled) else allocated + unfilled
    units = headline.get("allocated_units")
    missing = "-"
    print(f"\nrun_status    : {run_status}")
    print(f"need options  : {need if need is not None else missing}")
    print(f"allocated     : {allocated if allocated is not None else missing} options, "
          f"{units if units is not None else missing} units")
    print(f"unfilled      : {unfilled if unfilled is not None else missing} options")
    if None not in (need, allocated, unfilled):
        identity = "OK" if need == allocated + unfilled else "BROKEN"
        # The engine gates this too. Printing it is how a CI log says so without anyone
        # opening the payloads.
        print(f"identity      : {need} = {allocated} + {unfilled}  {identity}")
    if alloc_type == "RPL":
        print(f"stores served : {headline.get('rpl_stores_served', '-')}")
        print(f"wms feasible  : {headline.get('wms_feasible_units', '-')} units, "
              f"blocked {headline.get('wms_blocked_units', '-')}")
    print(f"output        : {out}")

    # A gate-failing run RAN. It is published, it is evidence, and promote_run.py is what
    # keeps it from becoming `latest`. Exiting 1 here would make the workflow skip the
    # publish step and destroy exactly the evidence that explains the failure.
    return 0 if run_status == "PASS" else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
