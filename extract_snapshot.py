"""Extract a frozen snapshot from Snowflake for ANY registered category.

Read-only, ONE connection attempt, no retry (project hard rule 1). Snowflake sends the
Duo approval challenge during login; approve it on the phone when prompted.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py extract_snapshot.py                 # TROUSERS (the default, unchanged)
    & $py extract_snapshot.py JEANS
    & $py extract_snapshot.py JEANS --with-v1 # also pull the V1 ideal (validation only)

Deliberately separate from the engine run. Extraction is a one-shot, interactive,
Duo-gated operation; the allocation run is iterative and must be re-runnable offline
against the immutable snapshot this writes. Jeans previously had no standalone extractor
at all -- its only path was the production notebook, which couples a Duo login to a full
allocation -- so a failed or unwanted run cost a fresh login.

`--with-v1` is OFF by default because that is what production does: the V1 ideal feeds
only the validation notebook's baseline comparison, and freezing it otherwise puts an
unused frame into an immutable snapshot. Neither jeans production snapshot on disk
carries it. A category whose spec sets supports_v1_comparison=False ignores the flag --
extract_sources refuses to build a comparison that has no baseline.

Snapshot ids keep the two conventions already on disk: jeans is BWV2-<ts>-<hash>, every
other category is BWV2-<CATEGORY>-<ts>-<hash>. Renaming jeans' form would orphan the
pinned baseline in test_category_parity.py.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import get_category_spec
from bottomwear_v2_io import (create_snowflake_connection_from_env, extract_sources,
                              load_frozen_snapshot, save_frozen_snapshot)

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "snowflake_config.json"


def main(argv: list[str]) -> int:
    positional = [a for a in argv if not a.startswith("--")]
    category = (positional[0] if positional else "TROUSERS").strip().upper()
    with_v1 = "--with-v1" in argv
    # --out-dir=PATH writes the snapshot where the caller says instead of under
    # frozen_snapshots/<run id>. This is what lets CI extract straight into the directory
    # the rest of the pipeline already reads, so SNOWFLAKE mode changes only WHERE the
    # snapshot comes from and nothing downstream has to know about it. Keeps the `--flag`
    # shape of the existing parser, so the positional category argument is unaffected.
    out_dir = next((a.split("=", 1)[1] for a in argv if a.startswith("--out-dir=")), None)

    try:
        spec = get_category_spec(category)
    except ValueError as exc:
        # get_category_spec already names the known categories, so do not repeat them.
        print(f"FAIL: {exc}")
        return 2

    # The JSON profile is the LOCAL path. On a CI runner only the repo is checked out, so
    # the file does not exist and every setting arrives as an environment variable instead
    # (load_snowflake_settings applies those on top, and raises naming whatever is short).
    # Requiring the file unconditionally is what would make an unattended run impossible.
    config_path = CONFIG if CONFIG.is_file() else None
    if config_path is None and not os.getenv("SNOWFLAKE_ACCOUNT"):
        print(f"FAIL: {CONFIG.name} not found and SNOWFLAKE_ACCOUNT is not set. Locally, "
              f"copy snowflake_config.example.json and fill it in; in CI, set the "
              f"SNOWFLAKE_* secrets.")
        return 1

    run_ts = pd.Timestamp.now(tz="Asia/Kolkata")
    include_v1 = with_v1 and spec.supports_v1_comparison
    print(f"Category      : {spec.category}")
    print(f"Ideal table   : {spec.ideal_table}")
    print(f"WH filter     : UPPER(CATEGORY) = '{spec.warehouse_category}'")
    print(f"V1 comparison : {include_v1}" + ("" if spec.supports_v1_comparison
                                             else "  (spec has no V1 baseline)"))
    print("\nConnecting -- one attempt, no retry. Approve the Duo push when it arrives.")

    # One attempt. A failure here is reported and the script exits; it is never retried,
    # because a retry loop against an SSO/Duo login is how an account gets locked.
    conn = create_snowflake_connection_from_env(config_path)
    try:
        print("Connected. Extracting governed sources...\n")
        sources, audit = extract_sources(conn, include_v1, spec=spec)
    finally:
        conn.close()

    print(audit[["SOURCE", "ROW_COUNT", "QUERY_SECONDS"]].to_string(index=False))
    snapshot_hash = str(audit["SNAPSHOT_HASH"].iloc[0])
    tag = "" if spec.key == "jeans" else f"-{spec.category}"
    run_id = f"BWV2{tag}-{run_ts.strftime('%Y%m%d-%H%M%S')}-{snapshot_hash[:8]}"
    directory = Path(out_dir) if out_dir else HERE / "frozen_snapshots" / run_id

    if directory.exists():
        print(f"\nFAIL: {directory} already exists. Snapshots are immutable; refusing "
              f"to overwrite.")
        return 1

    manifest_path = save_frozen_snapshot(sources, directory, metadata={
        "run_id": run_id,
        "category": spec.category,
        "spec_key": spec.key,
        "ideal_table": spec.ideal_table,
        "warehouse_category": spec.warehouse_category,
        "run_as_of_ts": run_ts.isoformat(),
        # Provenance travels WITH the bytes. A snapshot outlives the shell that made it,
        # and "was this live-extracted by a human on Duo, or by CI on a key?" is a
        # governance question somebody will ask months later about a specific allocation.
        # create_snowflake_connection_from_env sets this when the key-pair path is taken.
        "auth_method": os.getenv("BOTTOMWEAR_AUTH_METHOD") or "EXTERNALBROWSER",
        "source_query_audit": json.loads(audit.to_json(orient="records")),
    })

    print(f"\nSnapshot hash : {snapshot_hash}")
    print(f"Run id        : {run_id}")
    print(f"Manifest      : {manifest_path}")

    # A snapshot that cannot be re-read is not a snapshot. Validate the SHA-256 manifest
    # round-trip now, while the connection context is still fresh, rather than finding out
    # at the start of the allocation run.
    reloaded, _ = load_frozen_snapshot(directory)
    print(f"Reload check  : OK, {len(reloaded)} sources, hash matches manifest")

    empty = sorted(name for name, frame in reloaded.items() if len(frame) == 0)
    if empty:
        print(f"\nWARNING: these sources came back EMPTY -- investigate before running "
              f"the engine: {empty}")
    # Two source columns decide whether a run is usable, and both have been silently
    # absent before: metafields.COLOR is the governed colour source (without it colour
    # falls back to Unicommerce's numeric colourway and ~56% of jeans lands in "Others"),
    # and base_product.L1_CATEGORY is what makes a tier-filtered run possible at all.
    mf = reloaded.get("metafields", pd.DataFrame())
    if "COLOR" not in getattr(mf, "columns", []):
        print("\nWARNING: metafields has no COLOR column -- colour will fall back to "
              "Unicommerce's numeric colourway. Do not measure colour on this snapshot.")
    bp = reloaded.get("base_product", pd.DataFrame())
    if "L1_CATEGORY" not in getattr(bp, "columns", []):
        print("\nWARNING: base_product/L1_CATEGORY absent -- l1_category filtering will "
              "refuse to run against this snapshot.")
    else:
        tiers = bp["L1_CATEGORY"].astype(str).str.strip().str.lower().value_counts()
        print(f"L1 tiers      : {dict(tiers)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
