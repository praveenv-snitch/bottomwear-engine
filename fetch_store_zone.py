"""Read-only pull of STORE_CATEGORY_DELTA (the engine's governed source for store ZONE).

    & $py -I fetch_store_zone.py --out "...\\live_pull"
"""
import argparse, sys
from pathlib import Path
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from bottomwear_v2_io import create_snowflake_connection_from_env

ap = argparse.ArgumentParser(); ap.add_argument('--out', required=True)
out = Path(ap.parse_args().out); out.mkdir(parents=True, exist_ok=True)

print('Connecting - one attempt, no retry.', flush=True)
conn = create_snowflake_connection_from_env(HERE / 'snowflake_config.json')
try:
    cur = conn.cursor()
    cur.execute('SELECT * FROM SNITCH_DB.MAPLEMONK.STORE_CATEGORY_DELTA')
    df = pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
    cur.close()
finally:
    conn.close()

df.to_pickle(out / 'store_category_delta.pkl')
df.to_csv(out / 'store_category_delta.csv', index=False, encoding='utf-8-sig')
print(df.shape, list(df.columns))
