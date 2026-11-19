"""Byte-identity harness for the jeans production path.

Jeans is live. Every step of the trousers V2 parameterisation (CategorySpec) is
gated on this file: it runs the full governed jeans pipeline against a frozen
snapshot and hashes every emitted frame. If a hash moves and the change was not
deliberate, the refactor broke production behaviour.

    python test_category_parity.py --write-baseline   # first run only
    python test_category_parity.py                    # every run after that

The baseline lives in jeans_parity_baseline.json and is committed. It is not a
frozen snapshot -- it may be rewritten deliberately, but only with an explicit
--write-baseline and a commit message saying why.

## Why the baseline moved on 2026-10-05

`priority_method` defaults to FIT_NEED from 2026-10-05 (Kanishk), for BOTH categories.
Stores are now ranked within each fit on that fit's own need instead of inheriting one
rank computed from need summed across every fit, so the slot processing order changed
and with it the jeans allocation. This is an INTENDED jeans change -- the first one this
harness has been re-baselined for.

The pre-change baseline is kept beside it as `jeans_parity_baseline.pre-fitneed-20261005.json`.
Before re-baselining, the change was proved to be ordering-only: re-running this harness
with `priority_method="TOTAL_NEED"` reproduced **50 of 51 frames byte-identically**, the
one exception being `config_validation`, whose DETAIL string was edited to name the new
method. Nothing about need, the candidate pool or the ledger moved.

That control is the thing to repeat if this baseline is ever doubted: TOTAL_NEED must
still reproduce the pre-change frames. If it does not, something other than the ordering
changed and the bisect is on that, not on FIT_NEED.
"""
from __future__ import annotations

import argparse
import json
import sys
from copy import deepcopy
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import (
    RULE_VERSION,
    RunConfig,
    enrich_result,
    run_v2_heuristic,
    stable_frame_hash,
)
from bottomwear_v2_io import (
    build_legacy_frames,
    legacy_dashboard_payload,
    load_frozen_snapshot,
    validate_legacy_contracts,
)

HERE = Path(__file__).resolve().parent
# The newest real (non-synthetic) production snapshot. Pinned deliberately: a
# parity baseline is only meaningful against a fixed input.
#
# Moved 2026-10-07 from BWV2-20260925-194459-6dfbca08, which had no COLOR column in its
# metafields frame -- it predated the governed colour source, so colour fell back to
# Unicommerce's numeric colourway and 55.8% of jeans SKU groups landed in "Others".
# Measured on this snapshot that is 5.6%. The baseline had to move with it; a colour-
# driven rule cannot be measured, let alone baselined, on an input where most of the
# colour is wrong. This also carries base_product/L1_CATEGORY, which the old one lacks.
SNAPSHOT_DIR = HERE / "frozen_snapshots" / "BWV2-20261007-174533-00864b10"
BASELINE_PATH = HERE / "jeans_parity_baseline.json"

# Fixed so nothing in the run can pick up wall-clock time. run_as_of_ts is
# stamped into source_audit; run_id into nearly every dataset.
RUN_ID = "PARITY-JEANS"
RUN_AS_OF_TS = "2026-09-25T19:44:59.220779+05:30"
RUN_DATE = "2026-09-25"

# Timings are wall-clock and can never be part of a parity claim.
VOLATILE_METRICS = frozenset({
    "runtime_seconds", "transformation_seconds", "allocation_loop_seconds", "fallback_seconds",
})


def jeans_run_config(output_directory: str = "outputs/parity") -> RunConfig:
    """The production notebook's default configuration, with nothing left to the environment."""
    return RunConfig(
        category="JEANS",
        run_day=None,
        delivery_filter_enabled=False,
        include={},
        exclude={},
        enable_colour_guardrail=True,
        enable_depth_fallback=True,
        output_directory=output_directory,
        rule_version=RULE_VERSION,
    ).normalized()


def collect_frames(sources, config: RunConfig, run_id: str = RUN_ID):
    """Run the full governed jeans path and return every emitted frame plus stable metrics."""
    engine_sources = deepcopy(sources)
    result = enrich_result(
        run_v2_heuristic(engine_sources, config, run_id),
        engine_sources, config, run_id, RUN_AS_OF_TS, None,
    )
    frames: dict[str, pd.DataFrame] = {}
    for name, frame in result.datasets.items():
        frames["datasets." + name] = frame
    for name, frame in build_legacy_frames(result).items():
        frames["legacy." + name] = frame
    # validate_legacy_contracts is what the production notebook concatenates into
    # validation_results before deciding whether official output may be written,
    # so its rows are part of the production contract.
    frames["contracts.legacy_schema"] = validate_legacy_contracts(result, run_id)
    metrics = {k: v for k, v in result.metrics.items() if k not in VOLATILE_METRICS}
    payload = legacy_dashboard_payload(result, RUN_DATE)
    return result, frames, metrics, payload


def build_report() -> dict:
    sources, manifest = load_frozen_snapshot(SNAPSHOT_DIR)
    config = jeans_run_config()
    result, frames, metrics, payload = collect_frames(sources, config)
    return {
        "snapshot": SNAPSHOT_DIR.name,
        "snapshot_hash": manifest["snapshot_hash"],
        "run_id": RUN_ID,
        "run_as_of_ts": RUN_AS_OF_TS,
        "rule_version": RULE_VERSION,
        "frame_hashes": {name: stable_frame_hash(frame) for name, frame in sorted(frames.items())},
        "frame_rows": {name: int(len(frame)) for name, frame in sorted(frames.items())},
        "metrics": metrics,
        # The dashboard payload is a nested dict, not a frame; hash its canonical JSON.
        "dashboard_payload_hash": stable_frame_hash(
            pd.DataFrame([{"PAYLOAD": json.dumps(payload, sort_keys=True, default=str)}])
        ),
        "validation_status_counts": (
            result.datasets["validation_results"]["STATUS"].value_counts().sort_index().to_dict()
        ),
    }


def compare(baseline: dict, current: dict) -> list[str]:
    failures: list[str] = []
    if baseline.get("snapshot_hash") != current["snapshot_hash"]:
        failures.append(
            "snapshot_hash moved: baseline={} current={}".format(
                baseline.get("snapshot_hash"), current["snapshot_hash"])
            + " -- the frozen input itself changed; the comparison below is meaningless until that is explained."
        )
    base_hashes, cur_hashes = baseline.get("frame_hashes", {}), current["frame_hashes"]
    for name in sorted(set(base_hashes) - set(cur_hashes)):
        failures.append("frame DISAPPEARED: " + name)
    for name in sorted(set(cur_hashes) - set(base_hashes)):
        failures.append("frame APPEARED: {} (rows={})".format(name, current["frame_rows"].get(name)))
    for name in sorted(set(base_hashes) & set(cur_hashes)):
        if base_hashes[name] != cur_hashes[name]:
            failures.append("frame HASH MOVED: {} (rows {} -> {})".format(
                name, baseline.get("frame_rows", {}).get(name), current["frame_rows"].get(name)))
    for key in sorted(set(baseline.get("metrics", {})) | set(current["metrics"])):
        base_value, cur_value = baseline.get("metrics", {}).get(key), current["metrics"].get(key)
        if base_value != cur_value:
            failures.append("metric MOVED: {} {} -> {}".format(key, base_value, cur_value))
    if baseline.get("dashboard_payload_hash") != current["dashboard_payload_hash"]:
        failures.append("dashboard payload HASH MOVED: legacy_dashboard_payload output changed")
    if baseline.get("validation_status_counts") != current["validation_status_counts"]:
        failures.append("validation status counts MOVED: {} -> {}".format(
            baseline.get("validation_status_counts"), current["validation_status_counts"]))
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Jeans byte-identity parity harness.")
    parser.add_argument("--write-baseline", action="store_true",
                        help="Write jeans_parity_baseline.json from this run instead of comparing.")
    args = parser.parse_args(argv)

    current = build_report()
    frame_count = len(current["frame_hashes"])

    if args.write_baseline:
        if BASELINE_PATH.exists():
            previous = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
            failures = compare(previous, current)
            if failures:
                print("REFUSING to overwrite an existing baseline that disagrees with this run "
                      "({} difference(s)):".format(len(failures)))
                for line in failures:
                    print("  - " + line)
                print("Delete jeans_parity_baseline.json explicitly if the move is intended and understood.")
                return 2
            print("Baseline already present and identical; rewriting is a no-op.")
        BASELINE_PATH.write_text(json.dumps(current, indent=2, sort_keys=True, default=str), encoding="utf-8")
        print("Wrote baseline: {} ({} frames, snapshot {})".format(
            BASELINE_PATH.name, frame_count, current["snapshot"]))
        return 0

    if not BASELINE_PATH.exists():
        print("No baseline at {}. Run with --write-baseline first.".format(BASELINE_PATH.name))
        return 2

    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    failures = compare(baseline, current)
    if failures:
        print("JEANS PARITY FAILED -- {} difference(s) against {}:".format(len(failures), BASELINE_PATH.name))
        for line in failures:
            print("  - " + line)
        print("")
        print("Do not accept a moved jeans hash. Revert to the last clean commit and bisect.")
        return 1

    print("JEANS PARITY OK -- {} frames identical to baseline (snapshot {}, {} options / {} units).".format(
        frame_count, current["snapshot"],
        current["metrics"].get("allocated_options"), current["metrics"].get("allocated_units")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
