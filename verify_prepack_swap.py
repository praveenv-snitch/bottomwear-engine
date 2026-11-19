"""Independent re-read check of a prepack swap (run after run_prepack_swap.py). Reads ONLY the saved files and the run snapshot.
Prints PASS/FAIL per check and exits 1 if any check fails. See HOW_TO_RUN_PREPACK_ALLOCATION.md section 7.

Example:
  python -I verify_prepack_swap.py --src <engine run folder> --map "<map>.csv" --wms "<wms>.csv" --snapshot <snapshot folder> ^
      --facilities SAPL-NORTH-TAURU --tag Trousers_North10_02-11-26 [--cap 3]
"""
import argparse, os, sys
import numpy as np
import pandas as pd

ap = argparse.ArgumentParser()
ap.add_argument('--src', required=True); ap.add_argument('--map', required=True); ap.add_argument('--wms', required=True)
ap.add_argument('--snapshot', required=True); ap.add_argument('--tag', required=True)
ap.add_argument('--facilities', default='zone'); ap.add_argument('--cap', type=int, default=3)
ap.add_argument('--out-dir', default=None)
a = ap.parse_args()
OUT = a.out_dir or os.path.join(a.src, 'prepack-swap')
FACS = ['SAPL-NORTH-TAURU', 'SAPL-WH2', 'SAPL-WH1'] if a.facilities == 'zone' else a.facilities.split(',')
M = pd.read_csv(os.path.join(a.src, a.map), encoding='utf-8-sig', low_memory=False)
W = pd.read_csv(os.path.join(a.src, a.wms), encoding='utf-8-sig', low_memory=False)
mn, wn = os.path.splitext(a.map)[0], os.path.splitext(a.wms)[0]
M2 = pd.read_csv(os.path.join(OUT, mn + ' - ex-prepack.csv'), encoding='utf-8-sig', low_memory=False)
W2 = pd.read_csv(os.path.join(OUT, wn + ' - ex-prepack.csv'), encoding='utf-8-sig', low_memory=False)
M_COLS, W_COLS = M.columns.tolist(), W.columns.tolist()
book = os.path.join(OUT, f'Prepack_Allocation_{a.tag}.xlsx')
al = pd.read_excel(book, sheet_name='Allocation'); au = pd.read_excel(book, sheet_name='Line audit')
uc = pd.read_pickle(os.path.join(a.snapshot, 'unicommerce.pkl')); uc['code'] = uc.ITEM_SKUCODE.astype(str)
stock = uc[(uc.INVENTORY == 1) & uc.code.str.startswith('PP')].drop_duplicates('code').set_index('code')
used = set()
for line in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'prepack_used_files.txt'), encoding='utf-8'):
    p = line.strip()
    if p and not p.startswith('#') and os.path.abspath(p) != os.path.abspath(book):
        used |= set(pd.read_excel(p, sheet_name='Allocation')['sku code'])
fails = []


def chk(name, ok, detail=''):
    print(('PASS ' if ok else 'FAIL ') + name + (f'  [{detail}]' if detail else ''))
    if not ok:
        fails.append(name)


al['sku'] = al['sku code'].str.extract(r'^PP\d+-([A-Z0-9]+-\d+)-')[0]
P = set(au['sku code'])
isp = lambda d: d.SKU_GROUP.str.strip().str.upper().isin(P)
k = ['BRANCH_CODE', 'SKU_GROUP', 'SIZE', 'Item SkuCode', 'Allocated_Qty', 'FACILITY']

chk('prepack codes unique', al['sku code'].is_unique)
chk('every code is in stock (INVENTORY=1) in the run snapshot', al['sku code'].isin(stock.index).all())
chk('facility column == the code facility in the snapshot', (al.facility.values == stock.loc[al['sku code']].FACILITY.values).all())
chk('codes only from the allowed facilities ' + str(FACS), al.facility.isin(FACS).all())
chk('no code from an earlier output reused', not al['sku code'].isin(used).any(), f'{int(al["sku code"].isin(used).sum())} reused')
chk('qty is 1 on every prepack row', (al.qty == 1).all())
if a.cap > 0:
    chk(f'no store has more than {a.cap} prepacks of one SKU', al.groupby(['branch code', 'sku']).size().max() <= a.cap, f'max {al.groupby(["branch code", "sku"]).size().max()}')
W['sku'] = W.SKU.str.rsplit('-', n=1).str[0]; W['b'] = M.BRANCH_CODE.values
sp = W.groupby(['b', 'sku']).SP.first()
chk('cp == loose SP (WMS file) x 6 on every row', all(abs(r.cp - sp[(r['branch code'], r.sku)] * 6) < 1e-9 for _, r in al.iterrows()))
c = al.groupby(['branch code', 'sku']).size().rename('n').reset_index().merge(au[['branch code', 'sku code', 'prepacks given']], left_on=['branch code', 'sku'], right_on=['branch code', 'sku code'], how='outer')
chk('prepack count per store/SKU ties to the Line audit sheet', (c.n.fillna(0) == c['prepacks given'].fillna(0)).all())
xo = M[isp(M) & M.SIZE.isin(['XS', 'XXL'])][k].reset_index(drop=True); xn = M2[isp(M2) & M2.SIZE.isin(['XS', 'XXL'])][k].reset_index(drop=True)
chk('XS/XXL rows of prepack SKUs identical to the engine file (none removed)', xo.equals(xn), f'{len(xo)} rows, {int(xo.Allocated_Qty.sum())} units')
chk('non-prepack rows identical to the engine file', M[~isp(M)].reset_index(drop=True).equals(M2[~isp(M2)].reset_index(drop=True)), f'{int((~isp(M)).sum())} rows')
bad = 0
for _, r in au[au['prepacks given'] == 0].iterrows():
    o = M[(M.BRANCH_CODE == r['branch code']) & (M.SKU_GROUP == r['sku code'])][k].reset_index(drop=True)
    n = M2[(M2.BRANCH_CODE == r['branch code']) & (M2.SKU_GROUP == r['sku code'])][k].reset_index(drop=True)
    bad += not o.equals(n)
chk('unserved lines left untouched in the revised file', bad == 0, f'{int((au["prepacks given"] == 0).sum())} unserved lines')
core = M2[isp(M2) & ~M2.SIZE.isin(['XS', 'XXL'])]
chk('loose S/M/L/XL left == unserved lines + remainders of short lines',
    int(core.Allocated_Qty.sum()) == int(au[au['prepacks given'] == 0]['S+M+L+XL units (original)'].sum() + au[au['prepacks given'] > 0]['loose remainder'].sum()), f'{int(core.Allocated_Qty.sum())} units')
chk('wms file rows line up 1:1 with the mapping file', len(M2) == len(W2) and (M2['Item SkuCode'].values == W2.SKU.values).all() and (M2.Allocated_Qty.values == W2.Qty.values).all(), f'{len(M2)} rows')
chk('column layout unchanged', M2.columns.tolist() == M_COLS and W2.columns.tolist() == W_COLS)
print(f"units: engine {int(M.Allocated_Qty.sum())} -> loose {int(M2.Allocated_Qty.sum())} + prepack {len(al) * 6} = {int(M2.Allocated_Qty.sum()) + len(al) * 6}")
print('ALL PASS' if not fails else 'FAILED: ' + '; '.join(fails))
sys.exit(1 if fails else 0)
