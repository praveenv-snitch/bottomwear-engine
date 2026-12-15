#!/usr/bin/env python
"""Unicommerce sale-order (SO) file for a run, FRESH or RPL (2026-12-14).

Built at the end of every dispatched run by export_run_files.py, because only the run can
reach Snowflake. The rows are the run's own WMS lines (store x SKU code x facility x qty,
plus prepack codes as qty-1 lines), so the SO always agrees with the WMS file and with the
stock a save holds back. Quantities are NOT re-capped: the engine already decided them.

SO NUMBERING follows the merchandising SQL (SRU_RPL_6):
    base   = MAX(RIGHT(order_name, 5)) over B2B_JOURNEY (same filters as the SQL)
    number = base + 10 (SAPL-WH2) / + 11 (SAPL-WH1) / + 12 (SAPL-NORTH-TAURU), 5 digits
    code   = LEFT(UC "Short Name", 6) + number

and adds two guards the SQL did not have, so a code is never one B2B already holds:
  * an R2 register (so_register.json, the highest number ever issued). Two runs on the same
    day used to read the same B2B max and hand out identical codes; base is now
    max(B2B max, register max), and every run moves the register forward.
  * a collision check: every generated code is looked up in B2B_JOURNEY.ORDER_NAME, and on
    any hit the whole block moves up until none exist.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))
FACILITY_OFFSET = {"SAPL-WH2": 10, "SAPL-WH1": 11, "SAPL-NORTH-TAURU": 12}
BLOCK = 13                    # numbers one run may use: base+10..base+12, plus room for an unknown facility
MIN_SO_QTY = 15               # the SQL's SO_FILTER: HAVING SUM(Quantity) >= 15
REGISTER_KEY = "so_register.json"

B2B_MAX_SQL = """
SELECT MAX(UPPER(TRIM(RIGHT(ORDER_NAME, 5)))) AS ORDER_NAME_MAX
FROM SNITCH_DB.MAPLEMONK.B2B_JOURNEY
WHERE ORDER_DATE IS NOT NULL AND ORDER_DATE >= '2026-07-25'
  AND RIGHT(ORDER_NAME, 5) NOT IN ('D1115','A1115','R1115','I1115','M1264','A1264','R1264','N1264',
                                   'I1265','A1265','R1265','M1265','N1265','N1260','B1260')
  AND ORDER_NAME NOT LIKE '%QC-%' AND UPPER(ORDER_NAME) NOT LIKE '%TEST%'
  AND WAREHOUSE_NAME != 'Surat-VRMall'
"""
UC_SQL = "SELECT * FROM SNITCH_DB.MAPLEMONK.UC_IMPORT"
COST_SQL = ("SELECT UPPER(TRIM(SKU)) AS SKU, MAX(COST_PRICE) AS COST_PRICE "
            "FROM SNITCH_DB.MAPLEMONK.UC_FINAL_ITEM_MASTER GROUP BY 1")

COLUMNS = [
    "Sales Order Code*", "Display Sales Order Code", "Notification Email", "Notification Mobile", "COD*", "Channel",
    "Priority", "Shipping Address Id", "Shipping Address Name", "Shipping Address Line 1", "Shipping Address Line 2",
    "Shipping Address City", "Shipping Address State", "Shipping Address Country", "Shipping Address Pincode",
    "Shipping Address Latitude", "Shipping Address Longitude", "Shipping Address Phone", "Billing Address Id",
    "Billing Address Name", "Billing Address Line 1", "Billing Address Line 2", "Billing Address City",
    "Billing Address State", "Billing Address Country", "Billing Address Pincode", "Billing Address Latitude",
    "Billing Address Longitude", "Billing Address Phone", "Combination Identifier", "Combination Description",
    "Sale Order Item Code*", "Shipping Method*", "Item SKU Code*", "Channel Product Id", "Item Name",
    "Requires Customization", "Gift Wrap", "Gift Message*", "Selling Price", "Discount", "Shipping Charges",
    "Shipping Method Charges", "COD Service Charges", "Gift Wrap Charges", "Voucher Code", "Voucher Value",
    "Store Credit", "Packet Number", "On Hold", "Order Date as dd/mm/yyyy hh:MM:ss",
    "Channel Order Processing Date as dd/MM/yyyy hh:mm:ss", "Shipping Provider", "Tracking Number", "Quantity",
    "Quantity In Combo", "Prepaid Amount", "Customer Code", "Currency Code", "Customer GSTIN",
    "Order Total Shipping Charges", "Fulfillment Tat", "Shipping Package Type Code", "Transaction Id",
    "Transaction Date as dd/MM/yyyy hh:mm:ss", "Amount Paid", "Payment Mode", "Transaction Note", "Facility Code",
    "Parent Sale Order Code", "Item Tag", "CHANNEL_ORDER_NUMBER", "DiscountCode", "GiftMessage", "Order_Type",
    "SaleInvoicePrefix", "ShopifyTags", "SnitchOnline", "STORE-CODE*",
]


def _t(v) -> str:
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()


def _branch(v) -> str:
    s = _t(v)
    try:
        return str(int(float(s)))
    except ValueError:
        return s


TAGS = ["PASS", "CANDIDATE_CLASS"]   # carried on so_tagged.csv only; the UC upload stays COLUMNS


def order_lines(wms: pd.DataFrame, packs: pd.DataFrame, options: pd.DataFrame | None = None) -> pd.DataFrame:
    """BRANCH_CODE, SKU, FACILITY, QTY, SP, PASS, CANDIDATE_CLASS from the WMS mapping + prepack codes.

    PASS is the allocation pass that placed the line (LOOP1_SAME, RPL_POOLED, ...); CANDIDATE_CLASS
    is the warehouse ALLOCATION_STATUS of the option (from allocation_options), "RPL" when a run
    carries none. Prepack codes get PASS=PREPACK, CANDIDATE_CLASS=PREPACK.
    """
    cls = {}
    if options is not None and len(options) and "ALLOCATION_STATUS" in options.columns:
        for r in options.to_dict("records"):
            cls.setdefault((_branch(r.get("BRANCH_CODE")), _t(r.get("SKU_GROUP")).upper()), _t(r.get("ALLOCATION_STATUS")).upper())
    rows = []
    for r in (wms.to_dict("records") if len(wms) else []):
        q = int(float(r.get("WMS_FEASIBLE_QTY") or 0))
        if q > 0:
            b = _branch(r.get("BRANCH_CODE"))
            rows.append({"BRANCH_CODE": b, "SKU": _t(r.get("ITEM_SKUCODE")),
                         "FACILITY": _t(r.get("FACILITY")).upper(), "QTY": q, "SP": r.get("SP"),
                         "PASS": _t(r.get("PASS")).upper() or "UNKNOWN",
                         "CANDIDATE_CLASS": cls.get((b, _t(r.get("SKU_GROUP")).upper())) or "RPL"})
    for r in (packs.to_dict("records") if len(packs) else []):
        q = int(float(r.get("QTY") or 0))
        if q > 0:
            rows.append({"BRANCH_CODE": _branch(r.get("BRANCH_CODE")), "SKU": _t(r.get("ITEM_SKUCODE")),
                         "FACILITY": _t(r.get("FACILITY")).upper(), "QTY": q, "SP": r.get("CP"),
                         "PASS": "PREPACK", "CANDIDATE_CLASS": "PREPACK"})
    out = pd.DataFrame(rows, columns=["BRANCH_CODE", "SKU", "FACILITY", "QTY", "SP"] + TAGS)
    # One line per store x SKU x facility, like the SQL's QUALIFY ... = 1 (here summed, never dropped).
    if len(out):
        out = out.groupby(["BRANCH_CODE", "SKU", "FACILITY"], as_index=False).agg(
            QTY=("QTY", "sum"), SP=("SP", "first"), PASS=("PASS", "first"), CANDIDATE_CLASS=("CANDIDATE_CLASS", "first"))
    return out


def facility_numbers(base: int, facilities) -> dict[str, int]:
    """base+10/11/12 for the three known facilities; any other facility gets base+13, +14..."""
    out, extra = {}, BLOCK
    for f in sorted(set(facilities)):
        if f in FACILITY_OFFSET:
            out[f] = base + FACILITY_OFFSET[f]
        else:
            out[f] = base + extra
            extra += 1
    return out


def build_so(lines: pd.DataFrame, uc: pd.DataFrame, cost: dict, base: int, order_type: str,
             now: datetime | None = None) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """-> (so frame in COLUMNS order, dropped SOs under MIN_SO_QTY, highest number used)."""
    now = now or datetime.now(IST)
    if not len(lines):
        return pd.DataFrame(columns=COLUMNS), pd.DataFrame(columns=["SO", "BRANCH_CODE", "FACILITY", "QTY"]), base
    ucm = {}
    for r in uc.to_dict("records"):
        ucm.setdefault(_branch(r.get("STORE CODE")), r)
    nums = facility_numbers(base, lines["FACILITY"])
    tat = (datetime(now.year, now.month, now.day) + timedelta(days=2, hours=16)).strftime("%d-%m-%Y %I:%M %p")
    rows = []
    for ln in lines.sort_values(["BRANCH_CODE", "FACILITY", "SKU"], kind="mergesort").to_dict("records"):
        u = ucm.get(ln["BRANCH_CODE"], {})
        so = _t(u.get("Short Name"))[:6] + str(nums[ln["FACILITY"]]).zfill(5)
        store_name = _t(u.get("Store Name")) or _t(u.get("STORE NAME"))
        cp = cost.get(ln["SKU"].upper())
        if cp is None or pd.isna(cp):
            price = pd.to_numeric(ln.get("SP"), errors="coerce")           # WMS SP already carries FOCO x1.25
        else:
            price = round(float(cp) * (1.25 if "FOCO" in store_name.upper() else 1.0), 2)
        fac, state = ln["FACILITY"], _t(u.get("Shipping Address State")).upper()
        prefix = ("ST" if (fac == "SAPL-NORTH-TAURU" and state == "HARYANA")
                  or (fac in ("SAPL-WH1", "SAPL-WH2") and state == "KARNATAKA") else "WS")
        channel = _t(u.get("CHANNEL"))
        rows.append({
            "Sales Order Code*": so, "Display Sales Order Code": so, "Notification Email": _t(u.get("EMAIL ID")),
            "COD*": 1, "Channel": channel + "_B2B" if fac == "SAPL-NORTH-TAURU" else channel,
            "Shipping Address Id": _t(u.get("STORE CODE")), "Shipping Address Name": _t(u.get("Shipping Address Name")),
            "Shipping Address Line 1": _t(u.get("Shipping Address Line 2")), "Shipping Address Line 2": _t(u.get("COMPANY NAME")),
            "Shipping Address City": _t(u.get("Shipping Address City")), "Shipping Address State": _t(u.get("Shipping Address State")),
            "Shipping Address Country": _t(u.get("Shipping Address Country")), "Shipping Address Pincode": _t(u.get("Shipping Address Pincode")),
            "Shipping Address Phone": _t(u.get("Shipping Address Phone")), "Billing Address Id": _t(u.get("Billing Address Id")),
            "Billing Address Name": _t(u.get("Billing Address Name")), "Billing Address Line 1": _t(u.get("Billing Address Line 1")),
            "Billing Address Line 2": _t(u.get("Billing Address Line 2")), "Billing Address City": _t(u.get("Billing Address City")),
            "Billing Address State": _t(u.get("Billing Address State")), "Billing Address Country": "IN",
            "Billing Address Pincode": _t(u.get("Billing Address Pincode")), "Billing Address Phone": _t(u.get("Billing Address Phone")),
            "Shipping Method*": "STD", "Item SKU Code*": ln["SKU"], "Selling Price": price, "Discount": 0, "Shipping Charges": 0,
            "Quantity": int(ln["QTY"]), "Fulfillment Tat": tat, "Facility Code": fac, "Parent Sale Order Code": so,
            "DiscountCode": _t(u.get("DISCOUNTCODE")), "GiftMessage": _t(u.get("ACC CODE")), "Order_Type": order_type,
            "SaleInvoicePrefix": prefix, "STORE-CODE*": ln["BRANCH_CODE"],
            "_missing_store": not u,
            "PASS": _t(ln.get("PASS")) or "UNKNOWN", "CANDIDATE_CLASS": _t(ln.get("CANDIDATE_CLASS")) or "UNKNOWN",
        })
    so = pd.DataFrame(rows)
    # Item sequence within each SO, ordered by SKU (the SQL's ROW_NUMBER ... ORDER BY sku).
    so = so.sort_values(["Sales Order Code*", "Item SKU Code*"], kind="mergesort").reset_index(drop=True)
    so["_seq"] = so.groupby("Sales Order Code*").cumcount() + 1
    so["Sale Order Item Code*"] = so["Sales Order Code*"] + so["_seq"].astype(str)
    totals = so.groupby("Sales Order Code*")["Quantity"].sum()
    small = set(totals[totals < MIN_SO_QTY].index)
    dropped = (so[so["Sales Order Code*"].isin(small)].groupby(["Sales Order Code*", "STORE-CODE*", "Facility Code"], as_index=False)["Quantity"].sum()
               .rename(columns={"Sales Order Code*": "SO", "STORE-CODE*": "BRANCH_CODE", "Facility Code": "FACILITY", "Quantity": "QTY"}))
    keep = so[~so["Sales Order Code*"].isin(small)].sort_values(["STORE-CODE*", "Facility Code", "_seq"], kind="mergesort")
    return keep.reindex(columns=COLUMNS + ["_missing_store"] + TAGS), dropped, max(nums.values())


def _num(v) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


def b2b_max(conn) -> int:
    cur = conn.cursor()
    try:
        cur.execute(B2B_MAX_SQL)
        row = cur.fetchone()
        return _num(row[0] if row else 0)
    finally:
        cur.close()


def existing_codes(conn, codes) -> set[str]:
    codes = sorted({c for c in codes if c})
    if not codes:
        return set()
    cur = conn.cursor()
    try:
        found = set()
        for i in range(0, len(codes), 500):
            chunk = codes[i:i + 500]
            cur.execute("SELECT DISTINCT UPPER(TRIM(ORDER_NAME)) FROM SNITCH_DB.MAPLEMONK.B2B_JOURNEY "
                        "WHERE UPPER(TRIM(ORDER_NAME)) IN (%s)" % ",".join(["%s"] * len(chunk)), [c.upper() for c in chunk])
            found |= {r[0] for r in cur.fetchall()}
        return found
    finally:
        cur.close()


def read_frame(conn, sql) -> pd.DataFrame:
    cur = conn.cursor()
    try:
        cur.execute(sql)
        return pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
    finally:
        cur.close()


def generate(conn, sink, lines: pd.DataFrame, order_type: str, now: datetime | None = None):
    """Full path: B2B max + register -> numbers -> collision check -> register update.
    -> (so frame, dropped frame, info dict)."""
    uc = read_frame(conn, UC_SQL)
    cost = {str(r.SKU): r.COST_PRICE for r in read_frame(conn, COST_SQL).itertuples()}
    reg = sink.get_json(REGISTER_KEY) or {}
    from_b2b, from_reg = b2b_max(conn), _num(reg.get("max"))
    base = max(from_b2b, from_reg)
    for _ in range(50):
        so, dropped, top = build_so(lines, uc, cost, base, order_type, now)
        clash = existing_codes(conn, so["Sales Order Code*"].unique()) if len(so) else set()
        if not clash:
            break
        base = top                      # move the whole block past the clash
    else:
        raise SystemExit("SO numbering: could not find a free block of codes after 50 tries")
    if top > 99999:
        raise SystemExit("SO numbering passed 99999 - the 5-digit scheme is exhausted")
    from promote_run import put_json   # noqa: PLC0415
    put_json(sink, REGISTER_KEY, {"max": top, "updated_at": datetime.now(IST).isoformat(), "b2b_max_seen": from_b2b})
    info = {"b2b_max": from_b2b, "register_max": from_reg, "base": base, "top": top,
            "orders": int(so["Sales Order Code*"].nunique()) if len(so) else 0,
            "missing_store_rows": int(so["_missing_store"].sum()) if len(so) else 0,
            "dropped_orders": int(len(dropped))}
    # Callers write so[COLUMNS] as the upload and the full frame (COLUMNS + TAGS) as so_tagged.csv.
    return so.drop(columns=["_missing_store"]), dropped, info
