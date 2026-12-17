#!/usr/bin/env python
"""Unicommerce sale-order (SO) file for a run, FRESH or RPL (2026-12-14).

Built at the end of every dispatched run by export_run_files.py, because only the run can
reach Snowflake. The rows are the run's own WMS lines (store x SKU code x facility x qty,
plus prepack codes as qty-1 lines), so the SO always agrees with the WMS file and with the
stock a save holds back. Quantities are NOT re-capped: the engine already decided them.

SO RULES since 2026-12-17 = the merchandising SQL SRU_RPL_6_AUG_26 (same in TopWearAllocEngine):
    one SO per store x facility x loose/prepack (x order type);
    number: per store, base+1, +2, ... over its SOs ordered WH2, WH1, NORTH, other facility,
            loose before prepack (the SQL's DENSE_RANK per branch); code = LEFT(UC "Short Name", 6)
            + 5-digit number, so different stores share numbers under their own prefix;
    channel: prepack -> CHANNEL_B2B; SAPL-NORTH-TAURU -> CHANNEL_B2B; SAPL-WH2 FRESH -> CHANNEL_B2B;
            WH1 / WH2 RPL and WH1 FRESH -> the plain CHANNEL (B2C = no suffix, never "_B2C");
    price per unit: cost price, x 1.25 when the UC Store Name contains FOCO; a prepack = the
            highest cost among its sizes x depth (the SQL: component cost x PP<n>);
    SOs under 15 UNITS are dropped, a pack counting at its depth (PP6 = 6), not as qty 1;
    stores on the temporary replen hold (SO_HOLD_STORES) are left out.
    base = MAX(RIGHT(order_name, 5)) over B2B_JOURNEY (same filters as the merchandising SQL).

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
FAC_NORTH = "SAPL-NORTH-TAURU"
# TEMP HOLD in the SQL: stores paused from replen. Remove a code here when its hold is lifted.
SO_HOLD_STORES = {"135", "39", "149", "91", "40", "64", "162", "144", "86", "159", "188", "166"}
FACILITY_ORDER = {"SAPL-WH2": 1, "SAPL-WH1": 2, FAC_NORTH: 3}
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
# Loose SKUs: own cost. Prepack codes: component SKU cost x pack depth (PP6-... = 6), as the SQL's COST_PRICE_MAPPING.
COST_SQL = r"""
SELECT UPPER(TRIM(SKU)) AS SKU, MAX(TRY_TO_DOUBLE(TO_VARCHAR(COST_PRICE))) AS COST_PRICE,
       MAX(TRY_TO_DOUBLE(TO_VARCHAR(MRP))) AS MRP
FROM SNITCH_DB.MAPLEMONK.UC_FINAL_ITEM_MASTER WHERE UPPER(SKU) NOT LIKE 'PP%' GROUP BY 1
UNION ALL
SELECT UPPER(TRIM(p.SKU)),
       MAX(TRY_TO_DOUBLE(TO_VARCHAR(c.COST_PRICE)))
         * COALESCE(TRY_TO_NUMBER(REGEXP_SUBSTR(p.SKU, '^PP(\\d+)', 1, 1, 'i', 1)), 1),
       NULL
FROM SNITCH_DB.MAPLEMONK.UC_FINAL_ITEM_MASTER p
LEFT JOIN SNITCH_DB.MAPLEMONK.UC_FINAL_ITEM_MASTER c ON c.SKU = p."Component Product Code"
WHERE UPPER(p.SKU) LIKE 'PP%' GROUP BY p.SKU
"""


def so_channel(facility: str, is_pack: bool, order_type: str) -> str:
    """Channel suffix: "_B2B" or "" (plain channel = B2C)."""
    fac = _t(facility).upper()
    if fac == FAC_NORTH or is_pack:
        return "_B2B"
    if fac == "SAPL-WH2" and _t(order_type).upper() != "RPL":
        return "_B2B"
    return ""


def _cm(value) -> tuple[float | None, float | None]:
    """cost dict values may be a bare cost or {"cost":, "mrp":}."""
    if isinstance(value, dict):
        c, m = value.get("cost"), value.get("mrp")
    else:
        c, m = value, None
    c = None if c is None or pd.isna(c) else float(c)
    m = None if m is None or pd.isna(m) else float(m)
    return c, m


def so_price(branch: str, store_name: str, cost: float | None, mrp: float | None) -> tuple[float | None, str]:
    """Per-unit selling price and the rule used: cost, x 1.25 for FOCO stores (branch, mrp unused)."""
    if cost is None:
        return None, "no cost"
    if "FOCO" in _t(store_name).upper():
        return round(cost * 1.25, 2), "FOCO: cost + 25%"
    return round(cost, 2), "cost"


def pack_cost(code: str, sku_group: str, cost: dict) -> tuple[float | None, float | None, int]:
    """(cost, mrp, units) of one prepack: highest size cost x depth (the SQL's component cost x PP<n>).
    None if a size in the ratio has no cost."""
    from bottomwear_v2_engine import PREPACK_RATIOS, SIZE_CODE, prepack_depth_of   # noqa: PLC0415
    depth = prepack_depth_of(code)
    ratio = PREPACK_RATIOS.get(depth)
    if not ratio or not sku_group:
        return None, None, depth
    cs, ms = [], []
    for size, n in ratio.items():
        if not n:
            continue
        c, m = _cm(cost.get(f"{_t(sku_group).upper()}-{SIZE_CODE[size]}"))
        if c is None:
            return None, None, depth
        cs.append(c)
        ms.append(m or 0.0)
    return max(cs) * depth, ((max(ms) * depth) or None), depth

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
                         "CANDIDATE_CLASS": cls.get((b, _t(r.get("SKU_GROUP")).upper())) or "RPL",
                         "IS_PACK": False, "UNITS": q, "SKU_GROUP": _t(r.get("SKU_GROUP")).upper()})
    for r in (packs.to_dict("records") if len(packs) else []):
        q = int(float(r.get("QTY") or 0))
        if q > 0:
            per_pack = int(float(r.get("UNITS") or 6))
            rows.append({"BRANCH_CODE": _branch(r.get("BRANCH_CODE")), "SKU": _t(r.get("ITEM_SKUCODE")),
                         "FACILITY": _t(r.get("FACILITY")).upper(), "QTY": q, "SP": r.get("CP"),
                         "PASS": "PREPACK", "CANDIDATE_CLASS": "PREPACK",
                         "IS_PACK": True, "UNITS": q * per_pack, "SKU_GROUP": _t(r.get("SKU_GROUP")).upper()})
    out = pd.DataFrame(rows, columns=["BRANCH_CODE", "SKU", "FACILITY", "QTY", "SP"] + TAGS
                       + ["IS_PACK", "UNITS", "SKU_GROUP"])
    # One line per store x SKU x facility, like the SQL's QUALIFY ... = 1 (here summed, never dropped).
    if len(out):
        out = out.groupby(["BRANCH_CODE", "SKU", "FACILITY"], as_index=False).agg(
            QTY=("QTY", "sum"), SP=("SP", "first"), PASS=("PASS", "first"), CANDIDATE_CLASS=("CANDIDATE_CLASS", "first"),
            IS_PACK=("IS_PACK", "first"), UNITS=("UNITS", "sum"), SKU_GROUP=("SKU_GROUP", "first"))
    return out


def so_groups(lines: pd.DataFrame, order_type: str) -> dict[str, dict[tuple, int]]:
    """Per store: (facility, is_pack) -> rank 1..n, ordered WH2, WH1, NORTH, other, loose before pack
    (the SQL's DENSE_RANK() OVER (PARTITION BY branch_code ...))."""
    if not len(lines):
        return {}
    is_pack = lines["IS_PACK"] if "IS_PACK" in lines.columns else lines["SKU"].astype(str).str.upper().str.startswith("PP")
    keys: dict[str, set] = {}
    for b, f, p in zip(lines["BRANCH_CODE"], lines["FACILITY"], is_pack):
        keys.setdefault(_branch(b), set()).add((_t(f).upper(), bool(p)))
    order = lambda k: (FACILITY_ORDER.get(k[0], 4), k[0], k[1])   # noqa: E731
    return {b: {k: i + 1 for i, k in enumerate(sorted(ks, key=order))} for b, ks in keys.items()}


def build_so(lines: pd.DataFrame, uc: pd.DataFrame, cost: dict, base: int, order_type: str,
             now: datetime | None = None) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """-> (so frame in COLUMNS order, dropped SOs under MIN_SO_QTY units, highest number used)."""
    now = now or datetime.now(IST)
    empty_drop = pd.DataFrame(columns=["SO", "BRANCH_CODE", "FACILITY", "QTY"])
    if not len(lines):
        return pd.DataFrame(columns=COLUMNS), empty_drop, base
    lines = lines.copy()
    if "IS_PACK" not in lines.columns:
        lines["IS_PACK"] = lines["SKU"].astype(str).str.upper().str.startswith("PP")
    if "UNITS" not in lines.columns:
        lines["UNITS"] = lines["QTY"]
    if "SKU_GROUP" not in lines.columns:
        lines["SKU_GROUP"] = ""
    ucm = {}
    for r in uc.to_dict("records"):
        ucm.setdefault(_branch(r.get("STORE CODE")), r)
    lines["BRANCH_CODE"] = lines["BRANCH_CODE"].map(_branch)
    lines = lines[~lines["BRANCH_CODE"].isin(SO_HOLD_STORES)]
    if not len(lines):
        return pd.DataFrame(columns=COLUMNS), empty_drop, base
    ranks = so_groups(lines, order_type)
    top = base + max(r for g in ranks.values() for r in g.values())
    tat = (datetime(now.year, now.month, now.day) + timedelta(days=2, hours=16)).strftime("%d-%m-%Y %I:%M %p")
    rows = []
    for ln in lines.sort_values(["BRANCH_CODE", "FACILITY", "SKU"], kind="mergesort").to_dict("records"):
        u = ucm.get(ln["BRANCH_CODE"], {})
        fac, pack = ln["FACILITY"], bool(ln["IS_PACK"])
        chan = so_channel(fac, pack, order_type)
        so = _t(u.get("Short Name"))[:6] + str(base + ranks[ln["BRANCH_CODE"]][(fac, pack)]).zfill(5)
        store_name = _t(u.get("Store Name")) or _t(u.get("STORE NAME"))
        if pack:
            c, m = _cm(cost.get(_t(ln["SKU"]).upper()))                    # component cost x depth
            if c is None:
                c, m, _ = pack_cost(ln["SKU"], ln.get("SKU_GROUP", ""), cost)
        else:
            c, m = _cm(cost.get(_t(ln["SKU"]).upper()))
        price, _rule = so_price(ln["BRANCH_CODE"], store_name, c, m)
        if price is None:
            price = pd.to_numeric(ln.get("SP"), errors="coerce")       # engine SP / pack CP fallback
        state = _t(u.get("Shipping Address State")).upper()
        prefix = ("ST" if (fac == FAC_NORTH and state == "HARYANA")
                  or (fac in ("SAPL-WH1", "SAPL-WH2") and state == "KARNATAKA") else "WS")
        rows.append({
            "Sales Order Code*": so, "Display Sales Order Code": so, "Notification Email": _t(u.get("EMAIL ID")),
            "COD*": 1, "Channel": _t(u.get("CHANNEL")) + chan,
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
            "_missing_store": not u, "_units": int(ln["UNITS"]),
            "PASS": _t(ln.get("PASS")) or "UNKNOWN", "CANDIDATE_CLASS": _t(ln.get("CANDIDATE_CLASS")) or "UNKNOWN",
        })
    so = pd.DataFrame(rows)
    # Item sequence within each SO by SKU, store, facility (the SQL's ROW_NUMBER).
    so = so.sort_values(["Sales Order Code*", "Item SKU Code*", "STORE-CODE*", "Facility Code"], kind="mergesort").reset_index(drop=True)
    so["_seq"] = so.groupby("Sales Order Code*").cumcount() + 1
    so["Sale Order Item Code*"] = so["Sales Order Code*"] + so["_seq"].astype(str)
    # 15 UNITS, a pack at its depth (topwear SO_FILTER / the engine's store x WH minimum).
    totals = so.groupby("Sales Order Code*")["_units"].sum()
    small = set(totals[totals < MIN_SO_QTY].index)
    dropped = (so[so["Sales Order Code*"].isin(small)].groupby(["Sales Order Code*", "STORE-CODE*", "Facility Code"], as_index=False)["_units"].sum()
               .rename(columns={"Sales Order Code*": "SO", "STORE-CODE*": "BRANCH_CODE", "Facility Code": "FACILITY", "_units": "QTY"}))
    keep = so[~so["Sales Order Code*"].isin(small)].sort_values(["STORE-CODE*", "Facility Code", "Sales Order Code*", "_seq"], kind="mergesort")
    return keep.reindex(columns=COLUMNS + ["_missing_store"] + TAGS), dropped, top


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
    cost = {str(r.SKU): {"cost": r.COST_PRICE, "mrp": getattr(r, "MRP", None)}
            for r in read_frame(conn, COST_SQL).itertuples()}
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
