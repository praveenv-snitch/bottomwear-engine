#!/usr/bin/env python
"""Move a frozen snapshot between the operator's machine and R2. (Plan E6.)

    python snapshot_transfer.py upload   --snapshot-dir frozen_snapshots/<ID>
    python snapshot_transfer.py download --hash <sha256> --dest _snapshot
    python snapshot_transfer.py list

This is what lets SNAPSHOT mode ship before key-pair auth does, with **no new trust
assumption**. A human extracts interactively over SSO exactly as hard rule 1 says; the
snapshot is immutable and SHA-256 manifested; this moves the bytes; and CI re-validates
the manifest on load via `load_frozen_snapshot`, which raises on mismatch.

So the chain is: extracted under SSO → hashed → uploaded → downloaded → **re-hashed and
checked again**. Nothing between the two ends has to be trusted, which is the whole
reason this is a safe first cut.

Snapshots are keyed by their own hash (`snapshots/{hash}/...`), not by run id. Two runs
of one snapshot therefore share one upload, and a snapshot can never be silently replaced
with different bytes under the same key -- the key IS the bytes.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

R2_BUCKET = os.getenv("R2_BUCKET", "bottomwear-allocation")
PREFIX = "snapshots"


def client():
    """An R2 client, or a clear refusal naming what is missing."""
    required = ("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise SystemExit(f"FAIL: {', '.join(missing)} not set in the environment.\n"
                         f"      This copy of the repo deliberately holds no credentials.")
    import boto3
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"].strip()
    return boto3.client(
        "s3",
        endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(),
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip(),
        region_name="auto",
    )


def read_manifest(snapshot_dir: Path) -> dict:
    manifest_path = snapshot_dir / "manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"FAIL: no manifest.json in {snapshot_dir} -- not a frozen snapshot.")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def cmd_upload(args) -> int:
    snapshot_dir = Path(args.snapshot_dir)
    manifest = read_manifest(snapshot_dir)
    snapshot_hash = manifest["snapshot_hash"]

    # Validate locally BEFORE spending the upload. A snapshot that fails its own manifest
    # is not worth the bytes, and finding out in CI costs a whole run.
    from bottomwear_v2_io import load_frozen_snapshot
    load_frozen_snapshot(snapshot_dir)
    print(f"local manifest validates: {snapshot_hash[:16]}...")

    files = sorted(p for p in snapshot_dir.iterdir() if p.is_file())
    total = sum(p.stat().st_size for p in files)
    print(f"{len(files)} file(s), {total / (1024 * 1024):.1f} MB "
          f"-> r2://{R2_BUCKET}/{PREFIX}/{snapshot_hash}/")
    if args.dry_run:
        for path in files:
            print(f"  would upload {path.name}  {path.stat().st_size / (1024 * 1024):.1f} MB")
        return 0

    s3 = client()
    for path in files:
        key = f"{PREFIX}/{snapshot_hash}/{path.name}"
        s3.put_object(Bucket=R2_BUCKET, Key=key, Body=path.read_bytes(),
                      ContentType="application/json" if path.suffix == ".json"
                      else "application/octet-stream",
                      # A snapshot is immutable: its key is its hash, so it can be
                      # cached forever and never needs revalidating.
                      CacheControl="public, max-age=31536000, immutable")
        print(f"  uploaded {path.name}")
    print(f"\nsnapshot {snapshot_hash} is available to CI.")
    return 0


def cmd_download(args) -> int:
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    s3 = client()
    prefix = f"{PREFIX}/{args.hash}/"

    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=R2_BUCKET, Prefix=prefix)
    keys = [obj["Key"] for page in pages for obj in page.get("Contents", [])]
    if not keys:
        raise SystemExit(f"FAIL: no snapshot at r2://{R2_BUCKET}/{prefix}\n"
                         f"      Upload it first with: snapshot_transfer.py upload --snapshot-dir ...")

    for key in keys:
        body = s3.get_object(Bucket=R2_BUCKET, Key=key)["Body"].read()
        (dest / Path(key).name).write_bytes(body)
        print(f"  downloaded {Path(key).name}  {len(body) / (1024 * 1024):.1f} MB")

    # The point of the whole exercise: re-establish integrity at the far end rather than
    # trusting that the transfer was clean.
    from bottomwear_v2_io import load_frozen_snapshot
    _, manifest = load_frozen_snapshot(dest)
    if manifest["snapshot_hash"] != args.hash:
        raise SystemExit(f"FAIL: downloaded snapshot hashes to {manifest['snapshot_hash']}, "
                         f"not the requested {args.hash}")
    print(f"\nmanifest re-validated at the far end: {args.hash[:16]}... OK")
    return 0


def cmd_list(args) -> int:
    s3 = client()
    pages = s3.get_paginator("list_objects_v2").paginate(
        Bucket=R2_BUCKET, Prefix=f"{PREFIX}/", Delimiter="/")
    hashes = [p["Prefix"].split("/")[1] for page in pages
              for p in page.get("CommonPrefixes", [])]
    if not hashes:
        print("no snapshots uploaded.")
        return 0
    for snapshot_hash in sorted(hashes):
        print(f"  {snapshot_hash}")
    print(f"\n{len(hashes)} snapshot(s).")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    up = sub.add_parser("upload")
    up.add_argument("--snapshot-dir", required=True)
    up.add_argument("--dry-run", action="store_true")
    up.set_defaults(func=cmd_upload)

    down = sub.add_parser("download")
    down.add_argument("--hash", required=True)
    down.add_argument("--dest", default="_snapshot")
    down.set_defaults(func=cmd_download)

    sub.add_parser("list").set_defaults(func=cmd_list)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
