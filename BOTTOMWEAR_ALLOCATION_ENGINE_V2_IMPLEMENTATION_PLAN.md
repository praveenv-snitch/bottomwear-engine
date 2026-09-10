# Bottomwear Allocation Engine V2 — Detailed Implementation Plan

## Approved amendment — 2026-09-04

- The ideal fit mix and depth source is `SNITCH_DB.MAPLEMONK.GS__IDEAL_JEANS_V2`, with the same selected schema as the earlier V1 ideal table.
- Ten fits are active for need and allocation. `BARREL` remains recognized and auditable in the normalization code but is on business hold: its need is forced to zero, its SKUs are excluded from allocation, and its sales/inventory are excluded from active-fit need-mix denominators until explicitly activated.

## 1. Document status and reviewed sources

This document is an implementation plan for a new Jupyter notebook (`.ipynb`). It does not contain final allocation code and does not resolve undefined business rules by assumption.

Sources reviewed:

- `Denims_allocation_denimfest.ipynb` — current 35-cell denim allocation notebook.
- `color_theory.md` — latest five-family colour guardrail and operating ranges.
- `ALLOCATION_CONTEXT_MEMORY.md` — current engine, dashboard, snapshot, and known-risk context.
- `denim_allocation_v2_chat_export.md` — earlier colour discussion. Where it differs from `color_theory.md`, the newer `color_theory.md` is treated as authoritative.
- `Fit normalization code snippet -.txt` — supplied ordered fit-normalization patterns and authoritative plus-size prefix identifiers; used as design inspiration, not copied as an instruction to execute.
- `pasted-text.txt` supplied on 2026-09-03 — business-owner answers to the clarification register; approved decisions are recorded in Section 9.
- The dashboard allocation contract in `Bottomwear dashboard/allocation_script.js` and the store-health calculations in `Bottomwear dashboard/server.py` were inspected to identify output compatibility and definition mismatches.

Important security observation: the current notebook contains a plaintext Snowflake password. V2 must load credentials from an approved secret mechanism or environment variables and must not embed or print credentials.

## 2. V2 objectives and preservation rule

V2 should improve structure, runtime efficiency, auditability, reliability, and fulfilment while preserving current behaviour unless a requested V2 requirement explicitly changes it.

The preservation rule means that the following remain unchanged until the business approves a change:

- Need weighting: 60% 7-day sales mix, 25% 15-day sales mix, and 15% 30-day sales mix.
- Need composition: 70% opportunity sales mix and 30% ideal fit mix.
- Store priority: current-month denim target (`MTD_TARGET × CAT_MIX`), followed by base stock.
- Candidate status order: Fresh, Online NOOS, then Store Repeat.
- Same-region sourcing before cross-region sourcing.
- Store-SKU duplication exclusion.
- Default size weights and the low-data threshold of 20 fit units.
- Full-size option allocation only; fragmented replenishment remains out of scope.
- Existing CSV, Excel, WMS, and dashboard outputs, extended with V2 audit fields rather than silently renamed or removed.

Any apparent current bug whose correction changes allocation results must be isolated behind a V2 change flag and baseline-compared. Unsafe output, stock-conservation, or WMS mapping behaviour should fail validation instead of silently producing infeasible orders.

### 2.1 Approved development and production code structure

V1 and V2 must not be permanently interwoven through repeated `if mode == "V1"` branches. Use two clearly separated notebooks during development:

| Artifact | Purpose | Lifecycle |
|---|---|---|
| `Bottomwear_Allocation_V2_Validation.ipynb` | Temporary shadow-run harness that loads one frozen source snapshot, runs an isolated V1 baseline, V2 heuristic, and V2 global-optimizer shadow on independent state, and creates automatic comparisons | Used only during development, shadow testing, and approval; archived after V2 cutover |
| `Bottomwear_Allocation_Engine_V2.ipynb` | Clean production engine containing only V2 deterministic colour-aware heuristic orchestration and business logic | Final operational notebook after approval; contains no V1 or active global-optimizer path |

The validation design must follow this sequence:

```text
Extract all sources once
  -> freeze one immutable input snapshot
  -> deep-copy independent V1, V2 heuristic, and V2 optimizer inputs/stock ledgers
  -> run isolated V1 baseline
  -> run V2 deterministic colour-aware heuristic in shadow
  -> run V2 global optimizer in shadow
  -> compare all three on need, allocation, stock, colour, fallback, reasons, WMS feasibility, and runtime
  -> produce V1 official outputs during shadow testing
  -> produce the consolidated V2 comparison/audit workbook
```

Shared extraction, normalization, schema-validation, and output-formatting utilities should be reusable functions rather than duplicated cells. V1-only need/allocation functions must remain isolated in the temporary validation harness or a V1 baseline adapter. V2 heuristic and optimizer strategies share approved V2 inputs/constraints but must run on independent mutable state. No strategy may share ledgers, success sets, candidate-rejection state, colour state, allocation lists, or residual inventory.

Before routine shadow testing, the isolated V1 baseline runner must be verified against the original V1 notebook on a frozen dataset. After V2 approval, archive the validation notebook and V1 baseline adapter. The final operational notebook runs the deterministic V2 heuristic only and generates official legacy-format operational files plus the consolidated V2 workbook. Do not continue running the global optimizer after heuristic cutover. After 5–6 official heuristic runs, Kanishk will explicitly decide whether to begin a separate global-optimizer transition; that future decision is not automatic.

## 3. Current allocation algorithm — exact mapping

### 3.1 Current source tables

| Table | Current use | Key fields used |
|---|---|---|
| `SNITCH_DB.MAPLEMONK.GS__IDEAL_JEANS_V2` | Store-category-fit ideal mix and depth for ten active fits; Barrel retained on hold | `BRANCH CODE`, `STORE`, `CAT MIX`, `META1`, `META MIX`, `DEPTH` |
| `SNITCH_DB.MAPLEMONK.OFFLINE_MASTER` | Store master, stock, JIT, sales, base stock, store-SKU holdings; V2 store colour source | `BRANCH_CODE`, `MARKETPLACE_MAPPED`, `STATE`, `AM`, `SKU_GROUP`, `COLOR`, sales fields, inventory/JIT fields, size-unit fields, `BASE_STOCK` |
| `SNITCH_DB.MAPLEMONK.METAFIELDS_DATA` | Raw SKU fit mapped to six current normalized fits | `SKU_GROUP`, `CATEGORY`, `FIT` |
| `SNITCH_DB.MAPLEMONK.STORE_CATEGORY_DELTA` | Zone, cluster, cluster POC, delivery-day fields, current inventory total | `BRANCH_CODE`, `CATEGORY`, `ZONE`, `CLUSTER`, `CLUSTER_POC`, `NORTH_FRESH`, `SOUTH_FRESH`, `INVENTORY`, `JIT_QTY` |
| `SNITCH_DB.MAPLEMONK.MTD_TARGET` | Current-month store target and priority | `Branch `, `Target `, `Date ` |
| `SNITCH_DB.MAPLEMONK.AV_MASTER_HTMBASE` | Warehouse option pool | `SKU_GROUP`, `FIT`, `ALLOCATION_STATUS`, size units, `LIVE_DATE`, `IMAGE_LINK`, `WAREHOUSE_LOCATION` |
| `SNITCH_DB.MAPLEMONK.STORE_FACT_ITEMS_OFFLINE` | Store-fit historical size sales ratio | `BRANCH_CODE`, `SKU_GROUP`, `SIZE`, `SHIPPING_QUANTITY` |
| `SNITCH_DB.MAPLEMONK.FINAL_SOUTHRULEBOOK` | South fresh/RPL delivery schedule | `STORE NAME`, `Fresh Order Day`, `RPL Order Day` |
| `SNITCH_DB.MAPLEMONK.NORTH_RULE_MERCH` | North fresh/RPL delivery schedule | `STORE NAME`, `Fresh Order Day`, `RPL Order Day` |
| `SNITCH_DB.MAPLEMONK.UNICOMMERCE_LIVE_INVENTORY` | Post-allocation authoritative facility inventory, cost price, and V2 warehouse colour source | `Category Name`, `FACILITY`, `Item SkuCode`, `COLOR`, `INVENTORY`, `Cost Price` |
| `SNITCH_DB.MAPLEMONK.UC_IMPORT` | Branch-to-WMS store mapping | `STORE CODE`, `Short Name`, `STORE NAME` |

### 3.2 Current fit normalization

The same CASE expression is repeated in the need, pool, and size-ratio queries. It maps raw fits into:

- `STRAIGHT FIT`
- `BAGGY FIT`
- `BOOTCUT`
- `CARROT FIT`
- `SLIM FIT`
- `SKINNY FIT`

Every unmatched raw fit defaults to `STRAIGHT FIT`. The ideal table's `META1` is not passed through the same mapping before the full outer join. Therefore a mismatched ideal label can produce a zero-actual ideal row, while an unknown catalogue fit can be silently misclassified as Straight.

### 3.3 Current full-option and need calculation

For normal SKUs, a store SKU counts as a current full option when:

```text
at least 3 of S/M/L/XL are available
AND at least 4 of XS/S/M/L/XL/XXL are available
```

Availability includes physical inventory plus JIT. For the current hardcoded plus-size SKU prefixes, the rule instead checks whether at least three of 3XL/4XL/5XL/6XL are available.

For each store and normalized fit:

```text
sales_mix_7d  = fit_sales_7d  / store_jeans_sales_7d
sales_mix_15d = fit_sales_15d / store_jeans_sales_15d
sales_mix_30d = fit_sales_30d / store_jeans_sales_30d

opp_sales_mix = 0.60 * sales_mix_7d
              + 0.25 * sales_mix_15d
              + 0.15 * sales_mix_30d

inv_mix = fit_inventory_units / store_jeans_inventory_units

minimum_option_count = OFFLINE_IDEAL_JEANS_V1["OPTIONS"]  # JEANS options column from the offline ideal jeans v1 table

need = MAX(
    CEIL(
        ((0.70 * opp_sales_mix) + (0.30 * meta_mix) - inv_mix)
        * cat_mix
        * MAX(base_stock, store_current_inventory)
        / depth
    ),
    0
)
```

Current details that materially affect the result:

- `fit_inventory_units` includes inventory plus JIT.
- `store_current_inventory` comes from `STORE_CATEGORY_DELTA` grouped only by branch in the notebook query; it is not filtered to Jeans in that CTE.
- Only stores with `BASE_STOCK > 0` survive.
- The need query uses a full outer join between actual and ideal store-fit rows.

### 3.4 Current delivery and scope filters

The notebook cleans store names to alphanumeric uppercase, joins North and South fresh-day rulebooks, and chooses the earlier weekday when both exist. A selected branch or cluster bypasses the schedule. A missing rulebook entry is excluded.

However, after calculating `schedule_excluded_stores`, the notebook explicitly resets it to an empty set. Consequently, the delivery schedule has no effect on the final allocation.

The current scope controls are `SELECTED_CLUSTERS` and `SELECTED_STORES`. They support only inclusion. Cluster filtering is injected into the pool SQL; store filtering is applied later to the work queue. There is no store-name, cluster-POC, fit, warehouse, or exclusion filter framework.

### 3.5 Current priority and work queue

The current-month target is summed by branch. Priority is:

```text
DENSE_RANK by (monthly_branch_target * denim_cat_mix) descending,
then max_base_stock descending
```

Positive-need rows are inner-joined to priority. A store with need but no current-month target is silently dropped from allocation. Zone, cluster, and cluster POC are left-joined later. The queue is sorted by target rank and then fit alphabetically.

Hardcoded exclusions are inconsistent across components:

- Pool SQL excludes `98, 76, 94, 120, 123, 139`.
- Final notebook filtering excludes `98, 76, 94, 133, 120, 123, 139, 157, 155, 154, 146, 104`.
- Dashboard store-health code uses a different eight-store subset.

### 3.6 Current candidate pool

The warehouse source excludes `BDAY_SALE` and `EOSS`, requires positive XS–XXL units, and excludes `MP*` SKUs in Pandas. It cross-joins every warehouse SKU with every eligible store and removes a candidate if the store already has positive inventory plus JIT for that SKU. A SKU absent from the store is Fresh unless the warehouse status is Online NOOS; a held SKU with zero inventory plus JIT is Store Repeat.

This design fills assortment breadth but deliberately cannot repair size fragmentation for a SKU already held by a store.

### 3.7 Current size-ratio logic

Numeric denim sizes are mapped from 28–50 to XS–8XL. Sales are aggregated across all available history; no sales date filter is present. The ratio is calculated by store and normalized fit.

If total historical fit sales are below 20, or no valid ratio exists, the default XS–XXL weights are:

```text
XS:S:M:L:XL:XXL = 1:3:4:4:2:1
```

Only XS–XXL are allocated. Plus-size sales can still reduce the XS–XXL shares in the current ratio denominator because the sales query includes 3XL–8XL.

### 3.8 Current Loop 1

Loop 1 runs each positive-need store-fit in priority order:

1. Try the store's same-region warehouse.
2. If need remains, try other-region warehouses.
3. Require one SKU/warehouse to have total stock at least the configured depth.
4. Require all six sizes XS/S/M/L/XL/XXL to have at least one unit.
5. Round historical size ratios to depth, or use default weights.
6. Trim mathematical overage using the current order L, M, S, XL, XXL, XS while not trimming a size below one once it is positive.
7. Permit only a remaining shortfall of zero, one, or two pieces; fill one with L then M, or two with one L and one M.
8. Verify S/M/L/XL are all positive.
9. Deduct the allocation from the per-warehouse size ledger.

Candidates are sorted by status rank, then lowest total warehouse stock first, then newest live date. A successful SKU cannot be used again for that store.

### 3.9 Current Loop 2

Loop 2 pools remaining stock across warehouses by SKU and retries Loop 1's unfilled option needs. It permits these windows, in order of preference:

- XS/S/M/L/XL/XXL
- XS/S/M/L/XL
- S/M/L/XL/XXL
- S/M/L/XL

The selected allocation must still include all four core sizes. Stock is deducted from the pooled SKU ledger and then from physical warehouses in same-region-first order by size. One allocated option can therefore be split across warehouses.

### 3.10 Current outputs and mapping

Current outputs include:

- Loop 1 allocation CSV.
- Combined Loop 1 and Loop 2 allocation CSV.
- Remaining global ledger CSV.
- Store-level fulfilment CSV.
- Warehouse allocation workbook.
- Store allocation splits workbook.
- Unfulfilled reasons CSV.
- Store-wise mapping XLSX/CSV.
- WMS order CSV.
- Dashboard JavaScript allocation object.

The post-allocation mapping creates `Item SkuCode = SKU_GROUP-size_code` and then reads a second live inventory source. North allocations are emitted even when mapped facility inventory is insufficient. South uses WH2 first and emits any remainder against WH1 even when WH1 is also insufficient. This can make the WMS order infeasible even when the allocation ledger was feasible.

### 3.11 Current unfulfilment diagnosis

The final diagnosis assigns one of three broad labels after allocation:

- No more eligible SKUs for this fit in the pool.
- Insufficient depth.
- Inventory too fragmented to match strict sales ratio.

Core-size failures are appended separately. The diagnosis is reconstructed from final residual inventory rather than recorded at each decision, so it cannot reliably distinguish original infeasibility from stock consumed earlier, warehouse filtering, store-SKU exclusion, fit mapping, WMS infeasibility, or other rejection stages.

### 3.12 Current algorithm data flow

```text
Snowflake sources
    |
    +--> delivery rulebooks + store map --> schedule exclusions --> cleared to empty
    |
    +--> ideal + store stock/sales + fit map + base stock --> store-fit NEED
    |
    +--> MTD target + CAT_MIX + base stock --> priority rank
    |
    +--> warehouse availability + stores + store holdings --> candidate pool
    |
    +--> historical sales --> store-fit-size ratios
    |
    +--> positive need INNER JOIN priority + zone --> ordered work queue
             |
             +--> Loop 1 per-WH six-size allocation
             |
             +--> Loop 2 pooled-WH six/five/four-size allocation
             |
             +--> residual diagnosis and allocation exports
                           |
                           +--> separate Unicommerce live inventory mapping
                           +--> WMS order and dashboard JSON/JS
```

## 4. Proposed V2 notebook structure

Each section should begin with a Markdown cell stating purpose, inputs, outputs, invariants, and stop conditions. Code should be divided into small named functions instead of long stateful cells.

### Section 00 — Title, run contract, and change log

Responsibilities:

- State V2 version, owner, run date/time, category, and change flags.
- Link to the approved business-rule configuration.
- State that all demand is option-level and all dispatch is size-unit-level.
- Display a warning that final code must not run until blocking clarifications are resolved.

### Section 01 — Imports, dependency checks, and secure Snowflake connection

Proposed blocks:

```python
def validate_runtime_dependencies() -> None: ...
def create_snowflake_connection(secret_provider, session_timezone): ...
def close_connection_safely(conn) -> None: ...
```

No `pip install` should run unconditionally inside production execution. The session timezone remains Asia/Kolkata.

### Section 02 — Typed run configuration

One configuration object should replace scattered globals:

```python
RUN_CONFIG = {
    "category": "JEANS",
    "run_day": None,                 # None means current IST day
    "delivery_filter_enabled": False,
    "include": {
        "branch_code": [], "store_name": [], "cluster": [],
        "cluster_poc": [], "fit": [], "sku_group": [],
        "warehouse": [], "facility": []
    },
    "exclude": {
        "branch_code": [], "store_name": [], "cluster": [],
        "cluster_poc": [], "fit": [], "sku_group": [],
        "warehouse": [], "facility": []
    },
    "enable_colour_guardrail": True,
    "enable_depth_fallback": True,
    "output_directory": "...",
}
```

The final values and permitted aliases remain subject to the clarification section.

### Section 03 — Governed constants and rule dimensions

Responsibilities:

- Size order and numeric-to-letter mapping.
- The approved 11-fit mapping plus a separately reported `OTHERS` fallback bucket.
- Five-colour mapping and targets from `color_theory.md`.
- Plus-size identification rule.
- Hardcoded store exclusions with reason; no effective dates are required in V2.
- Warehouse-to-WMS facility mapping.
- Candidate status order.
- Depth fallback map.
- Versioned reason-code catalogue.

Proposed rule datasets:

```text
fit_map(raw_fit, normalized_fit, active_flag, rule_version)
colour_map(raw_colour, normalized_colour, active_flag, rule_version)
store_exclusion(branch_code, reason_code, effective_from, effective_to)
warehouse_facility_map(warehouse_location, facility, priority, active_flag)
```

Approved normalized fits and aliases:

| Normalized fit | Approved raw aliases/patterns |
|---|---|
| `BAGGY` | Super Baggy, Wide Leg, Baggy |
| `LOOSE` | Straight Loose, Loose |
| `FLARED` | Flared |
| `CARROT` | Carrot, Tapered, Tappered |
| `SLIM` | Custom Slim, Slim |
| `BOOTCUT` | Bootcut |
| `BALLOON` | Slouchy, Balloon |
| `SKINNY` | Skinny |
| `REGULAR` | Regular |
| `BARREL` | Barrel |
| `STRAIGHT` | Straight, Relaxed, Comfort |

Fit normalization must take inspiration from the supplied SQL snippet but be centralized and reused. Normalize case, leading/trailing whitespace, repeated internal whitespace, and separator/punctuation variants before applying ordered, most-specific-first aliases. Explicitly retain the supplied misspelling `TAPPERED` as a Carrot alias. Do not use unrestricted fuzzy matching that could silently misclassify a different fit. Anything still unmatched maps to `OTHERS` rather than Straight and is written to a separate unmapped-fit correction list with raw value and affected SKU counts. The same normalizer applies to catalogue, warehouse, and sales data; ideal fits pass through the same idempotent normalizer/validator even though they are expected to be normalized already.

The authoritative plus-size SKU prefixes are:

```text
4MBG, 4BRN, 4BPL, 4BTR, 4BCH, 4BJE, 4BJK, 4BSW, 4BHD,
4BOS, 4BSHS, 4BSFS, 4BSH, 4BBL, 4BCA, 4BSWT, 4BCD, 4BJO
```

The match is case-insensitive and starts-with after trimming. Plus-size SKUs are always excluded from this normal-jeans engine and cannot be restored by a user SKU-group inclusion.

### Section 04 — Run metadata and source extraction

Create a unique `RUN_ID` and one `RUN_AS_OF_TS`. Extract each source once, normalize column names at the boundary, and record row counts, distinct keys, native refresh/snapshot timestamps where available, maximum relevant business-data timestamps, extraction timestamps in IST, and query duration. V2 records these values only: source age must not warn, block, skip, or alter allocation. Automated freshness limits are deferred to V3 and freshness remains a manual pre-run responsibility in V2.

```python
def extract_sources(conn, run_config) -> dict[str, pd.DataFrame]: ...
def build_source_audit(sources, run_id, as_of_ts) -> pd.DataFrame: ...
```

### Section 05 — Canonical dimensions

Build one authoritative row per store, SKU, fit rule, colour rule, warehouse, and WMS facility.

```python
store_dim = build_store_dimension(...)
sku_dim = build_sku_dimension(...)
warehouse_dim = build_warehouse_dimension(...)
```

Map unsuccessfully normalized fits to `OTHERS` and list them separately for correction; do not default them to Straight. Map missing, invalid, or unrecognized raw colours to the normalized colour family `Others`. Retain every raw value for audit.

### Section 06 — Unified inclusion/exclusion and delivery filtering

Apply filters through one reusable engine and create a decision ledger for every store, fit, SKU group, warehouse, and facility.

Approved semantics:

- Empty include list means include all values for that dimension.
- Multiple include values within one dimension use OR and all entered values are processed.
- Branch-code and store-name include lists are unioned: three branch codes plus one different store name select all four stores.
- Branch-code, store-name, cluster, and cluster-POC include matches are unioned into one store scope. Fit scope, SKU candidate scope, and warehouse/facility scope combine with AND against that store union.
- Exclusions are applied after inclusions and win on conflict.
- Delivery filtering is disabled by default for Pan-India runs.
- When delivery filtering is enabled, scheduled stores are unioned with explicitly included stores/clusters; exclusions still win. Missing-rulebook stores are excluded and flagged. The existing earlier-weekday rule remains.
- Fit need is calculated before fit exclusions so filtered-out need remains visible in audit; excluded fits cannot enter allocation.
- SKU-group filters apply to allocation candidates in both loops and fallback. Plus-size exclusions are permanent and override every inclusion.
- Warehouse and facility filters apply before either stock ledger is built. NORTH maps to `SAPL-NORTH-TAURU`; SOUTH maps to independently selectable `SAPL-WH1` and `SAPL-WH2`.

```python
store_scope, store_filter_audit = apply_store_filters(store_dim, RUN_CONFIG)
fit_scope, fit_filter_audit = apply_fit_filters(fit_dim, RUN_CONFIG)
warehouse_scope, wh_filter_audit = apply_warehouse_filters(warehouse_dim, RUN_CONFIG)
sku_scope, sku_filter_audit = apply_sku_filters(sku_dim, RUN_CONFIG)
```

### Section 07 — Store and SKU eligibility snapshots

Responsibilities:

- Create only a transient `IS_PLUS_SIZE` exclusion flag using the approved prefix list; use it to remove those rows before all normal-jeans demand and candidate calculations. V2 does not need a retained plus-size population or separate plus-size activity report because plus size is outside this engine's scope.
- Build current store-SKU inventory by size.
- Mark physical full-size, physical cut-size, JIT Fresh full-size, and JIT Replenishment quantities using the approved store-health definition.
- Build the no-duplicate store-SKU exclusion set.
- Retain raw fit and raw colour alongside normalized values.

### Section 08 — Store-fit need calculation V2

Responsibilities:

- Exclude approved plus-size SKUs from every need component in the confirmed scope.
- Apply the 11-fit normalization to actual, ideal, warehouse, and sales data.
- Replace current all-inventory unit mix with units contained only in qualifying full options.
- Preserve the existing sales and ideal weights.
- Produce both component columns and final need for auditability.

Approved formula structure:

```text
full_option_inv_mix =
    units_contained_in_qualifying_full_options_for_store_fit
    / units_contained_in_qualifying_full_options_for_store_jeans

numerator(store, fit) =
    SUM(physical XS-XXL units + JIT XS-XXL units)
    for store SKUs where category = JEANS
      and SKU is not plus size
      and combined physical+JIT availability satisfies the store full-option rule
      and normalized fit = current fit

denominator(store) =
    SUM(physical XS-XXL units + JIT XS-XXL units)
    for every store SKU where category = JEANS
      and SKU is not plus size
      and combined physical+JIT availability satisfies the store full-option rule

# No condition on NEED, ideal requirement, current supply status,
# fit filter, candidate eligibility, or normalized fit is applied to the denominator.

need_v2 = MAX(
    CEIL(
        ((0.70 * opp_sales_mix) + (0.30 * meta_mix) - full_option_inv_mix)
        * cat_mix
        * base_stock
        / depth
    ),
    0
)
```

The store full-option rule remains the current health rule: at least three of S/M/L/XL and at least four of XS/S/M/L/XL/XXL, evaluated on combined physical plus JIT availability. For each qualifying non-plus store-SKU, count all of its physical plus JIT XS–XXL units in the mix, including cases where physical and JIT together create the full option. Fresh/Replenishment remains a reporting classification and does not remove an otherwise qualifying combined full option from this mix. The denominator includes every qualifying non-plus Jeans store-SKU currently present at the store, regardless of whether its fit has positive need, appears in the ideal table, is currently required/supplied, is selected by a fit filter, maps to `OTHERS`, or is eligible as an allocation candidate. `OTHERS` remains excluded from its own need and allocation, but its qualifying units remain in the denominator because they are real store inventory. Allocation remains V1's full-size-only six/five/four-window logic. If a store has zero qualifying full-option units, `full_option_inv_mix = 0`. Output `need_components` at grain `RUN_ID × BRANCH_CODE × FIT`, including numerator units, denominator units, raw result before rounding, rounded need, and applicable flags. Plus-size sales, physical inventory, JIT, full-option units, total-inventory basis, and size-ratio history must be removed from both numerator and denominator; the need scale uses `BASE_STOCK` only.

### Section 09 — Priority, work queue, and pre-allocation store reconciliation

Use left joins from the canonical scoped store universe so new or incomplete stores are visible. A separate eligibility flag determines whether a row can enter allocation; missing/zero target, ideal, base stock, zone, fit mapping, or delivery mapping must never silently remove a store.

```python
store_reconciliation = reconcile_store_inputs(store_scope, sources, need_components)
work_queue = build_work_queue(need_components, priority, store_reconciliation)
```

The current priority formula remains unchanged for stores with valid positive targets. A positive-need row with a missing, explicit zero, or invalid/unparseable current-month target must not be silently dropped. Place all such rows after valid targeted stores and order them by base stock descending. Add primary flag `TARGET_UNUSABLE_FALLBACK_RANK` and one specific secondary flag: `TARGET_MISSING`, `TARGET_ZERO`, or `TARGET_INVALID`. A new store with no ideal/depth row is excluded from that run and flagged. A new store without sales history uses the existing 1:3:4:4:2:1 fractions, scaled to its actual depth.

Use reusable row-level fields rather than one free-text warning:

```text
PROCESS_FLAG_CODES      # pipe-delimited stable codes for workbook filtering
PROCESS_FLAG_DETAILS    # human-readable evidence
PROCESS_FLAG_SEVERITY   # INFO, WARNING, or BLOCKED_ROW
```

Also create a normalized `flagged_issues` dataset with one row per issue so additional cases can be added without changing the work-table schema. It must be printed in the final notebook issue section and included as a worksheet in the consolidated V2 workbook.

### Section 10 — Size ratios and size-curve builder

Create one tested function used by both loops and the depth fallback:

```python
def build_size_curve(
    available_by_size,
    ratio_by_size,
    requested_depth,
    allowed_windows,
    enforce_core_minimum=True,
) -> SizeCurveResult: ...
```

`SizeCurveResult` should return feasibility, allocation by size, chosen window, ratio source, rounded values before correction, core-size corrections, trim actions, total shortfall, and failure code.

The first decision is ratio source. Use historical store-fit ratios only when they satisfy the existing validity rule, including at least 20 historical fit units and a valid ratio sum; otherwise use the default 1:3:4:4:2:1 fractions. Scale the selected fractions to the requested original or fallback depth. Only after selecting historical versus default should V2 round the size curve, force any zero S/M/L/XL value to one, and rebalance to exactly the requested depth using the current overage trim order L, M, S, XL, XXL, XS without reducing a core size below one. If candidate stock cannot support the corrected core curve, record `CORE_SIZE_STOCK_SHORTAGE` and continue to the next candidate.

### Section 11 — Warehouse allocation ledger and post-allocation authoritative WMS check

Build the planning allocation ledger from `AV_MASTER_HTMBASE`, as in V1, using only included warehouses/facilities. Do not make facility-level Unicommerce inventory a pre-allocation constraint. After allocation, treat `UNICOMMERCE_LIVE_INVENTORY` as authoritative for facility mapping and dispatch feasibility. A missing mapping or insufficient authoritative inventory blocks only the affected output rows, not the whole run, and creates a structured flag. The planned-versus-WMS-feasible difference must remain visible.

Required ledgers:

- `stock_ledger_start`: SKU × size × logical warehouse, with selected facility scope.
- `stock_ledger_current`: mutable or transaction-style allocation balance.
- `stock_ledger_events`: every reserve/deduct/release event.
- `stock_ledger_end`: final residual by the same grain.

The logical warehouse and physical facility mapping must be explicit, not inferred from an `else` branch. Valid mappings are NORTH → `SAPL-NORTH-TAURU` and SOUTH → independently selectable `SAPL-WH1` / `SAPL-WH2`. Default Pan-India configuration includes both logical warehouses and all three facilities. Loop 2 may continue splitting one option across multiple included warehouses/facilities.

### Section 12 — Colour starting state and colour scoring

Use the five authoritative families:

- Blue: target 65%, preferred 60–70%.
- Black: target 10%, preferred 5–15%.
- Grey: target 20%, preferred 15–25%.
- White: target 2%, preferred 0–5%.
- Others: target 3%, preferred 0–6%.

The score is based on post-allocation sellable full-size units:

```text
starting eligible full-size store units by colour
+ allocated full-size units by colour
```

Raw colour comes from `OFFLINE_MASTER.COLOR` for store inventory and `UNICOMMERCE_LIVE_INVENTORY.COLOR` for warehouse inventory. Missing/invalid colours map to `Others`. Starting units include all physical plus JIT units belonging to non-plus store-SKUs that satisfy the full-option health rule on combined availability, including physical+JIT combinations classified as Replenishment for reporting.

Colour is a soft guardrail only. Candidate feasibility, store-fit need, full-size windows, stock, no-duplicate rules, warehouse/facility feasibility, and store priority remain hard or higher-priority requirements.

```python
def score_colour_effect(store_colour_state, candidate_units) -> ColourScore: ...
def update_colour_state(store_colour_state, accepted_allocation) -> None: ...
```

Candidate selection must be lexicographic or use dominant objective levels; no unapproved numeric objective weights should be invented. During pre-cutover validation, compare the deterministic colour-aware heuristic with the global optimizer in shadow mode. Launch only the heuristic as the official production V2 strategy. Do not keep the optimizer running after cutover; after 5–6 official heuristic runs, Kanishk will explicitly decide whether to begin an optimizer transition. Within each separate heuristic region pass, candidate order is: allocation status, colour score, lowest residual stock first, then newest live date. The validation-only optimizer comparison must report fit fulfilment, colour-range compliance, total unfulfilled options, same-region sourcing, fallback use, warehouse utilization, changed-store count, and WMS-feasible percentage.

### Section 13 — Candidate index and common allocation primitives

Avoid the current store × warehouse-SKU cross join. Build warehouse SKU records once, index them by normalized fit and status, and apply store-SKU, plus-size, user SKU-group, warehouse, and facility exclusions when a store-fit is evaluated.

```python
candidates_by_fit = index_candidates(warehouse_stock, sku_dim)

def get_candidates(store, fit, pass_type, ledgers, rules): ...
def evaluate_candidate(candidate, context) -> CandidateEvaluation: ...
def commit_allocation(evaluation, ledgers, event_log) -> None: ...
```

Candidate ranking must preserve the approved order: separate same-region/cross-region passes, status, colour, lowest residual stock first, and live date.

### Section 14 — Loop 1: per-warehouse allocation

Keep the current same-region pass followed by cross-region pass. Use the shared size-curve builder, warehouse/facility and SKU filters, colour scorer, planning stock ledger, and reason event recorder.

Loop 1's normal-depth attempt remains six-size unless the business explicitly changes that existing rule.

### Section 15 — Loop 2: pooled allocation

Start from the complete eligible Jeans warehouse planning inventory in `AV_MASTER_HTMBASE`, excluding all plus-size prefixes, `MP*`, ineligible statuses, user-excluded SKU groups, excluded warehouses, and excluded facilities. After Loop 1 deductions, Loop 2 pools the entire remaining eligible inventory across included warehouses by SKU group and size—not the original pre-Loop-1 quantity. Preserve six-, five-, and four-size windows and core-size requirements, and allow the current multi-warehouse split behaviour. Every pooled allocation must retain exact warehouse/facility/size deductions for post-allocation authoritative Unicommerce checking.

### Section 16 — Controlled depth fallback pass

Run this only after both normal-depth loops have finished. It is a separate, visibly labelled exception pass rather than part of normal candidate ranking.

Proposed decision flow:

```text
unfilled store-fit option
  -> confirm at least one candidate failed solely on depth
  -> confirm no other hard rule caused the failure
  -> confirm original depth is in the approved fallback map
  -> look up the one direct fallback for the original depth
  -> test that fallback depth exactly once
  -> enforce approved full-size window and S/M/L/XL minimums
  -> score colour only among feasible fallback candidates
  -> allocate and record original depth, effective depth, depth reduction, and evidence
  -> stop at depth 12; never fall below 12
```

Hierarchy:

```text
24 -> 18
18 -> 15
15 -> 12
12 -> no fallback
```

There is no separate 3–4-piece shortfall threshold. For each option, the original depth is tried through same-region, cross-region, and global pooled allocation first. If and only if it failed solely because of depth, try exactly one direct mapping from its original depth: 24→18, 18→15, or 15→12. Never cascade 24→18→15 in one run, and never fall back from an original depth of 12. Apply fallback to every still-unfilled option at the store-fit after all full-depth needs across all stores have been attempted. Recompute the size ratio at effective depth, apply the core-size correction, and retain the same six/five/four windows as the relevant allocation loop. The pass must not alter normal-depth allocations and must report option count, units reduced, affected stores/fits, fulfilment uplift, and evidence.

### Section 17 — Decision-event and unfulfilment reason engine

Record reasons during evaluation, not by guessing from final residual inventory.

Proposed event grain:

```text
RUN_ID, event_sequence, branch_code, store_name, fit, need_slot,
loop, pass, sku_group, warehouse, facility, requested_depth,
effective_depth, decision, reason_code, reason_detail,
stock_before_by_size, required_by_size, stock_after_by_size,
priority_rank, rule_version
```

Reason families should include:

- `STORE_*`: hardcoded exclusion, user filter, delivery filter, missing delivery rule, missing/zero target with fallback rank, missing base stock, missing zone, missing ideal row.
- `FIT_*`: fit excluded, unmapped raw fit, no ideal mapping, no candidate for normalized fit.
- `SKU_*`: plus-size excluded, user SKU-group exclusion, MP prefix excluded, allocation status excluded, store already holds SKU, SKU already allocated to store, colour mapped to Others.
- `WAREHOUSE_*`: warehouse excluded, no mapped facility, same-region unavailable, cross-region unavailable.
- `STOCK_*`: insufficient total depth, missing mandatory size, core-size shortage, approved window unavailable, ratio-rounded requirement unavailable, stock consumed by earlier priority.
- `DEPTH_FALLBACK_*`: not eligible, original-depth attempts exhausted, direct fallback attempted, succeeded, failed, or no fallback for original depth.
- `WMS_*`: item code unmapped, store code unmapped, facility inventory shortfall, cost price missing.
- `COLOUR_*`: no feasible SKU in required colour, fit-colour combination unavailable, target miss caused by a higher-priority hard constraint. These explain colour misses and must not be used to claim that colour blocked fit fulfilment.

For each unfilled need slot, produce one terminal primary reason plus all contributing reason codes and candidate-rejection counts. Kanishk owns approval of reason-code precedence and business wording. All process-stage issues—including non-terminal data and filter issues—also flow into `PROCESS_FLAG_CODES` and the normalized `flagged_issues` output.

### Section 18 — Allocation outputs, WMS mapping, and orders

Generate post-allocation mapping from planning ledger events, then validate against authoritative Unicommerce inventory. Do not emit an infeasible affected row into the WMS order; block and flag only that row while allowing unaffected rows and the overall notebook audit to complete.

Add:

- `RUN_ID`, `RULE_VERSION`, and `RUN_AS_OF_TS`.
- `ORIGINAL_DEPTH`, `EFFECTIVE_DEPTH`, and `DEPTH_FALLBACK_USED`.
- Raw and normalized fit/colour.
- Source warehouse and facility for every size row.
- Allocation decision/pass identifiers.
- WMS feasibility status and reason.

Retain current filenames or provide compatibility aliases until dashboard and operating teams approve a contract change.

### Section 19 — Overview, reconciliation, and validation gates

The overview must be generated from dedicated audit datasets, not ad hoc prints.

Minimum store reconciliation metrics:

- Total unique active stores in the canonical source universe.
- Total stores after hardcoded exclusions.
- Number and details of hardcoded-excluded stores: branch code, store name, and reason.
- Total stores after user inclusion/exclusion filters.
- Total delivery-eligible, delivery-excluded, and missing-rulebook stores.
- Total stores with valid ideal, base stock, current-month target, zone, and fit mapping.
- Stores with positive need and missing/zero/invalid targets that received a fallback rank, with their process flags.
- New/master stores missing from each required source.
- Total stores with zero need.
- Total stores with positive need.
- Total stores with any allocation.
- Total stores fully fulfilled, partially fulfilled, and completely unfulfilled.
- Total stores with all WMS rows feasible.
- Stores dropped from the work queue, grouped by explicit reason.
- Duplicate branch codes/names and conflicting store attributes.
- Total flagged rows and issues by code, severity, processing stage, and affected/not-affected outcome.

Also reconcile options and units:

```text
need_options = allocated_options + unfilled_options

starting_stock[sku,size,warehouse,facility]
= allocated_units + ending_stock
```

### Section 20 — Colour scorecard and audit reporting

Output one row per store and colour with start units, target, range, allocated units, post-allocation percentage, variance, status, and miss reason. Also show company-, cluster-, and fit-level rollups without replacing the store-level control calculation.

### Section 21 — Dashboard export and compatibility tests

For the first V2 release, preserve the existing legacy dashboard `.js` object and its required keys. Put V2 detail into the consolidated workbook, including datasets intended to become future versioned dashboard sections:

```text
run_metadata
store_reconciliation
reason_summary
decision_events_summary
colour_scorecard
depth_fallback_summary
validation_summary
flagged_issues
unmapped_fit_corrections
strategy_comparison
```

Do not overhaul the dashboard in this engine phase and do not emit a second V2 audit `.js` object. The separate V2 audit object is the consolidated workbook dataset. Fix current legacy-contract issues only under explicit compatibility tests, including unique-store counts, residual warehouse grain, `SIZE` versus `Size`, total-unit field names, and allocation-status propagation. Defer the improved V2 `.js` contract to the dashboard-rehaul phase.

### Section 22 — Performance, regression, and run close

In the validation notebook, report V1, V2 heuristic, and V2 optimizer query-independent processing time, transformation time, allocation-loop time, fallback time, output time, peak row counts, and candidate evaluations from the same frozen source snapshot. After cutover, report only V2 heuristic timings because the optimizer will not continue automatically. Close the connection in a `finally` block. Keep V1 and optimizer comparison code outside the final V2 production notebook until Kanishk explicitly authorizes a future optimizer transition.

## 5. Requirement-by-requirement V2 logic

### 5.1 Colour theory as a soft assortment guardrail

1. Read raw store colour from `OFFLINE_MASTER.COLOR` and raw warehouse colour from `UNICOMMERCE_LIVE_INVENTORY.COLOR`; preserve both raw values.
2. Map the catalogue colours to the five approved families; missing or invalid values map to `Others`.
3. Calculate starting full-size units by store and normalized colour from all physical plus JIT units in store-SKUs that qualify as full options on combined availability, including Replenishment-classified combinations.
4. For each feasible candidate, simulate post-allocation store colour percentages.
5. Prefer fewer range breaches first, then smaller distance from target, only after higher-priority fulfilment and feasibility objectives.
6. Accept the only feasible full-size candidate even if it worsens the colour target.
7. Record explicit colour miss reasons and generate the scorecard defined in `color_theory.md`.

### 5.2 Exclude plus-size SKUs from need calculation

Apply the approved case-insensitive starts-with prefix rule before aggregating any normal-jeans inputs. Exclude plus-size SKUs from sales, physical inventory, JIT, full-option units/counts, every need denominator, size-ratio history, allocation candidates, and standard outputs. Plus size is a separate business category and receives no dedicated activity report in this engine. Validate only that no approved plus-size prefix leaked into normal-jeans need or allocation.

### 5.3 Core-size minimum fallback

Apply it inside the shared size-curve builder after rounding and before stock feasibility. Ensure S/M/L/XL are each at least one for every option allocated to the store-fit. Rebalance to exactly the requested depth using the current L, M, S, XL, XXL, XS trim order without reducing a core size below one, then test stock. Record every correction. If stock cannot satisfy it, tag `CORE_SIZE_STOCK_SHORTAGE` and continue to the next candidate.

### 5.4 Full-options inventory mix

Replace current all-inventory unit mix with `units contained in qualifying non-plus full options for the store-fit / units contained in every qualifying non-plus Jeans full option at the same store`. Qualify each non-plus store-SKU using the current health rule on combined physical+JIT availability, then include all physical+JIT XS–XXL units in that qualifying option, including Replenishment-classified combinations. The denominator is independent of need, ideal requirement, current supply status, fit filters, candidate filters, and normalized-fit allocation eligibility. Consequently, qualifying `OTHERS` units are included in the denominator while `OTHERS` remains excluded from need/allocation. Set the mix to zero when the store has no qualifying full-option units. Keep the old mix beside the new mix during shadow validation and use `BASE_STOCK` only as the need scale.

### 5.5 Eleven normalized fits

Create one versioned, ordered normalizer for BAGGY, LOOSE, FLARED, CARROT, SLIM, BOOTCUT, BALLOON, SKINNY, REGULAR, BARREL, and STRAIGHT. Use it for catalogue, ideal validation, store stock, warehouse stock, historical sales, filters, and outputs. Normalize case/spacing/separators and support approved aliases including `TAPPERED`; map all residual values to `OTHERS`, never Straight, and output a separate correction list. Remove duplicated CASE expressions.

### 5.6 Inclusion and exclusion filtering

Use one filter engine, one normalized comparison method, and a row-level audit. Default to Pan-India stores, all 11 fits, all eligible SKU groups, both warehouses, and all three facilities, with delivery filtering disabled. Support multiple-value inclusion/exclusion for approved store dimensions, fit, SKU group, warehouse, and facility. Exclusions win. Plus-size prefixes remain permanently excluded. Calculate excluded-fit need for audit before preventing allocation, and print the effective scope before allocation.

### 5.6A SKU-group filtering

Add both inclusion and exclusion SKU-group filtering to the common candidate builder used by Loop 1, Loop 2, and depth fallback. Match exactly after trim and uppercase; do not apply prefix or wildcard matching. SKU filters affect allocation candidates only and do not change need inputs, sales history, inventory mix, or size-ratio history. Multiple includes are unioned, exclusions win, and the permanent plus-size prefix exclusion cannot be overridden. If filtering removes the final feasible candidate, record user SKU exclusion as a contributing reason and expose filtered candidate counts.

### 5.7 Traceable unfulfilment reasons

Create one need slot for each option required and follow it through both loops and fallback. Candidate rejections become events. Every unfilled slot must have a terminal reason, evidence, and contributing reason counts. Validation fails if any positive unfilled need has no reason or if reason counts do not reconcile to unfilled need.

### 5.8 Warehouse inclusion/exclusion

Resolve included warehouses and facilities before building planning ledgers. Both loops use only those ledgers, and Loop 2 retains multi-warehouse splitting. Default scope is NORTH and SOUTH with all three facilities; SOUTH facilities are independently selectable. Use `AV_MASTER_HTMBASE` for allocation planning, then treat Unicommerce as authoritative post-allocation. Missing/infeasible WMS data blocks and flags affected rows only. Excluded stock remains visible in audit so the reason engine can identify stock available only outside scope.

### 5.9 Final store reconciliation

Start from distinct normalized `BRANCH_CODE` values in `OFFLINE_MASTER` and left-join every dependency. Total active stores equal total unique stores minus the 12 hardcoded exclusions. Show full and partial fulfilment separately. A new store without ideal/depth is excluded and flagged; a new store without sales history uses scaled default size fractions; a positive-need store with a missing/zero/invalid target follows all valid targeted stores, is ordered by base stock descending, and receives the approved primary and secondary target flags.

### 5.10 Controlled depth fallback

Use a final exception pass only after every full-depth need across all stores has been attempted. Eligibility requires evidence that same-region, cross-region, and global pooled attempts failed solely because of original depth. There is no continuous or separate 3–4-piece shortfall test: try exactly one direct fallback based on original depth—24→18, 18→15, or 15→12—and stop if it fails. Apply it to every still-unfilled store-fit option, never cascade, never fall back from 12, recompute the curve at effective depth, apply the core minimum, and retain original/effective depth in all outputs.

## 6. Intermediate datasets and contracts

| Dataset | Grain | Purpose |
|---|---|---|
| `run_metadata` | Run | Version, timestamps, config, manually verified freshness context, status |
| `source_audit` | Run × source | Row/key counts, available source timestamps, extraction time, query duration; no V2 freshness decision |
| `store_dim` | Branch | Canonical store attributes and data-quality flags |
| `sku_dim` | SKU group | Category, raw/normalized fit, raw/normalized colour, plus-size flag |
| `warehouse_dim` | Warehouse × facility | Region and facility mapping, included flag |
| `filter_audit` | Branch/fit/SKU/warehouse/facility × rule | Include/exclude/delivery decision and reason |
| `store_sku_inventory` | Branch × SKU × size | Physical, JIT, sellable, full-option status |
| `need_components` | Branch × fit | Formula inputs, old/new mixes, raw and rounded need |
| `store_reconciliation` | Branch | Dependency, scope, need, fulfilment, WMS status |
| `size_ratio` | Branch × fit × size | Historical/default ratio, evidence volume |
| `candidate_base` | SKU × warehouse × facility × size | Eligible dispatchable stock without store cross join |
| `candidate_evaluations` | Need slot × candidate × attempt | Feasibility and reason evidence |
| `allocation_options` | Branch × fit × need slot × SKU | Accepted option-level allocation |
| `allocation_units` | Branch × fit × SKU × size × facility | Physical dispatch rows |
| `stock_ledger_events` | Ordered stock event | Reserve/deduct/release audit |
| `unfulfilled_need` | Branch × fit × need slot | Primary and contributing reason codes |
| `colour_scorecard` | Branch × normalized colour | Start, target, allocated, post mix, miss reason |
| `depth_fallback_audit` | Need slot × attempt | Original/effective depth and eligibility evidence |
| `validation_results` | Run × check | Pass/warn/fail, observed value, details |
| `flagged_issues` | Run × stage × affected entity × issue | Stable flag code, severity, details, and processing outcome |
| `unmapped_fit_corrections` | Raw fit × normalized fallback | Raw value, affected SKUs/rows, source, and `OTHERS` assignment |
| `strategy_comparison` | Store × fit × strategy | V1, V2 heuristic, and global-optimizer shadow comparison metrics |

## 7. Required validation and reconciliation checks

### 7.1 Source and schema checks

- Required tables and columns exist.
- Branch codes and SKU keys normalize without null or duplicate collisions.
- Each branch has one store name, zone, cluster, and cluster POC or is explicitly flagged.
- Each SKU has exactly one normalized fit and colour; invalid colour is explicitly `Others`.
- All approved 11 normalized fits are recognized; residual raw fits map to `OTHERS` and are listed for correction.
- All warehouse values map to approved facilities.
- Ideal CAT/META mixes and colour targets meet their approved sum/tolerance rules.
- Source/extraction timestamps are recorded where available; V2 performs no source-age warning or blocking check.

### 7.2 Need checks

- No approved plus-size SKU contributes to any confirmed excluded need component.
- Sales and inventory mix denominators are category- and size-scope consistent.
- Full-option-unit mix across all denominator fit buckets, including the quarantined `OTHERS` bucket, sums to approximately one when the denominator is positive and is zero when the denominator is zero. Displayed allocation-fit rows alone may sum to less than one when `OTHERS` inventory exists.
- Need is non-negative and integral after rounding.
- Old versus V2 need deltas are reported by store, fit, and cause.
- Stores missing ideal/base stock/target/zone remain in reconciliation.

### 7.3 Allocation checks

- Allocated options never exceed need.
- Every allocated option uses an approved full-size window.
- S/M/L/XL are all at least one for every allocated option.
- Allocated unit sum equals effective depth.
- Normal allocations use original depth; fallback allocations follow only approved hierarchy.
- No SKU is duplicated at a store where the existing rule prohibits it.
- No excluded fit, store, SKU group, SKU status, warehouse, or facility is allocated; no plus-size prefix enters the normal-jeans allocation.
- Store priority and same-region-first behaviour match the configured strategy.
- Colour never causes an otherwise feasible priority fit to remain unfilled.

### 7.4 Stock and WMS checks

- No size-level warehouse or facility balance becomes negative.
- Start stock equals allocated plus residual at identical grain.
- Loop 2 pooled deductions equal physical warehouse/facility deductions.
- Every WMS item and store code is either mapped or the affected row is blocked and flagged.
- Every emitted WMS order row has sufficient authoritative Unicommerce facility inventory.
- Emitted order quantity equals WMS-feasible allocation-unit quantity; planned-but-blocked units reconcile separately.
- Excluded facilities never appear in WMS output.

### 7.5 Reason and reconciliation checks

- `NEED = ALLOCATED + UNFILLED` at store-fit, store, and company levels.
- Every unfilled option has exactly one terminal primary reason.
- Contributing reason counts and terminal reasons are traceable to decision events.
- Total active stores reconcile through hardcoded, user, delivery, dependency, need, allocation, and WMS stages.
- Fully, partially, and completely unfulfilled store groups are mutually exclusive.
- Hardcoded-excluded details include branch code and store name.
- Dashboard summary uses unique stores rather than store-fit row counts.
- Every missing-rulebook store, missing/zero-target fallback, missing ideal/depth exclusion, `OTHERS` fit, and affected-row WMS block appears in `flagged_issues`.

### 7.6 Regression and performance checks

- The temporary validation notebook runs the isolated V1 baseline, V2 heuristic, and V2 global optimizer against the same frozen input snapshot and independent mutable state.
- The isolated V1 baseline matches the original V1 notebook on the frozen fixture before it is used as the comparison control.
- V1 and V2 need changes are separated from allocation-selection changes so every difference is attributable to a named V2 rule.
- Each feature is compared independently: fit mapping, plus-size exclusion, full-option mix, core correction, colour, warehouse filters, and depth fallback.
- Runtime and memory are compared against the current notebook at the same input scale.
- Allocation results are deterministic for the same data/config/version.
- The final production notebook contains no V1 calculation, V1 allocation, or V1 comparison execution path.

## 8. Implementation sequence

1. Resolve all blocking clarification questions and version the approved business rules.
2. Capture a frozen baseline input/output fixture and document current expected mismatches.
3. Create the temporary V1-versus-V2 validation notebook and the clean V2 production notebook as separate artifacts; isolate V1-only and V2-only runners and share only reusable utilities.
4. Verify the isolated V1 baseline runner against the original V1 notebook on the frozen fixture.
5. Refactor connection, extraction, normalization, and outputs into reusable functions without changing the verified baseline behaviour.
6. Build canonical store/SKU/warehouse dimensions and source-audit checks.
7. Implement the unified filter engine and store reconciliation, keeping default Pan-India scope.
8. Implement the approved 11-fit mapping everywhere and run fit-migration comparisons.
9. Implement plus-size exclusion and full-options inventory mix behind separate flags; reconcile need deltas.
10. Replace duplicate split functions with the shared size-curve builder and implement the approved core-size correction.
11. Build included-warehouse, facility-feasible stock ledgers and make both loops use them.
12. Refactor Loop 1 and Loop 2 onto common candidate evaluation, event logging, and transactional stock deduction.
13. Add colour scorecard in shadow mode without changing allocation.
14. Enable the approved colour-aware selection strategy and compare fulfilment before colour compliance.
15. Implement the reason-code engine and require 100% terminal-reason coverage for unfilled need.
16. Implement the controlled depth fallback as a final pass and report uplift versus depth reduction.
17. Derive WMS outputs directly from committed facility deductions and block infeasible rows.
18. Extend overview, consolidated V2 workbook, residual stock, colour, reason, fallback, and comparison outputs with compatibility tests; defer the V2 dashboard `.js` contract to the dashboard-rehaul phase.
19. Run unit, integration, regression, stock-conservation, filter-combination, and performance tests.
20. Run the agreed shadow Pan-India cycles through the validation notebook; business-review allocation differences, reason distributions, colour results, fallback use, WMS feasibility, runtime, and reconciliation.
21. Apply the approved acceptance framework and obtain production approval.
22. Archive the validation notebook and V1 baseline adapter, promote the V2-only production notebook, and retain the original V1 assets only for agreed rollback/audit purposes.

## 9. Clarification decision register

Answers supplied on 2026-09-03 are recorded below as approved. Earlier approved answers for Questions 51, 58, 60, and 62 remain in force. The Unicommerce colour-conflict rule in Section 9.11 is also approved.

### 9.1 Eleven-fit framework

1. What are the exact 11 normalized fit labels?
2. What is the complete raw-fit-to-normalized-fit mapping for catalogue, ideal, warehouse, and sales data?
3. Should ideal `META1` values already in normalized form use the same mapping table?
4. Should an unmapped fit block the run, quarantine only the affected SKU/store-fit, or map to a named fallback? The current default-to-Straight behaviour must not be retained or removed without approval.

    **Approved answers 1–4:** The 11 normalized fits are BAGGY, LOOSE, FLARED, CARROT, SLIM, BOOTCUT, BALLOON, SKINNY, REGULAR, BARREL, and STRAIGHT. Approved aliases are documented in Section 03. Use the same ordered normalizer for catalogue, warehouse, sales, and idempotent ideal-fit validation. Normalize spelling/spacing/separator variants using explicit aliases, including `TAPPERED`; do not use uncontrolled fuzzy matching. Unmatched values map to the separate fallback bucket `OTHERS`, never Straight, and must appear in `unmapped_fit_corrections` for correction.

    **Approved `OTHERS` treatment:** `OTHERS` is quarantine/reporting-only. Do not use these rows in need or allocation even if an ideal `OTHERS` row exists. Add the raw fit, source, affected rows/SKUs, and exclusion outcome to the process flags and unmapped-fit correction worksheet.

### 9.2 Plus-size exclusion

5. Is the current hardcoded SKU-prefix list the authoritative way to identify plus-size SKUs? If not, which table/column is authoritative?
6. Does “exclude from need calculation” mean exclude plus-size SKUs from sales, inventory, JIT, full-option counts, total-current-inventory basis, and size-ratio history, or only from the `FULL_OPTIONS` count?
7. Should plus-size SKUs also be excluded from the allocation candidate pool and all standard-size outputs?
8. Should excluded plus-size activity remain visible in a separate audit report?

    **Approved answers 5–8:** The supplied 18-prefix starts-with list is authoritative. Plus-size SKUs are removed from sales, physical inventory, JIT, full-option units/counts, all need denominators, size-ratio history, allocation candidates, and normal-jeans outputs. They cannot be re-included by user filters. No separate plus-size activity report is required; V2 only validates that no plus-size SKU leaked into normal-jeans processing.

### 9.3 Full-options inventory mix

9. Is the new mix `full-option count for store-fit / total full-option count for the store`, or should it be based on units contained in full-size options?
10. Which definition makes a store SKU a “full option”: the current health rule (at least three core and four total sizes), the allocation rule (approved six/five/four windows), or another rule?
11. Does full-option availability include JIT, physical inventory only, or separate sellable/dispatchable definitions?
12. When a store has zero full options, should its full-option inventory mix be zero, null with a fallback, or handled by another approved rule?
13. Should the `MAX(base_stock, total_current_inventory)` basis continue, and should `total_current_inventory` be Jeans-only? The current notebook's delta CTE is not category-filtered.

    **Approved answers 9–13:** Inventory mix is unit-based only within qualifying full options: qualifying physical+JIT units for the store-fit divided by qualifying physical+JIT units in every non-plus Jeans full option at that store. A non-plus store SKU qualifies under the current health rule of at least three core sizes and at least four total XS–XXL sizes using combined physical+JIT availability. Include all physical+JIT XS–XXL units in every qualifying option, including cases where physical and JIT together form the full option. The denominator includes fits with zero need, no ideal requirement, no current supply requirement, fit-filter exclusion, and the quarantined `OTHERS` bucket; none may be removed merely because it cannot receive allocation. `OTHERS` still receives no need/allocation. Allocation candidates retain V1's six/five/four full-size windows. Set the mix to zero when the denominator is zero. Remove `MAX(base_stock, total_current_inventory)` and use `BASE_STOCK` only.

    **Current `server.py` rule presented for approval:**

    - `At Store`: physical size inventory alone satisfies the current health full-option rule.
    - `Fresh`: total physical inventory for the store-SKU is zero and combined physical+JIT size availability satisfies the health full-option rule; with zero physical inventory this is effectively a JIT full option.
    - `Replenishment`: `Actual Full Options - At Store Full Options - Fresh Full Options`; operationally, this captures cases where JIT completes an existing physical cut-size option, plus any residual classification cases.
    - Approved V2 treatment: Fresh/Replenishment labels remain valid for reporting, but they do not exclude combined physical+JIT full options from the inventory mix. If physical plus JIT together satisfies the health full-option rule, all physical+JIT XS–XXL units in that option are included.

### 9.4 Core-size minimum

14. Does the S/M/L/XL minimum apply to each allocated SKU option's size split, to an aggregated store-fit size need, or to another calculation?
15. When one or more core sizes are raised from zero to one, must total allocated units remain exactly equal to depth?
16. If depth must remain fixed, what is the approved trim/rebalance order? May V2 reuse the current L, M, S, XL, XXL, XS overage trim order while never reducing a core size below one?
17. If warehouse stock cannot support the corrected core minimum, should the candidate receive `CORE_SIZE_STOCK_SHORTAGE` and continue to the next candidate?

    **Approved answers 14–17:** Apply the minimum separately to every allocated SKU option for the store-fit after historical/default ratio rounding. Force S/M/L/XL to at least one, preserve exact total depth, and rebalance using V1's L, M, S, XL, XXL, XS trim order without taking any core size below one. If stock cannot satisfy the corrected curve, tag `CORE_SIZE_STOCK_SHORTAGE` and continue to the next candidate.

### 9.5 Colour guardrail

18. Which source table and column contain the raw SKU colour, and at what key grain is it reliable?
19. Should missing or invalid colours map to `Others` as stated in `color_theory.md`, or should missing mappings be quarantined for data quality before that fallback?
20. Confirm that `color_theory.md`'s five families and fixed targets/ranges supersede the earlier multi-family chat proposal.
21. Confirm that the controlled base is sellable full-size units including allocated units. Does “sellable” include JIT?
22. Should V2 launch with the deterministic colour-aware heuristic, a global optimizer, or both with one in shadow mode?
23. If heuristic, where exactly should colour rank relative to same-region, status, residual stock, and live date? `color_theory.md` provides objective order, but the current notebook evaluates region in separate passes.
24. Is the current lowest-warehouse-stock-first ordering intentional, or should scarce complete curves be preserved using a different approved rule?

    **Approved answers 18–24:** Store raw colour comes from `OFFLINE_MASTER.COLOR`; warehouse raw colour comes from `UNICOMMERCE_LIVE_INVENTORY.COLOR`. Missing/invalid colour maps to `Others`. The five-family targets/ranges in `color_theory.md` supersede the earlier proposal. The starting colour base includes all physical+JIT units belonging to qualifying non-plus full options, including physical+JIT combinations classified as Replenishment. Compare the deterministic colour-aware heuristic with the global optimizer in shadow during pre-cutover validation, but launch only the heuristic as production V2. Keep separate region passes and rank candidates by status, colour, lowest residual stock first, then live date within the applicable pass. Compare the two V2 strategies on fit fulfilment, colour compliance, unfulfilled options, same-region sourcing, fallback, warehouse use, changed stores, and WMS feasibility. Do not continue optimizer execution after cutover unless Kanishk explicitly authorizes a transition after 5–6 heuristic production runs.

### 9.6 Filters and delivery behaviour

25. Confirm proposed filter semantics: OR within a field, AND across fields, and exclusion wins over inclusion on conflict.
26. Should store-name matching be exact after normalization, exact raw text, or approved substring matching?
27. If a branch code and store name identify different stores in the same include request, should their conditions be ANDed or treated as alternative store identifiers?
28. For fit filters, should excluded fits be removed before need calculation or calculated and shown as filtered-out need in audit?
29. Does “same behaviour as the existing delivery filter” refer to its intended schedule logic before the final forced reset, or to the current effective behaviour where all schedule exclusions are cleared?
30. When delivery filtering is enabled, should explicit store/cluster inclusion continue to bypass the schedule?
31. When both North and South fresh days exist, should V2 continue choosing the earlier weekday, or should the store's zone determine the applicable rulebook?
32. Should a store missing from the delivery rulebook be excluded, included with warning, or block the run?
33. Do delivery filters apply only to Fresh allocation, or to all candidate statuses in this engine?

    **Approved answers 25–33:** Multiple values within every include/exclude list are supported. Store-identifying includes by branch code and store name are unioned, so three branch codes plus one different store name select four stores. Exclusions remove all matched entities and win over inclusions. Store names use V1-style exact comparison after uppercase alphanumeric normalization. Fit need is calculated and shown in audit before excluded fits are prevented from allocation. Delivery uses the intended V1 schedule logic before the forced reset and is an on/off toggle; when on, schedule-eligible stores are unioned with explicit included stores/clusters, while exclusions still win. Continue choosing the earlier valid North/South day. Missing-rulebook stores are excluded and flagged. Delivery scope applies to all candidate statuses.

    **Answer to the doubt in Question 25:** Yes. OR/set-membership inside each list guarantees that every entered value is included or excluded. The engine will print resolved matches and unmatched filter values before allocation, preventing a mistyped value from being silently ignored.

    **Approved combined-selector treatment:** Union all stores matched by branch code, store name, cluster, or cluster POC. Fit, SKU-group, warehouse, and facility scopes then apply to that resulting store union. Exclusions still win.

### 9.7 Warehouse controls and WMS feasibility

34. What are all valid logical warehouse values and their exact WMS facility mappings?
35. Confirm warehouse filter semantics and whether exclusion wins on an include/exclude conflict.
36. If SOUTH is included, are both `SAPL-WH2` and `SAPL-WH1` automatically included, or must facilities be separately selectable?
37. Should Loop 2 be allowed to split one option across multiple included warehouses as it does now?
38. Must facility-level Unicommerce inventory become a pre-allocation hard constraint? This is recommended to eliminate infeasible WMS output but changes current behaviour.
39. If the warehouse availability table and Unicommerce inventory disagree, which is authoritative and should the lower quantity be reserved?

    **Approved answers 34–39:** Logical mappings are NORTH → `SAPL-NORTH-TAURU` and SOUTH → `SAPL-WH1`, `SAPL-WH2`. Default scope includes both warehouses and all three facilities. Warehouse/facility exclusions win. SOUTH facilities must be independently selectable. Loop 2 retains multi-warehouse splitting. Keep V1's `AV_MASTER_HTMBASE` planning basis rather than making Unicommerce a pre-allocation constraint; Unicommerce is authoritative during post-allocation facility validation.

    **Approved explicit-SOUTH treatment:** If SOUTH is explicitly included, at least one SOUTH facility must be explicitly selected. An empty facility list is an invalid configuration and must be reported before allocation. The default Pan-India run remains a separate case and includes both SOUTH facilities plus the NORTH facility.

### 9.8 Hardcoded store exclusions and new stores

40. What is the authoritative hardcoded-exclusion list? Current notebook and dashboard lists differ.
41. What is the business reason for each excluded branch, and are effective dates required?
42. What qualifies as an active store for “Total unique stores”?
43. For “stores with need fulfilled,” does fulfilled mean all need fulfilled, any need fulfilled, or should both full and partial metrics be shown? The plan recommends both.
44. How should a newly added store with no current-month target be prioritized: remain in reconciliation but ineligible, receive a fallback rank, or use another target source?
45. How should a new store with no sales history receive size ratios? May the existing default 1:3:4:4:2:1 rule continue?
46. How should a new store with no ideal/depth row be handled? No rule is defined in the current code or request.

    **Approved answers 40–46:** The authoritative hardcoded exclusions are `98, 76, 94, 133, 120, 123, 139, 157, 155, 154, 146, 104`; they represent A+B or closed stores and require no effective dates. Total active stores equal distinct store-universe branch codes minus these 12 exclusions. Show fully and partially fulfilled stores separately. A new store with missing/zero current-month target receives a fallback rank and process flag rather than being silently dropped. A new store without sales history uses the V1 1:3:4:4:2:1 fractions scaled from depth 15 to actual depth. A new store without ideal/depth is excluded for the run and flagged.

    **Approved unique-store universe:** Use distinct normalized `BRANCH_CODE` values from `OFFLINE_MASTER`. Total active stores equal that universe minus the 12 hardcoded exclusions.

    **Approved fallback-rank rule:** All rows with a valid positive target retain the existing target/base-stock rank. Positive-need rows with no usable target follow all valid targeted rows and are ordered by base stock descending. Assign the shared primary flag `TARGET_UNUSABLE_FALLBACK_RANK`; use a specific secondary flag for `TARGET_MISSING`, `TARGET_ZERO`, or `TARGET_INVALID`. Missing, explicit zero, and invalid/unparseable targets all receive the same fallback-rank behaviour.

### 9.9 Controlled depth fallback

47. What is the exact shortfall condition: exactly 3 or 4 pieces, at most 4 pieces, or another definition?
48. How should 24→18 be reconciled with the stated approximately 3–4-piece shortfall, since that hierarchy step reduces depth by six?
49. Is shortfall measured as `original depth - total candidate stock`, `original depth - maximum feasible size-curve units`, or another quantity?
50. Can fallback be applied to every unfilled option at a store-fit, or is there a maximum number/percentage of fallback options per store, fit, or run?

    **Approved answers 47–50:** The former approximate 3–4-piece shortfall test is superseded. There is no continuous fallback and no separate shortfall metric controlling eligibility. After original-depth attempts fail solely because of depth, test exactly the direct fallback assigned to the original depth. Thus 24→18 is valid despite a six-unit reduction. Apply the direct fallback to every still-unfilled option in the store-fit.

    **Answer to Question 49:** Because eligibility is now based on actual size-curve feasibility at original and mapped fallback depth, neither proposed shortfall formula controls the decision. V2 should still record total candidate stock, maximum feasible curve units, and `DEPTH_REDUCTION = ORIGINAL_DEPTH - EFFECTIVE_DEPTH` as audit evidence, but not use an additional unapproved threshold.
51. Should fallback test same-region and cross-region stock before it is allowed, ensuring depth is truly the sole cause across both loops?

    **Decision — approved:** Yes. V2 must use the following sequence for every unfilled option before allowing depth fallback:

    1. Attempt allocation from the same-region warehouse at the original depth.
    2. Attempt allocation from cross-region warehouses at the original depth.
    3. Attempt allocation from the eligible global pooled stock at the original depth.
    4. Confirm that all original-depth attempts failed solely because sufficient depth was unavailable—not because of a missing core size, invalid size window, store-SKU exclusion, fit unavailability, warehouse exclusion, SKU eligibility, or WMS/facility infeasibility.
    5. Only then apply the next approved depth fallback step.

    Maintaining the store's original planned depth takes priority over avoiding cross-region sourcing. Cross-region freight avoidance must not silently trigger a lower-depth allocation.
52. Does fallback retain the same six/five/four window rules as the loop in which the candidate is found?
53. Should size ratios be recomputed at the lower effective depth and then receive the core-size minimum correction?
54. May an option move through more than one fallback step in one run (for example 24→18→15), or only one step from its original depth?
55. Should fallback allocations be allowed only after all full-depth needs across all stores have been attempted, as proposed?

    **Approved answers 51–55:** Retain the previously approved original-depth sequence in Question 51. Fallback retains the six/five/four window rules of the relevant loop, recomputes the size ratio at fallback depth, and then applies the core minimum correction. Each option may take only one direct step from its original depth; 24 cannot continue from 18 to 15 in the same run, and original depth 12 has no fallback. The fallback pass starts only after all full-depth needs across all stores have been attempted.

### 9.10 Reasons, outputs, and operating controls

56. Should one primary terminal reason plus contributing reasons be output, or are multiple equal-status reasons preferred?
57. Who owns approval of the reason-code precedence and wording shown to business users?

    **Approved answers 56–57:** Output one primary terminal reason plus all contributing reasons and candidate-rejection evidence. Kanishk, the user/business owner currently directing this design, owns approval of reason precedence and business wording.
58. Which outputs are mandatory for the first V2 release, and must existing filenames/columns remain byte-compatible?

    **Decision — approved:** Use a dual-output approach for the first V2 release.

    - Continue generating the existing V1 legacy operational files alongside V2. Preserve their mandatory filenames, required columns, column meanings, formats, and downstream compatibility. True byte-for-byte identity is not required because allocation values, dates, and row order can change between runs.
    - Generate one consolidated V2 workbook instead of multiple separate V2 files. The workbook must contain separate, properly labelled worksheets for all V2 operational-control and audit datasets, including at minimum:
      - Run metadata and configuration snapshot.
      - Source audit and data-freshness details.
      - V2 allocation overview.
      - Store reconciliation, including hardcoded exclusions and newly added or incomplete stores.
      - Need-calculation components and V1-versus-V2 need comparison.
      - Option-level allocations and size/facility-level allocation details.
      - Colour scorecard.
      - Depth-fallback audit.
      - Primary and contributing unfulfilment reasons.
      - Decision-event or candidate-rejection audit.
      - Filter, delivery, store, fit, SKU-group, warehouse, and facility exclusion audit.
      - Flagged issues with stable codes, severity, details, and affected-row outcome.
      - Unmapped-fit correction list for raw values assigned to `OTHERS`.
      - Starting stock, allocated stock, ending/residual stock, and stock-conservation reconciliation.
      - WMS mapping and feasibility checks.
      - Validation results and run-level pass/warn/fail status.
      - V1, V2 heuristic, and global-optimizer shadow strategy comparisons where applicable.
      - Comparative tracking fields required to compare individual allocation runs over time.
    - Every V2 worksheet must carry the appropriate comparison keys, including `RUN_ID`, run timestamp, rule/configuration version, branch code, fit, SKU, allocation pass, original depth, effective depth, and other applicable decision identifiers. This will support the planned day-to-day and allocation-to-allocation dashboard tracking.
    - V2 `.js` dashboard export is deferred from the first V2 release. After the allocation engine is completed, the dashboard will be overhauled in the next phase and the governed workbook datasets will then be exported into an improved `.js` contract for operational and comparative dashboard tracking.

    This decision preserves current operations while creating one complete, auditable V2 data package for the future dashboard rebuild.
59. May the dashboard schema be extended immediately, or must V2 emit a legacy object plus a separate V2 audit object?

    **Decision — approved:** “Separate V2 audit object” means the governed datasets/worksheets inside the consolidated V2 workbook. V2 does not create a second audit `.js` object in this phase. Continue the legacy dashboard object for compatibility and defer the improved V2 `.js` contract to the dashboard-rehaul phase.
60. What source-freshness thresholds should warn versus block a run?

    **Decision — approved:** V2 will not apply source-freshness thresholds, warnings, or blocking checks. It must run regardless of source age, with source freshness verified manually by the business owner before execution. Automated warning and run-blocking limits are deferred to V3.

    V2 must only record source-timing evidence in the consolidated V2 workbook. For every source, record where available:

    - Source/table name.
    - Native source refresh or snapshot timestamp.
    - Maximum business-data timestamp relevant to the extract.
    - V2 extraction/query timestamp in IST.
    - Whether a native refresh timestamp was available.
    - Run ID and source row count.

    If a source has no reliable native refresh timestamp, V2 must record that freshness is `NOT_VERIFIABLE_FROM_SOURCE` and retain the extraction timestamp. This status is informational only and must not warn, block, skip stores, or alter allocations in V2.

    **Analytical view:** This is a practical phased decision because it keeps V2 focused on allocation logic, reconciliation, colour, filtering, reasons, warehouse controls, and depth fallback without introducing potentially incorrect freshness limits before source refresh schedules are governed. The trade-off is operational risk: stale inventory can produce infeasible allocations, stale targets or sales can distort need and priority, and manual checks depend on consistent human execution. Recording timestamps now is therefore essential—it creates the evidence needed to measure actual source delays and define defensible source-specific warning and blocking thresholds in V3. Until V3, the run operator remains explicitly responsible for confirming freshness before approving V2 outputs for dispatch.
61. Should missing WMS store mapping, item mapping, facility inventory, or cost price block the whole run or only affected rows?

    **Approved answer 61:** Block only affected rows and add them to `PROCESS_FLAG_CODES` / `flagged_issues`; do not block the whole notebook run. Because Unicommerce is authoritative post-allocation, affected rows must not enter the emitted WMS order. Reconcile planned allocation, WMS-feasible quantity, and blocked quantity separately.
62. What acceptance thresholds define a successful shadow run: fulfilment, colour compliance, fallback usage, WMS feasibility, runtime, and reconciliation error count?

    **Decision — approved framework:** Evaluate every shadow run using non-negotiable hard gates plus V1-relative performance criteria. V1 and V2 must use the same frozen source snapshot, scope, and independent stock state. During shadow testing, only V1 produces the official WMS output; V2 remains comparison-only until approval.

    **Hard production gates — all must pass:**

    - 100% of allocated size-units are WMS-feasible: valid store/item/facility mappings and sufficient committed facility inventory.
    - Zero negative stock balances and zero unexplained stock-conservation differences.
    - Zero unexplained need, allocation, store, or output reconciliation errors.
    - Zero allocations to excluded stores, fits, warehouses, facilities, SKU statuses, or other ineligible records.
    - 100% of allocated options contain S, M, L, and XL and satisfy the approved size-window rule.
    - 100% of unfulfilled need slots have one primary terminal reason and traceable contributing reasons.
    - 100% of depth-fallback allocations follow the approved original-depth sequence, fallback hierarchy, eligibility evidence, and depth-12 floor.
    - Identical source snapshot, configuration, and rule version produce deterministic V2 results.
    - Required V1 legacy output contracts and the consolidated V2 workbook are generated successfully.

    **Comparative performance criteria:**

    - Overall V2 option and dispatchable-unit fulfilment must be equal to or higher than V1 on the same snapshot and scope.
    - Store-, fit-, cluster-, and priority-band comparisons must expose any localized reduction; an overall gain must not hide an unapproved material loss for high-priority stores or strategic fits.
    - V2 colour-range compliance and distance from target should improve versus the V1 post-allocation baseline without overriding fulfilment or any hard constraint. Feasible-stock limitations must carry explicit colour miss reasons.
    - Depth fallback must create measurable fulfilment uplift, remain an exception, and never be used when original depth is feasible through same-region, cross-region, or eligible global pooled stock.
    - V2 runtime must remain inside the operational window required to prepare and release allocation/WMS outputs.
    - Every V1-versus-V2 need and allocation difference must be attributable to a documented V2 rule or approved defect correction.

    Exact numeric limits for colour improvement, maximum fallback usage, localized fulfilment change, and runtime will not be invented before evidence exists. The validation notebook must record these measures across the agreed shadow runs; the resulting distributions will be used to approve realistic numeric production thresholds. WMS feasibility, stock conservation, core-size compliance, terminal-reason coverage, deterministic execution, and reconciliation remain mandatory at the stated 100% or zero-error levels.

    After the framework is satisfied and V2 is approved, archive the validation notebook and run only the clean `Bottomwear_Allocation_Engine_V2.ipynb` production notebook. The final V2 production notebook must not contain or execute V1 comparison logic.

### 9.11 Approved Unicommerce colour conflict rule

All previously listed follow-ups, including this conflict rule, are now resolved.

V1 does not reverse-derive `SKU_GROUP` from `Item SkuCode`. It generates the item key forward as:

```text
Item SkuCode = TRIM(SKU_GROUP) + '-' + SIZE_CODE
XS=28, S=30, M=32, L=34, XL=36, XXL=38
```

V2 should use this same forward mapping to join each warehouse SKU group/size to `UNICOMMERCE_LIVE_INVENTORY`, rather than stripping an assumed suffix from arbitrary item codes.

**Decision — approved:**

- If different raw `COLOR` values for a SKU group all normalize to the same five-family colour, use that normalized family and flag the raw inconsistency for correction.
- If rows for one SKU group normalize to different colour families, keep the SKU eligible because colour is a soft guardrail, assign `Others` for colour scoring, and add `SKU_COLOR_FAMILY_CONFLICT` with every observed raw/family value to `flagged_issues`.
- Do not silently select one conflicting family by row order, facility, or arbitrary majority.

This rule was approved by Kanishk on 2026-09-03.

### 9.12 Newly approved operational follow-ups

- `OTHERS` fits are quarantine/reporting-only and do not enter need or allocation; qualifying non-plus `OTHERS` inventory still contributes to the store-wide full-option inventory-mix denominator.
- All combined branch/name/cluster/cluster-POC include matches are unioned.
- Explicit SOUTH requires at least one explicitly selected SOUTH facility; otherwise configuration is invalid. Default Pan-India still includes all facilities.
- `OFFLINE_MASTER` distinct branch codes define the store universe.
- Missing, zero, and invalid targets share fallback-rank behaviour after targeted stores, ordered by base stock descending, with a shared primary flag and specific secondary flags.
- The V2 audit object is the consolidated workbook dataset, not a second `.js` object.
- SKU-group filters support both inclusion and exclusion, affect candidates only, and use exact trim/uppercase matching.
- The global optimizer does not continue after heuristic cutover. After 5–6 official heuristic runs, Kanishk will explicitly decide whether to start a global-optimizer transition.

## 10. Definition of ready for implementation

Final implementation code should begin only when:

- V1's forward `SKU_GROUP + '-' + SIZE_CODE` join is validated against actual Unicommerce item codes before colour-aware allocation testing.
- Output compatibility and affected-row blocking policies remain consistent with the approved dual-output design.
- A frozen V1 baseline dataset and expected outputs are available for regression comparison.

This gate prevents undefined rules from becoming accidental production policy.
