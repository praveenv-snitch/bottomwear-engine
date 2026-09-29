"""S2.4 step 1 -- extract a TROUSERS frozen snapshot from Snowflake.

Read-only, ONE connection attempt, no retry (project hard rule 1). Snowflake sends
the Duo approval challenge during login; approve it on the phone when prompted.

Deliberately separate from the engine run. Extraction is a one-shot, interactive,
Duo-gated operation; the allocation run is iterative and must be re-runnable offline
against the immutable snapshot this writes.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py extract_trousers_snapshot.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import TROUSERS
from bottomwear_v2_io import (create_snowflake_connection_from_env, extract_sources,
                              save_frozen_snapshot)

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "snowflake_config.json"


def main() -> int:
    if not CONFIG.is_file():
        print(f"FAIL: {CONFIG.name} not found. It is git-ignored; copy "
              f"snowflake_config.example.json and fill it in locally.")
        return 1

    run_ts = pd.Timestamp.now(tz="Asia/Kolkata")
    print(f"Category      : {TROUSERS.category}")
    print(f"Ideal table   : {TROUSERS.ideal_table}")
    print(f"WH filter     : UPPER(CATEGORY) = '{TROUSERS.warehouse_category}'")
    print(f"V1 comparison : {TROUSERS.supports_v1_comparison} "
          f"(offline_ideal_v1 is not extracted)")
    print("\nConnecting -- one attempt, no retry. Approve the Duo push when it arrives.")

    # One attempt. A failure here is reported and the script exits; it is never retried,
    # because a retry loop against an SSO/Duo login is how an account gets locked.
    conn = create_snowflake_connection_from_env(CONFIG)
    try:
        print("Connected. Extracting 10 governed sources...\n")
        sources, audit = extract_sources(conn, spec=TROUSERS)
    finally:
        conn.close()

    print(audit[["SOURCE", "ROW_COUNT", "QUERY_SECONDS"]].to_string(index=False))
    snapshot_hash = str(audit["SNAPSHOT_HASH"].iloc[0])
    run_id = f"BWV2-TROUSERS-{run_ts.strftime('%Y%m%d-%H%M%S')}-{snapshot_hash[:8]}"
    directory = HERE / "frozen_snapshots" / run_id

    if directory.exists():
        print(f"\nFAIL: {directory} already exists. Snapshots are immutable; refusing "
              f"to overwrite.")
        return 1

    manifest_path = save_frozen_snapshot(sources, directory, metadata={
        "run_id": run_id,
        "category": TROUSERS.category,
        "spec_key": TROUSERS.key,
        "ideal_table": TROUSERS.ideal_table,
        "warehouse_category": TROUSERS.warehouse_category,
        "run_as_of_ts": run_ts.isoformat(),
        "source_query_audit": json.loads(audit.to_json(orient="records")),
    })

    print(f"\nSnapshot hash : {snapshot_hash}")
    print(f"Run id        : {run_id}")
    print(f"Manifest      : {manifest_path}")

    # A snapshot that cannot be re-read is not a snapshot. Validate the SHA-256 manifest
    # round-trip now, while the connection context is still fresh, rather than finding out
    # at the start of the allocation run.
    from bottomwear_v2_io import load_frozen_snapshot
    reloaded, manifest = load_frozen_snapshot(directory)
    print(f"Reload check  : OK, {len(reloaded)} sources, hash matches manifest")

    empty = sorted(name for name, frame in reloaded.items() if len(frame) == 0)
    if empty:
        print(f"\nWARNING: these sources came back EMPTY -- investigate before running "
              f"the engine: {empty}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
