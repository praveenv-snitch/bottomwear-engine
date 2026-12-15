"""Contract tests for publish_run.py.

The publisher's output is what every dashboard screen reads, and a published run is
immutable — so a defect here is a wrong number that never self-corrects. These tests cover
the three properties the rest of the system assumes: the reconciliation identity survives
publication, the output is deterministic, and nothing is fabricated.
"""
from __future__ import annotations

import gzip
import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import RunConfig, enrich_result, freeze_sources, run_v2_heuristic, SIZE_ORDER
from bottomwear_v2_io import (export_dataset_bundle, PUBLISH_EXCLUDE, PUBLISH_BUNDLE_FILENAME,
                              WORKBOOK_BUNDLE_FILENAME)
from test_bottomwear_v2 import synthetic_sources

import publish_run
from publish_run import (Bundle, assign_lanes, build_payloads, check, colour_guardrail_summary, encode,
                         fit_size_profile, starved_branches, write_payloads)


def _bundle_dir(tmp: str) -> Path:
    frozen, _ = freeze_sources(synthetic_sources())
    config = RunConfig()
    result = enrich_result(run_v2_heuristic(frozen, config, "PUB"), frozen, config,
                           "PUB", "2026-10-07T12:00:00+05:30")
    result.datasets["run_metadata"] = pd.DataFrame([{
        "RUN_ID": "PUB", "RUN_AS_OF_TS": "2026-10-07T12:00:00+05:30", "RUN_STATUS": "PASS",
        "CATEGORY": "JEANS", "SPEC_KEY": "jeans"}])
    out = Path(tmp)
    export_dataset_bundle(result, out, exclude=PUBLISH_EXCLUDE, filename=PUBLISH_BUNDLE_FILENAME)
    return out


class BundleResolutionTests(unittest.TestCase):
    """A run archived before P0a kept only the workbook bundle. Publish from it anyway --
    it is the same export plus two datasets the publisher never reads. The slim bundle
    still wins when both are present, so default behaviour is unchanged."""

    def _touch(self, directory: Path, *names):
        for name in names:
            (directory / name).write_text("{}", encoding="utf-8")

    def test_the_slim_publish_bundle_still_wins_when_both_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            self._touch(run, PUBLISH_BUNDLE_FILENAME, WORKBOOK_BUNDLE_FILENAME)
            self.assertEqual(publish_run.resolve_bundle(run).name, PUBLISH_BUNDLE_FILENAME)

    def test_the_workbook_bundle_is_used_when_the_slim_one_is_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            self._touch(run, WORKBOOK_BUNDLE_FILENAME)
            self.assertEqual(publish_run.resolve_bundle(run).name, WORKBOOK_BUNDLE_FILENAME)

    def test_an_explicit_bundle_path_overrides_both(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            self._touch(run, PUBLISH_BUNDLE_FILENAME, "elsewhere.json")
            chosen = publish_run.resolve_bundle(run, str(run / "elsewhere.json"))
            self.assertEqual(chosen.name, "elsewhere.json")

    def test_a_run_with_no_bundle_at_all_is_refused_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError) as caught:
                publish_run.resolve_bundle(Path(tmp))
            self.assertIn(WORKBOOK_BUNDLE_FILENAME, str(caught.exception))

    def test_an_explicit_bundle_that_does_not_exist_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                publish_run.resolve_bundle(Path(tmp), str(Path(tmp) / "nope.json"))

    def test_a_workbook_bundle_publishes_the_same_payloads_as_the_slim_one(self):
        """Every payload built from a workbook bundle is identical to the one built from
        the slim bundle. The only difference is meta's dataset inventory, which honestly
        records the two extra diagnostic datasets the workbook carries and the publisher
        never reads. That is what makes backfilling from an archive honest rather than a
        second, differently-shaped source of truth."""
        with tempfile.TemporaryDirectory() as tmp:
            run = _bundle_dir(tmp)
            slim = run / PUBLISH_BUNDLE_FILENAME
            workbook = run / WORKBOOK_BUNDLE_FILENAME
            raw = json.loads(slim.read_text(encoding="utf-8"))
            # the two datasets the workbook carries and the publisher must ignore
            raw["candidate_evaluations"] = {"columns": ["X"], "rows": [[1]]}
            raw["stock_ledger_events"] = {"columns": ["X"], "rows": [[1]]}
            workbook.write_text(json.dumps(raw), encoding="utf-8")
            slim.unlink()

            self.assertEqual(publish_run.resolve_bundle(run).name, WORKBOOK_BUNDLE_FILENAME)
            from_workbook = build_payloads(Bundle(workbook))
            raw.pop("candidate_evaluations")
            raw.pop("stock_ledger_events")
            reference = run / "reference.json"
            reference.write_text(json.dumps(raw), encoding="utf-8")
            from_slim = build_payloads(Bundle(reference))

            self.assertEqual(sorted(from_workbook), sorted(from_slim))
            for name in from_slim:
                if name == "meta":
                    continue
                self.assertEqual(json.dumps(from_workbook[name], sort_keys=True),
                                 json.dumps(from_slim[name], sort_keys=True),
                                 f"payload {name} differs between the two bundle names")
            extra = set(from_workbook["meta"]["datasets_in_bundle"]) - set(from_slim["meta"]["datasets_in_bundle"])
            self.assertEqual(extra, {"candidate_evaluations", "stock_ledger_events"})


class EncodingTests(unittest.TestCase):
    def test_dictionary_columns_round_trip_and_are_sorted(self):
        frame = pd.DataFrame({"FIT": ["SLIM", "BAGGY", "SLIM"], "N": [1, 2, 3]})
        enc = encode(frame, dict_cols=("FIT",), sort_by=("N",))
        self.assertEqual(enc["dict"]["FIT"], ["BAGGY", "SLIM"])      # sorted vocabulary
        rebuilt = [enc["dict"]["FIT"][i] for i in enc["col"]["FIT_i"]]
        self.assertEqual(rebuilt, ["SLIM", "BAGGY", "SLIM"])
        self.assertEqual(enc["row_count"], 3)

    def test_every_column_array_is_the_same_length_as_row_count(self):
        """A short array would silently shift every value after it onto the wrong row."""
        frame = pd.DataFrame({"A": [1, 2, 3], "B": ["x", None, "z"]})
        enc = encode(frame, dict_cols=("B",))
        for name, values in enc["col"].items():
            self.assertEqual(len(values), enc["row_count"], name)

    def test_a_missing_value_stays_null_and_is_never_zero_filled(self):
        frame = pd.DataFrame({"QTY": [5, None, 7]})
        enc = encode(frame)
        self.assertEqual(enc["col"]["QTY"], [5, None, 7])

    def test_an_empty_frame_encodes_without_inventing_rows(self):
        enc = encode(pd.DataFrame())
        self.assertEqual(enc["row_count"], 0)

    def test_every_published_column_declares_a_type(self):
        """A column without a declared type is a column the browser has to guess at."""
        frame = pd.DataFrame({"FIT": ["SLIM", "BAGGY"], "N": [1, 2], "MIX": [0.5, 0.25]})
        enc = encode(frame, dict_cols=("FIT",))
        self.assertEqual(sorted(enc["col"]), sorted(enc["types"]))
        self.assertEqual(enc["types"]["FIT_i"], "int")   # the code, not the string
        self.assertEqual(enc["types"]["N"], "int")
        self.assertEqual(enc["types"]["MIX"], "float")

    def test_a_float_column_that_happens_to_hold_whole_numbers_is_declared_float(self):
        """The case the declaration exists for. TARGET_RANK is wholly integral on most
        runs; a browser inferring from the values packs it into an integer array, and a
        later run with one tied, averaged rank is silently truncated on arrival."""
        frame = pd.DataFrame({"TARGET_RANK": [43.0, 50.0, 8.0]})
        self.assertEqual(frame["TARGET_RANK"].dtype.kind, "f")
        self.assertEqual(encode(frame)["types"]["TARGET_RANK"], "float")

    def test_type_declarations_cover_bool_str_and_all_null(self):
        frame = pd.DataFrame({"IN_SCOPE": [True, False], "NAME": ["a", "b"],
                              "NEVER": [None, None]})
        types = encode(frame)["types"]
        self.assertEqual(types["IN_SCOPE"], "bool")
        self.assertEqual(types["NAME"], "str")
        # Not "int", not "float": nothing was observed, so nothing is claimed.
        self.assertEqual(types["NEVER"], "null")

    def test_an_object_column_of_mixed_numbers_is_declared_float(self):
        """Object dtype is the one case the dtype cannot answer, so the values are
        scanned in full rather than sampled."""
        frame = pd.DataFrame({"V": pd.Series([1, 2, 3, 4.5], dtype="object")})
        self.assertEqual(encode(frame)["types"]["V"], "float")


class DiagnosisTests(unittest.TestCase):
    def _profile(self, by_size):
        residual = pd.DataFrame([{"NORMALIZED_FIT": "BELLBOTTOM", "SIZE": s, "RESIDUAL": q}
                                 for s, q in by_size.items()])
        return fit_size_profile(residual)

    def test_a_fit_with_no_xxl_loses_every_window_that_needs_xxl(self):
        """The live BELLBOTTOM case: zero XXL nationally. Passes 1-2 demand the complete
        curve, so only the pooled pass can reach it and ~7% fill is a structural ceiling,
        not a bad run."""
        profile = self._profile({"XS": 8, "S": 54, "M": 31, "L": 18, "XL": 6, "XXL": 0})
        info = profile["BELLBOTTOM"]
        self.assertEqual(info["choke_sizes"], ["XXL"])
        self.assertFalse(info["complete_curve_available"])
        self.assertFalse(info["structurally_capped"])          # shorter windows survive
        for window in info["viable_windows"]:
            self.assertNotIn("XXL", window)

    def test_a_fit_with_stock_in_every_size_keeps_every_window(self):
        profile = self._profile({s: 10 for s in SIZE_ORDER})
        info = profile["BELLBOTTOM"]
        self.assertEqual(info["choke_sizes"], [])
        self.assertTrue(info["complete_curve_available"])
        self.assertEqual(info["viable_window_count"], info["window_count"])

    def test_a_fit_with_nothing_left_is_structurally_capped(self):
        profile = self._profile({s: 0 for s in SIZE_ORDER})
        self.assertTrue(profile["BELLBOTTOM"]["structurally_capped"])
        self.assertEqual(profile["BELLBOTTOM"]["viable_window_count"], 0)

    def test_the_dominant_reason_code_splits_into_supply_and_curve(self):
        """WINDOW_SIZE_STOCK_SHORTAGE was 100% of the shortfall on the 2026-10-05 trousers
        run. Reporting that code is reporting nothing; the split is the whole point."""
        unfulfilled = pd.DataFrame([
            {"NORMALIZED_FIT": "CURVEFIT", "PRIMARY_REASON": "WINDOW_SIZE_STOCK_SHORTAGE"},
            {"NORMALIZED_FIT": "GONEFIT", "PRIMARY_REASON": "WINDOW_SIZE_STOCK_SHORTAGE"},
        ])
        profile = {
            "CURVEFIT": {"total": 500, "choke_sizes": ["XXL"]},   # own it, wrong shape
            "GONEFIT": {"total": 0, "choke_sizes": list(SIZE_ORDER)},  # do not own it
        }
        lanes = assign_lanes(unfulfilled, profile)["LANE"].tolist()
        self.assertEqual(lanes, ["CURVE", "SUPPLY"])

    def test_enough_units_in_every_size_is_fragmentation_not_a_buying_gap(self):
        """The real LOOSE case on the 2026-10-01 trousers snapshot: 3,703 units of residual,
        no size at zero, all six windows nominally viable — and 12% fill. Calling that a
        supply gap would send a buyer to purchase more of stock we already own and cannot
        ship. It is CURVE: we have the units, not the shape."""
        info = {"total": 3703, "choke_sizes": []}
        lane, why = publish_run.classify_fit(info, required_units=2505)
        self.assertEqual(lane, "CURVE")
        self.assertIn("fragmentation", why)

    def test_genuinely_short_stock_is_still_a_buying_gap(self):
        """The real CARROT case beside it: 1,199 units against 2,418 needed. Same reason
        code as LOOSE, opposite answer, different owner."""
        lane, why = publish_run.classify_fit({"total": 1199, "choke_sizes": []}, required_units=2418)
        self.assertEqual(lane, "SUPPLY")
        self.assertIn("2,418 needed", why)

    def test_a_size_at_zero_outranks_the_unit_count(self):
        """BELLBOTTOM has 1,103 units left, which looks like plenty — but zero XXL kills
        every window containing XXL regardless of how many units sit in the other sizes."""
        lane, why = publish_run.classify_fit({"total": 1103, "choke_sizes": ["XXL"]}, required_units=100)
        self.assertEqual(lane, "CURVE")
        self.assertIn("XXL", why)

    def test_policy_data_and_depth_reasons_are_not_called_supply(self):
        unfulfilled = pd.DataFrame([
            {"NORMALIZED_FIT": "F", "PRIMARY_REASON": "STORE_USER_EXCLUSION"},
            {"NORMALIZED_FIT": "F", "PRIMARY_REASON": "SKU_L1_CATEGORY_FILTER"},
            {"NORMALIZED_FIT": "F", "PRIMARY_REASON": "STORE_ZONE_MISSING"},
            {"NORMALIZED_FIT": "F", "PRIMARY_REASON": "INSUFFICIENT_TOTAL_DEPTH"},
        ])
        lanes = assign_lanes(unfulfilled, {"F": {"total": 100, "choke_sizes": []}})["LANE"].tolist()
        self.assertEqual(lanes, ["POLICY", "POLICY", "DATA", "DEPTH"])

    def test_starvation_is_derived_from_rank_not_from_a_reason_code(self):
        stores = pd.DataFrame([
            {"BRANCH_CODE": "1", "NEED_OPTIONS": 10, "ALLOCATED_OPTIONS": 10, "TARGET_RANK": 1},
            {"BRANCH_CODE": "2", "NEED_OPTIONS": 5, "ALLOCATED_OPTIONS": 0, "TARGET_RANK": 99},
            {"BRANCH_CODE": "3", "NEED_OPTIONS": 0, "ALLOCATED_OPTIONS": 0, "TARGET_RANK": 98},
        ])
        starved = starved_branches(stores)
        self.assertIn("2", starved)                 # needed, got nothing, ranked last
        self.assertNotIn("1", starved)              # got what it needed
        self.assertNotIn("3", starved)              # zero need is not starvation


class PublishTests(unittest.TestCase):
    def test_the_need_identity_survives_publication(self):
        """NEED == ALLOCATED + UNFILLED is gate-proven in the engine. If publication breaks
        it, every screen built on it is wrong, so check() refuses to publish."""
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME)
            payloads = build_payloads(bundle)
            head = payloads["summary"]["headline"]
            self.assertTrue(head["identity_holds"])
            self.assertEqual(head["need_options"],
                             head["allocated_options"] + head["unfilled_options"])
            for fit, row in payloads["summary"]["by_fit"].items():
                self.assertEqual(row["need"], row["allocated"] + row["unfilled"], fit)

    def test_store_fit_units_reconcile_to_the_headline(self):
        """Unit grain at store x fit is published because it cannot be derived.

        ALLOCATED x DEPTH is the obvious browser-side derivation and it overstates:
        DEPTH is the INTENDED depth, so every unit the depth-fallback pass gave up is
        counted as shipped. On the 2026-10-07 trousers run that is 21,270 against a true
        21,186. The published column comes from TOTAL_UNITS, which is what
        allocation_overview's ALLOCATED_UNITS is built from.
        """
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            fits = payloads["store_fits"]["col"]
            self.assertIn("ALLOCATED_UNITS", fits)
            self.assertEqual(sum(fits["ALLOCATED_UNITS"]),
                             payloads["summary"]["headline"]["allocated_units"])

    def test_check_refuses_a_run_whose_store_fit_units_do_not_reconcile(self):
        """The gate that would have caught the derivation. Nothing checked units before."""
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            report = {n: {"budget_kb": None, "kb": 0} for n in payloads}
            self.assertEqual(check(payloads, report), [])
            payloads["store_fits"]["col"]["ALLOCATED_UNITS"][0] += 1
            problems = check(payloads, report)
            self.assertTrue(any("ALLOCATED_UNITS sums to" in p for p in problems), problems)

    def test_prepack_units_count_on_both_sides_of_the_unit_identity(self):
        """2026-12-15 jeans run: 3,534 units shipped in prepacks are in store_fits (TOTAL_UNITS)
        but not in the loose-unit headline, and publishing refused a correct run."""
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            report = {n: {"budget_kb": None, "kb": 0} for n in payloads}
            payloads["store_fits"]["col"]["ALLOCATED_UNITS"][0] += 12      # one pack
            payloads["summary"]["headline"]["prepack_units"] = 12
            self.assertEqual(check(payloads, report), [])
            payloads["summary"]["headline"]["prepack_units"] = 0
            self.assertTrue(any("ALLOCATED_UNITS sums to" in p for p in check(payloads, report)))

    def test_check_refuses_a_payload_with_an_undeclared_column_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            report = {n: {"budget_kb": None, "kb": 0} for n in payloads}
            payloads["stores"]["types"].pop("NEED_OPTIONS")
            problems = check(payloads, report)
            self.assertTrue(any("no declared type for NEED_OPTIONS" in p for p in problems),
                            problems)

    def test_facility_units_use_the_per_facility_column_not_the_parent_allocation(self):
        """The double-count that would have put Dispatch 437 units above Allocation Run.

        On a multi-facility split `wms_mapping` repeats the PARENT allocation on every
        split row: one allocation of 2 units served half from WH1 and half from WH2 is
        two rows of ALLOCATED_QTY 2 with WMS_FEASIBLE_QTY 1 and 1. Summing the obvious
        column overstates -- 21,623 against a true 21,186 on the 2026-10-07 trousers
        run, over 298 of 7,035 allocations.
        """
        mapping = pd.DataFrame([
            # one allocation, split across two facilities
            {"BRANCH_CODE": "100", "FACILITY": "WH1", "ALLOCATED_QTY": 2,
             "WMS_FEASIBLE_QTY": 1, "BLOCKED_QTY": 0},
            {"BRANCH_CODE": "100", "FACILITY": "WH2", "ALLOCATED_QTY": 2,
             "WMS_FEASIBLE_QTY": 1, "BLOCKED_QTY": 0},
            # one allocation, served whole from a single facility
            {"BRANCH_CODE": "101", "FACILITY": "WH2", "ALLOCATED_QTY": 5,
             "WMS_FEASIBLE_QTY": 5, "BLOCKED_QTY": 0},
        ])
        rollup = publish_run.facility_rollup(mapping)
        self.assertEqual(rollup["WH1"]["units"], 1)
        self.assertEqual(rollup["WH2"]["units"], 6)
        total = sum(f["units"] for f in rollup.values())
        self.assertEqual(total, 7)                                   # the truth
        self.assertEqual(int(mapping["ALLOCATED_QTY"].sum()), 9)     # the trap

    def test_facility_units_reconcile_to_the_headline_on_a_real_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            by_facility = payloads["summary"]["by_facility"]
            if not by_facility:
                self.skipTest("synthetic bundle publishes no wms_mapping facilities")
            self.assertEqual(sum(f["units"] for f in by_facility.values()),
                             payloads["summary"]["headline"]["allocated_units"])

    def test_check_refuses_a_run_whose_facility_units_do_not_reconcile(self):
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            if not payloads["summary"]["by_facility"]:
                self.skipTest("synthetic bundle publishes no wms_mapping facilities")
            report = {n: {"budget_kb": None, "kb": 0} for n in payloads}
            self.assertEqual(check(payloads, report), [])
            first = next(iter(payloads["summary"]["by_facility"]))
            payloads["summary"]["by_facility"][first]["units"] += 1
            problems = check(payloads, report)
            self.assertTrue(any("by_facility units sum to" in p for p in problems), problems)

    def test_the_dispatch_matrix_carries_a_facility_level(self):
        """Warehouse Dispatch is about which building a box leaves from, and FACILITY
        exists only on wms_mapping -- allocation_units knows NORTH/SOUTH but not which
        of the three facilities fulfils it."""
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            warehouses = payloads["warehouses"]
            if not warehouses["row_count"]:
                self.skipTest("synthetic bundle publishes no wms_mapping rows")
            self.assertIn("FACILITY_i", warehouses["col"])
            self.assertIn("DISPATCH_QTY", warehouses["col"])
            self.assertEqual(sum(warehouses["col"]["DISPATCH_QTY"]),
                             payloads["summary"]["headline"]["allocated_units"])

    def test_lane_totals_equal_the_unfilled_count(self):
        """Every unfilled slot lands in exactly one lane. A slot in no lane is a shortfall
        nobody owns, which is the failure this tab exists to prevent."""
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            self.assertEqual(sum(payloads["summary"]["by_lane"].values()),
                             payloads["summary"]["headline"]["unfilled_options"])

    def test_a_fit_with_no_need_reports_null_fill_not_zero_or_a_hundred(self):
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            for fit, row in payloads["summary"]["by_fit"].items():
                if row["need"] == 0:
                    self.assertIsNone(row["fill_pct"], f"{fit} invented a fill rate from 0/0")

    def test_publishing_the_same_bundle_twice_is_byte_identical(self):
        """Determinism is what makes 'this payload did not change between runs' a cheap,
        checkable claim rather than a diff of two multi-megabyte files."""
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = _bundle_dir(tmp)
            payloads = build_payloads(Bundle(run_dir / PUBLISH_BUNDLE_FILENAME))
            first = write_payloads(payloads, run_dir / "a")
            second = write_payloads(build_payloads(Bundle(run_dir / PUBLISH_BUNDLE_FILENAME)),
                                    run_dir / "b")
            for name in first:
                self.assertEqual(first[name]["sha256"], second[name]["sha256"], name)

    def test_every_payload_is_inside_its_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = _bundle_dir(tmp)
            payloads = build_payloads(Bundle(run_dir / PUBLISH_BUNDLE_FILENAME))
            self.assertEqual(check(payloads, write_payloads(payloads, run_dir / "out")), [])

    def test_a_broken_identity_is_refused_rather_than_published(self):
        """check() is the gate, so prove it actually fails rather than trusting it."""
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = _bundle_dir(tmp)
            payloads = build_payloads(Bundle(run_dir / PUBLISH_BUNDLE_FILENAME))
            report = write_payloads(payloads, run_dir / "out")
            payloads["summary"]["headline"]["identity_holds"] = False
            problems = check(payloads, report)
            self.assertTrue(any("NEED !=" in p for p in problems), problems)

    def test_the_written_files_are_valid_gzipped_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = _bundle_dir(tmp)
            payloads = build_payloads(Bundle(run_dir / PUBLISH_BUNDLE_FILENAME))
            write_payloads(payloads, run_dir / "out")
            for path in (run_dir / "out").glob("*.json.gz"):
                decoded = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
                self.assertIsInstance(decoded, dict)


class ColourGuardrailSummaryTests(unittest.TestCase):
    """Trends needs one colour number per run across 21 runs. Rolling it up at publish
    time is what keeps that from becoming 21 detail fetches on tab entry."""

    class _FakeBundle:
        def __init__(self, frames):
            self._frames = frames

        def frame(self, name):
            return self._frames.get(name, pd.DataFrame())

    def _bundle(self, store_statuses=(), rollup_rows=()):
        frames = {}
        if store_statuses:
            frames["colour_scorecard"] = pd.DataFrame({"STATUS": list(store_statuses)})
        if rollup_rows:
            frames["colour_scorecard_rollups"] = pd.DataFrame(
                [{"ROLLUP_GRAIN": g, "STATUS": s} for g, s in rollup_rows])
        return self._FakeBundle(frames)

    def test_the_store_grain_is_counted_because_that_is_what_the_rule_targets(self):
        """The guardrail is about the post-allocation STORE mix. A company row is a
        summary of that, never a stand-in for it -- on a real run the two read 100% and
        78.6%, and reporting only the first would say the opposite of the truth."""
        bundle = self._bundle(
            store_statuses=["WITHIN_RANGE"] * 3 + ["ABOVE_RANGE"],
            rollup_rows=[("COMPANY", "WITHIN_RANGE")])
        out = colour_guardrail_summary(bundle)
        self.assertEqual(out["store"]["within_pct"], 75.0)
        self.assertEqual(out["company"]["within_pct"], 100.0)

    def test_each_rollup_grain_is_reported_separately(self):
        out = colour_guardrail_summary(self._bundle(rollup_rows=[
            ("COMPANY", "WITHIN_RANGE"),
            ("CLUSTER", "WITHIN_RANGE"), ("CLUSTER", "BELOW_RANGE"),
            ("FIT", "ABOVE_RANGE"),
        ]))
        self.assertEqual(sorted(out), ["cluster", "company", "fit"])
        self.assertEqual(out["cluster"]["within_pct"], 50.0)
        self.assertEqual(out["fit"]["within_pct"], 0.0)

    def test_a_grain_the_run_never_recorded_is_absent_not_zero(self):
        """Absent must not read as 'nothing was within range' on an older engine."""
        out = colour_guardrail_summary(self._bundle(store_statuses=["WITHIN_RANGE"]))
        self.assertEqual(sorted(out), ["store"])
        self.assertNotIn("cluster", out)

    def test_a_run_with_no_colour_data_at_all_publishes_an_empty_object(self):
        self.assertEqual(colour_guardrail_summary(self._bundle()), {})

    def test_the_three_statuses_are_counted_and_the_denominator_is_stated(self):
        out = colour_guardrail_summary(self._bundle(
            store_statuses=["WITHIN_RANGE", "ABOVE_RANGE", "BELOW_RANGE", "WITHIN_RANGE"]))
        store = out["store"]
        self.assertEqual((store["WITHIN_RANGE"], store["ABOVE_RANGE"], store["BELOW_RANGE"]), (2, 1, 1))
        self.assertEqual(store["rows"], 4)

    def test_an_unknown_status_does_not_silently_inflate_the_within_share(self):
        """`rows` is the denominator actually counted, so a status outside the three
        known ones cannot quietly vanish and make the share look better than it is."""
        out = colour_guardrail_summary(self._bundle(
            store_statuses=["WITHIN_RANGE", "SOMETHING_NEW"]))
        self.assertEqual(out["store"]["rows"], 1)
        self.assertEqual(out["store"]["within_pct"], 100.0)

    def test_it_rides_in_summary_on_a_real_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            payloads = build_payloads(Bundle(_bundle_dir(tmp) / PUBLISH_BUNDLE_FILENAME))
            self.assertIn("colour_guardrail", payloads["summary"])


if __name__ == "__main__":
    unittest.main()
