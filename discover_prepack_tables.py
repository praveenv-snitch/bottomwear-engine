"""Read-only discovery: which SNITCH_DB tables/views could define prepack composition.

    & $py -I discover_prepack_tables.py --out "...\\live_pull"
"""
import argparse, json, sys
from pathlib import Path
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from bottomwear_v2_io import create_snowflake_connection_from_env

ap = argparse.ArgumentParser(); ap.add_argument('--out', required=True)
out = Path(ap.parse_args().out); out.mkdir(parents=True, exist_ok=True)

Q = {
 'tables': """SELECT TABLE_CATALOG, TABLE_SCHEMA, TABLE_NAME, TABLE_TYPE, ROW_COUNT
              FROM SNITCH_DB.INFORMATION_SCHEMA.TABLES
              WHERE UPPER(TABLE_NAME) LIKE '%PREPACK%' OR UPPER(TABLE_NAME) LIKE '%PRE_PACK%'
                 OR UPPER(TABLE_NAME) LIKE '%PACK%' OR UPPER(TABLE_NAME) LIKE '%KIT%'
                 OR UPPER(TABLE_NAME) LIKE '%COMBO%' OR UPPER(TABLE_NAME) LIKE '%BOM%'""",
 'columns': """SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE
               FROM SNITCH_DB.INFORMATION_SCHEMA.COLUMNS
               WHERE UPPER(COLUMN_NAME) LIKE '%PREPACK%' OR UPPER(COLUMN_NAME) LIKE '%PRE_PACK%'""",
 'all_maplemonk': """SELECT TABLE_NAME, TABLE_TYPE, ROW_COUNT FROM SNITCH_DB.INFORMATION_SCHEMA.TABLES
                     WHERE TABLE_SCHEMA = 'MAPLEMONK' ORDER BY TABLE_NAME""",
}

print('Connecting - one attempt, no retry.', flush=True)
conn = create_snowflake_connection_from_env(HERE / 'snowflake_config.json')
res = {}
try:
    cur = conn.cursor()
    for name, q in Q.items():
        cur.execute(q)
        df = pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
        df.to_csv(out / f'discovery_{name}.csv', index=False, encoding='utf-8-sig')
        res[name] = len(df)
        print(f'--- {name}: {len(df)} rows ---')
        print(df.to_string(max_rows=400))
    cur.close()
finally:
    conn.close()
print(json.dumps(res))
