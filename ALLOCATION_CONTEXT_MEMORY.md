# Bottomwear allocation — working memory

Created: 2026-08-25.  This is a context note only; no application or allocation code was changed.

## Scope read

- `Copy_of_Denims_allocation_teamfile(v3).ipynb`: 34 cells.  The source is the denims allocation engine.
- `Bottomwear dashboard/`: static dashboard: HTML/CSS, store-health generator and data snapshots, allocation UI and allocation JSON snapshots.
- The `past data` allocation JSON files are byte-identical copies of the current allocation JSON files.  The past store-health data files are different snapshots.

## Denims engine flow

1. Connects to Snowflake; sets IST timezone.
2. Builds store delivery eligibility, but then explicitly resets `schedule_excluded_stores` to an empty set, so the schedule filter has no final effect.
3. Calculates each store-fit's ideal options and need from ideal category/meta mix, opportunity sales mix (7/15/30-day weights 60/25/15), inventory mix, base stock, and depth.
4. Standardizes raw jeans fits to: Straight, Baggy, Bootcut, Carrot, Slim, Skinny.  Any unmatched raw fit defaults to Straight.
5. Creates a warehouse SKU pool only for a SKU that the store does not hold at all (or has zero inventory + JIT).  A SKU already at a store but cut/size-fragmented is excluded from allocation.
6. Prioritizes store-fits by current-month target × category mix, then base stock.  Stores without a MTD target are dropped by an inner join.
7. Allocates greedily in target rank order:
   - Loop 1: same region then cross region; requires the six-size window XS–XXL.
   - Loop 2: global pooled stock; allows 6, 5, or 4-size windows, but always requires S/M/L/XL in the final allocation.
   - A chosen SKU cannot be used again for that store; selected candidates are ordered Fresh, Online NOOS, Store Repeat and then by *lowest* warehouse stock first.
8. Generates a second Unicommerce SKU/facility mapping using a separate live-inventory snapshot.  North outputs the requested quantity even when recorded inventory is insufficient; South falls through to WH1 even where WH1 is insufficient.
9. Exports dashboard JSON, mapping/order files, and a simple unfilled-reason diagnosis.

## Metric definition mismatch to retain

- Store health counts a normal SKU as full-size at >=3 core sizes (S/M/L/XL) and >=4 total sizes.  Loop 1 instead demands all six XS–XXL sizes.  Therefore an option can be healthy in the dashboard but ineligible in Loop 1.
- The engine's special plus-size full-option rule uses 3XL–6XL for listed SKU prefixes, but its allocation size ledger and output use only XS–XXL.  This is an inconsistent size universe.
- Actual/need and dashboard health both include JIT in much of their availability definition.  JIT is not necessarily physically dispatchable stock.
- The ideal table's `META1` is joined directly to the standardized actual fit.  If ideal fit labels are not standardized identically, the full outer join creates an ideal row with zero actual options.

## Stored snapshot evidence

### Allocation snapshot

- Denims run: 2026-08-17; 790 options needed, 655 allocated (82.9%), 135 unfilled; 119 stores, 89 stores affected.
- Denims: Loop 1 = 556 options; Loop 2 = 99 (67 five-size, 32 four-size).
- Trousers run: 2026-08-24; 699 need, 565 allocated (80.8%), 134 unfilled; 104 stores, 65 stores affected.
- Every unfilled option in each allocation JSON is labelled only `Inventory too fragmented to match strict sales ratio (Failed size window)`.
- Both allocation JSON files contain an empty residual list, even though the notebook exports a global ledger CSV.  The dashboard cannot use its residual inventory view to identify recoverable stock.

### Store health snapshot (2026-08-25)

- Denims: 123 stores, 6,721 ideal options, 14,119 current options, 10,997 full-size options.  Yet 237 positive option gaps remain across 110 store-fits / 79 stores.  Zero-full-size rows with an ideal are concentrated in Skinny (35 of 37) and Carrot (2).
- Trousers: 123 stores, 6,968 ideal options, 12,438 current options, 10,042 full-size options.  389 positive option gaps remain across 150 store-fits / 92 stores.  Zero-full-size rows with an ideal: Loose 13, Carrot 5, Custom 2.
- Aggregate option abundance therefore masks local store-fit, size, and depth shortages; total current/full options are not an allocation-feasibility measure.
- Denims health is eight days newer than its allocation snapshot, so it cannot by itself measure execution or gap reduction from that allocation run.

## Dashboard roles

- `server.py`: builds store-health snapshots from Snowflake for denims and trousers; it has separate SQL/calculation logic from the notebook.
- `data.js`, `trousers_data.js`: current Store Health snapshots.
- `allocation_data_denims.js`, `allocation_data_trousers.js`: notebook-exported Allocation Intelligence snapshots.
- `script.js`: Store Health filters, cards, warehouse display, and Excel export.
- `allocation_script.js`: Allocation Intelligence, mapping, reason/eligible drawers, and category switching.  It displays supplied data; it does not solve allocation.
- `index.html`, `styles.css`: static presentation.

## Primary diagnosis hypotheses to test first

1. Fit-taxonomy/ideal-label mismatch creates false zero options and artificial need.
2. The pool excludes existing cut options, so the algorithm fills breadth but cannot repair the most commercially harmful gaps.
3. The engine is stricter than the health definition, and depth/rounding can make viable inventory infeasible. A Loop-1 `window is None` failure can still be retried in Loop 2; permanent `store_sku_success` exclusion applies only when a split exists but yields zero in S/M/L/XL.
4. Greedy rank ordering and lowest-stock-first consume scarce complete size curves early; there is no reservation/fairness/optimization across store-fits.
5. Allocation-to-WMS feasibility is not guaranteed against the second live inventory source, so planned options may not ship.
6. One generic unfilled label, no residual export, stale/misaligned dashboard dates, and no allocation-vs-receipt-vs-availability reconciliation make operational leakage look like "inventory fragmentation."

## Recommended measurement design before changing logic

Build a run-level audit table keyed by run, store, fit, SKU and size with: need before allocation; starting store stock; starting WH stock by facility; eligibility/exclusion reason; candidate rejection reason; allocation; WMS requested; WMS accepted/picked/shipped; goods received; stock after receipt; option status after 1/7/14 days; sales and transfers.  Break lost options into fit mapping, no SKU, insufficient total depth, missing core size, missing tail only, store-SKU exclusion, priority starvation, region restriction, mapping inventory shortfall, and execution/receipt failure.
