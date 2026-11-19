"""Live pull of prepack codes (and the loose rows of the same style families) from Snowflake. READ-ONLY, ONE connection attempt, no retry.

Snowflake sends a Duo push during login (externalbrowser SSO): approve it when it arrives.

    cd "C:\\KANISHK\\BOTTOMWEAR\\Code files"
    & $py fetch_prepack_live.py --styles 4JE0022 4JE0024 4JE141 --out "C:\\KANISHK\\BOTTOMWEAR\\TEMP FILES\\prepack live pull 2026-11-18"

Reads SNITCH_DB.MAPLEMONK.UNICOMMERCE_LIVE_INVENTORY (the table the engine snapshots as `unicommerce`):
  prepack_codes_live.csv : every row whose item code starts 'PP6-' for the given styles (one row per code and facility, INVENTORY 1/0)
  loose_rows_live.csv    : loose item rows ('<STYLE>-<colour>-<size>') of the same styles: facility, inventory, MRP / cost columns if the table has them
  pull_info.json         : timestamps, row counts, column list
Only SELECTs are issued. Nothing is written to Snowflake.
"""
import argparse, json, sys
from pathlib import Path
import pandas as pd
from bottomwear_v2_io import create_snowflake_connection_from_env

HERE = Path(__file__).resolve().parent
TABLE = 'SNITCH_DB.MAPLEMONK.UNICOMMERCE_LIVE_INVENTORY'

ap = argparse.ArgumentParser()
ap.add_argument('--styles', nargs='+', required=True, help='style codes, e.g. 4JE0022 4JE0024 4JE141 (no colour suffix)')
ap.add_argument('--out', required=True)
a = ap.parse_args()
styles = [s.strip().upper() for s in a.styles]
assert all(s.replace('-', '').isalnum() for s in styles), 'styles must be alphanumeric'
out = Path(a.out); out.mkdir(parents=True, exist_ok=True)

pp_like = ' OR '.join(f"UPPER(\"Item SkuCode\") LIKE 'PP6-{s}-%'" for s in styles)
loose_like = ' OR '.join(f"UPPER(\"Item SkuCode\") LIKE '{s}-%'" for s in styles)
q_pp = f'SELECT * FROM {TABLE} WHERE {pp_like}'
q_loose = f'SELECT * FROM {TABLE} WHERE ({loose_like}) AND UPPER("Item SkuCode") NOT LIKE \'PP%\''

started = pd.Timestamp.now(tz='Asia/Kolkata')
print('Connecting - one attempt, no retry. Approve the Duo push when it arrives.', flush=True)
conn = create_snowflake_connection_from_env(HERE / 'snowflake_config.json')
try:
    print('Connected. Running 2 SELECTs...', flush=True)
    pp = pd.read_sql(q_pp, conn)
    ts_pp = pd.Timestamp.now(tz='Asia/Kolkata')
    loose = pd.read_sql(q_loose, conn)
finally:
    conn.close()
pp.to_csv(out / 'prepack_codes_live.csv', index=False, encoding='utf-8-sig')
loose.to_csv(out / 'loose_rows_live.csv', index=False, encoding='utf-8-sig')
info = {'table': TABLE, 'styles': styles, 'started_ist': started.isoformat(), 'prepack_query_done_ist': ts_pp.isoformat(),
        'prepack_rows': len(pp), 'loose_rows': len(loose), 'columns': list(pp.columns), 'queries': [q_pp, q_loose]}
(out / 'pull_info.json').write_text(json.dumps(info, indent=2), encoding='utf-8')
print(json.dumps({k: info[k] for k in info if k != 'queries'}, indent=2))
