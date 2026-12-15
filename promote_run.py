"""Promote a published run to R2, and maintain the indexes the dashboard reads.

`publish_run.py` turns a bundle into payloads on disk. This puts them where the Worker
can serve them, and keeps the three index files that make a run discoverable:

    runs_index.json                        every run, every category -- the picker
    runs/{category}/index.json             that category's runs
    runs/{category}/latest.json            the pointer the client resolves first

R2 layout (existing keys are untouched):

    runs/{category}/{run_id}/{payload}.json.gz
    runs/{category}/{run_id}/mapping/{_index|BRANCH_CODE}.json(.gz)

WHAT THIS REFUSES TO DO, and why each one matters:

  * Promote a run whose own identities do not hold. NEED == ALLOCATED + UNFILLED at
    company and fit grain, lane totals equalling unfilled, store-fit units equalling the
    headline, facility units equalling the headline. These are checked against the
    PUBLISHED PAYLOADS, not against STATE.md -- comparing a run against another run's
    recorded figures produces false alarms, which is a rule Kanishk set on 2026-10-08
    after two of them dissolved on investigation.

  * Make a gate-failing run `latest`. A blocked run is still promoted and still appears
    in the index, tagged -- the evidence is the point, and P0a exists so a blocked run
    has evidence at all. It simply never becomes the run the dashboard opens on.

  * Overwrite an existing run id. A published run is immutable and its payloads are
    served with a one-year cache; re-promoting different bytes under the same id would
    be served from that cache for a year. `--replace` is the deliberate escape.

Credentials, env vars, never hardcoded:
    CLOUDFLARE_ACCOUNT_ID
    R2_ACCESS_KEY_ID
    R2_SECRET_ACCESS_KEY
    R2_BUCKET_NAME         optional, defaults to "bottomwear-allocation"

Usage:
    python promote_run.py --published <dir>                 upload to R2
    python promote_run.py --published <dir> --dry-run <dir> write what WOULD upload
    python promote_run.py --reindex-from <dir>              rebuild indexes from a tree
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from pathlib import Path

SCHEMA_VERSION = 1
DEFAULT_BUCKET = "bottomwear-allocation"

# Payloads kept for a run that has aged out of full retention. Rolling 90 days full,
# then slim forever: 500 runs of permanent trend history is ~400 MB, and the comparison
# view only needs option grain for recent runs.
SLIM_PAYLOADS = ("meta", "summary", "stores", "store_fits", "validation", "rules")


class PromotionRefused(Exception):
    """A run that must not reach the dashboard. Never caught inside this module."""


# ---------------------------------------------------------------- reading

def read_payload(published: Path, name: str):
    """A published payload, gzipped or not. publish_run.py writes .json.gz by default."""
    gz = published / f"{name}.json.gz"
    plain = published / f"{name}.json"
    if gz.exists():
        with gzip.open(gz, "rb") as fh:
            return json.load(fh)
    if plain.exists():
        return json.loads(plain.read_text(encoding="utf-8"))
    raise PromotionRefused(f"{published} has no {name} payload")


def payload_files(published: Path):
    """Every payload file to upload, as (r2_relative_key, local_path, is_gzipped)."""
    out = []
    for path in sorted(published.glob("*.json*")):
        if path.name.endswith(".json.gz"):
            out.append((path.name, path, True))
        elif path.name.endswith(".json"):
            out.append((path.name, path, False))
    shard_dir = published / "mapping"
    if shard_dir.is_dir():
        for path in sorted(shard_dir.glob("*.json*")):
            gzipped = path.name.endswith(".json.gz")
            out.append((f"mapping/{path.name}", path, gzipped))
    return out


# ---------------------------------------------------------------- verification

def verify(published: Path) -> dict:
    """Re-check the run's own identities against what was actually published.

    publish_run.py already checks these before writing. Checking again here is not
    redundant: this reads the FILES, so it also catches a truncated write, a payload
    that never made it to disk, and a directory someone edited by hand.
    """
    meta = read_payload(published, "meta")
    summary = read_payload(published, "summary")
    head = summary["headline"]
    problems = []

    if head["need_options"] != head["allocated_options"] + head["unfilled_options"]:
        problems.append(
            f"company grain: {head['need_options']} != {head['allocated_options']}"
            f" + {head['unfilled_options']}")

    for fit, row in summary["by_fit"].items():
        if row["need"] != row["allocated"] + row["unfilled"]:
            problems.append(f"fit {fit}: {row['need']} != {row['allocated']}+{row['unfilled']}")

    lanes = sum(summary.get("by_lane", {}).values())
    if lanes != head["unfilled_options"]:
        problems.append(f"lanes sum to {lanes}, unfilled is {head['unfilled_options']}")

    store_fits = read_payload(published, "store_fits")
    units = store_fits["col"].get("ALLOCATED_UNITS")
    expected = head["allocated_units"] + int(head.get("prepack_units") or 0)   # loose + packs
    if units is not None and sum(units) != expected:
        problems.append(f"store_fit units {sum(units)} != headline {head['allocated_units']}"
                        f" + prepack {int(head.get('prepack_units') or 0)}")

    facilities = summary.get("by_facility") or {}
    if facilities:
        total = sum(f["units"] for f in facilities.values())
        if total != head["allocated_units"]:
            problems.append(f"facility units {total} != headline {head['allocated_units']}")

    if problems:
        raise PromotionRefused(
            "this run's own identities do not hold, so it is not promoted:\n  - "
            + "\n  - ".join(problems))

    return {"meta": meta, "summary": summary}


# ---------------------------------------------------------------- category

def resolve_spec_key(run: dict) -> str:
    """The run's dashboard category key -- jeans or trousers.

    `SPEC_KEY` is the direct answer and is used whenever the run recorded one. Runs from
    before the category generalisation (the oldest archived bundle here is 2026-09-18)
    carry neither SPEC_KEY nor CATEGORY in `run_metadata`, but every one of them still
    recorded `{"category": ...}` inside `CONFIG_JSON` -- the config the engine was
    actually executed with. Reading it there is the same fact from the run's own record,
    not a substitute for a missing one, and the JEANS/TROUSERS -> key mapping used is the
    engine's own `CategorySpec`, never a string guess.

    A run that declares its category nowhere is refused. There is no default.
    """
    from bottomwear_v2_engine import get_category_spec

    key = run.get("SPEC_KEY")
    if key:
        return key
    category = run.get("CATEGORY")
    if not category:
        try:
            category = (json.loads(run.get("CONFIG_JSON") or "{}") or {}).get("category")
        except (TypeError, ValueError):
            category = None
    if not category:
        raise KeyError(
            f"run {run.get('RUN_ID')!r} declares no category: run_metadata has neither "
            f"SPEC_KEY nor CATEGORY, and CONFIG_JSON carries no 'category'.")
    return get_category_spec(category).key


# ---------------------------------------------------------------- run scope

#: Which config filter narrows what, and therefore which published number stops being
#: comparable with a full run. A scoped run is not a worse run -- it is a different
#: question -- but a picker that shows "115 opt" next to "1,193 opt" with nothing between
#: them invites exactly the wrong read, and a trend line built on the two together
#: measures scope, not performance.
SCOPE_DIMENSIONS = {
    # who the run was for -- need options and units cover only these stores
    "branch_code": "store", "cluster": "store", "cluster_poc": "store", "store_name": "store",
    # what the run was allowed to place -- need, fit mix and fit coverage are a subset
    "fit": "assortment", "sku_group": "assortment", "l1_category": "assortment",
    # what stock could serve it -- fill % is held down by supply, not by performance
    "facility": "supply", "warehouse": "supply",
}


def _filter_counts(block) -> dict:
    """{dimension: how many values were pinned}, for the filters that were actually set."""
    if not isinstance(block, dict):
        return {}
    counts = {}
    for dimension, value in block.items():
        if dimension not in SCOPE_DIMENSIONS or not value:
            continue
        counts[dimension] = len(value) if isinstance(value, (list, tuple, set)) else 1
    return dict(sorted(counts.items()))


def run_scope(config: dict) -> dict:
    """How narrow this run was, read from the config the engine was executed with.

    Derived, never guessed: an empty `include`/`exclude` is a full run and says so. The
    kinds are what the dashboard warns about, because each one breaks a different
    comparison -- see SCOPE_DIMENSIONS.
    """
    config = config if isinstance(config, dict) else {}
    include = _filter_counts(config.get("include"))
    exclude = _filter_counts(config.get("exclude"))
    kinds = sorted({SCOPE_DIMENSIONS[d] for d in (*include, *exclude)})
    return {
        "scoped": bool(include or exclude),
        "kinds": kinds,
        "include": include,
        "exclude": exclude,
    }


# ---------------------------------------------------------------- index records

def index_record(meta: dict, summary: dict, sizes: dict) -> dict:
    """One picker row. Everything here must be answerable without loading a run."""
    run = meta["run"]
    spec_key = resolve_spec_key(run)
    gates = meta["gates"]
    try:
        config = json.loads(run.get("CONFIG_JSON") or "{}")
    except (TypeError, ValueError):
        config = {}
    return {
        "run_id": run["RUN_ID"],
        "category": spec_key,
        "dashboard_key": "denims" if spec_key == "jeans" else "trousers",
        "run_date": run.get("RUN_DATE"),
        "as_of_ts": run.get("RUN_AS_OF_TS"),
        "run_status": run.get("RUN_STATUS"),
        "input_mode": run.get("INPUT_MODE"),
        "entry_point": run.get("ENTRY_POINT"),
        "auth_method": run.get("AUTH_METHOD"),
        "trigger_source": run.get("TRIGGER_SOURCE"),
        "snapshot_hash": run.get("SNAPSHOT_HASH"),
        "rule_version": run.get("RULE_VERSION"),
        "family_policy": run.get("FAMILY_POLICY"),
        "engine_git_sha": run.get("ENGINE_GIT_SHA"),
        "duration_seconds": round(run["DURATION_SECONDS"], 1) if run.get("DURATION_SECONDS") else None,
        "config": config,
        "scope": run_scope(config),
        "gates": {
            "passed": gates["passed"], "failed": gates["failed"],
            "total": gates["total"], "failed_checks": gates["failed_checks"],
        },
        "headline": summary["headline"],
        "payload_bytes": sizes,
        "tier": "full",
    }


def merge_index(existing: dict | None, record: dict, *, replace: bool) -> dict:
    """Add a run to an index, newest first. Nothing is ever deleted from the index.

    Retention drops PAYLOADS, never rows: a trend line needs every run's headline
    forever, and a run vanishing from history would silently change every chart.
    """
    index = existing if existing else {"schema": SCHEMA_VERSION, "runs": []}
    runs = [r for r in index.get("runs", []) if r.get("run_id") != record["run_id"]]
    if len(runs) != len(index.get("runs", [])) and not replace:
        raise PromotionRefused(
            f"{record['run_id']} is already in the index. A published run is immutable "
            f"and its payloads are cached for a year; pass --replace to overwrite it "
            f"deliberately.")
    runs.append(record)
    runs.sort(key=lambda r: (str(r.get("as_of_ts") or ""), r.get("run_id") or ""), reverse=True)
    index["runs"] = runs
    index["schema"] = SCHEMA_VERSION
    return index


def pick_latest(runs: list[dict]) -> dict | None:
    """The newest PASSING run.

    A gate-failing run is promoted and listed, but never becomes the run the dashboard
    opens on -- operational files were withheld for it, so presenting it as the current
    state of the estate would be wrong.
    """
    passing = [r for r in runs if r.get("run_status") == "PASS"]
    if not passing:
        return None
    newest = max(passing, key=lambda r: str(r.get("as_of_ts") or ""))
    return {
        "run_id": newest["run_id"],
        "category": newest["category"],
        "as_of_ts": newest.get("as_of_ts"),
    }


# ---------------------------------------------------------------- destinations

class LocalSink:
    """Writes the tree to a directory. What `--dry-run` uses, and what the tests use."""

    def __init__(self, root: Path):
        self.root = root
        self.written = []

    def put_bytes(self, key: str, body: bytes, content_type: str, encoding: str | None):
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        self.written.append((key, len(body)))

    def get_json(self, key: str):
        path = self.root / key
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))


class R2Sink:
    """The real bucket. boto3 is imported here so --dry-run needs neither it nor keys."""

    def __init__(self, bucket: str | None = None):
        import boto3  # noqa: PLC0415 -- deliberately lazy; see the class docstring

        account = os.environ["CLOUDFLARE_ACCOUNT_ID"].strip()
        self.bucket = (bucket or os.environ.get("R2_BUCKET_NAME", DEFAULT_BUCKET)).strip()
        self.client = boto3.client(
            "s3",
            endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
            aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(),
            aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip(),
            region_name="auto",
        )
        self.written = []

    def put_bytes(self, key: str, body: bytes, content_type: str, encoding: str | None):
        extra = {"ContentType": content_type}
        # The Worker copies this onto the response. Without it the browser is handed
        # gzip bytes labelled application/json and fails to parse them.
        if encoding:
            extra["ContentEncoding"] = encoding
        self.client.put_object(Bucket=self.bucket, Key=key, Body=body, **extra)
        self.written.append((key, len(body)))

    def get_json(self, key: str):
        try:
            obj = self.client.get_object(Bucket=self.bucket, Key=key)
        except self.client.exceptions.NoSuchKey:
            return None
        body = obj["Body"].read()
        if obj.get("ContentEncoding") == "gzip":
            body = gzip.decompress(body)
        return json.loads(body)


# ---------------------------------------------------------------- promotion

def promote(published: Path, sink, *, replace: bool = False) -> dict:
    checked = verify(published)
    meta, summary = checked["meta"], checked["summary"]
    run = meta["run"]
    run_id, category = run["RUN_ID"], resolve_spec_key(run)
    prefix = f"runs/{category}/{run_id}"

    sizes = {}
    for relative, path, gzipped in payload_files(published):
        body = path.read_bytes()
        name = relative.split("/")[-1].split(".")[0]
        if "/" not in relative:
            sizes[name] = len(body)
        sink.put_bytes(f"{prefix}/{relative}", body,
                       "application/json; charset=utf-8",
                       "gzip" if gzipped else None)

    record = index_record(meta, summary, sizes)

    category_index = merge_index(sink.get_json(f"runs/{category}/index.json"),
                                 record, replace=replace)
    global_index = merge_index(sink.get_json("runs_index.json"), record, replace=replace)

    put_json(sink, f"runs/{category}/index.json", category_index)
    put_json(sink, "runs_index.json", global_index)

    latest = pick_latest(category_index["runs"])
    if latest:
        put_json(sink, f"runs/{category}/latest.json", latest)

    return {
        "run_id": run_id,
        "category": category,
        "status": run.get("RUN_STATUS"),
        "objects": len(sink.written),
        "bytes": sum(n for _, n in sink.written),
        "is_latest": bool(latest and latest["run_id"] == run_id),
        "runs_in_index": len(global_index["runs"]),
    }


def put_json(sink, key: str, obj: dict):
    body = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sink.put_bytes(key, body, "application/json; charset=utf-8", None)


# ---------------------------------------------------------------- cli

def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--published", help="a directory written by publish_run.py")
    ap.add_argument("--dry-run", metavar="DIR",
                    help="write the R2 tree to DIR instead of uploading")
    ap.add_argument("--replace", action="store_true",
                    help="overwrite a run id already in the index")
    ap.add_argument("--bucket", default=None)
    args = ap.parse_args(argv)

    if not args.published:
        ap.error("--published is required")
    published = Path(args.published)
    if not published.is_dir():
        print(f"FAIL: {published} is not a directory")
        return 1

    sink = LocalSink(Path(args.dry_run)) if args.dry_run else R2Sink(args.bucket)
    where = args.dry_run if args.dry_run else f"r2://{sink.bucket}"

    try:
        result = promote(published, sink, replace=args.replace)
    except PromotionRefused as exc:
        print(f"REFUSED: {exc}")
        return 1

    print(f"promoted {result['run_id']}  ({result['category']}, {result['status']})")
    print(f"  {result['objects']} objects, {result['bytes'] / 1024:.1f} KB -> {where}")
    # Two different reasons a run is not `latest`, and conflating them misleads: a
    # PASSING run that is simply older is normal, a BLOCKED one being held back is the
    # gate doing its job.
    if result["is_latest"]:
        why = "yes"
    elif result["status"] != "PASS":
        why = f"NO -- {result['status']}, held back from latest"
    else:
        why = "no -- a newer passing run holds it"
    print(f"  latest  : {why}")
    print(f"  index   : {result['runs_in_index']} run(s)")
    if args.dry_run:
        print("\n  Dry run. Nothing was uploaded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
