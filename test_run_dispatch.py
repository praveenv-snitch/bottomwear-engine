"""Tests for the dispatch spine: request validation and phase reporting. (Plan E1-E3.)

    python -m unittest test_run_dispatch

Deliberately fast: these use synthetic inputs and never load a frozen snapshot, which
takes ~74 s. The snapshot path is exercised by the real-data checks recorded in
`2026-11-20-p8-dispatch.md`, not here -- a 74-second unit test gets skipped, and a test
that gets skipped is not a test.

The one thing these cannot prove is the thing that actually bit: `offline_master` stores
BRANCH_CODE as a float, so the universe arrives as `'100.0'` while configs say `"107"`.
That was found by running against a real snapshot. The fix -- route both sides through
the engine's own `normalize_branch` -- is pinned below with values in that exact shape.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import pandas as pd

import validate_run_request as V
import run_progress as P
from bottomwear_v2_engine import RunConfig


def request(**overrides) -> dict:
    base = {
        "category": "JEANS",
        "input_mode": "SNAPSHOT",
        "client_run_token": "tok-abcdef123456",
        "config_json": json.dumps({"category": "JEANS"}),
    }
    base.update(overrides)
    return base


class ShapeTests(unittest.TestCase):
    def test_a_well_formed_request_has_no_shape_complaints(self):
        self.assertEqual(V.check_shape(request()), [])

    def test_synthetic_input_is_refused_as_forbidden_not_unsupported(self):
        """Hard rule 3. The wording matters: 'rejected', not 'not yet supported'."""
        reasons = V.check_shape(request(input_mode="SYNTHETIC"))
        self.assertTrue(any("SYNTHETIC" in r and "rejected" in r for r in reasons), reasons)

    def test_an_unknown_input_mode_is_refused(self):
        self.assertTrue(any("input_mode" in r for r in V.check_shape(request(input_mode="MAGIC"))))

    def test_a_missing_or_short_token_is_refused(self):
        for token in (None, "", "short"):
            self.assertTrue(any("client_run_token" in r
                                for r in V.check_shape(request(client_run_token=token))), token)

    def test_the_config_contract_is_reflected_off_RunConfig_not_restated(self):
        """A validator with its own copy of the field list drifts the first time a field
        is added, and then accepts something the engine will reject."""
        import dataclasses
        self.assertEqual(V.config_field_names(),
                         {f.name for f in dataclasses.fields(RunConfig)})

    def test_a_field_RunConfig_does_not_define_is_refused_by_name(self):
        # A silently dropped flag produces a run whose config says one thing and whose
        # behaviour is another.
        reasons = V.check_shape(request(config_json=json.dumps({"enable_colur_guardrail": True})))
        self.assertTrue(any("enable_colur_guardrail" in r for r in reasons), reasons)

    def test_the_scope_dimensions_match_what_RunConfig_normalizes(self):
        """Pinned against the engine's own tuple so the two cannot drift."""
        config = RunConfig(exclude={dim: ["x"] for dim in V.SCOPE_DIMENSIONS}).normalized()
        self.assertEqual(set(config.exclude), set(V.SCOPE_DIMENSIONS))

    def test_an_unknown_filter_dimension_is_refused(self):
        reasons = V.check_shape(request(config_json=json.dumps({"exclude": {"colour": ["RED"]}})))
        self.assertTrue(any("colour" in r for r in reasons), reasons)

    def test_too_many_branch_codes_is_refused_with_both_numbers(self):
        payload = json.dumps({"exclude": {"branch_code": ["1"] * (V.MAX_BRANCH_CODES + 1)}})
        reasons = V.check_shape(request(config_json=payload))
        self.assertTrue(any(str(V.MAX_BRANCH_CODES) in r for r in reasons), reasons)

    def test_an_oversized_config_is_refused(self):
        payload = json.dumps({"exclude": {"store_name": ["x" * V.MAX_CONFIG_BYTES]}})
        self.assertTrue(any("exceeds" in r for r in V.check_shape(request(config_json=payload))))

    def test_unparseable_config_json_is_refused_rather_than_crashing(self):
        self.assertTrue(any("not valid JSON" in r
                            for r in V.check_shape(request(config_json="{nope"))))


class RunDayTests(unittest.TestCase):
    def test_absent_run_day_is_fine(self):
        self.assertEqual(V.check_run_day(None, {}), [])
        self.assertEqual(V.check_run_day("", {}), [])

    def test_a_non_iso_run_day_is_refused(self):
        self.assertTrue(any("ISO date" in r for r in V.check_run_day("01-02-2026", {})))

    def test_a_future_run_day_is_refused(self):
        """Not pedantry: with the delivery filter on, a future run_day matches no store,
        so the run allocates as though nothing were due -- which reads as a collapse in
        need rather than as a mistake."""
        self.assertTrue(any("future" in r for r in V.check_run_day("2099-01-01", {})))

    def test_a_past_run_day_is_accepted(self):
        self.assertEqual(V.check_run_day("2026-01-01", {}), [])

    def test_run_day_is_read_from_the_config_when_not_at_the_top_level(self):
        self.assertTrue(any("future" in r for r in V.check_run_day(None, {"run_day": "2099-01-01"})))


class CategoryTests(unittest.TestCase):
    def test_both_registered_categories_resolve(self):
        for category in ("JEANS", "TROUSERS"):
            self.assertEqual(V.check_category({"category": category}, {}), [])

    def test_an_unregistered_category_is_refused(self):
        self.assertTrue(V.check_category({"category": "SHIRTS"}, {}))

    def test_a_missing_category_is_refused_rather_than_defaulted(self):
        self.assertTrue(V.check_category({}, {}))


class BranchCodeTests(unittest.TestCase):
    """Plan A7: an unknown branch code FAILS the run. It is never dropped."""

    def test_the_universe_is_normalised_the_way_the_engine_normalises_it(self):
        """THE regression. offline_master carries BRANCH_CODE as a float, so the raw
        values are '100.0'. A config says '107'. Compared raw, every valid code reads as
        unknown and every run fails -- the false positive this module exists to prevent,
        inverted. Found against a real snapshot, pinned here."""
        sources = {"offline_master": pd.DataFrame({"BRANCH_CODE": [100.0, 107.0, 38.0]})}
        universe = V.store_universe(sources)
        self.assertEqual(universe, {"100", "107", "38"})
        self.assertEqual(V.check_branch_codes({"exclude": {"branch_code": ["107", "38"]}}, universe), [])

    def test_an_unknown_code_fails_and_is_named(self):
        universe = {"107", "38"}
        reasons = V.check_branch_codes({"exclude": {"branch_code": ["107", "99999"]}}, universe)
        self.assertTrue(reasons)
        self.assertIn("99999", reasons[0])
        self.assertNotIn("107", reasons[0])

    def test_include_is_checked_as_well_as_exclude(self):
        self.assertTrue(V.check_branch_codes({"include": {"branch_code": ["99999"]}}, {"107"}))

    def test_a_long_list_of_unknowns_is_truncated_but_counted(self):
        reasons = V.check_branch_codes({"exclude": {"branch_code": [str(i) for i in range(50)]}}, {"999"})
        self.assertIn("50 code(s)", reasons[0])
        self.assertIn("more", reasons[0])

    def test_an_empty_universe_is_reported_rather_than_passed(self):
        """'We could not check' must never render as 'it is fine'."""
        self.assertTrue(V.check_branch_codes({"exclude": {"branch_code": ["1"]}}, set()))

    def test_no_branch_filter_means_nothing_to_complain_about(self):
        self.assertEqual(V.check_branch_codes({}, {"107"}), [])


class RejectionTests(unittest.TestCase):
    def test_validate_raises_with_every_reason_not_just_the_first(self):
        """One round trip, one fix. Reporting reasons one at a time means the operator
        fixes, waits, and learns about the next one."""
        bad = request(input_mode="SYNTHETIC", client_run_token="x",
                      config_json=json.dumps({"nope": 1}))
        with self.assertRaises(V.Rejected) as caught:
            V.validate(bad)
        self.assertGreaterEqual(len(caught.exception.reasons), 3)

    def test_a_rejection_record_carries_the_reasons_the_dashboard_shows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "_inflight" / "tok.json"
            V.write_inflight(path, "tok", "rejected", ["because"])
            written = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(written["status"], "rejected")
            self.assertEqual(written["reasons"], ["because"])
            self.assertEqual(written["client_run_token"], "tok")

    def test_a_valid_request_returns_the_parsed_config(self):
        # The snapshot gate is stubbed because this test is about parsing the config, not
        # about the snapshot. It used to pass input_mode=SNOWFLAKE for the same reason --
        # SNOWFLAKE skipped the gate entirely. That skip was the bug, so the shortcut had
        # to go with it.
        with unittest.mock.patch.object(V, "check_snapshot", return_value=([], None)):
            config = V.validate(request(input_mode="SNOWFLAKE"), snapshot_dir=Path("."))
        self.assertEqual(config["category"], "JEANS")

    def test_a_live_run_is_gated_on_its_snapshot_too(self):
        """The regression guard for a real hole.

        `validate` used to run the snapshot gate only for input_mode SNAPSHOT. A SNOWFLAKE
        run extracts into the same directory, so by this point a snapshot exists either
        way -- and this gate is where the branch-code check (A7) gets its store universe.
        Gating only replays meant the LIVE path skipped the first real gate, which is
        exactly backwards: fresh data is where an unknown branch code is most likely,
        because nobody has looked at it yet.
        """
        with self.assertRaises(V.Rejected) as caught:
            V.validate(request(input_mode="SNOWFLAKE"), snapshot_dir=None)
        self.assertTrue(any("snapshot-dir" in r for r in caught.exception.reasons),
                        caught.exception.reasons)

    def test_a_live_run_is_not_asked_for_a_hash_it_could_not_know(self):
        """Nothing requested a snapshot: the run produced one. So there is no expected
        hash to compare against, and demanding one would reject every live run."""
        seen = {}

        def spy(snapshot_dir, expected_hash):
            seen["expected"] = expected_hash
            return [], None

        with unittest.mock.patch.object(V, "check_snapshot", side_effect=spy):
            V.validate(request(input_mode="SNOWFLAKE"), snapshot_dir=Path("."))
        self.assertFalse(seen["expected"], seen)


class UnattendedAuthTests(unittest.TestCase):
    """Hard rule 1, as amended 2026-12-07: a key pair for unattended CI runs only.

    These are the teeth. BOTTOMWEAR_UNATTENDED=true says there is no human here to
    approve anything, and the guard must REFUSE rather than let the connection find some
    other way in -- because the whole point of an unattended run is that nobody is
    watching it choose.
    """

    def setUp(self):
        import bottomwear_v2_io
        self.io = bottomwear_v2_io
        self.settings = {"user": "u", "account": "a", "warehouse": "w",
                         "database": "d", "schema": "s"}

    def _connect(self, env, settings=None):
        with unittest.mock.patch.dict(os.environ, env, clear=False),              unittest.mock.patch.object(self.io, "load_snowflake_settings",
                                        return_value=dict(settings or self.settings)):
            return self.io.create_snowflake_connection_from_env()

    def test_an_unattended_run_with_no_key_is_refused(self):
        os.environ.pop("SNOWFLAKE_PRIVATE_KEY", None)
        with self.assertRaises(RuntimeError) as caught:
            self._connect({"BOTTOMWEAR_UNATTENDED": "true"})
        self.assertIn("no key pair", str(caught.exception))

    def test_an_unattended_run_with_a_password_is_refused(self):
        """Even though the key would have won anyway. A stray SNOWFLAKE_PASSWORD means
        the credential set is not what whoever configured it believes, and an unattended
        run is precisely where nobody would notice."""
        with self.assertRaises(RuntimeError) as caught:
            self._connect({"BOTTOMWEAR_UNATTENDED": "true"},
                          settings={**self.settings, "password": "hunter2"})
        self.assertIn("password", str(caught.exception))

    def test_an_interactive_run_is_completely_unchanged(self):
        """No key, not unattended: the externalbrowser path must not even notice this
        feature exists. Every local extraction depends on it."""
        os.environ.pop("SNOWFLAKE_PRIVATE_KEY", None)
        os.environ.pop("BOTTOMWEAR_UNATTENDED", None)
        captured = {}

        def fake_connect(**kwargs):
            captured.update(kwargs)
            return "conn"

        with unittest.mock.patch("snowflake.connector.connect", side_effect=fake_connect),              unittest.mock.patch.object(self.io, "load_snowflake_settings",
                                        return_value=dict(self.settings)):
            self.assertEqual(self.io.create_snowflake_connection_from_env(), "conn")
        self.assertNotIn("private_key", captured)
        self.assertEqual(captured["session_parameters"]["TIMEZONE"], "Asia/Kolkata")


class ProgressTests(unittest.TestCase):
    def test_the_phase_ladder_is_the_engines_phases_not_the_runners(self):
        """'fetching_snapshot' and 'gates' are states an operator can act on;
        'in_progress' for fourteen minutes is a state they can only stare at."""
        self.assertEqual(P.PHASES,
                         ("validating", "fetching_snapshot", "engine", "gates", "publishing"))

    def test_a_running_phase_reports_status_running(self):
        payload = P.build_payload("tok", "engine")
        self.assertEqual(payload["status"], "running")
        self.assertEqual(payload["phase"], "engine")

    def test_a_terminal_phase_reports_itself_as_the_status(self):
        for phase in P.TERMINAL:
            self.assertEqual(P.build_payload("tok", phase)["status"], phase)

    def test_the_payload_carries_the_ladder_so_the_ui_can_show_where_it_stopped(self):
        self.assertEqual(P.build_payload("tok", "gates")["phase_order"], list(P.PHASES))

    def test_optional_fields_are_omitted_rather_than_published_as_null(self):
        payload = P.build_payload("tok", "engine")
        for absent in ("detail", "run_id", "run_status", "log_url"):
            self.assertNotIn(absent, payload)

    def test_the_inflight_key_is_where_the_dashboard_polls(self):
        self.assertEqual(P.inflight_key("jeans", "tok"), "runs/jeans/_inflight/tok.json")

    def test_a_missing_credential_is_reported_not_raised(self):
        """A progress PUT that fails must never fail the RUN: losing a status line costs
        a spinner, losing the run costs seventeen minutes."""
        import os
        saved = {k: os.environ.pop(k, None)
                 for k in ("CLOUDFLARE_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")}
        try:
            message = P.put_to_r2("k", b"{}")
            self.assertIn("not uploaded", message)
        finally:
            for key, value in saved.items():
                if value is not None:
                    os.environ[key] = value

    def test_report_writes_the_file_locally_when_asked(self):
        with tempfile.TemporaryDirectory() as tmp:
            P.report("tok", "jeans", "engine", local_dir=Path(tmp))
            written = Path(tmp) / "runs/jeans/_inflight/tok.json"
            self.assertTrue(written.exists())
            self.assertEqual(json.loads(written.read_text(encoding="utf-8"))["phase"], "engine")


class WorkerContractTests(unittest.TestCase):
    """The Worker validates in JavaScript and cannot reflect off a Python dataclass, so
    its allowlist is hand-maintained. That is exactly how `exclude_sale_stock` -- added to
    RunConfig on 2026-10-08 -- ended up being refused by the Worker while the Run
    Configuration tab offered a toggle for it.

    This is the drift guard. It reads the constant out of `worker.js` and compares it to
    the engine's own fields, so the next field to be added fails here instead of failing
    a planner at 9am.
    """

    WORKER = Path(__file__).resolve().parent / "Bottomwear dashboard" / "src" / "worker.js"

    #: RunConfig fields the Worker deliberately does NOT take from the caller. `category`,
    #: `run_day` and `legacy_label` are top-level dispatch inputs, not config; the other
    #: two are set by the runner and must never be caller-controlled -- `output_directory`
    #: especially, since it is a path.
    NOT_CALLER_SUPPLIED = {"category", "run_day", "output_directory", "rule_version"}

    @staticmethod
    def dispatch_target_fields() -> tuple[set[str], str]:
        """RunConfig's fields in the engine this Worker actually dispatches TO.

        That engine is `Kanishk-snitch/bottomwear-engine`, whose working tree is
        `BOTTOMWEAR/Code files/`. This rehaul copy is a working copy and is deliberately
        behind it -- `exclude_sale_stock` landed in the original on 2026-10-08 and has
        never been merged here. Checking the contract against the stale copy would report
        a correct Worker as broken, which is how a useful test gets deleted.

        The fields are PARSED from the source rather than imported: importing the sibling
        engine pulls its whole dependency graph into this process for four strings, and
        when that import fails the honest answer is "I could not read it", not a quiet
        fallback to the wrong tree. Inside the engine repo there is no sibling and the
        local dataclass is the dispatch target, so this is right in both places.
        """
        import dataclasses
        sibling = Path(__file__).resolve().parent.parent / "Code files" / "bottomwear_v2_engine.py"
        if sibling.exists():
            source = sibling.read_text(encoding="utf-8", errors="replace")
            match = re.search(r"^class RunConfig:\n(.*?)^    def ", source, re.S | re.M)
            if match:
                fields = set(re.findall(r"^    ([a-z_][a-z0-9_]*)\s*:", match.group(1), re.M))
                if fields:
                    return fields, str(sibling)
        return ({f.name for f in dataclasses.fields(RunConfig)}, "this tree (no sibling engine found)")

    def worker_source(self) -> str:
        """The Worker this tree dispatches through, or a skip saying why there is none.

        This guard reads a file belonging to a DIFFERENT repository that merely happens to
        sit beside this one. Two situations are not drift and must not be reported as it:

        * **No dashboard checkout at all** -- the engine repo's CI clones only itself.
        * **A checkout predating the dispatch layer.** `Code files/Bottomwear dashboard`
          is on `main`, and `RUN_CONFIG_KEYS` has only ever existed on `rehaul-part2`. A
          file with no such constant is not a Worker that lost its allowlist; it is a
          Worker from before there was one, and nothing in THIS repo can fix it.

        Skipping is right in both: a red test in a repo that cannot act on it gets
        disabled, and then the guard protects nobody. Where the Worker IS current -- the
        rehaul tree -- the comparison runs and fails loudly, which is what caught the five
        missing `prepack_*` keys.
        """
        if not self.WORKER.exists():
            self.skipTest(f"no dashboard checkout beside this tree ({self.WORKER})")
        source = self.WORKER.read_text(encoding="utf-8")
        if "RUN_CONFIG_KEYS" not in source:
            self.skipTest(f"{self.WORKER} predates the dispatch layer (no RUN_CONFIG_KEYS); "
                          f"it is on main, and that constant only exists on rehaul-part2")
        return source

    def _worker_keys(self) -> set[str]:
        source = self.worker_source()
        match = re.search(r"const RUN_CONFIG_KEYS = new Set\(\[(.*?)\]\)", source, re.S)
        self.assertIsNotNone(match, "RUN_CONFIG_KEYS not found in worker.js")
        return set(re.findall(r"'([a-z0-9_]+)'", match.group(1)))

    def test_the_worker_accepts_every_caller_supplied_RunConfig_field(self):
        engine, where = self.dispatch_target_fields()
        missing = sorted((engine - self.NOT_CALLER_SUPPLIED) - self._worker_keys())
        self.assertEqual(missing, [],
                         f"worker.js RUN_CONFIG_KEYS is missing {missing} (checked against "
                         f"{where}); a run setting the engine supports would come back to "
                         f"the operator as 'unknown config key'")

    def test_the_worker_accepts_nothing_the_engine_does_not_define(self):
        engine, where = self.dispatch_target_fields()
        extra = sorted(self._worker_keys() - engine)
        self.assertEqual(extra, [],
                         f"worker.js accepts {extra}, which RunConfig does not define "
                         f"(checked against {where}); the workflow would pass it through "
                         f"and the engine would reject it with a TypeError")

    def test_the_worker_and_the_validator_agree_on_the_filter_dimensions(self):
        source = self.worker_source()
        match = re.search(r"const SELECTOR_DIMS = new Set\(\[(.*?)\]\)", source, re.S)
        self.assertIsNotNone(match)
        worker_dims = set(re.findall(r"'([a-z0-9_]+)'", match.group(1)))
        self.assertEqual(worker_dims, set(V.SCOPE_DIMENSIONS))


if __name__ == "__main__":
    unittest.main()
