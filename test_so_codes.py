import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import pandas as pd

import so_codes
from promote_run import LocalSink

UC = pd.DataFrame([
    {"STORE CODE": 3, "Short Name": "JAYANAGAR", "Store Name": "SNITCH - COCO - JAYANAGAR", "CHANNEL": "OWN_STORE",
     "Shipping Address State": "Karnataka", "EMAIL ID": "j@x", "DISCOUNTCODE": "D", "ACC CODE": "A"},
    {"STORE CODE": 4, "Short Name": "MBHSURAT", "Store Name": "SNITCH - FOCO - MBH", "CHANNEL": "FRANCHISE_STORE",
     "Shipping Address State": "Gujarat"},
    {"STORE CODE": 67, "Short Name": "ELANMIRACLE", "Store Name": "SNITCH - COCO - ELAN", "CHANNEL": "OWN_STORE",
     "Shipping Address State": "Haryana"},
])
COST = {"A-32": 100.0, "B-34": 200.0}


def lines(rows):
    return pd.DataFrame(rows, columns=["BRANCH_CODE", "SKU", "FACILITY", "QTY", "SP"])


class FakeConn:
    """b2b max + a set of order names that already exist in B2B_JOURNEY."""
    def __init__(self, b2b_max, existing=()):
        self.b2b_max, self.existing = b2b_max, {e.upper() for e in existing}

    def cursor(self):
        conn = self

        class C:
            description = None
            def execute(self, sql, params=None):
                self.sql, self.params = sql, params
                if "UC_IMPORT" in sql:
                    self.rows, self.description = UC.values.tolist(), [(c,) for c in UC.columns]
                elif "UC_FINAL_ITEM_MASTER" in sql:
                    self.rows, self.description = [[k, v] for k, v in COST.items()], [("SKU",), ("COST_PRICE",)]
                elif "MAX(" in sql:
                    self.rows = [[str(conn.b2b_max)]]
                else:
                    self.rows = [[p] for p in params if p in conn.existing]
            def fetchone(self): return self.rows[0] if self.rows else None
            def fetchall(self): return self.rows
            def close(self): pass
        return C()


class SoTests(unittest.TestCase):
    NOW = datetime(2026, 12, 14, 18, 0)

    def test_codes_offsets_channel_prefix_price_and_item_codes(self):
        ln = lines([["3", "A-32", "SAPL-WH2", 10, 0], ["3", "B-34", "SAPL-WH2", 6, 0], ["67", "A-32", "SAPL-NORTH-TAURU", 15, 0],
                    ["4", "A-32", "SAPL-WH1", 16, 0]])
        so, dropped, top = so_codes.build_so(ln, UC, COST, 74645, "RPL", self.NOW)
        by = so.groupby("Sales Order Code*").first()
        self.assertEqual(set(by.index), {"JAYANA74655", "ELANMI74657", "MBHSUR74656"})
        self.assertEqual(top, 74657)
        self.assertEqual(by.loc["ELANMI74657", "Channel"], "OWN_STORE_B2B")
        self.assertEqual(by.loc["ELANMI74657", "SaleInvoicePrefix"], "ST")           # TAURU -> Haryana
        self.assertEqual(by.loc["JAYANA74655", "SaleInvoicePrefix"], "ST")           # WH2 -> Karnataka
        self.assertEqual(by.loc["MBHSUR74656", "SaleInvoicePrefix"], "WS")
        self.assertEqual(by.loc["MBHSUR74656", "Selling Price"], 125.0)              # FOCO x1.25
        self.assertEqual(sorted(so.loc[so["Sales Order Code*"].eq("JAYANA74655"), "Sale Order Item Code*"]),
                         ["JAYANA746551", "JAYANA746552"])
        self.assertTrue(so["Order_Type"].eq("RPL").all())
        self.assertEqual(so["Fulfillment Tat"].iloc[0], "16-12-2026 04:00 PM")
        self.assertEqual(list(so.columns[:len(so_codes.COLUMNS)]), so_codes.COLUMNS)
        self.assertEqual(len(dropped), 0)

    def test_orders_under_15_units_are_left_out_and_reported(self):
        ln = lines([["3", "A-32", "SAPL-WH2", 5, 0], ["67", "A-32", "SAPL-WH2", 20, 0]])
        so, dropped, _ = so_codes.build_so(ln, UC, COST, 100, "FRESH", self.NOW)
        self.assertEqual(set(so["STORE-CODE*"]), {"67"})
        self.assertEqual(dropped.iloc[0]["QTY"], 5)

    def test_register_moves_forward_so_two_runs_same_day_never_share_codes(self):
        ln = lines([["3", "A-32", "SAPL-WH2", 20, 0]])
        with tempfile.TemporaryDirectory() as tmp:
            sink = LocalSink(Path(tmp))
            so1, _, i1 = so_codes.generate(FakeConn(74645), sink, ln, "FRESH", self.NOW)
            so2, _, i2 = so_codes.generate(FakeConn(74645), sink, ln, "RPL", self.NOW)   # B2B not updated yet
            self.assertNotEqual(set(so1["Sales Order Code*"]), set(so2["Sales Order Code*"]))
            self.assertEqual(i2["base"], i1["top"])
            self.assertEqual(json.loads((Path(tmp) / "so_register.json").read_text())["max"], i2["top"])

    def test_a_code_already_in_b2b_is_skipped(self):
        ln = lines([["3", "A-32", "SAPL-WH2", 20, 0]])
        with tempfile.TemporaryDirectory() as tmp:
            so, _, info = so_codes.generate(FakeConn(74645, existing={"JAYANA74655"}), LocalSink(Path(tmp)), ln, "RPL", self.NOW)
            self.assertNotIn("JAYANA74655", set(so["Sales Order Code*"]))
            self.assertGreater(info["base"], 74645)

    def test_order_lines_merge_wms_and_prepacks(self):
        wms = pd.DataFrame([{"BRANCH_CODE": 3.0, "ITEM_SKUCODE": "A-32", "FACILITY": "sapl-wh2", "WMS_FEASIBLE_QTY": 2, "SP": 9},
                            {"BRANCH_CODE": 3, "ITEM_SKUCODE": "A-32", "FACILITY": "SAPL-WH2", "WMS_FEASIBLE_QTY": 3, "SP": 9}])
        packs = pd.DataFrame([{"BRANCH_CODE": 3, "ITEM_SKUCODE": "PP1-A", "FACILITY": "SAPL-WH2", "QTY": 1, "CP": 60}])
        out = so_codes.order_lines(wms, packs).set_index("SKU")
        self.assertEqual(out.loc["A-32", "QTY"], 5)
        self.assertEqual(out.loc["PP1-A", "QTY"], 1)
        self.assertEqual(out.loc["A-32", "BRANCH_CODE"], "3")

    def test_lines_carry_pass_and_candidate_class_onto_the_so(self):
        wms = pd.DataFrame([{"BRANCH_CODE": 3, "SKU_GROUP": "A", "ITEM_SKUCODE": "A-32", "FACILITY": "SAPL-WH2",
                             "WMS_FEASIBLE_QTY": 20, "SP": 9, "PASS": "LOOP1_SAME"}])
        packs = pd.DataFrame([{"BRANCH_CODE": 3, "ITEM_SKUCODE": "PP1-A", "FACILITY": "SAPL-WH2", "QTY": 1, "CP": 60}])
        opts = pd.DataFrame([{"BRANCH_CODE": "3", "SKU_GROUP": "A", "ALLOCATION_STATUS": "fresh"}])
        ln = so_codes.order_lines(wms, packs, opts).set_index("SKU")
        self.assertEqual((ln.loc["A-32", "PASS"], ln.loc["A-32", "CANDIDATE_CLASS"]), ("LOOP1_SAME", "FRESH"))
        self.assertEqual((ln.loc["PP1-A", "PASS"], ln.loc["PP1-A", "CANDIDATE_CLASS"]), ("PREPACK", "PREPACK"))
        with tempfile.TemporaryDirectory() as tmp:
            so, _, _ = so_codes.generate(FakeConn(74645), LocalSink(Path(tmp)), ln.reset_index(), "FRESH", self.NOW)
        self.assertEqual(list(so.columns), so_codes.COLUMNS + so_codes.TAGS)
        self.assertEqual(sorted(so["PASS"]), ["LOOP1_SAME", "PREPACK"])


if __name__ == "__main__":
    unittest.main()
