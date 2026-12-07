#!/usr/bin/env python
"""Phase reporting for a dispatched run. (Plan E3.)

    python run_progress.py --token T --category jeans --phase engine [--detail "..."]
    python run_progress.py --token T --category jeans --phase done --run-id BWV2-...

Writes `runs/{category}/_inflight/{token}.json` and, when R2 credentials are present,
PUTs it. **The dashboard polls R2 for this, not the GitHub API** — free, no rate limit,
and it reports the engine's own phases rather than GitHub's uninformative `in_progress`.

The phase list is the engine's, not the CI runner's, and that is the point: `fetching
_snapshot` and `gates` are states an operator can act on, where "in_progress" for
fourteen minutes is a state they can only stare at.

Writing the file is best-effort by design. A progress PUT that fails must never fail the
RUN -- losing a status line costs the operator a spinner, losing the run costs seventeen
minutes. Every failure here is reported on stdout and swallowed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

#: In order. `rejected` is terminal and is written by validate_run_request.py, never here.
PHASES = ("validating", "fetching_snapshot", "engine", "gates", "publishing")
TERMINAL = ("done", "failed", "rejected")

R2_BUCKET = os.getenv("R2_BUCKET", "bottomwear-allocation")


def inflight_key(category: str, token: str) -> str:
    return f"runs/{category}/_inflight/{token}.json"


def build_payload(token: str, phase: str, *, detail: str | None = None,
                  run_id: str | None = None, run_status: str | None = None,
                  log_url: str | None = None, started_at: str | None = None) -> dict:
    payload = {
        "client_run_token": token,
        "phase": phase,
        "status": phase if phase in TERMINAL else "running",
        "updated_at": datetime.now(IST).isoformat(),
        # So the UI can draw a ladder rather than a single word, and can say which step
        # a failure happened ON -- "failed during gates" is actionable, "failed" is not.
        "phase_order": list(PHASES),
    }
    for key, value in (("detail", detail), ("run_id", run_id),
                       ("run_status", run_status), ("log_url", log_url),
                       ("started_at", started_at)):
        if value:
            payload[key] = value
    return payload


def put_to_r2(key: str, body: bytes) -> str:
    """Upload, or say why not. Never raises -- see the module docstring."""
    required = ("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        return f"not uploaded: {', '.join(missing)} not set"
    try:
        import boto3
        account = os.environ["CLOUDFLARE_ACCOUNT_ID"].strip()
        client = boto3.client(
            "s3",
            endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(),
            aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip(),
            region_name="auto",
        )
        client.put_object(
            Bucket=R2_BUCKET, Key=key, Body=body,
            ContentType="application/json; charset=utf-8",
            # Progress is the one thing that must never be served stale.
            CacheControl="no-store",
        )
        return f"uploaded r2://{R2_BUCKET}/{key}"
    except Exception as exc:                                   # noqa: BLE001
        return f"not uploaded: {type(exc).__name__}: {exc}"


def report(token: str, category: str, phase: str, *, local_dir: Path | None = None,
           **fields) -> dict:
    payload = build_payload(token, phase, **fields)
    body = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
    key = inflight_key(category, token)

    if local_dir is not None:
        target = local_dir / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        print(f"wrote {target}")

    print(f"{phase:18s} {put_to_r2(key, body)}")
    return payload


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--token", required=True)
    ap.add_argument("--category", required=True)
    ap.add_argument("--phase", required=True, choices=[*PHASES, *TERMINAL])
    ap.add_argument("--detail", default=None)
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--run-status", default=None)
    ap.add_argument("--log-url", default=None)
    ap.add_argument("--started-at", default=None)
    ap.add_argument("--local-dir", default=None,
                    help="also write the file here (for --dry-run style local checks)")
    args = ap.parse_args(argv)

    report(args.token, args.category, args.phase,
           local_dir=Path(args.local_dir) if args.local_dir else None,
           detail=args.detail, run_id=args.run_id, run_status=args.run_status,
           log_url=args.log_url, started_at=args.started_at)
    # Always 0. A progress report must not be able to fail a run.
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
