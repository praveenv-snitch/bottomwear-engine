"""Tests for promote_run.py.

The point of this script is what it REFUSES to do, so most of these break a good run
and assert the refusal fires. A promotion gate that has never been seen to fail is a
gate nobody should trust.
"""

from __future__ import annotations

import gzip
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import promote_run
from promote_run import (LocalSink, PromotionRefused, merge_index, pick_latest,
                         promote, verify)

REAL_RUN = Path("outputs/p1_trousers/published_v2")


def _copy_run(tmp: str) -> Path:
    """A writable copy of the real published run, so a test can corrupt one payload."""
    dst = Path(tmp) / "published"
    shutil.copytree(REAL_RUN, dst)
    return dst


def _rewrite(published: Path, name: str, mutate) -> None:
    path = published / f"{name}.json.gz"
    with gzip.open(path, "rb") as fh:
        payload = json.load(fh)
    mutate(payload)
    with gzip.open(path, "wb") as fh:
        fh.write(json.dumps(payload).encode("utf-8"))


@unittest.skipUnless(REAL_RUN.is_dir(), "needs a published run on disk")
class VerifyTests(unittest.TestCase):
    def test_a_good_run_verifies(self):
        checked = verify(REAL_RUN)
        self.assertEqual(checked["summary"]["headline"]["need_options"], 1732)

    def test_a_broken_company_identity_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            published = _copy_run(tmp)
            _rewrite(published, "summary",
                     lambda p: p["headline"].__setitem__("unfilled_options", 1))
            with self.assertRaises(PromotionRefused) as ctx:
                verify(published)
            self.assertIn("company grain", str(ctx.exception))

    def test_a_broken_fit_identity_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            published = _copy_run(tmp)

            def break_fit(payload):
                fit = next(iter(payload["by_fit"]))
                payload["by_fit"][fit]["unfilled"] += 5

            _rewrite(published, "summary", break_fit)
            with self.assertRaises(PromotionRefused) as ctx:
                verify(published)
            self.assertIn("fit ", str(ctx.exception))

    def test_lane_totals_that_lose_a_slot_are_refused(self):
        """A shortfall in no lane is a shortfall nobody owns."""
        with tempfile.TemporaryDirectory() as tmp:
            published = _copy_run(tmp)
            _rewrite(published, "summary",
                     lambda p: p["by_lane"].__setitem__("CURVE", p["by_lane"]["CURVE"] - 1))
            with self.assertRaises(PromotionRefused) as ctx:
                verify(published)
            self.assertIn("lanes sum to", str(ctx.exception))

    def test_facility_units_that_disagree_with_the_headline_are_refused(self):
        """Dispatch and Allocation Run must not be able to disagree on the live site."""
        with tempfile.TemporaryDirectory() as tmp:
            published = _copy_run(tmp)

            def bump(payload):
                first = next(iter(payload["by_facility"]))
                payload["by_facility"][first]["units"] += 437

            _rewrite(published, "summary", bump)
            with self.assertRaises(PromotionRefused) as ctx:
                verify(published)
            self.assertIn("facility units", str(ctx.exception))

    def test_a_missing_payload_is_refused_rather_than_half_promoted(self):
        with tempfile.TemporaryDirectory() as tmp:
            published = _copy_run(tmp)
            (published / "summary.json.gz").unlink()
            with self.assertRaises(PromotionRefused):
                verify(published)


class IndexTests(unittest.TestCase):
    def _record(self, run_id, ts, status="PASS"):
        return {"run_id": run_id, "category": "trousers", "as_of_ts": ts,
                "run_status": status}

    def test_runs_are_newest_first(self):
        index = None
        for run_id, ts in [("A", "2026-10-01T10:00"), ("C", "2026-10-03T10:00"),
                           ("B", "2026-10-02T10:00")]:
            index = merge_index(index, self._record(run_id, ts), replace=False)
        self.assertEqual([r["run_id"] for r in index["runs"]], ["C", "B", "A"])

    def test_a_duplicate_run_id_is_refused_without_replace(self):
        """A published run is immutable and cached for a year; a silent overwrite would
        be served from that cache long after the bytes changed."""
        index = merge_index(None, self._record("A", "2026-10-01T10:00"), replace=False)
        with self.assertRaises(PromotionRefused):
            merge_index(index, self._record("A", "2026-10-01T10:00"), replace=False)
        replaced = merge_index(index, self._record("A", "2026-10-01T10:00"), replace=True)
        self.assertEqual(len(replaced["runs"]), 1)

    def test_latest_skips_a_gate_failing_run_even_when_it_is_newest(self):
        runs = [
            self._record("NEW", "2026-10-05T10:00", status="BLOCKED_BY_VALIDATION"),
            self._record("OLD", "2026-10-04T10:00", status="PASS"),
        ]
        self.assertEqual(pick_latest(runs)["run_id"], "OLD")

    def test_latest_is_none_when_no_run_has_passed(self):
        runs = [self._record("A", "2026-10-05T10:00", status="BLOCKED_BY_WMS_RECONCILIATION")]
        self.assertIsNone(pick_latest(runs))

    def test_a_run_is_never_dropped_from_the_index(self):
        """Retention drops payloads, never rows -- a trend needs every headline forever."""
        index = None
        for i in range(12):
            index = merge_index(index, self._record(f"R{i:02d}", f"2026-10-{i + 1:02d}T10:00"),
                                replace=False)
        self.assertEqual(len(index["runs"]), 12)


@unittest.skipUnless(REAL_RUN.is_dir(), "needs a published run on disk")
class PromoteTests(unittest.TestCase):
    def test_promoting_writes_the_payloads_the_shards_and_three_indexes(self):
        with tempfile.TemporaryDirectory() as tmp:
            sink = LocalSink(Path(tmp))
            result = promote(REAL_RUN, sink)
            keys = {k for k, _ in sink.written}
            run = result["run_id"]
            self.assertIn("runs_index.json", keys)
            self.assertIn("runs/trousers/index.json", keys)
            self.assertIn("runs/trousers/latest.json", keys)
            self.assertIn(f"runs/trousers/{run}/summary.json.gz", keys)
            self.assertTrue(any("/mapping/" in k for k in keys))
            self.assertTrue(result["is_latest"])

    def test_a_gzipped_payload_is_uploaded_with_its_content_encoding(self):
        """Without it the browser gets gzip bytes labelled JSON and cannot parse them."""
        recorded = {}

        class Recording(LocalSink):
            def put_bytes(self, key, body, content_type, encoding):
                recorded[key] = encoding
                super().put_bytes(key, body, content_type, encoding)

        with tempfile.TemporaryDirectory() as tmp:
            promote(REAL_RUN, Recording(Path(tmp)))
        gz = [k for k in recorded if k.endswith(".json.gz")]
        self.assertTrue(gz)
        for key in gz:
            self.assertEqual(recorded[key], "gzip", key)
        # The indexes are written uncompressed and must not claim otherwise.
        self.assertIsNone(recorded["runs_index.json"])

    def test_a_blocked_run_is_promoted_but_does_not_become_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            published = _copy_run(tmp)
            _rewrite(published, "meta",
                     lambda p: p["run"].__setitem__("RUN_STATUS", "BLOCKED_BY_VALIDATION"))
            sink = LocalSink(Path(tmp) / "r2")
            result = promote(published, sink)
            self.assertFalse(result["is_latest"])
            # Still published and still listed: the evidence is the point.
            keys = {k for k, _ in sink.written}
            self.assertIn(f"runs/trousers/{result['run_id']}/summary.json.gz", keys)
            index = sink.get_json("runs_index.json")
            self.assertEqual(index["runs"][0]["run_status"], "BLOCKED_BY_VALIDATION")
            self.assertIsNone(sink.get_json("runs/trousers/latest.json"))

    def test_a_second_run_joins_the_index_and_takes_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            sink = LocalSink(Path(tmp) / "r2")
            promote(REAL_RUN, sink)

            newer = _copy_run(tmp)
            _rewrite(newer, "meta", lambda p: p["run"].update({
                "RUN_ID": "BWV2-20261108-120000-deadbeef",
                "RUN_AS_OF_TS": "2026-11-08T12:00:00+05:30",
            }))
            result = promote(newer, sink)
            self.assertTrue(result["is_latest"])
            self.assertEqual(result["runs_in_index"], 2)
            latest = sink.get_json("runs/trousers/latest.json")
            self.assertEqual(latest["run_id"], "BWV2-20261108-120000-deadbeef")
            # And the first run is still there, with its payloads.
            index = sink.get_json("runs_index.json")
            self.assertEqual(len(index["runs"]), 2)

    def test_re_promoting_the_same_run_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            sink = LocalSink(Path(tmp) / "r2")
            promote(REAL_RUN, sink)
            with self.assertRaises(PromotionRefused):
                promote(REAL_RUN, sink)

    def test_the_index_record_carries_what_the_picker_needs(self):
        with tempfile.TemporaryDirectory() as tmp:
            sink = LocalSink(Path(tmp))
            promote(REAL_RUN, sink)
            record = sink.get_json("runs_index.json")["runs"][0]
            for field in ("run_id", "category", "as_of_ts", "run_status", "gates",
                          "headline", "config", "snapshot_hash", "engine_git_sha"):
                self.assertIn(field, record)
            self.assertGreater(record["headline"]["need_options"], 0)
            self.assertIn("summary", record["payload_bytes"])


class SlimTests(unittest.TestCase):
    def test_the_slim_set_is_what_a_trend_line_needs(self):
        """Rolling 90 days full, then slim forever. The slim set must keep every field
        the picker and the trend charts read, or an aged run breaks both."""
        for name in ("meta", "summary", "stores", "store_fits", "validation"):
            self.assertIn(name, promote_run.SLIM_PAYLOADS)
        for name in ("options", "unfulfilled", "colour", "residual", "warehouses"):
            self.assertNotIn(name, promote_run.SLIM_PAYLOADS)


class SpecKeyResolutionTests(unittest.TestCase):
    """Runs archived before the category generalisation carry no SPEC_KEY and no CATEGORY
    in run_metadata. They do still carry the config they were executed with, and that
    config names the category. Read it there rather than refuse three real runs -- but
    refuse a run that names its category nowhere, because guessing one would file an
    allocation under the wrong category forever."""

    def test_spec_key_is_used_whenever_the_run_recorded_one(self):
        run = {"RUN_ID": "R", "SPEC_KEY": "trousers", "CATEGORY": "JEANS",
               "CONFIG_JSON": '{"category": "JEANS"}'}
        self.assertEqual(promote_run.resolve_spec_key(run), "trousers")

    def test_category_is_mapped_through_the_engine_spec_when_spec_key_is_absent(self):
        run = {"RUN_ID": "R", "CATEGORY": "TROUSERS", "CONFIG_JSON": "{}"}
        self.assertEqual(promote_run.resolve_spec_key(run), "trousers")

    def test_an_archived_run_falls_back_to_the_category_inside_its_own_config(self):
        run = {"RUN_ID": "BWV2-20260918", "CONFIG_JSON": '{"category": "JEANS"}'}
        self.assertEqual(promote_run.resolve_spec_key(run), "jeans")

    def test_a_run_that_names_no_category_anywhere_is_refused(self):
        with self.assertRaises(KeyError):
            promote_run.resolve_spec_key({"RUN_ID": "R", "CONFIG_JSON": "{}"})

    def test_unparseable_config_json_is_refused_rather_than_defaulted(self):
        with self.assertRaises(KeyError):
            promote_run.resolve_spec_key({"RUN_ID": "R", "CONFIG_JSON": "not json"})

    def test_an_unknown_category_is_refused_not_filed_under_trousers(self):
        with self.assertRaises(ValueError):
            promote_run.resolve_spec_key({"RUN_ID": "R", "CONFIG_JSON": '{"category": "SHIRTS"}'})


class RunScopeTests(unittest.TestCase):
    """A scoped run is not a worse run, it is a different question. It must still be
    promoted and still be readable -- but the picker and the trend line have to say so,
    or a 115-option single-fit run sits next to a 1,193-option full run with nothing
    between them and gets read as a collapse in need."""

    def test_an_unfiltered_run_is_not_scoped(self):
        scope = promote_run.run_scope({"include": {"branch_code": [], "fit": []},
                                       "exclude": {"warehouse": []}})
        self.assertFalse(scope["scoped"])
        self.assertEqual(scope["kinds"], [])
        self.assertEqual(scope["include"], {})

    def test_a_missing_or_malformed_config_is_not_scoped_rather_than_an_error(self):
        for config in ({}, None, "not a dict", {"include": None}, {"include": "nope"}):
            self.assertFalse(promote_run.run_scope(config)["scoped"])

    def test_a_store_subset_is_flagged_as_a_store_scope(self):
        scope = promote_run.run_scope({"include": {"branch_code": ["1", "2", "3"]}})
        self.assertTrue(scope["scoped"])
        self.assertEqual(scope["kinds"], ["store"])
        self.assertEqual(scope["include"], {"branch_code": 3})

    def test_a_fit_or_sku_group_subset_is_an_assortment_scope(self):
        scope = promote_run.run_scope({"include": {"fit": ["BOOTCUT"], "sku_group": ["A", "B"]}})
        self.assertEqual(scope["kinds"], ["assortment"])
        self.assertEqual(scope["include"], {"fit": 1, "sku_group": 2})

    def test_a_facility_or_warehouse_subset_is_a_supply_scope(self):
        """This one matters most and is the easiest to miss: it does not shrink need at
        all, it shrinks what can serve need, so fill % drops for a reason that is not
        performance."""
        scope = promote_run.run_scope({"include": {"facility": ["WH1"], "warehouse": ["W"]}})
        self.assertEqual(scope["kinds"], ["supply"])

    def test_several_kinds_are_all_reported_not_just_the_first(self):
        scope = promote_run.run_scope({"include": {"branch_code": ["1"] * 48,
                                                   "fit": ["BOOTCUT"],
                                                   "sku_group": ["A"] * 6}})
        self.assertEqual(scope["kinds"], ["assortment", "store"])
        self.assertEqual(scope["include"], {"branch_code": 48, "fit": 1, "sku_group": 6})

    def test_an_exclude_filter_scopes_a_run_just_as_an_include_does(self):
        scope = promote_run.run_scope({"exclude": {"warehouse": ["WH2"]}})
        self.assertTrue(scope["scoped"])
        self.assertEqual(scope["kinds"], ["supply"])
        self.assertEqual(scope["exclude"], {"warehouse": 1})

    def test_a_config_key_that_is_not_a_scope_dimension_does_not_flag_the_run(self):
        """`exclude_sale_stock` and `delivery_filter_enabled` are run settings, not
        subsets. Flagging them would cry wolf on every run."""
        scope = promote_run.run_scope({"exclude_sale_stock": True,
                                       "delivery_filter_enabled": True,
                                       "include": {"nonsense": ["x"]}})
        self.assertFalse(scope["scoped"])

    def test_dimensions_are_sorted_so_the_record_is_deterministic(self):
        scope = promote_run.run_scope({"include": {"sku_group": ["A"], "branch_code": ["1"],
                                                   "fit": ["F"]}})
        self.assertEqual(list(scope["include"]), ["branch_code", "fit", "sku_group"])


if __name__ == "__main__":
    unittest.main()
