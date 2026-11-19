# How to run the trousers allocation engine

> **SUPERSEDED for the run procedure (2026-10-16).**
> **[../HOW_TO_RUN_ALLOCATION.md](../HOW_TO_RUN_ALLOCATION.md) is the canonical runbook, and it
> covers BOTH jeans and trousers** — same engine, same notebook, only `BOTTOMWEAR_CATEGORY`
> changes. It carries the current config defaults (sale stock IN, `family_policy=PREFER`
> on both, minimum-15 on, `FIT_NEED` ranking), the branch-code validation step, and the
> standard summary via `summarise_run.py`.
>
> **This file is still worth reading** for the trousers-specific background: the fit and
> colour tables, the BELLBOTTOM supply ceiling, the chino hold, and the traps.


**Written:** 2026-10-01 · **Applies to:** `bottomwear_v2_engine.py` at commit `0d4b52f` onward.
Read `BOTTOMWEAR/STATE.md` first for current status; this file is the operating procedure.

---

## 0. Toolchain

Neither is on PATH. The terminal is **Windows PowerShell 5.1** — `&&` is a parse error; chain with `;`.

```powershell
cd "C:\KANISHK\BOTTOMWEAR\Code files"
$py = "C:\Users\Yash\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
```

---

## 1. Pull fresh data from Snowflake

```powershell
& $py extract_snapshot.py TROUSERS
```

`extract_trousers_snapshot.py` still works and does exactly this — it is now a thin shim over
`extract_snapshot.py`, which takes any registered category (`JEANS` included; jeans had no
standalone extractor before 2026-10-07 and could only be pulled by the production notebook, which
couples a Duo login to a full allocation).

**One connection attempt, no retry** (hard rule 1). A Duo push arrives during login — approve it on
the phone. A retry loop against an SSO/Duo login is how an account gets locked, so if it fails,
report the failure and stop; do not reconnect.

Takes ~1 minute. Writes an immutable, SHA-256-manifested snapshot to
`frozen_snapshots/BWV2-TROUSERS-<YYYYMMDD-HHMMSS>-<hash8>/` and prints the run id. **Copy that id —
every later command takes it.**

### Check the extraction before using it

The script prints a row count per source and warns about empty ones. Two to watch:

- **`mtd_target` is EMPTY on the 1st of the month.** Its query filters to the *current* month, so
  until that month's targets are loaded it returns 0 rows. Nothing gates this: the run still reports
  all gates PASS. The cost is that priority ranking loses a tiebreak: `CALCULATED_TARGET` goes NaN
  and the chain degrades to `BASE_STOCK`. Measured on 2026-09-30 data under the then-default
  `TOTAL_NEED`: **91 of 129 stores change rank, mean movement 1.5 places, max 7.** Under the
  `FIT_NEED` default (2026-10-05) the blast radius is **smaller**, because MTD target is now the
  *third* key — the fit's own need and then total need both rank ahead of it — so fewer contests
  ever reach it. Still not something to dispatch on: wait for the targets and re-extract.
- **Any other empty source** — stop and investigate. The engine will happily run on a hole.

---

## 2. Run the allocation

```powershell
& $py run_trousers_live.py <snapshot-id>
```

~8–17 minutes. This runs the **registered spec unmodified**. Use this script, not the others:

| Script | What it is |
|---|---|
| **`run_trousers_live.py`** | **The one to use.** Registered spec, no overrides. |
| `run_trousers_s24.py` | S2 harness — **hardcodes the BELLBOTTOM hold**, which is obsolete. |
| `run_trousers_s36.py` | S3.6 policy comparison — also hardcodes the BELLBOTTOM hold. |

Output: `outputs/trousers_live_<snapshot-id>[_ex<n>][_<tag>]/`, one CSV per governed dataset.

### Options

```powershell
--legacy=Trousers_        also write the eight V1-format operational files, into legacy/
--exclude=89,171,57       branch codes to hold out of THIS run
--exclude-file=<path>     same, one per line or comma-separated (for long lists)
--tag=<name>              suffix the output directory
```

Everything in one pass — allocation plus operational files — rather than two runs that could drift:

```powershell
& $py run_trousers_live.py <snapshot-id> --exclude=89,171,57 --legacy=Trousers_
```

### Before trusting the output

The script prints these; read them rather than skipping to the numbers.

1. **`All active fits have ideal-table coverage.`** A fit with no row in
   `OFFLINE_IDEAL_TROUSERS_V1` generates **zero need regardless of the spec**. That is how the
   missing BELLBOTTOM rows stayed invisible for weeks. If it warns, the run is incomplete.
2. **`=== EXCLUSIONS === asked N, applied N`** and `every requested branch was found and excluded`.
   A branch code that matches nothing is a typo, and it would otherwise look like success.
3. **`=== GATES === {'PASS': 34}`** with no FAIL rows. **Never bypass a gate to produce output**
   (hard rule 3).
4. With `--legacy`: `legacy contracts {'PASS': 10}` and `reconciliation: engine N | combined N |
   splits N | wms N` — all four must be the **same number**. The WMS order moves real stock.

---

## 3. Analyse

```powershell
& $py analyse_family_benefit.py <snapshot-id>[_ex<n>]    # colours per family, fit, size, benefit
& $py reconcile_wms_stores.py  <snapshot-id>             # why each store is absent from the WMS file
```

`reconcile_wms_stores.py` needs both `trousers_live_<id>/` and `trousers_legacy_<id>/`, so it applies
to runs made with the separate `write_trousers_legacy.py`. For a `--legacy` run the files are in
`<run>/legacy/` instead.

The line that matters in the reconciliation is **"No store was allocated stock that failed to reach
the WMS file."** Anything else means stock was allocated and then silently dropped.

---

## 4. Store exclusions are TEMPORARY

`--exclude` is a **run-scoped** list. It is not saved anywhere, not part of the spec, and does not
carry to the next run. Supplying it once does not exclude those stores tomorrow.

**The 25 codes used on 2026-10-01 were a one-off for that run** (Kanishk). Do not treat that list as
standing policy and do not copy it into a later run without asking.

There are two other, *permanent* exclusion mechanisms — do not confuse them with `--exclude`:

| Mechanism | Where | Nature |
|---|---|---|
| `--exclude=` | command line | **temporary**, this run only, `STORE_USER_EXCLUSION` |
| `HARDCODED_STORE_EXCLUSIONS` | `bottomwear_v2_engine.py` | permanent, A+B/closed stores, `STORE_HARDCODED_EXCLUSION` |
| `excluded_sku_prefixes` | `CategorySpec` | permanent, SKU-level (chinos `4LCH`/`4CH`), `SKU_PREFIX_BUSINESS_HOLD` |

All three land in `filter_audit` and in `store_dim.FILTER_REASON`, so any run can be asked which
stores were held out and why.

---

## 5. Current spec — what runs when you pass no overrides

```
family_policy              PREFER          family_intent_min_siblings  0
excluded_sku_prefixes      ("4LCH","4CH")  inactive_fits               ()  -- all 7 fits
status_rank                STORE REPEAT COMPLETION=0, FRESH=1, ONLINE NOOS=2, STORE REPEAT=3
```

BELLBOTTOM is **no longer held** — its ideal-table rows were added 2026-09-30 and confirmed in the
2026-10-01 pull.

---

## 6. Known structural limits — report them, do not treat them as engine faults

- **CARROT, LOOSE and BELLBOTTOM under-fill.** Their warehouse supply is far below their ideal mix.
  On 2026-10-01: CARROT 24.7%, LOOSE 14.0%, BELLBOTTOM 13.1%, while STRAIGHT/SLIM/BAGGY/CUSTOM all
  filled 100%. Essentially every unfilled option is `WINDOW_SIZE_STOCK_SHORTAGE` in those three.
  **This is a buying position, not an allocation defect.**
- **BELLBOTTOM is one style family (`4TR007`) with zero XXL nationally.** Passes 1 and 2 require a
  complete XS–XXL curve, so it can only ever allocate in the pooled pass. Its `META_MIX` is ~3.5× its
  supply share, so a low fill rate is the structural ceiling.
- **A handful of small, low-ranked stores receive nothing**, because their entire need sits in those
  three fits. **This was substantially addressed on 2026-10-05**: `priority_method` now defaults to
  `FIT_NEED`, which ranks stores *within each fit* on that fit's own need, so a store that is short
  of one minority fit is no longer buried by its small total need. Under the old `TOTAL_NEED`
  ranking the four stores with the highest CARROT need in the country each received zero. Still name
  the stores that end up with nothing (`analyse` + `store_dim`) rather than reporting a bare count —
  a genuine supply ceiling (BELLBOTTOM) will still leave stores empty, and that is a buying
  question, not a ranking one.

---

## 7. Jeans is a different path

**Do not run jeans with these scripts.** Jeans runs from the production notebook
`Bottomwear_Allocation_Engine_V2.ipynb`, which does extraction, snapshot, allocation and legacy
output in one place.

The notebook reads `BOTTOMWEAR_CATEGORY` (default `JEANS`), **but it does not pass `spec` to
`extract_sources` or `write_legacy_outputs`**, both of which default to `JEANS`. Setting that env var
to `TROUSERS` would therefore run the trousers engine against **jeans source queries** and write
**unprefixed, `Denims_`-labelled** legacy files that collide with a jeans run. Making the notebook
genuinely category-aware is S4.2; until then it is jeans-only.
