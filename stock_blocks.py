#!/usr/bin/env python
"""Stock held back by SAVED allocations (2026-12-14), the bottomwear twin of topwear's
"inventory blocked" rule.

When an operator saves a run on the dashboard, the Worker copies that run's
`runs/{cat}/{run_id}/block.json` to `saved_runs/blocks/{cat}/{run_id}.json` and stamps an
`expires_at` (10:00 IST the next day, by which time the morning Unicommerce pull has
caught up with the dispatch). Releasing or deleting the save removes the object.

Every run reads the ACTIVE blocks for its category and subtracts them from the sources
BEFORE the engine sees them, so two runs on the same day cannot hand the same units out
twice:

* `unicommerce.INVENTORY` per (ITEM_SKUCODE, FACILITY) -- live stock, including PP codes;
* `warehouse_stock.<SIZE>_UNITS` per (SKU_GROUP, WAREHOUSE_LOCATION) -- the planning
  catalogue, so the allocation loop does not plan units the WMS mapping would refuse.

A block line looks like
    {"ITEM_SKUCODE", "FACILITY", "QTY", "SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE"}
and the catalogue part is empty for a prepack code (a PP code is its own inventory row).
"""
from __future__ import annotations

import gzip
import json
import os
from datetime import datetime, timezone

import pandas as pd

from bottomwear_v2_engine import SIZE_ORDER, normalize_sku, normalize_token

BLOCK_PREFIX = "saved_runs/blocks"


def _parse_ts(value) -> datetime | None:
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def active_blocks(blocks: list[dict], now: datetime | None = None) -> list[dict]:
    """Drop expired or released blocks. A block with no expiry is treated as expired:
    stock held forever by a malformed record is worse than a missed hold."""
    now = now or datetime.now(timezone.utc)
    out = []
    for b in blocks:
        exp = _parse_ts(b.get("expires_at"))
        if exp and exp > now and not b.get("released"):
            out.append(b)
    return out


def fetch_blocks(category_key: str) -> list[dict]:
    """Read every block object for one category from R2. Empty without credentials."""
    if not all(os.environ.get(k) for k in ("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")):
        print("stock blocks  : skipped (no R2 credentials)")
        return []
    from promote_run import R2Sink  # noqa: PLC0415 -- lazy, boto3 only when needed
    sink = R2Sink()
    prefix = f"{BLOCK_PREFIX}/{category_key}/"
    blocks, token = [], None
    while True:
        kw = {"Bucket": sink.bucket, "Prefix": prefix}
        if token:
            kw["ContinuationToken"] = token
        page = sink.client.list_objects_v2(**kw)
        for obj in page.get("Contents", []):
            body = sink.client.get_object(Bucket=sink.bucket, Key=obj["Key"])
            raw = body["Body"].read()
            if body.get("ContentEncoding") == "gzip":
                raw = gzip.decompress(raw)
            try:
                blocks.append(json.loads(raw))
            except ValueError:
                print(f"stock blocks  : unreadable {obj['Key']} ignored")
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
    return blocks


def apply_blocks(sources: dict, blocks: list[dict]) -> dict:
    """Subtract the block lines from the sources in place. Returns a small summary."""
    live, catalogue = {}, {}
    for b in blocks:
        for line in b.get("lines", []):
            qty = int(line.get("QTY") or 0)
            if qty <= 0:
                continue
            item, fac = normalize_sku(line.get("ITEM_SKUCODE", "")), normalize_sku(line.get("FACILITY", ""))
            if item and fac:
                live[(item, fac)] = live.get((item, fac), 0) + qty
            sku, loc, size = (normalize_sku(line.get("SKU_GROUP", "")),
                              normalize_token(line.get("WAREHOUSE_LOCATION", "")), str(line.get("SIZE", "")).upper())
            if sku and loc and size in SIZE_ORDER:
                k = (sku, loc, size)
                catalogue[k] = catalogue.get(k, 0) + qty

    live_taken = cat_taken = 0
    uni = sources.get("unicommerce")
    if uni is not None and len(uni) and live:
        inv = pd.to_numeric(uni["INVENTORY"], errors="coerce").fillna(0).astype(int).tolist()
        keys = list(zip(uni["ITEM_SKUCODE"].map(normalize_sku), uni["FACILITY"].map(normalize_sku)))
        left = dict(live)
        for i, k in enumerate(keys):
            want = left.get(k, 0)
            if want and inv[i] > 0:
                take = min(want, inv[i]); inv[i] -= take; left[k] = want - take; live_taken += take
        uni["INVENTORY"] = inv

    wh = sources.get("warehouse_stock")
    if wh is not None and len(wh) and catalogue:
        skus = wh["SKU_GROUP"].map(normalize_sku).tolist()
        locs = wh["WAREHOUSE_LOCATION"].map(normalize_token).tolist()
        left = dict(catalogue)
        for size in SIZE_ORDER:
            col = f"{size}_UNITS"
            if col not in wh:
                continue
            vals = pd.to_numeric(wh[col], errors="coerce").fillna(0).astype(int).tolist()
            for i in range(len(vals)):
                k = (skus[i], locs[i], size)
                want = left.get(k, 0)
                if want and vals[i] > 0:
                    take = min(want, vals[i]); vals[i] -= take; left[k] = want - take; cat_taken += take
            wh[col] = vals

    return {"blocks": len(blocks), "live_units_blocked": live_taken, "catalogue_units_blocked": cat_taken}


def apply_active_blocks(sources: dict, category_key: str) -> dict:
    blocks = active_blocks(fetch_blocks(category_key))
    summary = apply_blocks(sources, blocks)
    summary["run_ids"] = [b.get("run_id") for b in blocks]
    print(f"stock blocks  : {summary['blocks']} saved run(s) holding "
          f"{summary['live_units_blocked']} live / {summary['catalogue_units_blocked']} catalogue units")
    return summary
