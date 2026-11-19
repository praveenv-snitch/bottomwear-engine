# Trousers V2 — gap analysis against the Jeans V2 engine

**Date:** 2026-09-22 · **Status:** analysis only, no code written.
**Sources read line by line:**
- `BOTTOMWEAR/Code files/Trousers allocation engine/Trousers_allocation_denimfest.ipynb` (36 cells, V1-generation notebook)
- `BOTTOMWEAR/Code files/bottomwear_v2_engine.py` (governed jeans V2 heuristic)
- `BOTTOMWEAR/Code files/bottomwear_v2_io.py` (extraction, snapshots, output contracts)
- `BOTTOMWEAR/Code files/Bottomwear dashboard/server_build.py` (`TROUSERS_FIT_MAP`)
- `BOTTOMWEAR/Code files/color_theory.md`

**Open input, not yet received:** Kanishk's revised trousers fit normalization. Everything below that
touches fit is written against the *current* six-fit trousers map and will need re-checking once the
new taxonomy lands.

---

## Part A — What Jeans V2 has that the trousers notebook does not

Grouped by kind. "Defect" = the trousers notebook is demonstrably wrong today, not merely older.

### A1. Governance / architecture (the whole V2 frame is missing)

| # | Gap | Trousers today | Jeans V2 |
|---|---|---|---|
| 1 | **Credentials in code** | Cell 1 hardcodes user + password + account | `snowflake_config.json` (git-ignored), `externalbrowser` SSO/Duo, one attempt no retry |
| 2 | **Pure engine module** | All logic inline in notebook cells; no importable, testable unit | `bottomwear_v2_engine.py` — pure dataframe transforms, never opens a connection, never writes |
| 3 | **Single governed extraction** | 8 ad-hoc `pd.read_sql` calls scattered through phases; SQL and business logic interleaved | `SOURCE_QUERIES` in the io module; one extraction, shared by deep copy |
| 4 | **Immutable frozen snapshots** | None — every rerun hits live Snowflake, runs are not reproducible | `save_frozen_snapshot` / `load_frozen_snapshot`, SHA-256 manifest, hash verified on load |
| 5 | **Source audit** | None | `build_source_audit` — row counts, distinct key counts, per-source hash, freshness/native-refresh timestamps |
| 6 | **Required-schema validation** | None; a renamed column fails deep in a loop | `validate_required_schema` — 11 sources × required columns, raises before any work |
| 7 | **Source-quality validation** | None | `validate_source_quality` |
| 8 | **Typed run config** | Module-level `SELECTED_STORES` / `SELECTED_CLUSTERS` globals, read via `globals().get()` in two places | frozen `RunConfig` dataclass, `.normalized()`, include/exclude across 8 dimensions |
| 9 | **Selector validation** | A typo'd branch code silently selects nothing | `validate_selector_matches` — an unmatched selector is a FAIL, not a silent empty run |
| 10 | **Governed rule registry** | Rules live only as literals inside SQL and Python | `build_governed_rules` — fit aliases, colour targets, store exclusions, all versioned by `RULE_VERSION` |
| 11 | **Hard validation gates** | None. The notebook writes output files unconditionally | `validate_result` — ~30 checks; official outputs blocked when any hard gate fails |
| 12 | **Stock conservation proof** | None | `STOCK_CONSERVATION` gate: start − allocated − end = 0 for every SKU×WH×size |
| 13 | **Decision-event log** | Nothing recorded per rejected candidate | `candidate_evaluations` — one row per SKU tested per need slot, with reason code, stock before/by size, required/by size, chosen window, ratio source, trim actions |
| 14 | **Stock ledger events** | None | `stock_ledger_events` / `_start` / `_end` |
| 15 | **Unit + contract test suite** | None | `test_bottomwear_v2.py` (36 KB) |
| 16 | **Synthetic-input rejection** | n/a | Production rejects synthetic input unless an explicit test-only flag is set |
| 17 | **Reconciliation & overview tables** | Ad-hoc `print()` block | `build_store_reconciliation`, `build_allocation_overview` |

### A2. Need model

| # | Gap | Trousers today | Jeans V2 |
|---|---|---|---|
| 18 | **Inventory-mix definition** | `INV_MIX` = *all* inventory + JIT units / store total. Counts cut-size and fragmented stock as if it satisfied the ideal | `FULL_OPTION_INV_MIX` = units belonging to **full-size options only** / store full-option total. A store full of broken curves correctly still shows need |
| 19 | **Need scale term** | `GREATEST(BASE_STOCK, TOTAL_CURRENT_INV)` — an overstocked store gets a *bigger* need multiplier | `BASE_STOCK` only |
| 20 | **Need denominator vs scope** | Need computed over the full estate, then the work queue is filtered — fill rate is understated whenever a store subset is selected | `scope_need` — operational `NEED` is 0 outside scope; estate figure preserved as `ESTATE_NEED` with `EXCLUSION_REASON`. (This was a V2 defect found and fixed 2026-09-10; do not re-introduce it.) |
| 21 | **Plus-size SKUs in the mix** | Plus SKUs are *not* excluded from need or the mix denominators, but the size universe for allocation is XS–XXL only — inconsistent | `~IS_PLUS_SIZE` filter on need, mixes, ratios and allocation; `NO_PLUS_SIZE_ALLOCATION` and `NO_PLUS_SIZE_FULL_OPTION_MIX_UNITS` gates |
| 22 | **Need grain uniqueness** | Not checked; a duplicate ideal row silently doubles need | `NEED_GRAIN_UNIQUE` gate on (branch, fit) |
| 23 | **Unmapped-fit handling** | `ELSE 'STRAIGHT FIT'` — every unrecognised fit is silently dumped into STRAIGHT, inflating it | Unmapped → `OTHERS`, quarantined from need and allocation, and every affected raw value is reported in `unmapped_fit_corrections` |
| 24 | **`ACTUAL_FULL_OPTIONS` is computed but unused** | Column carried into the work queue, never used in the need formula | n/a — V2 derives the full-option state properly via `store_sku_inventory` |

### A3. Store priority

| # | Gap | Trousers today | Jeans V2 |
|---|---|---|---|
| 25 | **Stores with no MTD target are silently dropped** | `INNER JOIN monthly_branch_targets` — a store with no target row disappears from the work queue with no record | Left join; `TARGET_STATUS` ∈ {VALID, MISSING, INVALID, ZERO}, store stays visible and rankable |
| 26 | **Priority key** | `DENSE_RANK` by (MTD target × cat mix) DESC, base stock DESC | Default `priority_method="TOTAL_NEED"` — rank by how far short of ideal the store is, target only as tiebreak (Kanishk's 2026-09-18 decision). `MTD_TARGET` method retained as an option |
| 27 | **Out-of-scope stores consume ranks** | Yes | Only in-scope stores are ranked |

### A4. Candidate pool and size curve

| # | Gap | Trousers today | Jeans V2 |
|---|---|---|---|
| 28 | **Pool built as a SQL cross join** | `wh CROSS JOIN stores` — one row per store × SKU × WH. Memory-heavy, and store eligibility is baked into SQL | Candidate stock is one row per SKU×WH; store-level eligibility resolved in-engine via `holdings` / `store_seen` sets, with reasons recorded |
| 29 | **Size-ratio denominator includes 3XL–8XL** | `store_fact_items_offline` maps sizes up to 8XL, and `PCT` is computed over **all** of them, but only XS–XXL ratios are consumed → ratios sum to <1 → systematic under-allocation absorbed by the shortfall patch | `build_size_ratios` filters to `SIZE_ORDER` **before** computing `TOTAL_FIT_UNITS`; PCT normalised over XS–XXL only |
| 30 | **Size ratios include plus SKUs and held fits** | No filter | `~IS_PLUS_SIZE` and `NORMALIZED_FIT.isin(ACTIVE_FIT_VALUES)` |
| 31 | **Size-window preference order** | Loop 2 picks the window by `sort(key=(len(window), Σ ratio), reverse=True)` — widest, then highest ratio coverage | Fixed approved preference list: 6-size → XS-XL → S-XXL → **S-M-L-XL → M-L-XL-XXL → XS-S-M-L**. The 4-size order is an explicit business decision by Kanishk (2026-09-18), not derived from weights |
| 32 | **Approved-window enforcement** | None | `APPROVED_SIZE_WINDOW_ONLY` and `WINDOW_SIZE_COMPLIANCE` gates (every size in the chosen window must get ≥1 unit) |
| 33 | **Depth fallback** | None — a slot that cannot make its depth is simply unfilled | `DEPTH_FALLBACK = {24:18, 18:15, 15:12}`, applied **only** to slots whose failure was depth-only, after all normal passes, with a full `depth_fallback_audit` and the `NORMAL_DEPTH_UNCHANGED` / `DEPTH_FALLBACK_HIERARCHY` gates |
| 34 | **Colour guardrail** | None | Soft guardrail — colour never hard-blocks a candidate; it is a tiebreak on (range breach, distance to target). Enforced by the `COLOUR_NEVER_HARD_BLOCKS` gate, plus `colour_scorecard` and company/cluster/fit rollups. **See Part B — the jeans targets are denim-specific and must not be copied.** |
| 35 | **Candidate tiebreak determinism** | `sort_values(['STATUS_RANK','WH_STOCK','LIVE_DATE'])` then `.iterrows()` — ties resolved by dataframe order | Fully deterministic composite sort: (status rank, colour score, residual, live-date-desc, SKU) |
| 36 | **`Fresh` / `Store Repeat` classification** | Derived in SQL from whether the store row exists in `offline_master` | Derived in-engine from `store_seen`, so it is auditable and cannot drift from the pool query |

### A5. Defects specific to the trousers notebook (fix, don't port)

| # | Defect | Evidence |
|---|---|---|
| 37 | **Loop 1 permanently bans a SKU from a store on a core-size failure.** When a split exists but misses S/M/L/XL, the code does `store_sku_success.add((store, sku))` — marking a *failure* as a success. That SKU is then invisible to Loop 2 for that store, even though a relaxed window might have worked | Cell 21, `try_allocate` |
| 38 | **Delivery-schedule filter is dead code.** The whole rulebook computation runs, then the last line of Cell 5 is `schedule_excluded_stores = set()` | Cell 5, final line |
| 39 | **Two divergent hardcoded store-exclusion lists.** Pool SQL excludes `98,76,94,120,123,139`; Cell 17 excludes those plus `133,157,155,154,146,104` | Cell 11 vs Cell 17 |
| 40 | **Dashboard `residual` is always empty.** Cell 33 reads `global_ledger_remaining`, which is never assigned anywhere (the variable is `global_ledger`) | line 1744 of the extracted source |
| 41 | **Dashboard `mapping[].size` is always `""`.** `r.get('Size', '')`; the column is `SIZE` | line 1721 |
| 42 | **Dashboard `mapping[].cluster` / `.poc` are always `""`.** `mapped_df`'s `final_cols` never includes `CLUSTER` / `CLUSTER_POC` | Cell 29 `final_cols` vs Cell 33 |
| 43 | **WMS output can be physically infeasible.** In the SOUTH branch, if WH2 is short, the remaining qty is written against WH1 **without checking WH1 has it** — the row ships on paper only | Cell 29, `else: inv2 = ...; new_row['Allocated_Qty'] = alloc_qty` |
| 44 | **WMS facility comment contradicts the code.** Comment says "SOUTH → SAPL-WH1 (primary), SAPL-WH2 (overflow)"; code tries WH2 then WH1. The *code* matches jeans V2's `WAREHOUSE_FACILITIES`; the comment is wrong | Cell 29 header vs body |
| 45 | **Whole-notebook `try/except Exception: print(e)` blocks** around WMS mapping, order generation and download. A failure prints and the run continues, producing a partial output set that looks successful | Cells 29, 31, 35 |
| 46 | **`SELECTED_STORES` ships with 30 branch codes hardcoded in the committed notebook** | Cell 3 |
| 47 | **Unfulfilled reasons are effectively three generic labels** — "No more eligible SKUs", "Insufficient Depth", "Inventory too fragmented", plus the mislabelled core-size rows | Cell 25 |

### A6. WMS / output contract

| # | Gap | Trousers today | Jeans V2 |
|---|---|---|---|
| 48 | **WMS feasibility as a hard gate** | Not checked | `map_wms_feasibility` splits every planned unit into `wms_mapping` (feasible) vs `wms_blocked` with reason codes (`WMS_STORE_CODE_UNMAPPED`, `WMS_FACILITY_UNMAPPED`, `WMS_ITEM_CODE_UNMAPPED`, `WMS_COST_PRICE_MISSING`, `WMS_FACILITY_INVENTORY_SHORTFALL`). `WMS_100_PERCENT_FEASIBLE` is a hard production gate |
| 49 | **WMS reconciliation** | None | `WMS_PLANNED_RECONCILIATION`: planned = feasible + blocked |
| 50 | **Terminal reason coverage** | No guarantee | `TERMINAL_REASON_COVERAGE` gate — every unfilled slot needs a ranked `PRIMARY_REASON` *and* at least one contributing reason; `INELIGIBLE_PRECEDENCE` picks the terminal one |
| 51 | **Store/fit need reconciliation** | None | `STORE_FIT_NEED_RECONCILIATION`: need = allocated + unfilled at (branch, fit) |
| 52 | **Dataset bundle export** | 7 loose CSV/XLSX writes | `export_dataset_bundle` + `validate_legacy_contracts` — the legacy V1-format files are produced *from* the governed datasets and contract-checked |

---

## Part B — Trousers-specific things that must be preserved in V2

These are the things a copy-paste of the jeans engine would silently break.

1. **Category keys differ per source, including casing.**
   - `OFFLINE_MASTER.NEW_CATEGORY = 'TROUSERS'`
   - `METAFIELDS_DATA.CATEGORY = 'TROUSERS'`
   - `AV_MASTER_HTMBASE.category = 'Trousers'` — **mixed case in the existing query**; jeans V2 uses `UPPER(CATEGORY) = 'JEANS'`. Normalise, don't copy the literal.
   - `STORE_CATEGORY_DELTA.CATEGORY` is used in jeans V2's `build_dimensions` to pick the store attribute rows — must become the trousers value.

2. **Ideal table is `OFFLINE_IDEAL_TROUSERS_V1`, not a V2 table.**
   Jeans moved to `GS__IDEAL_JEANS_V2`. **Open question for Kanishk: is there a `GS__IDEAL_TROUSERS_V2`?**
   If not, trousers V2 runs the V2 *engine* against a V1-shaped ideal, and the fit taxonomy in that
   table constrains what normalization can produce.

3. **`OFFLINE_IDEAL_TROUSERS_V1."JEANS OPTIONS"` holds the trousers MOC** despite the column name
   (confirmed by Kanishk, recorded in STATE.md). Trousers has *full* MOC coverage; jeans has three
   gaps. Do not "fix" the column name.

4. **Trousers fit taxonomy is its own universe.** Current map:
   `BAGGY` (BAGGY, BELLBOTTOM) · `CARROT` (CARROT, BALLOON) · `CUSTOM` (CUSTOM, CUSTOM REGULAR, CUSTOM STRAIGHT) · `LOOSE` (LOOSE, WIDE, WIDE LEG) · `SLIM` · `STRAIGHT` (COMFORT, REGULAR, RELAXED, STRAIGHT).
   - **`CUSTOM FIT` has no jeans equivalent at all** — this is exactly why the IST engine was scoped
     jeans-only (STATE.md: `legacy_v1_fit` has no mapping for CUSTOM FIT).
   - Jeans-only fits absent from trousers: `BOOTCUT`, `SKINNY`, `FLARED`, `BARREL`.
   - `BELLBOTTOM` → `BAGGY` and `WIDE LEG` → `LOOSE` are **trousers-specific**; jeans V2 maps
     `WIDE LEG` → `BAGGY`. Same raw string, different destination per category.
   - **`BARREL`'s business hold is a jeans decision.** Trousers has no `BARREL`; `INACTIVE_FITS` must
     be per-category, not a module constant.
   - The `ELSE 'STRAIGHT FIT'` catch-all is deliberate in the dashboard for continuity. In V2 it should
     become `OTHERS` + quarantine + audit, but that **will move volume out of STRAIGHT** — expect and
     explain the shift rather than treat it as a regression.
   - *All of the above is superseded by Kanishk's revised normalization, still to be supplied.*

5. **Colour targets are denim-specific and must not be reused.** `color_theory.md` is titled
   "Colour Assortment Guardrail for Full-Size **Denim** Allocation" and sets Blue 65% / Grey 20% /
   Black 10% / White 2% / Others 3%. Trousers' real palette (black, khaki, beige, olive, navy, grey)
   would be crushed into "Others" at a 3% target. Options: (a) new trousers `COLOUR_RULES` +
   `COLOUR_ALIASES` from Kanishk, or (b) run trousers with `enable_colour_guardrail=False` until
   targets exist. **Do not ship trousers with denim targets.** Note `COLOUR_TARGETS_SUM_TO_ONE` is a
   gate, so any new table must sum to 1.

6. **Size code mapping is identical** — 28/30/32/34/36/38 → XS/S/M/L/XL/XXL. Trousers additionally
   maps 40–50 → 3XL–8XL in the sales query; keep the extra mappings for reporting but exclude them
   from the ratio denominator (gap #29).

7. **Plus-size prefix list is shared** (`4MBG, 4BRN, 4BPL, 4BTR, 4BCH, 4BJE, 4BJK, 4BSW, 4BHD, 4BOS,
   4BSHS, 4BSFS, 4BSH, 4BBL, 4BCA, 4BSWT, 4BCD, 4BJO`) and appears in both notebooks with the same
   3XL–6XL ≥3 rule. Keep it in one place, not two.

8. **Output naming and dashboard contract.**
   - Files: `trousers_allocation_loop1_only.csv`, `trousers_allocation_loop1_and_loop2.csv`,
     `trousers_global_ledger_remaining.csv`, `trousers_store_level_fulfillment.csv`,
     `trousers_sku_allocation_by_warehouse.xlsx`, `trousers_store_allocation_splits.xlsx`,
     `trousers_unfulfilled_reasons.csv`.
   - Cluster label prefix `Trousers_`; `Store wise mapping - Trousers_… `, `wms_format - Trousers_… `.
   - Dashboard: `allocation_data_trousers.js`, writing `window.ALLOCATION_DATA["trousers"]`, and
     `"category": "TROUSERS"` in the payload. The dashboard's trousers tab reads these keys.

9. **Warehouse / facility routing is the same** (NORTH → `SAPL-NORTH-TAURU`; SOUTH → `SAPL-WH2` then
   `SAPL-WH1`) and the `BDAY_SALE` / `EOSS` allocation-status exclusion is the same. Reuse, don't
   re-derive.

10. **`MP`-prefixed SKUs are excluded** in both. Same rule.

11. **Depth values seen in production are 24 / 18 / 15** — the jeans `DEPTH_FALLBACK` chain
    `{24:18, 18:15, 15:12}` is likely valid for trousers, but **confirm against the trousers ideal
    table's own `DEPTH` distribution before reusing it.**

---

## Part C — Colour-family (style-family) allocation: design options

**Requirement.** When a style is picked for a store, send its whole colour family. `4CH024` is the
style; `4CH024-01 / -02 / -03` are the three colour SKU groups.

### C1. The key is already derivable
`SKU_GROUP` is `<STYLE><-><COLOUR_SEQ>`, e.g. `4JE149-02`. `STYLE_FAMILY` = everything before the
final `-<digits>`. This needs to become a first-class column on `sku_dim`, derived once and audited
(some SKU groups may not match the pattern — those become a family of one, and the count must be
reported, never guessed).

### C2. What the real data says (measured, jeans run `BWV2-20260918-173502-817ef327`)

- Warehouse pool: **1,261 SKU groups across 514 style families.**
  - 206 families (40%) are single-colour.
  - 308 (60%) are multi-colour: 115 have 2 colours, 79 have 3, 42 have 4, 35 have 5, 21 have 6,
    10 have 7, 5 have 8, 1 has 9.
- Allocated: **993 options across 696 (store × family) pairs.**
  - **522 of those 696 pairs (75%) received exactly one colour.**
  - 99 got 2, 52 got 3, 7 got 4, 11 got 5, 1 got 6, 4 got 7.

**Read this carefully before designing.** A hard "all-or-nothing family" rule would change the
outcome for three quarters of everything the engine currently does. Most of those 522 are single-colour
picks out of multi-colour families — each one would either have to pull in siblings it has no need
for, or be dropped entirely. This is not a tweak; it is a different objective function.

### C3. The four cases you named, and what each costs

| Case | Situation | Consequence of a hard rule |
|---|---|---|
| 1 | Store needs 1 option, family has 3 colours | Over-allocate by 2 options (≈2 × depth units, so 30–48 extra units) against an ideal that did not ask for them, **or** skip the family |
| 2 | Store needs 3 options, family has 1 colour | No change — need is met from other families |
| 3 | Store needs 3, family has 3, but only 2 have a feasible size curve | All-or-nothing ⇒ allocate 0 and fall through to another family, losing 2 good options |
| 4 | Two stores both want the same family, stock covers one full set | The first store by rank takes all 3; the second gets none. Under today's rule both would get 1–2 |

Also worth naming: (5) a colour already at the store — the family is "incomplete" through no fault of
the allocation; (6) colour-guardrail interaction — forcing 3 colours of one family can push a store's
colour mix out of range, and the guardrail is soft so it cannot stop it.

### C4. My recommendation — a graded family rule, not a hard one

Do **not** make family completeness a feasibility constraint. Make it a **scoring and packaging**
concept layered on the existing slot mechanism, in three parts:

**(a) Family as the unit of selection, colours as the unit of fulfilment.**
When a need slot picks a candidate, evaluate the *family*: compute the feasible size curve for every
sibling in that family at that store, in one go. Let `k_feasible` = siblings that pass, and
`k_wanted` = min(remaining need for that store-fit, `k_feasible`, `FAMILY_MAX`). Allocate `k_wanted`
siblings together and consume `k_wanted` slots. This alone lifts the median family coverage a long
way without ever over-allocating.

**(b) A family-completeness bonus in the candidate sort, above colour and below status.**
Today's key is `(status_rank, colour_score, residual, live_date_desc, sku)`. Insert a
`family_completion_score` — prefer a family where more siblings are jointly feasible, and strongly
prefer a family the store already partly holds (finishing an existing family is cheaper and more
visually coherent in-store than starting a new one). This is a soft preference: it changes *which*
family is chosen, never whether an option is allowed.

**(c) A `FAMILY_MIN_COLOURS` policy knob, enforced only where it is free.**
A rule like "never send exactly 1 colour of a family when ≥2 are feasible and the store has the need"
captures most of the merchandising intent at near-zero cost, because it only binds when the extra
option was going to be allocated to *something* anyway. Make it config (`family_policy` ∈
`OFF | PREFER | MIN_TWO | STRICT`) so you can run all four against one frozen snapshot and compare
fill rate, unit count, and colour-mix breach before committing.

**Why not strict all-or-nothing:** given C2, it converts a 75%-of-pairs single-colour outcome into
either a large unplanned unit increase or a large fill-rate drop, and it makes case 3 (partial size
feasibility) actively destructive. Strict should exist as a mode for measurement, not as the default.

### C5. Things that have to be decided before any of this is coded

1. **Does "colour family" mean the SKU-group prefix, or a merchandising style ID that exists in a
   source table?** The prefix is inferable today; a real style column would be safer. Is there one in
   `METAFIELDS_DATA` or `AV_MASTER_HTMBASE`?
2. **Does the family rule apply within a fit only?** Siblings of one style should share a fit, but
   that must be *verified*, not assumed — if two siblings normalise to different fits, they belong to
   different need pools and the rule breaks. Add a `FAMILY_FIT_CONFLICT` audit.
3. **Does a colour already at the store count toward family completeness?** (i.e. store has `-01`,
   warehouse has `-02`/`-03` — is that family "complete" if we send 2?)
4. **Does the family rule outrank store priority?** Case 4 is a fairness question: a strict rule makes
   rank-1 stores take whole families and starves the tail.
5. **Depth per colour.** Is each sibling allocated at full store depth (3 × 24 = 72 units for one
   style at one store), or is depth shared across the family? This is the single biggest driver of the
   unit-count impact and is a merchandising decision, not a technical one.
6. **Do trousers' colour-guardrail targets (once they exist) get evaluated before or after the family
   rule?** They interact.

### C6. Gates this feature would need

- `FAMILY_KEY_DERIVATION_COVERAGE` — % of SKU groups whose family key parsed; unparsed ones reported.
- `FAMILY_FIT_CONSISTENCY` — no family spans more than one normalized fit (or the exceptions are listed).
- `FAMILY_POLICY_RESPECTED` — under `MIN_TWO`/`STRICT`, no allocation violates the configured minimum.
- `FAMILY_NO_OVER_ALLOCATION` — allocated options at a store-fit never exceed `NEED` (the family rule
  must not become a back door around the need model).

---

## Suggested order of work

1. Receive Kanishk's revised trousers fit normalization; settle Part B items 2, 4, 5 and the Part C5
   questions.
2. Generalise the jeans V2 engine to be category-parameterised (category keys, ideal table, fit map,
   inactive fits, colour rules, output prefixes) rather than forking it. A fork doubles every future
   fix.
3. Port trousers onto that engine with the colour guardrail off, reach gate-green, and compare against
   a V1 trousers run on the same frozen snapshot.
4. Add the family policy behind a config flag; measure all four modes on one snapshot.
5. Trousers colour targets, if and when the business supplies them.

**Recommendation on #2:** parameterise, do not fork. Nearly every A-section gap is category-neutral
governance; only Part B is genuinely trousers-shaped, and all of it fits behind a `CategorySpec`-style
object — which the dashboard's `server_build.py` already proves works for exactly this two-category
problem.
