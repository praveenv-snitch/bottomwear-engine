#!/usr/bin/env python
"""Reject a bad allocation request BEFORE it costs a 17-minute run. (Plan E2, layer 2.)

    python validate_run_request.py --request request.json [--snapshot-dir DIR]
                                   [--inflight-out runs/{cat}/_inflight/{token}.json]

This is the workflow's FIRST step, before any heavy install. The Worker runs a cheap
shape check in <100 ms so the operator gets an instant answer; this is the one that can
actually be right, because it has the engine and the snapshot in front of it.

WHY IT EXISTS, precisely: on 2026-10-05 a run was aborted in cell 4 by
`exclude.sku_group.*.matched` FAIL, fourteen minutes in, because four SKUs existed in
`metafields` but not in `warehouse_stock`. Every check here is one that would otherwise
surface that late, or not at all.

Three rules it is built on:

1. **The config contract is REFLECTED off `RunConfig`, never restated.** A validator with
   its own copy of the field list drifts from the engine the first time a field is added,
   and then silently accepts something the engine will reject. `dataclasses.fields()` is
   the single source of truth.
2. **An unknown branch code FAILS the run** (plan A7). It is not dropped, not warned
   about. Silently ignoring a typo'd exclusion means allocating to a store the operator
   believed they had excluded -- the 25-branch incident in a different costume.
3. **A rejection is not a run.** On failure this writes `_inflight/{token}.json` with
   `status: rejected` and the reasons, then exits 1 before the engine is ever imported.
   The dashboard polls that file and shows the reasons; no run record is created.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

#: SYNTHETIC is rejected outright, by hard rule 3: production never accepts fabricated
#: input. SNOWFLAKE is accepted here but is gated separately in CI until P9 lands.
INPUT_MODES = ("SNAPSHOT", "SNOWFLAKE")

#: The ceiling the Worker also enforces. Both sides check it: the Worker so the operator
#: hears instantly, this side so a hand-crafted dispatch cannot walk around the Worker.
MAX_BRANCH_CODES = 500
MAX_CONFIG_BYTES = 8192

#: Filter dimensions the engine accepts. Mirrors RunConfig.normalized()'s own tuple; a
#: test pins them equal so this cannot drift either.
SCOPE_DIMENSIONS = (
    "branch_code", "store_name", "cluster", "cluster_poc",
    "fit", "sku_group", "warehouse", "facility", "l1_category",
)


class Rejected(Exception):
    """Carries every reason, not just the first -- one round trip, one fix."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


# ---------------------------------------------------------------- checks

def config_field_names() -> set[str]:
    """RunConfig's own field names. Reflected, never restated -- see rule 1."""
    from bottomwear_v2_engine import RunConfig
    return {f.name for f in dataclasses.fields(RunConfig)}


def check_shape(request: dict) -> list[str]:
    """Everything answerable without the engine or the snapshot."""
    reasons = []

    token = request.get("client_run_token")
    if not token or not isinstance(token, str) or len(token) < 8:
        reasons.append("client_run_token missing or shorter than 8 characters")

    mode = request.get("input_mode")
    if mode == "SYNTHETIC":
        # Not "unsupported" -- forbidden. Hard rule 3.
        reasons.append("input_mode SYNTHETIC is rejected: production never accepts "
                       "synthetic input (hard rule 3)")
    elif mode not in INPUT_MODES:
        reasons.append(f"input_mode must be one of {', '.join(INPUT_MODES)}, got {mode!r}")

    raw = request.get("config_json")
    if raw is None:
        reasons.append("config_json missing")
        return reasons
    if isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_CONFIG_BYTES:
            reasons.append(f"config_json exceeds {MAX_CONFIG_BYTES} bytes")
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError) as exc:
            reasons.append(f"config_json is not valid JSON: {exc}")
            return reasons
    if not isinstance(raw, dict):
        reasons.append("config_json must be a JSON object")
        return reasons

    # Unknown keys are an error, not a shrug: a misspelled flag that is silently dropped
    # produces a run whose config says one thing and whose behaviour is another.
    unknown = sorted(set(raw) - config_field_names())
    if unknown:
        reasons.append(f"config_json has field(s) RunConfig does not define: {', '.join(unknown)}")

    for side in ("include", "exclude"):
        block = raw.get(side)
        if block is None:
            continue
        if not isinstance(block, dict):
            reasons.append(f"config_json.{side} must be an object")
            continue
        bad_dims = sorted(set(block) - set(SCOPE_DIMENSIONS))
        if bad_dims:
            reasons.append(f"config_json.{side} has unknown dimension(s): {', '.join(bad_dims)}")
        for dim, values in block.items():
            if values is None:
                continue
            if not isinstance(values, (list, tuple)):
                reasons.append(f"config_json.{side}.{dim} must be a list")
                continue
            if dim == "branch_code" and len(values) > MAX_BRANCH_CODES:
                reasons.append(f"config_json.{side}.branch_code has {len(values)} values, "
                               f"the limit is {MAX_BRANCH_CODES}")

    reasons.extend(check_run_day(request.get("run_day"), raw))
    return reasons


#: The engines a dispatch may ask for. IST is a separate entry point (`run_ist.py`) with
#: a different request shape, so it is not dispatchable here yet and says so.
ALLOCATION_TYPES = ("FRESH", "RPL")

#: RunConfig fields the RPL engine does not read. Accepting them would let the dashboard
#: send a setting, the run record show it, and the engine ignore it -- a run that cannot
#: be reproduced from its own metadata. Refused with the reason instead.
RPL_IGNORED_CONFIG = ("enable_colour_guardrail", "enable_depth_fallback", "priority_method")


def check_allocation_type(request: dict, config: dict) -> list[str]:
    """The engine choice, and the settings that do not survive it.

    RPL is not FRESH with a flag flipped. `bottomwear_rpl_engine` reads neither the
    colour guardrail nor depth fallback nor the priority method, and it RAISES on
    `delivery_filter_enabled` because RPL_ORDER_DAY is not wired (engine line 422). A
    request carrying any of those is refused here, with the reason, rather than being
    dropped quietly or crashing the engine 40 minutes in.
    """
    reasons = []
    value = str(request.get("allocation_type") or "FRESH").strip().upper()
    if value == "IST":
        reasons.append("allocation_type IST is not dispatchable yet: inter-store transfer "
                       "runs through run_ist.py, which takes a different request")
        return reasons
    if value not in ALLOCATION_TYPES:
        reasons.append(f"allocation_type must be one of {', '.join(ALLOCATION_TYPES)}, got {value!r}")
        return reasons
    if value != "RPL":
        return reasons

    if config.get("delivery_filter_enabled"):
        reasons.append("delivery_filter_enabled is not supported on an RPL run: RPL_ORDER_DAY "
                       "is not wired, and the engine refuses rather than filtering by the "
                       "wrong day")
    for field in RPL_IGNORED_CONFIG:
        if field in config:
            reasons.append(f"config_json.{field} has no effect on an RPL run and must not be "
                           f"sent: the replenishment engine never reads it")

    rpl = request.get("rpl")
    if rpl is None:
        return reasons
    if not isinstance(rpl, dict):
        reasons.append("rpl must be an object")
        return reasons
    unknown = set(rpl) - {"max_held", "excluded_windows", "facility_minimum", "pareto_pct", "need_days",
                          "require_full_size"}
    if unknown:
        reasons.append(f"rpl has unknown field(s): {', '.join(sorted(unknown))}")
    held = rpl.get("max_held", 0)
    if held is not None and str(held).strip().lower() != "none":
        try:
            if int(held) < 0:
                reasons.append("rpl.max_held must be >= 0, or null/'none' to remove the bar")
        except (TypeError, ValueError):
            reasons.append(f"rpl.max_held must be a whole number or 'none', got {held!r}")
    windows = rpl.get("excluded_windows")
    if windows is not None and not isinstance(windows, list):
        reasons.append("rpl.excluded_windows must be a list of window names")
    if "facility_minimum" in rpl and not isinstance(rpl["facility_minimum"], bool):
        reasons.append("rpl.facility_minimum must be true or false")
    pct = rpl.get("pareto_pct")
    if pct is not None and (isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 < pct <= 100):
        reasons.append(f"rpl.pareto_pct must be a number in (0, 100], or null to switch it off, got {pct!r}")
    days = rpl.get("need_days")
    if days is not None and (isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 60):
        reasons.append(f"rpl.need_days must be a whole number 1-60, or null to switch it off, got {days!r}")
    if "require_full_size" in rpl and not isinstance(rpl["require_full_size"], bool):
        reasons.append("rpl.require_full_size must be true or false")
    return reasons


def check_run_day(run_day, config: dict) -> list[str]:
    """`run_day` must parse, and must not be in the future.

    A future run_day is not a harmless setting: the delivery filter would silently match
    nothing and the run would allocate as though no store were due, which reads as a
    collapse in need rather than as a mistake.
    """
    value = run_day if run_day not in (None, "") else config.get("run_day")
    if value in (None, ""):
        return []
    if not isinstance(value, str):
        return [f"run_day must be a string, got {type(value).__name__}"]
    try:
        parsed = datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return [f"run_day {value!r} is not an ISO date (YYYY-MM-DD)"]
    today = datetime.now(IST).date()
    if parsed > today:
        return [f"run_day {parsed.isoformat()} is in the future (today is {today.isoformat()} IST)"]
    return []


def check_category(request: dict, config: dict) -> list[str]:
    """The category must resolve to a spec the engine has actually registered."""
    from bottomwear_v2_engine import get_category_spec
    category = request.get("category") or config.get("category")
    if not category:
        return ["category missing from both the request and config_json"]
    try:
        get_category_spec(category)
    except ValueError as exc:
        return [str(exc)]
    return []


def check_snapshot(snapshot_dir: Path | None, expected_hash: str | None) -> tuple[list[str], dict | None]:
    """The snapshot exists, its manifest validates, and it is the one that was asked for.

    `load_frozen_snapshot` re-computes the SHA-256 and raises on mismatch, so immutability
    is re-established in CI rather than assumed from the upload. That is the whole reason
    SNAPSHOT mode needs no new trust assumption (plan E6).
    """
    if snapshot_dir is None:
        return ["--snapshot-dir is required for input_mode SNAPSHOT and SNOWFLAKE"], None
    if not (snapshot_dir / "manifest.json").exists():
        return [f"no manifest.json in {snapshot_dir} -- not a frozen snapshot"], None
    from bottomwear_v2_io import load_frozen_snapshot
    try:
        sources, manifest = load_frozen_snapshot(snapshot_dir)
    except RuntimeError as exc:
        # The hash check failing is the one error here that means "do not trust this".
        return [f"snapshot failed its own integrity check: {exc}"], None
    except Exception as exc:                                   # pragma: no cover
        return [f"snapshot could not be loaded: {exc}"], None

    reasons = []
    if expected_hash and manifest.get("snapshot_hash") != expected_hash:
        reasons.append(f"snapshot_hash mismatch: requested {expected_hash}, "
                       f"the snapshot on disk is {manifest.get('snapshot_hash')}")
    # The sources are returned EVEN ON MISMATCH. The snapshot passed its own integrity
    # check; it is simply not the one that was asked for. Withholding it here would hide
    # every branch-code problem behind the hash problem, so the operator fixes one thing,
    # waits, and then learns about the next -- which is the round trip this module exists
    # to collapse into one.
    return reasons, sources


def store_universe(sources: dict) -> set[str]:
    """Every branch code the run could address, normalised the way the ENGINE does.

    This must use `normalize_branch`, not `str().strip()`. `offline_master` carries the
    column as a float, so the raw values arrive as `'100.0'`, `'101.0'` — while a config
    says `"107"`. Comparing the two raw would mark every single valid branch code as
    unknown and fail every run: the exact false positive this module exists to prevent,
    inverted. Found by running against a real snapshot, not by reading the code.

    Using the engine's own function rather than a local lookalike is the same discipline
    as reflecting the field list off `RunConfig` — one definition, no drift.
    """
    frame = sources.get("offline_master")
    if frame is None or "BRANCH_CODE" not in getattr(frame, "columns", []):
        return set()
    from bottomwear_v2_engine import normalize_branch
    return {code for code in (normalize_branch(v) for v in frame["BRANCH_CODE"].dropna().unique())
            if code}


def check_branch_codes(config: dict, universe: set[str]) -> list[str]:
    """Plan A7: an unknown branch code FAILS the run. It is never dropped.

    Silently ignoring a typo'd exclusion allocates to a store the operator believed was
    excluded. That is the 25-branch incident wearing a different hat, and it is exactly
    the class of thing that is invisible afterwards in the output.
    """
    if not universe:
        # Say so rather than pass: "we could not check" must never read as "it is fine".
        return ["store universe is empty -- offline_master carried no BRANCH_CODE, "
                "so branch codes could not be validated"]
    from bottomwear_v2_engine import normalize_branch
    reasons = []
    for side in ("include", "exclude"):
        values = (config.get(side) or {}).get("branch_code") or []
        # Both sides through the same normaliser, or the comparison is meaningless.
        unknown = [str(v) for v in values if normalize_branch(v) not in universe]
        if unknown:
            shown = ", ".join(sorted(unknown)[:10])
            more = f" (+{len(unknown) - 10} more)" if len(unknown) > 10 else ""
            reasons.append(f"{side}.branch_code: {len(unknown)} code(s) are not in the "
                           f"store universe: {shown}{more}")
    return reasons


# ---------------------------------------------------------------- driver

def validate(request: dict, snapshot_dir: Path | None = None) -> dict:
    """Every reason at once, or the parsed config on success."""
    reasons = check_shape(request)
    raw = request.get("config_json")
    config = json.loads(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})

    reasons.extend(check_category(request, config))
    reasons.extend(check_allocation_type(request, config))

    # SNOWFLAKE belongs here too. A SNOWFLAKE run extracts into the same directory a
    # SNAPSHOT run downloads into, so by the time this gate runs there IS a frozen
    # snapshot either way -- and this is where the branch-code gate (A7) gets its store
    # universe. Checking only SNAPSHOT would mean a live run skipped the first real gate,
    # which is the opposite of the right way round: fresh data is the case where a bad
    # branch code is MOST likely, because nobody has seen the data yet.
    #
    # `snapshot_hash` is empty on a SNOWFLAKE request -- nothing was requested, the run
    # produced it -- so check_snapshot skips the equality test and still re-computes the
    # SHA-256 from the bytes on disk.
    if request.get("input_mode") in ("SNAPSHOT", "SNOWFLAKE"):
        snapshot_reasons, sources = check_snapshot(snapshot_dir, request.get("snapshot_hash"))
        reasons.extend(snapshot_reasons)
        if sources is not None:
            reasons.extend(check_branch_codes(config, store_universe(sources)))

    if reasons:
        raise Rejected(reasons)
    return config


def write_inflight(path: Path, token: str, status: str, reasons: list[str] | None = None) -> None:
    """The record the dashboard polls. A rejection writes this and nothing else."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "client_run_token": token,
        "status": status,
        "phase": status,
        "updated_at": datetime.now(IST).isoformat(),
    }
    if reasons:
        payload["reasons"] = reasons
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--request", required=True, help="the dispatch request as JSON")
    ap.add_argument("--snapshot-dir", default=None)
    ap.add_argument("--inflight-out", default=None,
                    help="where to write the rejection record the dashboard polls")
    args = ap.parse_args(argv)

    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    snapshot_dir = Path(args.snapshot_dir) if args.snapshot_dir else None
    token = str(request.get("client_run_token") or "unknown")

    try:
        validate(request, snapshot_dir)
    except Rejected as rejection:
        print(f"REJECTED: {len(rejection.reasons)} problem(s) -- no run was started.")
        for reason in rejection.reasons:
            print(f"  - {reason}")
        if args.inflight_out:
            write_inflight(Path(args.inflight_out), token, "rejected", rejection.reasons)
            print(f"\nwrote {args.inflight_out}")
        return 1

    print("OK: request is valid.")
    if args.inflight_out:
        write_inflight(Path(args.inflight_out), token, "validating")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
