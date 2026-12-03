# How to run an allocation — JEANS or TROUSERS

**The canonical runbook for both categories.** One engine, one notebook, one procedure;
only `BOTTOMWEAR_CATEGORY` changes. Supersedes the category-specific instructions in
`Trousers allocation engine/HOW_TO_RUN_TROUSERS.md`, which is kept for its trousers
background and its traps.

`$py` is the pinned interpreter — see [[toolchain-paths]]. The terminal is PowerShell 5.1:
chain with `;`, never `&&`.

---

## The four steps, in order

### 1. Validate the branch codes FIRST — before any Duo login

An unmatched selector raises and aborts the run, and the extraction is one-shot and
Duo-gated. Catching a typo here costs nothing; catching it after extraction costs a
login. This is a read-only check against the newest snapshot already on disk.

```powershell
& $py -c "
import sys,pathlib,collections,json; sys.path.insert(0,'.')
from bottomwear_v2_io import load_frozen_snapshot
from bottomwear_v2_engine import normalize_branch, HARDCODED_STORE_EXCLUSIONS
raw='106,82,152'.split(',')                       # <-- paste the list here
want=[normalize_branch(x.strip()) for x in raw]; uniq=list(dict.fromkeys(want))
print('given',len(want),'| unique',len(uniq),'| dupes',[k for k,v in collections.Counter(want).items() if v>1] or 'none')
s,_=load_frozen_snapshot(pathlib.Path('frozen_snapshots')/'<newest-snapshot>')
d=s['store_category_delta'].copy(); d['B']=d['BRANCH_CODE'].map(normalize_branch)
i=s['offline_ideal'].copy(); i['B']=i['BRANCH_CODE'].map(normalize_branch)
known=set(d['B']); ideal=set(i['B']); z=d.drop_duplicates('B').set_index('B')['ZONE'].to_dict()
print('NOT in universe   :',[b for b in uniq if b not in known] or 'none')
print('NO ideal-table row:',[b for b in uniq if b not in ideal] or 'none')
print('HARDCODED EXCLUDED:',[b for b in uniq if b in set(map(str,HARDCODED_STORE_EXCLUSIONS))] or 'none')
print('zones             :',dict(collections.Counter(str(z.get(b,'?')) for b in uniq)))
print('bad zone          :',[b for b in uniq if str(z.get(b,'')).upper() not in ('NORTH','SOUTH')] or 'none')
print(json.dumps(uniq))
"
```

Report **duplicates, unknown codes, hard-coded exclusions, and any store whose ZONE is
not NORTH/SOUTH** (those are ineligible and will receive nothing — the Dimapur failure).
Paste the printed JSON list straight into step 3.

### 2. Extract live data

```powershell
& $py extract_snapshot.py JEANS        # or TROUSERS
```

**One connection attempt, no retry** (hard rule 1). A Duo push arrives during login —
approve it on the phone. If it times out, the operator may ask for another attempt; that
is a fresh deliberate action, not an automatic retry loop. Never loop.

Takes ~1 minute. Prints the run id and warns if `metafields.COLOR` or
`base_product.L1_CATEGORY` is missing. **Check `mtd_target` is not 0 rows** — it is empty
on the 1st of the month and that silently degrades the priority tiebreak.

### 3. Run the allocation

```powershell
$env:BOTTOMWEAR_CATEGORY     = "JEANS"          # or TROUSERS
$env:BOTTOMWEAR_INPUT_MODE   = "SNAPSHOT"
$env:BOTTOMWEAR_SNAPSHOT_DIR = "frozen_snapshots/<run-id-from-step-2>"
$env:BOTTOMWEAR_OUTPUT_DIR   = "outputs/<category>-<n>stores-<yyyymmdd>"
$env:BOTTOMWEAR_BUILD_WORKBOOK = "false"
$env:BOTTOMWEAR_INCLUDE_JSON = '{"branch_code":["106","82","152"]}'
& $py execute_notebook.py Bottomwear_Allocation_Engine_V2.ipynb $env:BOTTOMWEAR_OUTPUT_DIR/executed.ipynb
```

Takes 1–5 minutes depending on store count. **`BUILD_WORKBOOK=false` still writes
`v2_workbook_bundle.json`**, which step 5 needs.

### 4. Verify, then summarise

```powershell
& $py verify_wms_store_names.py <snapshot-id> --order="outputs/<dir>/wms_format - ....csv"
& $py summarise_run.py outputs/<dir>
```

`verify_wms_store_names.py` proves every emitted `Store Name` resolves to exactly one
Unicommerce store. `summarise_run.py` prints the standard summary — see below.

---

## Focused replenishment (RPL) run — a separate run, not part of the fresh notebook

Built 2026-10-26 ([design](2026-10-26-focused-replenishment-design.md),
[[replenishment-decisions]]). A run is **either** FRESH (the steps above) **or** RPL. RPL tops up every
store × SKU that is **cut size** at the store (fails the dashboard full-size test: ≥3 of S/M/L/XL and ≥4
of 6 sizes, physical + JIT), holds **1–18 units** (inventory + JIT), **has sold at that store before**,
and sits in a store-fit with **NEED > 0**. It fills to the store-fit ideal depth on an approved size
window, using fresh's passes (own-zone 6-size, other-zone 6-size, pooled any window, fallback 1, fallback 2), run
for one store at a time (STORE_FIRST). At depth ≥ 15, a size the warehouse is short of is sent as far as stock
allows, so the store can end up to 3 under depth. Depth can step down twice (24→18→15, 18→15→12), and nothing is sent if the window can't be
completed. **The 15-unit store × facility minimum applies (since 2026-11-02)**, using fresh's trim/top-up rule (audit in
`rpl_wms_minimum_order_audit.csv`; `--no-facility-minimum` turns it off). Size windows can be dropped for one run with
`--exclude-windows M-L-XL-XXL,XS-S-M-L`. `ORDER_TYPE = RPL`. The store's total after the top-up is capped at
depth. Sends are trimmed from sizes the store already holds first, and a missing size is never cut below
min(planned, 2). Options that stay over because of held stock are marked `CAP_LIMITED`.

Steps 1 and 2 are the same as above (validate codes, `extract_snapshot.py JEANS`). Then:

```powershell
& $py run_rpl.py --snapshot frozen_snapshots/<run-id-from-step-2> --category JEANS
# optional: --include-json '{"branch_code":["106","82"]}'   (same format as BOTTOMWEAR_INCLUDE_JSON)
& $py verify_wms_store_names.py <run-id> "--order=outputs/rpl-jeans-<stamp>/wms_format - RPL JEANS - <date>.csv"
```

`run_rpl.py` prints the gates and the summary itself (`summarise_run.py` is fresh-only). Output
folder `outputs/rpl-<category>-<stamp>/`: `wms_format - RPL …csv` (**written only when every gate
passes**), `Store wise mapping - RPL …csv`, `rpl_topups.csv` (held / target / sent per size, score, rank),
`rpl_unfilled.csv`, `rpl_candidates.csv` (every 1–18-held row, with the reason it was ineligible),
`rpl_validation.csv`, `rpl_run_metadata.json`.

**Priority between stores wanting the same SKU:** fewest held units first (buckets 1–4 / 5–8 / 9–12 / 13–18), then 50/50 store-fit NEED (fresh formula) and lifetime
units of the SKU sold at the store, each as a percentile among the stores competing for that SKU.
Recent velocity (0.60·7D/7 + 0.25·15D/15 + 0.15·30D/30) is only the first tiebreak.

**Reading the unfilled reasons:** `RPL_STOCK_TAKEN_BY_HIGHER_PRIORITY_STORE` means the warehouse had
enough for this store, but a higher-ranked store took it first. `INSUFFICIENT_DEPTH_AFTER_FALLBACK`
means every window size exists but not in enough units, even at the lowest depth on the ladder.
`WINDOW_SIZE_STOCK_SHORTAGE` means a size is missing from both the store and the warehouse.

**Running FRESH after RPL:** the two runs don't share a ledger. Run FRESH on an extraction taken
after the RPL order is in WMS. (An opt-in "deduct a prior RPL output" switch for FRESH is agreed
but **not built yet**.)

---

## Run configuration — the current defaults

**All of these are already the defaults. Do not set them unless deviating.** When an
operator asks for "sale stock included, family policy prefer, min 15 on", that is the
default state — say so rather than passing redundant config.

| setting | default | how to change |
|---|---|---|
| `priority_method` | `FIT_NEED` — stores ranked within each fit on that fit's own need | `RunConfig(priority_method=...)` |
| `family_policy` | `PREFER` — **both** categories | spec field |
| `minimum_facility_order_units` | **15** (`0` disables) | spec field |
| sale stock (BDAY SALE / EOSS) | **INCLUDED** | `$env:BOTTOMWEAR_EXCLUDE_SALE_STOCK="true"` |
| chinos (`4LCH`,`4CH`) | **excluded, trousers only** | `spec.excluded_sku_prefixes` |
| plus sizes, marketplace | always excluded | — |
| **short-window depth cap** | **ON** — a four-size window at depth 18 or 24 ships **15** (jeans) / **12** (trousers) | `spec.short_window_depth_cap` (`{}` disables) |
| **size-window selection** | all six approved windows | `RunConfig(included_windows=[...])` / `excluded_windows=[...]` |
| **in-engine prepack swap** | **OFF** | `RunConfig(enable_prepack_swap=True)` |

### Short-window depth cap (2026-12-01)

When the size curve falls through to a **four-size** window — `S-M-L-XL`,
`M-L-XL-XXL` or `XS-S-M-L` — a store whose ideal depth is 18 or 24 is served at 15
(jeans) or 12 (trousers) instead. Wider windows are unaffected: a store that can take 18
across six sizes still gets 18. The reduction is audited per option in
`allocation_options.SHORT_WINDOW_DEPTH_DELTA` and summarised in
`metrics.options_capped_by_short_window` / `units_removed_by_short_window_cap`.

**Fresh engine only.** `bottomwear_rpl_engine.py` shares `build_size_curve` but passes no
cap, so replenishment keeps the old rule.

**Expect the four-size share of a run to rise.** A lower depth is easier to fill, so
options that previously failed every window now land on four sizes. Nobody has measured
the size of that shift on real data yet — do it on a dry run before trusting the mix.

### Size-window selection (2026-12-01)

```powershell
# Allocate on the six-size and S-M-L-XL windows only
RunConfig(category="JEANS", included_windows=["XS-S-M-L-XL-XXL","S-M-L-XL"])
# Or leave specific windows out, as RPL's --exclude-windows already does
RunConfig(category="JEANS", excluded_windows=["M-L-XL-XXL","XS-S-M-L"])
```

An allowlist empty means all six. The denylist applies after it. An unknown key, or a
selection that leaves no window, **raises** rather than quietly allocating nothing. The
try-order inside the approved list never changes — a run picks *which* windows, not the
order. Excluding `XS-S-M-L-XL-XXL` correctly stops loop 1 allocating at all, since loop 1
is six-size only. Gate: `NO_EXCLUDED_SIZE_WINDOW`.

### In-engine prepack swap (2026-12-01)

Runs inside `enrich_result`, **after WMS mapping and before the 15-unit facility
minimum**, so the minimum is applied once the packs are out. Same rules as
`run_prepack_swap.py`: 1 pack = 6 units S1 M2 L2 XL1, closest multiple of 6 with ties
**up**, cap 3 per SKU per store, XS/XXL never removed, short stock served in `TARGET_RANK`
order, cp = SP × 6.

```powershell
RunConfig(category="JEANS", enable_prepack_swap=True, prepack_cap=3,
          prepack_facilities=["SAPL-NORTH-TAURU"],
          prepack_code_last_used={"PP123-4BJE1234-01-SET": "2026-11-28T16:40:00+05:30"},
          prepack_reuse_hours=24)
```

`cp` per pack is the **same SP the loose order uses** — cost price, ×1.25 for a FOCO
store, the value in the `wms_format` SP column — multiplied by 6.

**Code reuse: the fresh inventory pull decides, not the register.** A code handed out two
or three days ago that still shows `INVENTORY = 1` today was never actually dispatched,
so it goes back in the pool. The register still records every code (each emitted pack row
carries `USED_AT`); what it does not do is veto one.

- `prepack_code_last_used` is `{code: timestamp}` and is the normal path. A code is held
  back only if it was handed out within `prepack_reuse_hours` (**default 24**) — the
  margin for an order placed too recently for the pull to show it.
- A timestamp that will not parse is treated as "just used". Reusing a box that may
  already be on a truck is the expensive mistake, so the failure is one-sided on purpose.
- `prepack_used_codes` is still there as an **unconditional** blocklist for codes you know
  are dispatched whatever the pull says. Empty by default; prefer the timestamped register.
- Watch `prepack_codes_held_back_recent`, `prepack_codes_blocklisted` and
  `prepack_codes_reused_still_in_stock` in the run metrics.
- The engine does no file I/O — the caller reads `prepack_used_files.txt` and passes the
  codes and dates in.

**Packs never enter `wms_format`.** They are emitted as `prepack_allocation` (plus
`prepack_line_audit`, `prepack_sku_stock`), which reach the workbook bundle as their own
sheets. The WMS file keeps only the loose rows — the same contract as `- ex-prepack.csv`.

**The 15-unit minimum counts LOOSE units only.** Pack units have no role in the unit
total: 15 or more loose units from a warehouse is fine whatever is also packed, and fewer
is trimmed or topped up whatever is also packed. Packs are indivisible and are never
trimmed. Where packs *do* count is the **size** test — a trim checks window survival
against the four sizes the pack delivers, so it stays Case 1 and does not cascade.
**Consequence to expect:** a line whose whole core went into packs leaves only XS and XXL
loose, which is under the floor, so those edges are trimmed. The store still receives the
pack.

**Do not swap a run both ways.** `run_prepack_swap.py` still works on an already-written
run and shares the same register; using both on one run double-allocates codes.

### Optional filters

```powershell
# Only one product tier (luxe / plus / core / Snitch / long_tail)
$env:BOTTOMWEAR_INCLUDE_JSON = '{"branch_code":[...],"l1_category":["luxe"]}'
```

**A tier-filtered run narrows SUPPLY, not NEED.** It carries the category's whole need and
reports most of it `WINDOW_SIZE_STOCK_SHORTAGE`. **Read the allocated side only; fill% and
unfilled reasons are meaningless for such a run** — say this explicitly when reporting one.

---

## The summary to give back

`summarise_run.py` prints all of it. Report these sections, in this order:

1. **Headline** — gates, need → allocated, units, stores, fill %, order lines, facility
   orders below 15, store-name resolution. State plainly that totals reconcile.
2. **Fit-wise fill** — need / allocated / unfilled / fill % per fit.
3. **Stores** — units and lines per store.
4. **Size windows** — how many options got the full XS–XXL curve vs a relaxed one.
5. **Allocation status** — FRESH / STORE REPEAT COMPLETION / STORE REPEAT.
6. **Facility minimum (15)** — by ACTION, and iterations to settle.
7. **Colour families** — store now → allocated → **post-allocation** vs target.
8. **Unfilled reasons.**

### How to read it — these are the recurring mistakes

- **Colour: always report the POST-ALLOCATION store mix against target**, never the
  allocated mix alone. The guardrail scores where the candidate *leaves* the store. See
  [[bottomwear-colour-guardrail-reading]].
- **A low fill % is usually a few fits, not a broad failure.** Name them. Jeans loses
  **BOOTCUT** (missing XS/S — 0.3% of its stock is S); trousers loses **LOOSE / CARROT /
  BELLBOTTOM** (missing XXL). Both are buy-side, reproduced across many runs.
- **Minimum-15 cost scales with how narrow the run is** — ~1–4% of units on a normal run,
  but ~30% on a tier-filtered one, because narrow runs make small orders and small orders
  are what the rule deletes. The **cascade** (orphaned siblings pulled from other
  facilities) is usually the larger half.
- **Flag stores that received nothing**, with the reason. A requested store missing from
  the order is the thing an operator most needs told.
- **`family_fit_unreviewed > 0`** means multi-fit families await a ruling — currently 5 on
  trousers, 0 on jeans. Non-blocking, worth a line.

---

## Hard rules that bite here

- **Snowflake: read-only, ONE attempt, no retry, `externalbrowser` SSO/Duo.** A retry loop
  is how an account gets locked.
- **A failing gate blocks operational output.** Never bypass one to produce a file.
- **Snapshots are immutable** and SHA-256 manifest validated; the loader raises on
  mismatch. The run refuses a snapshot extracted for a different category.
- **Notebooks are generated, never hand-edited** — change `generate_v2_notebooks.py` and
  regenerate.
- **An emitted dataset with no rows is an EMPTY FILE with no header.** `pd.read_csv` raises
  `EmptyDataError`; any reader must tolerate it.
