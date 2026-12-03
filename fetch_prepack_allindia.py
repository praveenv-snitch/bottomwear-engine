"""Live pull for the all-India prepack allocation (2026-11-27). READ-ONLY, ONE connection, no retry.

SELECTs only:
  unicommerce_prepacks.csv : every UNICOMMERCE_LIVE_INVENTORY row whose item code starts 'PP'
  unicommerce_loose.csv    : every non-PP row of the same table (loose warehouse stock, cost price)
  offline_master.csv       : the whole OFFLINE_MASTER (store x sku inventory, per-size, JIT, flags)
  metafields.csv           : SKU_GROUP -> CATEGORY / FIT / COLOR
  pull_info.json           : timestamps and row counts

Usage:
    & $py -I fetch_prepack_allindia.py --out "C:\\KANISHK\\BOTTOMWEAR\\Prepack allocation 2026-11-27\\live_pull"
"""
import argparse, json, sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # -I drops the script dir from sys.path

from bottomwear_v2_io import create_snowflake_connection_from_env
UC = 'SNITCH_DB.MAPLEMONK.UNICOMMERCE_LIVE_INVENTORY'

QUERIES = {
    'unicommerce_prepacks': f'''SELECT "Category Name" AS CATEGORY_NAME, FACILITY,
        "Item SkuCode" AS ITEM_SKUCODE, COLOR, INVENTORY, "Cost Price" AS COST_PRICE
        FROM {UC} WHERE UPPER("Item SkuCode") LIKE 'PP%' ''',
    'unicommerce_loose': f'''SELECT "Category Name" AS CATEGORY_NAME, FACILITY,
        "Item SkuCode" AS ITEM_SKUCODE, COLOR, INVENTORY, "Cost Price" AS COST_PRICE
        FROM {UC} WHERE UPPER("Item SkuCode") NOT LIKE 'PP%' ''',
    'offline_master': 'SELECT * FROM SNITCH_DB.MAPLEMONK.OFFLINE_MASTER',
    'metafields': 'SELECT SKU_GROUP, CATEGORY, FIT, COLOR FROM SNITCH_DB.MAPLEMONK.METAFIELDS_DATA',
}

ap = argparse.ArgumentParser()
ap.add_argument('--out', required=True)
a = ap.parse_args()
out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)

started = pd.Timestamp.now(tz='Asia/Kolkata')
print('Connecting - one attempt, no retry.', flush=True)
conn = create_snowflake_connection_from_env(HERE / 'snowflake_config.json')
info = {'started_ist': started.isoformat(), 'queries': QUERIES, 'tables': {}}
try:
    cur = conn.cursor()
    for name, q in QUERIES.items():
        t0 = pd.Timestamp.now(tz='Asia/Kolkata')
        cur.execute(q)
        cols = [d[0] for d in cur.description]
        df = pd.DataFrame(cur.fetchall(), columns=cols)
        df.to_pickle(out / f'{name}.pkl')
        if name in ('unicommerce_prepacks', 'metafields'):
            df.to_csv(out / f'{name}.csv', index=False, encoding='utf-8-sig')
        info['tables'][name] = {'rows': int(len(df)), 'cols': list(df.columns),
                                'done_ist': pd.Timestamp.now(tz='Asia/Kolkata').isoformat(),
                                'seconds': (pd.Timestamp.now(tz='Asia/Kolkata') - t0).total_seconds()}
        print(f'{name}: {len(df):,} rows', flush=True)
    cur.close()
finally:
    conn.close()

(out / 'pull_info.json').write_text(json.dumps(info, indent=2), encoding='utf-8')
print(json.dumps({k: v['rows'] for k, v in info['tables'].items()}, indent=2))
