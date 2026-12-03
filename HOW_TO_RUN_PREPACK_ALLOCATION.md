# Prepack allocation / prepack swap — runbook (jeans and trousers)

Written 2026-11-11 from the sessions of 2026-10-22 → 2026-11-02 with Kanishk. It is meant for a session that has **no memory of those
sessions**. Read `BOTTOMWEAR/STATE.md` first (project rule), then this file. Every number below was produced by a run; none is a target.

Everything lives under `C:\KANISHK\BOTTOMWEAR\`. Paths in this file are relative to `C:\KANISHK\BOTTOMWEAR\Code files\` ("`CF`") unless they start with `BOTTOMWEAR`.

---

## 0. What this is, in one page

A **prepack** is a sealed box of **6 jeans/trousers of one SKU: S×1, M×2, L×2, XL×1**. It has its own item code
(e.g. `PP6-4JE0004-02-000499-01-001`), inventory **1** per code, and sits in a warehouse. XS and XXL are **not** in prepacks.

The allocation engine (`Bottomwear_Allocation_Engine_V2.ipynb`, outputs in `CF/outputs/<run>/`) always allocates **loose units by size**.
For SKUs that also exist as prepacks, Kanishk wants the **S/M/L/XL part shipped as prepacks instead of loose units**. So after every
engine run there is a **prepack swap**:

```
engine files (loose, by size)                              swap                                       outputs
 Store wise mapping - <Cat>_ - <dd-mm-yy>.csv   ──►  S/M/L/XL of prepack SKUs  ──►  prepacks   ──►  1. Prepack_Allocation_<tag>.xlsx   (the list to ship)
 wms_format - <Cat>_ - <dd-mm-yy>.csv                 (XS/XXL stay loose)                           2. <map> - ex-prepack.csv
                                                                                                    3. <wms> - ex-prepack.csv   (loose part that is still shipped loose)
```

**Do this with `CF/run_prepack_swap.py` + `CF/verify_prepack_swap.py`** (section 5/7). They reproduce, with identical
allocation rows, the north jeans (236 prepacks) and north trousers (69 prepacks) runs of 2026-11-02 and, through the `--codes-xlsx`
fallback, the 26-10 trousers run (52 prepacks).

There are also (a) the **manual gap-based prepack allocation** of 22-10 that existed before the swap (section 9) and (b) three
**one-off variants** (section 10). Only use them if Kanishk asks for them by name.

---

## 1. Vocabulary (assume known by Kanishk, never re-explain to him)

| Term | Meaning |
|---|---|
| Loose / normal allocation | engine output by SKU-size. Size codes in item codes: **28 XS, 30 S, 32 M, 34 L, 36 XL, 38 XXL** (`4JE141-03-34` = L) |
| Prepack SKU | an allocation SKU that has `PP…` codes in the stock source |
| Line | one (store, prepack SKU) pair; the unit the swap works on |
| core units | S+M+L+XL units of a line (XS/XXL excluded) |
| NORTH / SOUTH warehouse | NORTH = `SAPL-NORTH-TAURU`; SOUTH = `SAPL-WH2` (primary) and `SAPL-WH1` |
| TARGET_RANK | engine's store priority from MTD target; **1 = served first** |
| SP | per-unit price in the WMS file; for FOCO stores it already includes the +25% |
| FOCO / COFO / COCO | store types in `STORE_NAME` ("SNITCH - FOCO - KOTA"); FOCO is the +25% type |
| Snapshot | `CF/frozen_snapshots/BWV2-…` immutable data pull the engine used |
| Short | stock of prepack codes is lower than the packs wanted |

Prepack code anatomy: `PP6-<SKU>-<batch>-<seq>`; the SKU is extracted with `^PP\d+-([A-Z0-9]+-\d+)-`. A SKU can have several batches
(4JE138-04 has `000265-00-…` at WH2 and `000382-01-…` at NORTH-TAURU). One code = one pack = `qty 1`.

---

## 2. Inputs and where to find them

| Input | Where | Notes |
|---|---|---|
| Engine mapping file | `CF/outputs/<run folder>/Store wise mapping - Denims_ - <dd-mm-yy>.csv` (trousers: `Trousers_`) | columns `TARGET_RANK, BRANCH_CODE, STORE_NAME, ZONE, FIT, SKU_GROUP, PASS, DEPTH, TOTAL_UNITS_ALLOCATED, SIZES_HIT, SIZE, Item SkuCode, FACILITY, Allocated_Qty, Live_Inventory, REMARK` |
| Engine WMS file | same folder, `wms_format - Denims_ - <dd-mm-yy>.csv` | columns `SO Number, Store Name, SKU, Qty, SP, Warehouse, ORDER_TYPE`; **row i of the WMS file is row i of the mapping file** (same SKU code, qty, facility) — the script asserts it |
| Run snapshot | `CF/frozen_snapshots/<id>/` (`unicommerce.pkl`, `manifest.json`, …) | see 2.1 |
| Fallback stock list | `BOTTOMWEAR/TEMP FILES/prepack code_26-10.xlsx` (sheet `Sheet1` = jeans, `trousers` = trousers); older: `Prepack codes.xlsx` | Unicommerce export, one row per code; only when the snapshot has no prepack codes |
| MRP (only if MRP-based cp is ever wanted) | `BOTTOMWEAR/TEMP FILES/Inventory Snapshot Not Found_<ddmmyyyyhhmmss>.csv` | prepack MRP = 6 × loose MRP (held for every SKU checked); no MRP exists for SKUs newer than the export |
| Used-codes register | `CF/prepack_used_files.txt` | one prepack workbook path per line; see 2.2 |

Python: `C:\Users\Yash\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe` (the only interpreter with pandas/openpyxl).
Always run with `-I`. Git is not used (folder is not a repo): never overwrite engine files; write only into `prepack-swap/` subfolders.

### 2.1 Finding "the latest snapshot" (Kanishk says "take the codes from the latest data pull / recent snapshot")

1. `ls -t CF/frozen_snapshots | head` — newest first. Jeans snapshots are `BWV2-<yyyymmdd>-<hhmmss>-<hash>`, trousers are `BWV2-TROUSERS-…`.
2. Open its `manifest.json` → `metadata.category` (JEANS/TROUSERS), `run_as_of_ts`, and `source_query_audit` row `SOURCE = unicommerce` (`EXTRACTION_TS_IST`).
3. The notebook run id inside `executed.ipynb` (e.g. `BWV2-20261102-181302-…`) is **not** the snapshot id; it is a later id. The snapshot is the most
   recent frozen snapshot of the same category taken just before the notebook ran. North and south runs of the same category and day share one snapshot
   (jeans 02-11: `BWV2-20261102-180601-22ca691d`; trousers 02-11: `BWV2-TROUSERS-20261102-184946-57cb0a5c`).
4. The stock table is `unicommerce.pkl`: columns `CATEGORY_NAME, FACILITY, ITEM_SKUCODE, COLOR, INVENTORY, COST_PRICE`. Prepack rows have `ITEM_SKUCODE`
   starting `PP`; **`INVENTORY` is 1 (in stock) or 0** — the same code can appear once per facility (one row 1, one row 0). Only `INVENTORY == 1` is stock.
   `COST_PRICE` is blank for prepacks; there is **no MRP** in the snapshot.
5. If the snapshot has **no** prepack codes for the allocation's SKUs, Kanishk's rule (27-10) is: use the most recent prepack export file
   (`prepack code_*.xlsx`) after removing previously used codes → `--codes-xlsx … --codes-sheet …` (validated against the 26-10 trousers run).

### 2.2 "Previously used codes" and the register

Kanishk's rule: **a prepack code that was already handed out in any earlier output is never used again.** The register `CF/prepack_used_files.txt`
lists every earlier output workbook (it reads the `sku code` column of each file's `Allocation` sheet). Facts to know:

- A fresh snapshot already shows dispatched codes as `INVENTORY 0`, so removal usually changes nothing (reported as "0 removed").
- Codes that were **proposed but are still in stock** are excluded too. Example: 11 jeans codes (4JE0021-01 ×2, 4JE0021-04 ×9) and 1 trousers code
  (4TR0002-02) from the 22-10 manual allocation still showed in stock on 02-11 and were excluded; that left some lines loose. **Say so in the report** and offer to include them.
- Both 4JE141 versions (cap-3 swap and the all-6 redistribution) are in the register on purpose: both were proposed and neither was withdrawn.
- After each new run, add its workbook to the register: run the swap with `--register` (or append the path by hand).

---

## 3. The rules (decision log) — hard rules in force

Each rule says who/when. If an instruction in the current chat conflicts, the chat wins and you record it in `STATE.md`.

| # | Rule | Source / date |
|---|---|---|
| R1 | **Only SKUs with prepack codes are swapped**; every other row of both engine files is left byte-identical | defined 26-10 |
| R2 | **Packs per line = core units ÷ 6, rounded to the closest whole prepack; an exact half (core % 6 == 3) rounds UP.** Prepack = S1 M2 L2 XL1 = 6 units | 26-10 ("in multiples of 6 to the closest") |
| R3 | **XS and XXL are never removed** from the loose files, north or south warehouse | 26-10 first said "keep only if north warehouse"; then exception; then "add back the south XS/XXL" → all kept; repeated 02-11 ("don't delete xs and xxl") |
| R4 | **Cap: max 3 prepacks per SKU per store.** First runs (26-10, 27-10) had no cap; from 29-10 the cap is 3 because 4-pack lines were only rounding artefacts of 21–23 units. Capped lines do **not** keep the cut units loose | 29-10 and every run after; confirmed again 02-11 |
| R5 | **Stock short → serve lines in TARGET_RANK order (1 first); the unserved part stays loose.** A line that gets 0 packs is left completely untouched; a line that gets part keeps a loose remainder per size `max(0, size_units − packs_given × ratio)` | 26-10 ("keep the unserved as loose rows") |
| R6 | **Prepack codes come from the run's snapshot** (`INVENTORY == 1`), minus used codes (2.2). If Kanishk names a warehouse ("north codes only", "south only"), **only that warehouse's codes** are used and lines stay loose where it has none/too few; never "borrow" from the other warehouse | 27-10 (source), 02-11 (north/south only) |
| R7 | **cp (the price column of the prepack file) = the line's loose `SP` from the WMS file × 6.** FOCO already carries +25% inside SP, so no extra uplift | Kanishk 29-10 ("765 × 6"), used 02-11. **Earlier files (22-10 to 27-10) used MRP, +25% for FOCO** — see section 12 |
| R8 | Facility preference when several are allowed: the facility the loose line was allocated from, then the store zone order (NORTH: TAURU, WH2, WH1; SOUTH: WH2, WH1, TAURU). Codes within a SKU/facility are handed out in sorted order | 26-10 |
| R9 | The prepack list shows the **facility of the code**, not of the loose line | 26-10 |
| R10 | The 4JE0027-02 pairing (section 10.3) is **jeans 26-10 only**; do not repeat it unless asked | 26-10 |
| R11 | Nothing outside `prepack-swap/` is written; engine files and snapshots are immutable | project hard rule |

---

## 4. Algorithm (what `run_prepack_swap.py` does)

1. Read the two engine CSVs; assert the WMS file is row-aligned to the mapping file; `sku = SKU_GROUP.strip().upper()`; `sp = WMS.SP` per row.
2. Build the used-code set from the register (skipping the workbook that this run itself will write).
3. Read the stock source; keep `PP…` rows; `prepack SKUs = allocation SKUs ∩ SKUs with prepack rows`; stock = rows with `INVENTORY == 1` at the allowed facilities, de-duplicated by code, minus used codes.
4. Pivot the prepack-SKU rows to one **line** per (BRANCH_CODE, sku) with units per size; `core = S+M+L+XL`; `packs_round = floor(core/6 + 0.5)`; `packs_target = min(packs_round, cap)`; `tie = core % 6 == 3`. Assert one facility and one SP per line.
5. Sort lines by `TARGET_RANK, BRANCH_CODE, sku`. For each line take `packs_target` codes (R8 order) until stock runs out → `packs_given`, loose remainder per size (R5).
6. Revised mapping/WMS files: for prepack-SKU rows — XS/XXL: keep (REMARK = "Prepack SKU: XS/XXL kept loose"); S/M/L/XL: if the line got ≥1 pack delete the row, or keep it with `Allocated_Qty = remainder` if the line is short; if the line got 0 packs leave it. The WMS file gets the same deletions/quantities (aligned by row). For touched lines `TOTAL_UNITS_ALLOCATED` and `SIZES_HIT` are recomputed from the rows that remain. The helper columns are dropped, so the layout equals the engine's.
7. Workbook `Prepack_Allocation_<tag>.xlsx` (section 6) and the printed summary.

Units reconcile as: `engine units = loose kept + prepack units − rounding gain` (rounding changes a line by a few units; the cap removes units;
the summary prints both totals).

---

## 5. Running it

PowerShell (Kanishk's terminal is **Windows PowerShell 5.1: no `&&`**; chain with `;`):

```powershell
$py = "C:\Users\Yash\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
$F  = "C:\KANISHK\BOTTOMWEAR\Code files"
& $py -I "$F\run_prepack_swap.py" `
   --src "$F\outputs\jeans-north-34stores-20261102" `
   --map "Store wise mapping - Denims_ - 02-11-26.csv" `
   --wms "wms_format - Denims_ - 02-11-26.csv" `
   --snapshot "$F\frozen_snapshots\BWV2-20261102-180601-22ca691d" `
   --facilities SAPL-NORTH-TAURU `
   --tag North34_02-11-26 --register
```

| Flag | Use |
|---|---|
| `--facilities SAPL-NORTH-TAURU` | "north codes only" |
| `--facilities SAPL-WH2,SAPL-WH1` | "south only" (comma, no space) |
| `--facilities zone` (default) | no warehouse restriction: loose line's facility first, then zone order (as the 26-10 / 27-10 / 29-10 runs) |
| `--cap 3` (default) / `--cap 0` | cap per SKU per store / no cap (26-10 behaviour) |
| `--codes-xlsx <file> --codes-sheet <name>` | fallback stock source instead of `--snapshot` |
| `--used-list <file>` | other register (default `CF/prepack_used_files.txt`) |
| `--register` | append the new workbook to the register when done |
| `--out-dir` | default `<src>/prepack-swap` |

Tag convention used so far: `North34_02-11-26`, `South20_02-11-26`, `Trousers_South21_02-11-26`, `Trousers_North10_02-11-26`
(workbook becomes `Prepack_Allocation_<tag>.xlsx`). Folder names in `outputs/` carry a store count that is not always right (the "14 stores"
trousers folder had 13; "48 stores" had 47): **count `BRANCH_CODE` yourself and tell Kanishk when it differs.**

Which flags to pick: read his message. "north/south warehouse only" → R6. "keep 3 max" → default. No warehouse words → ask only if the choice
changes the result; otherwise `zone` and say so. A run that should be re-done after a rule change: copy the previous outputs to `*_before_<change>.*`
first (Kanishk has had files open in Excel: a `PermissionError` on the workbook means he has it open — write under a new name instead), then rerun.

---

## 6. Outputs

In `<run folder>/prepack-swap/`:

1. **`Prepack_Allocation_<tag>.xlsx`** — sheets
   - `Allocation` — **the deliverable**: `branch code, store name, sku code, qty, cp, facility`. One row per prepack code, `qty` always 1, `sku code` = the prepack code (two packs of one SKU at a store = two rows, identical except the code). `store name` is the full engine name ("SNITCH - COFO - KOLHAPUR").
   - `Store Summary` — branch, store, total prepacks, one column per prepack SKU.
   - `By SKU` — codes in stock at the allowed facilities, removed (already used), usable, prepacks wanted, given, left, units, and codes in stock at the other facilities (not used) + a TOTAL row.
   - `Line audit` — every line: rank, sizes, core units, packs by rounding / wanted / capped / given, tie flag, short flag, loose remainder, cp per prepack.
   - `Used codes removed` — per register entry: codes used and how many of them are still in stock.
2. **`<mapping name> - ex-prepack.csv`** and **`<wms name> - ex-prepack.csv`** — the engine files after the swap (UTF-8 with BOM, same columns).
3. **`QC`-style numbers** are printed by the script and by the verifier; paste the relevant ones into the report.

---

## 7. Verification (always re-read the saved files; never trust the run's own print)

```powershell
& $py -I "$F\verify_prepack_swap.py" --src "$F\outputs\jeans-north-34stores-20261102" `
   --map "Store wise mapping - Denims_ - 02-11-26.csv" --wms "wms_format - Denims_ - 02-11-26.csv" `
   --snapshot "$F\frozen_snapshots\BWV2-20261102-180601-22ca691d" --facilities SAPL-NORTH-TAURU --tag North34_02-11-26
```

It prints PASS/FAIL (exit code 1 on any FAIL) for: codes unique; every code `INVENTORY == 1` in the run snapshot; facility equals the snapshot's; only allowed
facilities; no code from an earlier output; qty 1; cap respected; cp = SP × 6; counts tie to the audit sheet; **XS/XXL rows identical to the engine file**;
non-prepack rows identical; unserved lines untouched; loose S/M/L/XL left = unserved + remainders; WMS rows aligned 1:1 with the mapping rows; column layout unchanged.
Pass `--cap 0` if the run used no cap. If you register the new workbook before verifying, the verifier skips it automatically.

Also do by eye: total units before/after, count of prepacks, number of stores/lines served, ties, short lines.

---

## 8. What to tell Kanishk (his expected report, in this order)

1. One-line result: prepacks, units, stores served of stores in the file (mention if the count differs from the folder name), lines served.
2. **Code source** (snapshot id + extraction time, facility restriction), used codes removed (and any proposed-but-still-in-stock codes you excluded).
3. Rules applied in one line (cap, XS/XXL kept, cp basis).
4. **Per-SKU table**: codes in stock / wanted / used / left (add units if useful).
5. **Shortfalls**: which SKUs/lines stay loose and why (no codes at that warehouse, codes used up…), loose units kept, whether the other warehouse has codes he did not allow.
6. Rounding ties (list the lines) and anything notable (e.g. a store with 2 prepacks).
7. Unit reconciliation (engine units → loose + prepack) and the verification summary.
8. File links (markdown links, relative paths) and one line that `STATE.md` was updated.
9. Ask **one** question only if a real decision is open.

Style: numbers come from files; state assumptions in a line and proceed; no hedging on verified results; no re-explaining the glossary.

---

## 9. Procedure A — the manual gap-based prepack allocation (22-10, before the swap existed)

Use only if Kanishk asks to *allocate prepacks to stores by gap* (not "swap an engine run"). Reference scripts, rules in their docstrings:
`BOTTOMWEAR/JEANS allocation/Prepack 2026-10-22/prepack_allocation_v3.py` (jeans, final v7) and
`BOTTOMWEAR/Trousers allocation/Prepack 2026-10-22/trousers_prepack_allocation.py` (trousers). Their outputs and older versions are in the same folders.

Inputs (`BOTTOMWEAR/TEMP FILES/`): `Snitch_DENIM_Analytics_<date>.xlsx` / `Snitch_TROUSERS_Analytics_<date>.xlsx` (sheet `Fit Level`: per store×fit
`Gap Mix %, Inv Delta (Units), Opp Sales Mix %, Meta Mix %, Sales Mix (L30) %`; sheet `Store Level`: POC, zone, full store name),
`existing stores name.csv` / `existing stores - trousers.csv` (SKUs a store already has), `Prepack codes.xlsx` (codes, MRP, facility; sheets `Jeans`/`Trousers `),
`fill rate.xlsx` (column `Fill % after JIT`, `BASE_STOCK`; fill = total inventory ÷ base stock).

Rules as finally agreed (jeans; trousers identical except where noted):

1. **SKU groups = style code** (4JE0004, 4JE138, 4JE0021 for jeans; 4TR0001, 4TR0002, 4LTR0001 for trousers). A store that takes a group gets **all colours of it** except colours it already has; min 1 and **max 3 prepacks per colour per store**; **min 2 prepacks per store**. A SKU a store already has (existing-stores file) is never given again.
2. **Fit mapping**: jeans 4JE0004/4JE138 = BAGGY, 4JE0021 = STRAIGHT. Trousers fit names come from the engine taxonomy: Relaxed (4TR0001) and Regular (4LTR0001) normalise to **STRAIGHT FIT**, Slim (4TR0002) to **SLIM FIT** (`TROUSERS_FIT_PATTERNS` in `bottomwear_v2_engine.py`).
3. **Qualifying store/fit**: Gap Mix % > 0 **and** Inv Delta > 0 **and** (Opp Sales Mix % > Meta Mix %; Baggy also if L30 Sales Mix % > Meta). Tier 2 (only when packs are left): any store with a gap, support test dropped. Jeans tier 3/4 (negative-gap stores, opp > meta first, then any store) were used while packs had to be exhausted; **trousers: gap stores only, packs are not exhausted**.
4. **Order**: rank by Opp Sales Mix % descending, then Inv Delta descending. Round 1 = one pack of every colour of the group; rounds 2–3 add one more pack per SKU **while Inv Delta − 6 × packs already given in that fit is still > 0**.
5. **Fill-rate rule**: stores with fill after JIT ≥ 120% are dropped; a store's room = floor(Base × (1.20 − fill) ÷ 6) minus packs already planned (trousers also subtract the jeans packs of the same store); **max 12 prepacks per store**.
6. **Exceptions agreed (jeans)**: C21 (branch 72) removed; Sikar (branch 166, not in the analytics file; full-gap, ranked first) 4 of every SKU = 32 (earlier 12 → 20); Yuvraj's stores (POC = Yuvraj, 26): fill rule relaxed, gap-only, min 4 / max 12; stores 150 and 167 exempt from gap-only; nine FOCO stores (31, 15, 22, 37, 4, 137, 7, 5, 116) added with fill rule relaxed, gap-driven, max 12, min 2. **Trousers**: C21 removed, Sikar 3 of each of 10 SKUs = 30, none of the jeans relaxations.
7. Output: `branch code, store name, sku code (prepack code), qty (=1), cp, facility` + `Store Summary`, `Fill check`, `Unallocated prepacks`, `Dropped stores`. cp = MRP (+25% FOCO) — the MRP basis, from the prepack sheet.

Final results: jeans v7 = 989 of 1,059 placed, 95 stores; trousers = 495 of 875 placed, 52 stores (4LTR0001-01 included after Kanishk added it). These scripts are **one-offs with hard-coded store lists** (`EXCLUDE`, `YUVRAJ`, `EXTRA_RELAXED`, `STORE_MAX`); copy and edit, do not import.

---

### 9.1 Bootcut gap-based allocation of 2026-11-18 (min 2 per SKU) — the latest use of procedure A

Script `BOTTOMWEAR/JEANS allocation/Bootcut prepack 2026-11-18/bootcut_prepack_allocation.py` (store list, SKUs, presence file and snapshot are constants at the top; copy and edit).
Request: bootcut prepacks for the **108 stores on `Sheet2`** of `Snitch_DENIM_Analytics_<date>.xlsx` and SKUs 4JE0022-01, 4JE0024-02, 4JE140-01, 4JE141-04
(Sheet2 had the header 4JE0024-02 twice; Kanishk said the third column is 4JE140-01). Differences from the 22-10 rules, all stated by Kanishk that day:
- **Presence file** `prepack query_<date>-<time>.csv` (columns `MARKETPLACE_MAPPED, BRANCH_CODE, <SKU>…, TOTAL_QTY, SKUS_IN_STOCK`) = units of those SKUs **already at each store**; a store with qty > 0 does not get that SKU. SKUs that are not columns of the file (4JE140-01, 4JE141-04) are treated as held nowhere (checked: zero stores hold them in the snapshot's `offline_master`). Do not use `offline_master.INVENTORY` for the two columns the file has: it only holds the loose units (18 and 13 stores), the file holds the prepack-origin stock (84 / 75 stores).
- **Min 2 / max 3 prepacks of a SKU at a store** ("minimum 2 of each SKU wherever you allot it"): a SKU is given to a store only while ≥ 2 codes are left; 2 first (tier 1 stores, then tier 2), a 3rd pack only while Inv Delta − 6 × packs given is still > 0.
- **Fill-rate rule skipped** (no file supplied; Kanishk said skip). No negative-gap fallback, leftovers stay unallocated. Stores ranked by BOOTCUT Opp Sales Mix then Inv Delta; tier 1 = Opp > Meta.
- **Codes from the run snapshot** (`BWV2-20261118-142317-f9fd77e9`, `INVENTORY = 1`, minus the register); facility preference by store zone. 4JE0022-01 / 4JE0024-02 exist only at SAPL-NORTH-TAURU and 4JE140-01 / 4JE141-04 only at SAPL-WH2, so about half of the south stores' packs come from the north warehouse (and vice versa) — say so in the report.
- cp = loose `COST_PRICE` from the snapshot × 6 (+25% FOCO).
Result: 364 prepacks (2,184 units) to 66 of the 108 stores (134 store/SKU pairs at 2, 32 at 3). 4JE140-01 (96 codes) and 4JE141-04 (91) were fully used (48 and 45 stores of 103 eligible); 4JE0022-01 and 4JE0024-02 ended with 40 and 26 codes left because every gap store that does not already hold them was served (34 and 39 stores). 37 gap stores got nothing (codes ran out; they already hold both older SKUs), 5 have no bootcut gap.

### 9.2 All-fits gap-based allocation of the 29 prepack SKUs, 2026-11-18 (same day, after 9.1)

Script `BOTTOMWEAR/JEANS allocation/Prepack all fits 2026-11-18/allfits_prepack_allocation.py` (constants at the top; copy and edit). Files Kanishk attached:
`Snitch_DENIM_Analytics_<date> (1)-all fits.xlsx` (sheet `Fit Level` = gap per store × every fit; 136 stores), `prepack query_<date>-<time>-allsku.csv` (units of each SKU already at each store, 31 SKU columns),
`inventory_<date>-<time>.csv` (**one row per prepack SKU = the SKU list**: `SKU_GROUP, FIT, COGS, MRP, _SHOPIFY_STATUS, PREPACK_DEPTH/SETS/TOTAL_INVENTORY`; 29 rows). Differences from 9.1:
- **Each SKU uses the gap of its own fit.** `FIT` of the inventory file is normalised with the jeans taxonomy (first match wins: BAGGY, BARREL, LOOSE incl. "STRAIGHT LOOSE", FLARED, CARROT, SLIM, BOOTCUT, BALLOON, SKINNY, REGULAR, STRAIGHT incl. RELAXED/COMFORT; BARREL would be excluded = business hold). The 29 SKUs fell into BAGGY 8, STRAIGHT 6, REGULAR 5, SLIM 4, LOOSE 2, CARROT 2, BOOTCUT 2.
- Stores = all stores of the `Fit Level` sheet (no Sheet2 list this time); stores that exist only in the presence file (139, 152, 155) have no gap data and are ignored.
- Gap burn (6 units per pack) is **per store × fit** and shared by the SKUs of that fit.
- **Breadth first**: every eligible store gets the minimum 2 of a SKU (tier 1 stores, then tier 2) **before** any store gets a 3rd pack, so scarce SKUs cover as many stores as possible. (9.1's script finishes tier 1 incl. 3rd packs before tier 2; re-running 9.1 breadth-first gives the same store × SKU counts and the same code set, only a few code-to-store pairs shift.)
- cp = loose `COST_PRICE` × 6 (= `COGS` of the inventory file, asserted), +25% FOCO. Fill-rate rule not applied. DRAFT-status SKUs (4JE0006-02, 4JE143-01, 4JE143-03, 4JE140-01, 4JE141-04) were allocated like the rest.
- The register already contained the 9.1 workbook, so **4JE140-01 and 4JE141-04 (both in the 29) had 0 usable codes** — all 187 were handed out in 9.1.
Result: **1,133 prepacks (6,798 units), 122 of 136 stores, 478 store/SKU pairs at 2 and 59 at 3.** SKUs limited by codes: 4JE0006-02 (125 codes, 62 of 74 eligible stores), 4JE134-01, 4JE136-01 (29 of 57 / 74), 4JE139-05 (7 codes, 3 stores), 4JE138-01, 4JE138-03, 4JE143-04, 4JE0004-02. SKUs limited by stores: the five REGULAR SKUs, the STRAIGHT SKUs, 4JE0004-01/-03, 4JE143-03 end with 1,233 unused codes in total because only 8–25 stores per fit have a gap and do not already hold the SKU.

---

## 10. Procedure B — one-off variants (only on request)

10.1 **XS add-back (4JE141 run, 29-10)** — script `CF/outputs/jeans-48stores-4JE141-20261029/prepack-swap/prepack_swap_4je141.py`.
Lines that had no loose S and no XS (S exhausted in the engine) now get S from the prepack, so loose XS is added: **1 unit per such line**
(every full-curve line in that run carried exactly XS 1), only if the line was served ≥1 prepack, only if it has no XS already (no double allocation), and within the
free loose XS = snapshot loose XS (`<SKU>-28` at the facility) − XS already allocated in the run; cross-check that equals `global_ledger_remaining.csv`.
New rows are inserted after the line's XL row in both files (WMS row copied from the XL row with SKU `<sku>-28`).
Kanishk asked for it once; for other runs do it only if he asks, and verify the ledger equality.

10.2 **"All 6 colours in every store" redistribution (4JE141, 29-10)** — `.../prepack-swap/redistribute_all6.py`, outputs in `prepack-swap/all6/`.
Request: every store gets all 6 colours with 2–3 prepacks each + loose XS/XXL accordingly. **Infeasible for all stores**: 75 in-stock codes per colour serve
⌊75/2⌋ = 37 stores at min 2 (47 stores would need 94). Built for the top 37 stores by TARGET_RANK, 2 packs per colour, the 1 spare code per colour as a 3rd pack
at the top-ranked stores, loose XS 1 + XXL 1 per store/colour (the original run's full-curve pattern), original 4JE141 allocation replaced by those 444 XS/XXL rows
(450 prepacks, all codes used). **Not confirmed by Kanishk**: he compared the 37 stores with his own list (33 matched, 4 differed) and the rebuild with his list was offered, not requested.
General lesson: before promising "min N for all stores" compute `⌊codes ÷ N⌋` first.

10.3 **4JE0027-02 pairing (jeans 26-10)** — the 27-store jeans swap also added 4JE0027-02 prepacks, same count per store, to every store that received
4JE0027-01 prepacks (4JE0027-02 had codes but no loose allocation). It was applied once more in the 60-store run by assumption. Not part of the generic script.

10.4 **Facility-minimum rule after the swap (74-store trousers run, 18-11)** — the swap removes most S/M/L/XL loose units, so some warehouse→store loose orders fall under the engine's
15-unit minimum that the engine had already satisfied before the swap (that run: 6 orders under 10 units, 3 more at 10–14). Kanishk asked to apply the engine rule to the orders under 10.
Engine rule (`bottomwear_v2_engine.apply_facility_minimum_order`; trousers spec = defaults `minimum_facility_order_units 15`, `facility_order_topup_floor 10`): an order = all units from ONE facility to ONE store;
below 10 → the whole order is trimmed; 10–14 → topped up from leftover live stock to 15, trimmed if it cannot reach 15; **cascade**: for each SKU group of a trimmed order, if the sizes still reaching the store
from the other facilities no longer contain a complete approved window (`SIZE_WINDOWS`), that SKU group's lines at the other facilities go too; iterate to a fixed point. Script `BOTTOMWEAR/JEANS allocation/Final prepack allocation 2026-11-18/min15_trim_trousers74.py`
applies trim + cascade only (no top-up) to the swap's loose files and writes `<outputs>/prepack-swap/min15-trim/` (`… - min15.csv` ×2 and `Min15_trim_trousers74_18-11-26.xlsx`: removed SKU lines, per store, changed orders, orders still below 15).
Assumption written into it: the sizes S/M/L/XL that the same store's prepacks of that SKU supply count as present for the window test. Open question for Kanishk each time: the prepacks shipped from the same warehouse
arguably count towards the 15 (physical dispatch), in which case only orders with no prepacks (here Sindhubhavan, 1 unit) are really below the minimum.

---

## 11. Pitfalls (each cost time once)

- **Quoting**: writing Python through a bash heredoc with Windows paths (`'\'`) breaks. Write script files with the Write tool, or use raw strings; never type `'\'+x`.
- **Excel locks**: if `Prepack_Allocation_*.xlsx` or a CSV is open in Excel the write raises `PermissionError`; save under a new name (`…_v5`, `…_cap3`) and say so.
- **Excel writer**: always `pd.ExcelWriter(..., engine='openpyxl')` (the default engine here has no `.worksheets`). `DataFrame.to_markdown` needs `tabulate`, which is not installed — use `to_string()`/`to_csv`.
- **Snapshot table**: duplicate codes exist across facilities (rows with INVENTORY 0 and 1); filter `INVENTORY == 1` then de-duplicate by code. Dispatched codes are 0, not missing.
- **No MRP anywhere in the snapshot**; new SKUs may be absent from the last Unicommerce export. cp = SP × 6 avoids this; for an MRP basis ask Kanishk.
- **Store counts in folder names are unreliable**; count `BRANCH_CODE`.
- **Row alignment**: the WMS file is row-aligned with the mapping file; never sort or filter one without the other (the scripts assert alignment).
- **A line must have one SP** (asserted). It may be loose-allocated from **several warehouses**: the 18-11 trousers run (`LOOP2_GLOBAL` / `DEPTH_FALLBACK_GLOBAL` rows) had 151 of 658 lines, and 137 (store, SKU, size) keys with two or three rows. `run_prepack_swap.py` therefore pools the units of a size across warehouses, uses the warehouse holding most of the line's units only as the code-facility preference, and for a short line spreads the loose remainder over a size's rows in file order. Do not go back to a one-facility assert. (Re-validated: the 02-11 north jeans and north trousers outputs are still reproduced exactly.)
- **Same file name in two registered folders** (fixed 2026-11-25): `jeans-27stores-20261026` and `jeans-60stores-20261026` both hold `Prepack_Allocation_26-10-26.xlsx`. `run_prepack_swap.py` used to key the used-codes dict by basename, so one of the two was dropped and its codes could be handed out again. Now keyed by full path. Give every new workbook a unique name (the tag), and always run `verify_prepack_swap.py` (it keys by path) - it caught this. A quick global check: load every registered workbook and look for a code in more than one (only the 4JE141 cap-3/all-6 pair and the 20-11 4JE138-04 reuse are intentional).
- **Appending to the register**: `printf` with Windows paths turns `\t` (as in `\trousers-…`) into a tab. Append with Python or the script's `--register`, then check that every listed file exists.
- **Ties** (core % 6 == 3) always round up; list them in the report.
- **Capped lines lose units**: a 22-unit line with 3 packs ships 18 prepack units; the 4 units are *not* kept loose (Kanishk's decision). Mention the unit difference if he asks about totals.
- **Reading pickles**: the snapshot pickles are the engine's own files; still run Python with `-I` and never execute anything from downloaded data.
- **Live Snowflake pull**: the pinned Python has **no `snowflake-connector`** (checked 2026-11-18: `ModuleNotFoundError` at import, nothing was sent, so the one-attempt rule was not used up). `Code files/fetch_prepack_live.py` is a read-only SELECT-only puller for prepack and loose rows of given styles; it needs a Python with the connector. On 18-11 Kanishk made the pull himself, which produced a frozen snapshot (`BWV2-20261118-142317-f9fd77e9`) — use whatever snapshot he points to. Never install packages without asking him.
- The `outputs/` folders are engine artefacts: add only a `prepack-swap/` subfolder.
- A never-confirmed choice is not a decision: when you rebuild after feedback keep the older file as `*_before_<change>`.

---

## 12. Assumptions to re-confirm with Kanishk when they matter

1. **cp basis.** 22-10 → 27-10 outputs used **MRP** (+25% FOCO); from 29-10 he asked for **loose SP × 6**. The runbook default is SP × 6; if a downstream system expects MRP, convert (MRP = 6 × loose MRP; FOCO ×1.25) — do not mix both in one file.
2. **Cap 3** is the standing rule since 29-10 (not applied to the first 26-10/27-10 runs).
3. **Used = anything listed in the register**, including proposals never executed. If the excluded stock matters for a shortfall, ask whether to release it.
4. **Zone/facility words**: "north only" = `SAPL-NORTH-TAURU`; "south only" = `SAPL-WH2` + `SAPL-WH1`. WH1 rarely holds prepacks.
5. **Lines left loose** when the permitted warehouse has no codes (he confirmed this for the 26-10 and 02-11 runs).
6. Whether he wants the XS add-back (10.1) or the pairing (10.3) on a new run — default **no**.

---

## 13. Run history (outputs to compare against)

| Date | Run (folder under `CF/outputs/`) | Source of codes | Result |
|---|---|---|---|
| 22-10 | manual jeans allocation (`BOTTOMWEAR/JEANS allocation/Prepack 2026-10-22/…_v7_aparna9.xlsx`) | `Prepack codes.xlsx` | 989 of 1,059 placed, 95 stores |
| 22-10 | manual trousers allocation (`BOTTOMWEAR/Trousers allocation/Prepack 2026-10-22/`) | `Prepack codes.xlsx` | 495 of 875 placed, 52 stores |
| 26-10 | `jeans-27stores-20261026` | `prepack code_26-10.xlsx` Sheet1 | 307 prepacks (incl. 48 of 4JE0027-02), XS/XXL kept, no cap |
| 26-10 | `trousers-27stores-20261026` (23 stores) | same file, sheet `trousers` | 52 prepacks (reproduced by `run_prepack_swap.py --codes-xlsx … --cap 0`) |
| 26-10 | `jeans-60stores-20261026` | same, used codes removed | 285 prepacks, 36 stores |
| 27-10 | `trousers-14stores-20261027` (13 stores) | run snapshot `BWV2-TROUSERS-20261027-180052-a0372882` | 108 prepacks, 4TR051 had no in-stock codes |
| 29-10 | `jeans-48stores-4JE141-20261029` (47 stores) | snapshot `BWV2-20261029-152410-613789e7` | 301 prepacks (cap 3) + XS add-back; all-6 variant 450 (not confirmed) |
| 02-11 | `jeans-north-34stores-20261102` | `BWV2-20261102-180601-22ca691d`, north only | 236 prepacks, 31 of 34 stores, 4JE0004-02 short (7 north codes) |
| 02-11 | `jeans-south-20stores-20261102` | same snapshot, south only | 270 prepacks, 20 stores, 28 lines loose (499 units) |
| 02-11 | `trousers-south-21stores-20261102` | `BWV2-TROUSERS-20261102-184946-57cb0a5c`, south only | 243 prepacks, 19 of 21 stores, 169 units loose |
| 02-11 | `trousers-north-10stores-20261102` | same trousers snapshot, north only | 69 prepacks, 9 of 10 stores, 353 units loose |
| 18-11 | bootcut gap-based allocation, 108 Sheet2 stores, 4 SKUs (`BOTTOMWEAR/JEANS allocation/Bootcut prepack 2026-11-18/`) | snapshot `BWV2-20261118-142317-f9fd77e9` | 364 prepacks, 66 stores, min 2 / max 3 per SKU (section 9.1) |
| 18-11 | `trousers-74stores-20261118` (swap, `run_prepack_swap.py`, `--facilities zone --cap 3`) | trousers snapshot `BWV2-TROUSERS-20261118-153958-3bc8c013` (extracted 15:41) | 589 prepacks, 58 of 74 stores, 143 units loose; 4TR0002-03 short (20 codes vs 43 wanted), 4LTR0001-02 no codes |
| 18-11 | `jeans-18stores-20261118-fitfix` (swap after removing 33 store x SKU pairs that already got prepacks in the morning; `--facilities zone --cap 3`) | snapshot `BWV2-20261118-175142-b8c3a1a1`, 428 of 627 codes already used | 17 prepacks, 4 stores; filter script `prepack-swap/remove_morning_prepack_skus.py` |
| 20-11 | trousers gap-based allocation, 7 SKUs (`Trousers allocation/Prepack 2026-11-20/trousers_prepack_allocation_20-11.py`; live pull via `fetch_live_trousers_prepack.py`) | live pull 12:55 IST, 81 usable codes (all NORTH-TAURU) | 81 prepacks, 16 stores, min 2 / max 3, all codes used; presence = live OFFLINE_MASTER + in-flight 74-store run |
| 25-11 | `trousers-9stores-skuexcl-20261125` (plain swap, `--facilities zone --cap 3`) | trousers snapshot `BWV2-TROUSERS-20261125-162045-343ce4a4`, 472 usable codes | 31 prepacks, 4 stores; loose 437; no order < 15; 4LTR0005-01 no codes |
| 25-11 | `jeans-25stores-skuexcl-20261125` (plain swap, `--facilities zone --cap 3`) | new snapshot `BWV2-20261125-154530-78a9b252`, 723 usable codes | 98 prepacks, 17 stores; loose 1,000; 11 orders < 15; found + fixed the basename register bug (see pitfalls) |
| 24-11 | `trousers-7stores-skuexcl-deduct-20261124` (plain swap, `--facilities zone --cap 3`; same snapshot as the 22-store run) | `BWV2-TROUSERS-20261124-123919-b8ad26c7`, 555 usable codes (22-store workbook codes excluded via register) | 48 prepacks, 5 stores; loose 151; 1 order < 10 (Esplanade 2 units) |
| 24-11 | `jeans-20stores-skuexcl-20261124` (plain swap, `--facilities zone --cap 3`) | snapshot `BWV2-20261124-143445-595e6a08`, 523 usable codes | 122 prepacks, 16 of 19 stores; loose 1,786; no order under 15 |
| 24-11 | `trousers-22stores-skuexcl-20261124` (plain swap, `--facilities zone --cap 3`) | trousers snapshot `BWV2-TROUSERS-20261124-123919-b8ad26c7`, 720 usable codes | 136 prepacks, 15 stores; loose 787; 4LTR0005 had no codes; 7 orders < 10 left |
| 23-11 | `trousers-8stores-skuexcl-20261123` (plain swap, `--facilities zone --cap 3`) | trousers snapshot `BWV2-TROUSERS-20261123-151808-92032556`, 770 usable codes | 50 prepacks, 7 stores; loose 475; 4LTR0005 had no codes left (used on 20-11); 3 orders < 10 left |
| 23-11 | `jeans-30stores-skuexcl-20261123` (engine rerun with the exclusion list; plain swap, `--facilities zone --cap 3`) | snapshot `BWV2-20261123-144412-1bad1cf4`, 1,117 usable codes (the earlier `Jeans30` workbook was un-registered as superseded) | 262 prepacks, 30 stores; loose 3,111; 3 orders < 10 left. **Lesson: when an engine run is replaced, un-register the swap workbook built on the old run before swapping the new one** |
| 23-11 | `jeans-30stores-20261123` (SUPERSEDED; swap after removing 125 exclusion-list SKUs at all stores, `remove_excluded_skus.py`; `--facilities zone --cap 3`) | snapshot `BWV2-20261123-144412-1bad1cf4`, 899 usable codes | 253 prepacks, 29 stores; loose 2,136; 7 orders < 10 left |
| 20-11 | jeans rough working (store name + SKU, 14 rows, `Last Prepacks left.xlsx` Sheet2) merged into the trousers workbook (`merge_jeans_rough_working.py`; second live pull 13:05 IST) | live codes minus register | 12 prepacks added (93 rows in total); 2 rows had no unused code (4JE138-04, 4JE0006-02) and were left out |
| 18-11 | all-fits gap-based allocation, 29 SKUs, 136 stores (`BOTTOMWEAR/JEANS allocation/Prepack all fits 2026-11-18/`) | same snapshot, used codes removed (incl. 9.1) | 1,133 prepacks, 122 stores, min 2 / max 3, breadth first (section 9.2) |

Per-run scripts (frozen copies of what produced those files, useful for diffing): `…/prepack-swap/prepack_swap*.py` in each folder above; their rules are the ones in section 3.
`run_prepack_swap.py` supersedes them: it reproduces the allocation of the north jeans and north trousers runs exactly (only the wording of three REMARK cells differs) and the 26-10 trousers run via the xlsx fallback.
For south runs the old scripts handed codes out in one sorted list across WH2+WH1; the generic script prefers the line's facility first — counts are identical, a few code-to-store pairs may differ.

---

## 14. End of a session

- Update `BOTTOMWEAR/STATE.md` (project rule: read first, rewrite last): objective, what was produced (paths), numbers, open decisions, exact next action. Keep long findings in files, link them.
- Append the new workbook to `CF/prepack_used_files.txt` (`--register`).
- Keep `*_before_<change>` copies of anything you replaced.
- Never claim a figure that was not read from a file in this session.
