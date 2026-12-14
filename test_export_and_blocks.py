import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from bottomwear_v2_engine import RunConfig, enrich_result, freeze_sources, run_v2_heuristic
from export_run_files import export
from promote_run import LocalSink
from stock_blocks import active_blocks, apply_blocks
from test_bottomwear_v2 import synthetic_sources


def _run(frozen, run_id="EXP"):
    cfg = RunConfig(allow_cross_zone=True)
    return enrich_result(run_v2_heuristic(frozen, cfg, run_id), frozen, cfg, run_id, "2026-12-14T12:00:00+05:30")


class ExportTests(unittest.TestCase):
    def test_export_writes_detailed_csv_manifest_block_and_latest_any(self):
        frozen, _ = freeze_sources(synthetic_sources())
        result = _run(frozen)
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"; run_dir.mkdir()
            for name, frame in result.datasets.items():
                if isinstance(frame, pd.DataFrame):
                    frame.to_csv(run_dir / f"{name}.csv", index=False)
            pd.DataFrame([{"RUN_AS_OF_TS": "2026-12-14T12:00:00+05:30", "RUN_STATUS": "PASS",
                           "SNAPSHOT_HASH": "abc"}]).to_csv(run_dir / "run_metadata.csv", index=False)
            (run_dir / ".run_id").write_text("EXP")
            sink = LocalSink(Path(tmp) / "r2")
            manifest = export(run_dir, "jeans", "FRESH", "PASS", sink)
            root = Path(tmp) / "r2" / "runs" / "jeans"
            detailed = pd.read_csv(root / "EXP" / "exports" / "allocation_detailed.csv", encoding="utf-8-sig")
            self.assertEqual(len(detailed), len(result.datasets["allocation_options"]))
            for col in ("STORE_NAME", "SKU_GROUP", "FACILITIES", "UNITS_M"):
                self.assertIn(col, detailed.columns)
            block = json.loads((root / "EXP" / "block.json").read_text())
            self.assertEqual(block["units"], int(result.datasets["wms_mapping"]["WMS_FEASIBLE_QTY"].sum()))
            self.assertEqual(json.loads((root / "latest_any.json").read_text())["run_id"], "EXP")
            self.assertEqual(manifest["run_status"], "PASS")

    def test_blocks_subtract_live_and_catalogue_stock_and_expire(self):
        frozen, _ = freeze_sources(synthetic_sources())
        first = _run(frozen, "A")
        lines = [{"ITEM_SKUCODE": r["ITEM_SKUCODE"], "FACILITY": r["FACILITY"], "QTY": int(r["WMS_FEASIBLE_QTY"]),
                  "SKU_GROUP": r["SKU_GROUP"], "WAREHOUSE_LOCATION": r["WAREHOUSE_LOCATION"], "SIZE": r["SIZE"]}
                 for r in first.datasets["wms_mapping"].to_dict("records")]
        now = datetime.now(timezone.utc)
        blocks = [{"run_id": "A", "expires_at": (now + timedelta(hours=5)).isoformat(), "lines": lines},
                  {"run_id": "OLD", "expires_at": (now - timedelta(hours=1)).isoformat(), "lines": lines}]
        live = active_blocks(blocks, now)
        self.assertEqual([b["run_id"] for b in live], ["A"])
        frozen2, _ = freeze_sources(synthetic_sources())
        before = int(pd.to_numeric(frozen2["unicommerce"]["INVENTORY"]).sum())
        summary = apply_blocks(frozen2, live)
        self.assertEqual(summary["live_units_blocked"], sum(l["QTY"] for l in lines))
        self.assertEqual(int(pd.to_numeric(frozen2["unicommerce"]["INVENTORY"]).sum()),
                         before - summary["live_units_blocked"])
        self.assertGreater(summary["catalogue_units_blocked"], 0)
        second = _run(frozen2, "B")
        self.assertLessEqual(int(second.datasets["wms_mapping"]["WMS_FEASIBLE_QTY"].sum()) if len(second.datasets["wms_mapping"]) else 0,
                             before - summary["live_units_blocked"])


if __name__ == "__main__":
    unittest.main()
