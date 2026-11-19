"""CLI entry point for the IST engine.

    python run_ist.py                      # live Snowflake query (production)
    python run_ist.py --freeze-snapshot D  # live query, also freeze to D for offline iteration
    python run_ist.py --snapshot D         # development only: replay a frozen snapshot
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from bottomwear_ist_engine import run_ist
from bottomwear_ist_io import (
    create_snowflake_connection_from_env,
    extract_master,
    load_snapshot,
    save_snapshot,
    summarise,
    write_workbook,
)

HERE = Path(__file__).resolve().parent
DEFAULT_OUTPUT = HERE.parent / "IST ENGINE" / "outputs"
DEFAULT_CONFIG = HERE / "snowflake_config.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the bottomwear IST engine (jeans).")
    parser.add_argument("--snapshot", help="Development only: replay this frozen snapshot instead of querying.")
    parser.add_argument("--freeze-snapshot", help="After a live extraction, freeze the source here.")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--run-date", default=datetime.now().strftime("%Y-%m-%d"))
    parser.add_argument("--config", help="Path to the git-ignored snowflake_config.json.")
    args = parser.parse_args(argv)

    if args.snapshot:
        print(f"[dev] replaying snapshot {args.snapshot}", flush=True)
        try:
            master = load_snapshot(args.snapshot)
        except FileNotFoundError as exc:
            print(f"\n{exc}", file=sys.stderr)
            return 2
    else:
        print("connecting to Snowflake (one attempt, no retry)...", flush=True)
        config = args.config or (str(DEFAULT_CONFIG) if DEFAULT_CONFIG.exists() else None)
        conn = create_snowflake_connection_from_env(config)
        try:
            master = extract_master(conn)
        finally:
            conn.close()
        if args.freeze_snapshot:
            print(f"frozen to {save_snapshot(master, args.freeze_snapshot)}", flush=True)

    print(f"source rows: {len(master):,}", flush=True)
    result = run_ist(master, run_id=f"IST-{args.run_date}")

    for _, row in result.gates.iterrows():
        marker = "PASS" if row["STATUS"] == "PASS" else "FAIL"
        print(f"  [{marker}] {row['CHECK']}: {row['DETAIL']}")

    summary = summarise(result)
    print("\n" + "\n".join(f"  {k}: {v:,}" for k, v in summary.items()))

    if result.blocked:
        print("\nOutput BLOCKED — a hard gate failed. No workbook written.", file=sys.stderr)
        return 1

    path = write_workbook(result, args.output_dir, args.run_date)
    print(f"\nwrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
