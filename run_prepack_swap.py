"""Prepack swap for ONE allocation-engine run (jeans or trousers). See HOW_TO_RUN_PREPACK_ALLOCATION.md.

Takes the engine's `Store wise mapping - <Cat>_ - <dd-mm-yy>.csv` and `wms_format - <Cat>_ - <dd-mm-yy>.csv` and
  1. replaces the S/M/L/XL loose units of every (store, prepack-SKU) line by prepacks (1 prepack = 6 units = S1 M2 L2 XL1),
     packs = closest whole number of 6s (units / 6, ties round UP), capped at --cap per sku per store (default 3);
  2. keeps ALL XS / XXL loose rows (never removed);
  3. takes prepack codes from the run's frozen snapshot (unicommerce table, INVENTORY = 1), only from the allowed facilities,
     never reusing a code listed in the used-codes register; when stock is short, lines are served in TARGET_RANK order
     and the unserved part stays loose;
  4. cp per prepack = the loose unit price (SP column of the WMS file) x 6.

Outputs (in <src>/prepack-swap/ unless --out-dir): '<map> - ex-prepack.csv', '<wms> - ex-prepack.csv', 'Prepack_Allocation_<tag>.xlsx'.
Never writes into the engine's own files.

Example (north trousers run):
  python -I run_prepack_swap.py --src "<...>/outputs/trousers-north-10stores-20261102" ^
      --map "Store wise mapping - Trousers_ - 02-11-26.csv" --wms "wms_format - Trousers_ - 02-11-26.csv" ^
      --snapshot "<...>/frozen_snapshots/BWV2-TROUSERS-20261102-184946-57cb0a5c" --facilities SAPL-NORTH-TAURU ^
      --tag Trousers_North10_02-11-26 --register
"""
import argparse, collections, math, os, sys
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
RATIO = {'S': 1, 'M': 2, 'L': 2, 'XL': 1}            # units per 6-unit prepack
CORE, EDGE = list(RATIO), ['XS', 'XXL']
ZONE_PREF = {'NORTH': ['SAPL-NORTH-TAURU', 'SAPL-WH2', 'SAPL-WH1'], 'SOUTH': ['SAPL-WH2', 'SAPL-WH1', 'SAPL-NORTH-TAURU']}
ALL_FAC = ['SAPL-NORTH-TAURU', 'SAPL-WH2', 'SAPL-WH1']

ap = argparse.ArgumentParser()
ap.add_argument('--src', required=True, help='engine output folder of the run')
ap.add_argument('--map', required=True, help='file name of the Store wise mapping csv inside --src')
ap.add_argument('--wms', required=True, help='file name of the wms_format csv inside --src')
ap.add_argument('--snapshot', default=None, help='frozen snapshot folder of the run (needs unicommerce.pkl)')
ap.add_argument('--codes-xlsx', default=None, help='FALLBACK stock source instead of --snapshot: a prepack export (columns Facility, Item SkuCode; every row = 1 code in stock)')
ap.add_argument('--codes-sheet', default=0, help='sheet name/index of --codes-xlsx')
ap.add_argument('--facilities', default='zone', help="comma list of allowed prepack facilities, e.g. SAPL-NORTH-TAURU or SAPL-WH2,SAPL-WH1; 'zone' = any, line facility first then zone order")
ap.add_argument('--cap', type=int, default=3, help='max prepacks per sku per store (0 = no cap)')
ap.add_argument('--tag', required=True, help="workbook name tag, e.g. Trousers_North10_02-11-26")
ap.add_argument('--used-list', default=os.path.join(HERE, 'prepack_used_files.txt'), help='text file: one prepack workbook path per line (codes already handed out)')
ap.add_argument('--register', action='store_true', help='append the new workbook to the used-codes register when done')
ap.add_argument('--out-dir', default=None)
a = ap.parse_args()

SRC = a.src
OUT = a.out_dir or os.path.join(SRC, 'prepack-swap')
os.makedirs(OUT, exist_ok=True)
MAPN, WMSN = os.path.splitext(a.map)[0], os.path.splitext(a.wms)[0]
BOOK = os.path.join(OUT, f'Prepack_Allocation_{a.tag}.xlsx')
FACS = ALL_FAC if a.facilities == 'zone' else [f.strip() for f in a.facilities.split(',')]
CAP = a.cap if a.cap > 0 else 10 ** 6

# ---------- engine files
m = pd.read_csv(os.path.join(SRC, a.map), encoding='utf-8-sig', low_memory=False)
w = pd.read_csv(os.path.join(SRC, a.wms), encoding='utf-8-sig', low_memory=False)
assert len(m) == len(w) and (m['Item SkuCode'].values == w['SKU'].values).all() and (m.Allocated_Qty.values == w.Qty.values).all(), 'map / wms rows are not aligned'
assert (m.FACILITY.values == w.Warehouse.values).all()
m['sku'] = m.SKU_GROUP.str.strip().str.upper()
m['sp'] = w.SP.values

# ---------- codes already handed out
used = {}
for line in open(a.used_list, encoding='utf-8'):
    p = line.strip()
    if not p or p.startswith('#'):
        continue
    if os.path.abspath(p) == os.path.abspath(BOOK):          # re-running the same run: do not exclude its own previous output
        continue
    # keyed by the FULL path: two registered workbooks can share a file name (jeans-27stores and jeans-60stores are both
    # 'Prepack_Allocation_26-10-26.xlsx'); keying by basename silently dropped one of them (bug found 2026-11-25)
    used[os.path.abspath(p)] = set(pd.read_excel(p, sheet_name='Allocation')['sku code'])
used_all = set().union(*used.values()) if used else set()

# ---------- prepack codes from the run snapshot
if a.codes_xlsx:
    x = pd.read_excel(a.codes_xlsx, sheet_name=a.codes_sheet)
    uc = pd.DataFrame({'ITEM_SKUCODE': x['Item SkuCode'], 'FACILITY': x['Facility'], 'INVENTORY': x['Inventory'] if 'Inventory' in x else 1})
else:
    assert a.snapshot, 'give --snapshot or --codes-xlsx'
    uc = pd.read_pickle(os.path.join(a.snapshot, 'unicommerce.pkl'))
uc['code'] = uc.ITEM_SKUCODE.astype(str)
ucp = uc[uc.code.str.startswith('PP')].copy()
ucp['sku'] = ucp.code.str.extract(r'^PP\d+-([A-Z0-9]+-\d+)-')[0]
PSKU = sorted(set(m.sku) & set(ucp.sku))
assert PSKU, 'no allocation SKU has prepack codes in the snapshot'
ucp = ucp[ucp.sku.isin(PSKU)]
in_stock = ucp[ucp.INVENTORY == 1]
pool = in_stock[in_stock.FACILITY.isin(FACS)].drop_duplicates('code')
usable = pool[~pool.code.isin(used_all)]
stock = {s: {f: sorted(usable[(usable.sku == s) & (usable.FACILITY == f)].code) for f in FACS} for s in PSKU}
left = lambda s: sum(len(v) for v in stock[s].values())
stock0 = {s: left(s) for s in PSKU}
pool_n = pool.groupby('sku').size().to_dict()
other_n = in_stock[~in_stock.FACILITY.isin(FACS)].groupby('sku').size().to_dict()
removed_used = {s: int(pool[(pool.sku == s) & pool.code.isin(used_all)].shape[0]) for s in PSKU}


def take(sku, prefer):
    for f in prefer:
        if f in stock[sku] and stock[sku][f]:
            return stock[sku][f].pop(0), f
    return None


# ---------- one line = (store, prepack SKU)
pm = m[m.sku.isin(PSKU)]
qty = pm.pivot_table(index=['BRANCH_CODE', 'sku'], columns='SIZE', values='Allocated_Qty', aggfunc='sum', fill_value=0)
for c in CORE + EDGE:
    if c not in qty:
        qty[c] = 0
meta = pm.groupby(['BRANCH_CODE', 'sku']).agg(store=('STORE_NAME', 'first'), rank=('TARGET_RANK', 'first'), zone=('ZONE', 'first'),
                                              sp=('sp', 'first'), nsp=('sp', 'nunique'))
assert meta.nsp.max() == 1, 'a line has two prices'
# a line can be loose-allocated from several warehouses (LOOP2_GLOBAL / DEPTH_FALLBACK_GLOBAL rows): 'fac' = the warehouse holding most of its units (preference only)
fac_units = pm.groupby(['BRANCH_CODE', 'sku', 'FACILITY']).Allocated_Qty.sum().reset_index().sort_values(['BRANCH_CODE', 'sku', 'Allocated_Qty', 'FACILITY'], ascending=[True, True, False, True])
meta['fac'] = fac_units.drop_duplicates(['BRANCH_CODE', 'sku']).set_index(['BRANCH_CODE', 'sku']).FACILITY
meta['nfac'] = pm.groupby(['BRANCH_CODE', 'sku']).FACILITY.nunique()
lines = qty.join(meta).reset_index().sort_values(['rank', 'BRANCH_CODE', 'sku'])
lines['core'] = lines[CORE].sum(axis=1)
lines['packs_round'] = np.floor(lines.core / 6 + 0.5).astype(int)
lines['packs_target'] = np.minimum(lines.packs_round, CAP)
lines['capped'] = lines.packs_round > lines.packs_target
lines['tie'] = (lines.core % 6 == 3)

# ---------- hand out codes in TARGET_RANK order
alloc, served, remainder = [], {}, {}
for r in lines.itertuples():
    prefer = ZONE_PREF.get(r.zone, ALL_FAC) if a.facilities == 'zone' else FACS
    prefer = ([r.fac] if r.fac in prefer else []) + [f for f in prefer if f != r.fac]
    n = 0
    for _ in range(r.packs_target):
        got = take(r.sku, prefer)
        if got is None:
            break
        alloc.append((r.BRANCH_CODE, r.store, got[0], 1, r.sp * 6, got[1], r.sku))
        n += 1
    served[(r.BRANCH_CODE, r.sku)] = n
    remainder[(r.BRANCH_CODE, r.sku)] = {s: max(0, int(getattr(r, s)) - n * RATIO[s]) for s in CORE} if n < r.packs_target else {s: 0 for s in CORE}
lines['packs_served'] = [served[(b, s)] for b, s in zip(lines.BRANCH_CODE, lines.sku)]
lines['short'] = lines.packs_served < lines.packs_target
target = {(b, s): t for b, s, t in zip(lines.BRANCH_CODE, lines.sku, lines.packs_target)}

# ---------- revised engine files: XS/XXL never touched; served lines lose their S/M/L/XL rows (or keep the loose remainder)
keep = np.ones(len(m), bool)
rem_left = {}
newq = m.Allocated_Qty.copy()
note = m.REMARK.copy()
for i, r in m.iterrows():
    if r.sku not in PSKU:
        continue
    if r.SIZE in EDGE:
        note[i] = 'Prepack SKU: XS/XXL kept loose'
        continue
    key = (r.BRANCH_CODE, r.sku)
    if served[key] == 0:
        continue                                                      # no prepack available: line left untouched
    # loose remainder of a short line, per size; a size can have several rows (one per warehouse): fill them in file order
    left_rem = rem_left.setdefault((r.BRANCH_CODE, r.sku, r.SIZE), remainder[key][r.SIZE]) if served[key] < target[key] else 0
    take_q = min(int(r.Allocated_Qty), left_rem)
    if take_q > 0:
        newq[i] = take_q
        rem_left[(r.BRANCH_CODE, r.sku, r.SIZE)] = left_rem - take_q
        note[i] = 'Prepack SKU: loose remainder (prepack stock short)'
    else:
        keep[i] = False
m2, w2 = m.copy(), w.copy()
m2['Allocated_Qty'], m2['REMARK'] = newq, note
w2['Qty'] = newq.values
m2, w2 = m2[keep].copy(), w2[keep].copy()
touched_lines = {k for k, n in served.items() if n > 0}
mask = [(b, s) in touched_lines for b, s in zip(m2.BRANCH_CODE, m2.sku)]
g = m2[mask].groupby(['BRANCH_CODE', 'sku'])
m2.loc[mask, 'TOTAL_UNITS_ALLOCATED'] = g.Allocated_Qty.transform('sum')
m2.loc[mask, 'SIZES_HIT'] = g.Allocated_Qty.transform('size')
m2 = m2.drop(columns=['sku', 'sp'])
m2.to_csv(os.path.join(OUT, MAPN + ' - ex-prepack.csv'), index=False, encoding='utf-8-sig')
w2.to_csv(os.path.join(OUT, WMSN + ' - ex-prepack.csv'), index=False, encoding='utf-8-sig')

# ---------- workbook
al = pd.DataFrame(alloc, columns=['branch code', 'store name', 'sku code', 'qty', 'cp', 'facility', '_sku'])
al['_o'] = al._sku.map({s: i for i, s in enumerate(PSKU)})
al = al.sort_values(['branch code', '_o', 'sku code']).reset_index(drop=True)
out = al[['branch code', 'store name', 'sku code', 'qty', 'cp', 'facility']]
if len(al):
    summ = al.pivot_table(index=['branch code', 'store name'], columns='_sku', values='qty', aggfunc='sum', fill_value=0).reindex(columns=PSKU, fill_value=0)
    summ.insert(0, 'total prepacks', summ.sum(axis=1))
    summ = summ.reset_index()
else:
    summ = pd.DataFrame(columns=['branch code', 'store name', 'total prepacks'] + PSKU)
aud = lines.copy()
aud['prepack units'] = aud.packs_served * 6
aud['loose remainder'] = [sum(remainder[(b, s)].values()) for b, s in zip(aud.BRANCH_CODE, aud.sku)]
aud['cp per prepack'] = aud.sp * 6
aud = aud.rename(columns={'BRANCH_CODE': 'branch code', 'store': 'store name', 'sku': 'sku code', 'rank': 'TARGET_RANK', 'fac': 'allocated from',
                          'core': 'S+M+L+XL units (original)', 'packs_target': 'prepacks wanted', 'packs_served': 'prepacks given',
                          'tie': 'rounding tie (x.5)', 'short': 'stock short', 'packs_round': 'prepacks by rounding', 'capped': 'capped'})
aud = aud[['TARGET_RANK', 'branch code', 'store name', 'sku code', 'allocated from', 'S', 'M', 'L', 'XL', 'XS', 'XXL', 'S+M+L+XL units (original)',
           'prepacks by rounding', 'prepacks wanted', 'capped', 'prepacks given', 'prepack units', 'rounding tie (x.5)', 'stock short', 'loose remainder', 'cp per prepack']]
given = al.groupby('_sku').size().to_dict() if len(al) else {}
wanted = {s: int(lines[lines.sku == s].packs_target.sum()) for s in PSKU}
stk = pd.DataFrame([(s, pool_n.get(s, 0), removed_used[s], stock0[s], wanted[s], given.get(s, 0), left(s), int(given.get(s, 0)) * 6, other_n.get(s, 0)) for s in PSKU],
                   columns=['sku', 'codes in stock (allowed facilities)', 'removed: already used', 'codes usable', 'prepacks wanted', 'prepacks given',
                            'codes left', 'units in prepacks', 'in stock at OTHER facilities (not used)'])
stk.loc[len(stk)] = ['TOTAL'] + [stk[c].sum() for c in stk.columns[1:]]
src_tab = pd.DataFrame([(os.path.basename(os.path.dirname(os.path.dirname(k))) + ' / ' + os.path.basename(k) if os.path.basename(os.path.dirname(k)) == 'prepack-swap' else os.path.basename(k), len(v), len(v & set(pool.code))) for k, v in used.items()], columns=['earlier output', 'codes used', 'of which still in stock (allowed facilities)'])
with pd.ExcelWriter(BOOK, engine='openpyxl') as xw:
    out.to_excel(xw, sheet_name='Allocation', index=False)
    summ.to_excel(xw, sheet_name='Store Summary', index=False)
    stk.to_excel(xw, sheet_name='By SKU', index=False)
    aud.to_excel(xw, sheet_name='Line audit', index=False)
    src_tab.to_excel(xw, sheet_name='Used codes removed', index=False)
    for ws in xw.book.worksheets:
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = max(len(str(c.value or '')) for c in col) + 2
        ws.freeze_panes = 'A2'

# ---------- checks (also re-read the saved files, see the runbook)
print('stock source', os.path.basename(a.snapshot) if a.snapshot else os.path.basename(a.codes_xlsx), '| allowed facilities', FACS, '| cap', a.cap)
print('codes in stock (allowed)', len(pool), '| already-used removed', int(pool.code.isin(used_all).sum()), '| usable', len(usable))
print('prepack SKUs', len(PSKU), PSKU)
print('original rows', len(m), 'units', int(m.Allocated_Qty.sum()), '-> revised rows', len(m2), 'units', int(m2.Allocated_Qty.sum()), '| wms rows', len(w2), 'units', int(w2.Qty.sum()))
print('prepack rows', len(al), 'units', len(al) * 6, '| unique', al['sku code'].is_unique, '| reused', int(al['sku code'].isin(used_all).sum()),
      '| outside allowed facilities', int((~al.facility.isin(FACS)).sum()))
print(stk.to_string(index=False))
print(src_tab.to_string(index=False))
print('multi-warehouse lines', int((meta.nfac > 1).sum()), '| lines', len(lines), '| served', int((lines.packs_served > 0).sum()), '| unserved', int((lines.packs_served == 0).sum()), '| short', int(lines.short.sum()),
      '| capped', int(lines.capped.sum()), '| ties', int(lines.tie.sum()), '| max packs per line', int(lines.packs_served.max()) if len(lines) else 0)
print('loose S/M/L/XL units kept from unserved/short lines', int(sum(sum(v.values()) for v in remainder.values())))
print('non-prepack rows unchanged:', m[~m.sku.isin(PSKU)].drop(columns=['sku', 'sp']).reset_index(drop=True).equals(m2[~m2.SKU_GROUP.str.upper().isin(PSKU)].reset_index(drop=True)))
print('wms == map rows', (m2['Item SkuCode'].values == w2['SKU'].values).all(), (m2.Allocated_Qty.values == w2.Qty.values).all())
print('ties:'); print(lines[lines.tie][['rank', 'BRANCH_CODE', 'store', 'sku', 'core', 'packs_target']].to_string(index=False))
print('short lines:'); print(lines[lines.short][['rank', 'BRANCH_CODE', 'store', 'sku', 'core', 'packs_target', 'packs_served']].to_string(index=False))
if a.register:
    reg = open(a.used_list, encoding='utf-8').read()
    if os.path.abspath(BOOK) not in [os.path.abspath(x.strip()) for x in reg.splitlines() if x.strip() and not x.startswith('#')]:
        with open(a.used_list, 'a', encoding='utf-8') as fh:
            fh.write(('' if reg.endswith('\n') else '\n') + BOOK + '\n')
        print('registered in', a.used_list)
