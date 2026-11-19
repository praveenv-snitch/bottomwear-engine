# Focused replenishment — design (2026-10-26)

Status: **RPL mode BUILT 2026-10-26**: `bottomwear_rpl_engine.py`, `run_rpl.py`, and
`test_bottomwear_rpl.py` (14 tests). The fresh engine was not modified. **Not built yet:** the
FRESH opt-in "deduct a prior RPL output" (L13), and notebook integration. First run:
`outputs/rpl-jeans-20261026-163740/` (§7). Decisions marked LOCKED were given by Kanishk on
2026-10-26. The §3 score was approved with need added (L14). §4–§5 describe the plan as written
before the build; where they differ, the code is right. Sizing numbers come from the jeans
snapshot `frozen_snapshots/BWV2-20261026-130234-c8abce01` (extracted today).

## 1. Locked decisions (Kanishk, 2026-10-26)

| # | Decision |
|---|---|
| L1 | Trigger: store × SKU with **1 ≤ INVENTORY + JIT_QTY ≤ 8** (≤ 8, not < 8) and the SKU has **ever sold at that store** in `STORE_FACT_ITEMS_OFFLINE`. |
| L2 | Depth = the store × fit `DEPTH` from the ideal table (15 / 18 / 24). |
| L3 | Scarcity priority: that SKU's sales at that store — total units sold, plus a second velocity/mix metric (proposed in §3). |
| L4 | ~~Replenishment first, then fresh on the same ledger in one run~~ — **superseded by L9 (revised)**. Replenishment-before-fresh is now an operating sequence Kanishk follows, not something one run enforces. |
| L5 | SKUs at **0 units** with sales history stay with fresh as `STORE REPEAT`. Replenishment never touches them. |
| L6 | SKUs at **> 8 units with missing sizes** are out of scope for now. |
| L7 | `ORDER_TYPE = "RPL"` on replenishment rows. |
| L8 | **No cap** on replenishment's share of warehouse stock. |
| L9 (revised) | **Separate runs.** Each engine run is either a FRESH run or an RPL run (`run_mode`), with its own extraction, gates and WMS file. |
| L12 | The **15-unit facility minimum does not apply** to RPL output. |
| L13 | Option (b) approved, but **opt-in only**: a FRESH run deducts a prior RPL output from the ledger only when Kanishk asks for it on that run. |
| L14 | Priority score approved, **with the store-fit NEED added**: a store with higher need in that fit is preferred. Built as an equal-weight blend (⅓ each) of the within-SKU percentiles of FIT_NEED, LIFE_SOLD and RECENT_ROS. Ties break on NEED, then ROS, then lifetime sold, then branch. |
| L10 | Replenishment-only depth fallback, **two steps**: 24 → 18 → 15 and 18 → 15 → 12. Depth-15 stores keep the single step 15 → 12. Fresh keeps its one-step ladder. |
| L11 | If the size window can't be completed even at the last fallback depth, **send nothing**. |

**Consequence of separate runs (flagged, not decided):** each run reads its own warehouse snapshot. If
a FRESH run is extracted before the RPL order has left the warehouse, or been reserved in Unicommerce,
both runs can promise the same units. The WMS mapping gate checks each run against live inventory
separately, not the two combined. Options: (a) operating rule: run FRESH only after the RPL order is
pushed to WMS and a fresh extraction reflects it; (b) let a FRESH run optionally take a prior RPL
output and deduct it from the ledger first.

## 2a. Option count with the engine's own filters (same snapshot)

Counted as store × SKU options: a SKU in range at 4 stores counts 4. Built with the engine's
`build_dimensions` + `_prepare_master`.

| Step | Options |
|---|---|
| Jeans, 1 ≤ held ≤ 8, ever sold at the store | 6,776 |
| − plus-size SKUs | −474 |
| − marketplace SKUs | −2 |
| − fit OTHERS / blank / BARREL | −1 |
| − hard-coded excluded stores (`HARDCODED_STORE_EXCLUSIONS`) | −1,714 |
| − zone not NORTH/SOUTH | 0 |
| **In scope** | **4,585** options · 565 SKUs · 133 stores (NORTH 2,490, SOUTH 2,095) |

By fit: STRAIGHT 1,676 · BAGGY 719 · LOOSE 646 · BOOTCUT 583 · SLIM 486 · FLARED 222 · BALLOON 129 ·
CARROT 89 · REGULAR 23 · SKINNY 12. Of the 4,885 in-scope options holding 1–8 units, 300 have never sold
at that store.

## 2. What the data says (measured on today's snapshot, jeans, before fit/plus/MP filters)

- **6,755 store × SKU candidates** (141 stores, 1,025 SKUs). 7,936 rows hold 1–8 units, and 85% of them have sold at the store before.
- Held units: 1 unit 1,514 · 2–4 units 1,687 · 5–8 units 3,554.
- 6,200 of the 6,755 candidates have some warehouse stock for the SKU.
- **Approximate demand at depth 18: ~91,300 units, against 187,369 jeans units in the warehouse (XS–XXL; North 68,295, South 119,074).** Replenishment-first could take about half the warehouse before fresh runs. This is the biggest commercial consequence of L4 (see Q1).
- `STORE_FACT_ITEMS_OFFLINE`, as extracted, has **no date column** (`BRANCH_CODE, SKU_GROUP, SIZE, SHIPPING_QUANTITY`). It gives lifetime units only, so velocity has to come from `OFFLINE_MASTER`.
- Lifetime sold (fact table) vs `OFFLINE_MASTER.TOTAL_SALES`: equal on 75% of candidates, correlation 0.87. Per L1, the fact table is the source.
- `OFFLINE_MASTER` also carries `NATURAL_ROS` / `FINAL_ROS` (identical on every candidate) and `DAYS_SINCE_FIRST_ORDER`. Their definitions aren't documented in this repo, so I don't propose using them.

## 3. Scarcity priority (PROPOSED)

Contention is **per SKU**: several stores want the same SKU group from the same warehouse. So the
queue ranks stores **within each SKU**, not across the whole estate.

```
LIFE_SOLD     = Σ SHIPPING_QUANTITY, STORE_FACT_ITEMS_OFFLINE, store × SKU
RECENT_ROS    = 0.60·(S7/7) + 0.25·(S15/15) + 0.15·(S30/30)      -- units/day, OFFLINE_MASTER
REPLEN_SCORE  = 0.5·pct_rank(LIFE_SOLD) + 0.5·pct_rank(RECENT_ROS)  -- percentiles within the SKU
order: REPLEN_SCORE desc, RECENT_ROS desc, LIFE_SOLD desc, BRANCH_CODE asc
```

Why this second metric:
- **Recent velocity, not sales mix.** The question is which store will sell this SKU faster. Sales mix (the SKU's share of store × fit sales) rewards small stores where one SKU is a big share, even if they sell fewer units.
- **The 60/25/15 weights are the project's existing opportunity-sales weights**, divided per day so the 7, 15 and 30-day windows are comparable.
- **A blend, not a tiebreak.** Lifetime sold is continuous, so a lexicographic sort would almost never reach the second key. The blend lets a newer SKU that sells fast beat an old SKU with a large lifetime total that is selling slowly now.
- **Percentiles within the SKU** keep the two metrics on the same scale, because one counts units and the other is a daily rate.

## 4. Top-up curve (PROPOSED)

For each candidate, in priority order, against the running warehouse ledger:

1. `held[s]` = store units + JIT per size, XS–XXL. This is the same basis as the L1 trigger.
2. Target curve = the existing ratio logic (store × fit sales ratio, ≥ 20 units, else default weights) at depth `D`, on an approved window.
3. `send[s] = max(target[s] − held[s], 0)`. A size the store is already over on is not reduced and doesn't offset the others.
4. **Feasibility = the store's stock after replenishment covers an approved window**, and every `send[s]` is available in the ledger. Windows are tried in the existing order (6-size first). Own zone first, then the other zone, then pooled, as in the fresh passes.
5. Depth-only failure → step down the replenishment ladder (L10: 24→18→15, 18→15→12, 15→12). Still infeasible → send nothing, record the reason (L11).
6. Deduct from the ledger and write RPL rows. The run ends there: no fresh pass and no facility minimum (L12).

Not used: need, `TARGET_MIX`, status ranks, colour guardrail, family rule. The SKU is already fixed.

## 5. Engine changes (additive)

- `RunConfig.run_mode` = `FRESH` (default, today's behaviour) | `RPL`. The notebook and runbook pass it the way they pass `BOTTOMWEAR_CATEGORY`.
- RPL mode: new `build_replenishment_candidates()` (set-based), new pure `build_topup_curve()` reusing `SIZE_WINDOWS` / ratios / `TRIM_ORDER`, and a new `run_replenishment()` loop on the warehouse ledger. Then the existing `map_wms_feasibility`. `apply_facility_minimum_order` is skipped.
- RPL gates: `RPL_TRIGGER_COMPLIANCE` (1–8 held, ever sold), `RPL_POST_WINDOW_COMPLIANCE`, `RPL_UNITS_EQUAL_TOPUP`, `RPL_NO_ZERO_HELD_SKU` (L5), `RPL_DEPTH_LADDER` (L10), plus the existing `NO_NEGATIVE_STOCK`, `STOCK_CONSERVATION`, `WMS_100_PERCENT_FEASIBLE`, plus-size and exclusion gates. Fresh-only gates (need reconciliation, colour, family) don't run in RPL mode.
- `ORDER_TYPE` comes from `run_mode` (`RPL` / `FRESH`) instead of the hard-coded literal. RPL file name: `wms_format - RPL - <label> - <date>.csv`.
- FRESH mode stays byte-identical to today; a regression test on a frozen snapshot will check this.

## 7. First run — jeans, snapshot `BWV2-20261026-130234-c8abce01`, all stores (2026-10-26)

Output: `outputs/rpl-jeans-20261026-163740/`. **All 22 gates PASS**, and WMS is 100% feasible
(12,395 / 12,395 units). All 129 store names resolve in Unicommerce.

| | |
|---|---|
| Store × SKU rows holding 1–8 (active fits, ex plus/MP) | 7,335 |
| − hard-coded excluded stores | 2,482 |
| − never sold at the store | 293 |
| **Eligible** | **4,560** |
| **Topped up** | **991 (21.7%)** · 12,395 units · 129 stores · median 12 units per option, min 4, max 23 |
| Unfilled | 3,569 |

Eligible is 4,560, not the 4,585 counted earlier, because duplicate store × SKU rows are now summed
first (branch 150 and the Bouleward Walk mapping; one row at 142).

- **Unfilled reasons:** depth short even after fallback 1,464 · stock taken by a higher-priority
  store 1,442 · a window size missing everywhere 650 · no warehouse stock 13.
- **By fit (options / units):** STRAIGHT 334/4,166 · SLIM 305/4,150 · BAGGY 134/1,592 · BOOTCUT 63/688 ·
  FLARED 63/831 · LOOSE 58/616 · BALLOON 14 · CARROT 13 · REGULAR 6 · SKINNY 1.
- **Depth:** 745 options at original depth, 246 on a fallback step (18→12 alone: 119).
- **Windows:** M-L-XL-XXL 665 · 6-size 181 · S-XXL 70 · S-XL 57 · XS-XL 11 · XS-L 7.
- **Warehouses:** NORTH-TAURU 5,578 · WH2 5,419 · WH1 1,398.

Reading it:
- **Fill is limited by small-size scarcity, not by the logic.** Of the in-scope pool, XS is 8,560
  units and S 7,646, against L at 62,754. Two-thirds of the top-ups land on M-L-XL-XXL.
- **About 1,440 misses are contention between stores:** the stock existed, and a higher-ranked store took it.
- **Unfilled is the "send nothing" rule working (L11).** The 1,464 depth-short options would mostly
  be served by a partial-size send.
- The earlier ~91k-unit demand estimate was a ceiling. Actual placement is 12.4k units, so RPL
  takes far less warehouse stock than feared.

### 7.1 Review of the first run (2026-10-26, no code changed)

- **Fill falls as the store gets thinner.**

  | Held | Eligible | Topped up | Fill |
  |---|---|---|---|
  | 1–2 | 1,178 | 104 | 8.8% |
  | 3–5 | 1,044 | 196 | 18.8% |
  | 6–8 | 2,338 | 691 | 29.6% |

  The most broken options are served least.
- **Recent velocity is suppressed by the stockout itself.** Median RECENT_ROS is 0.000 at 1–2 held,
  0.112 at 3–5 and 0.134 at 6–8. Median lifetime sold is 15 / 16 / 13, so the thin stores have sold
  as much or more. The ROS third of the score penalises a store for being out of stock.
  Example, 4JE125-05: stores 37 and 132 sold 45 lifetime each, but rank 7–8 on ROS ≈ 0.05.
- **Skip-and-continue:** when a higher-ranked store needs more than the warehouse has left, a
  lower-ranked store that needs less can still be served. In 4JE125-05, rank 2 (store 22, holding 3)
  missed, while rank 3 (store 26, holding 8) was served. This is deliberate, because otherwise the
  stock is stranded, but it hasn't been agreed.
- **Partial-send upside (upper bound):** 1,280 of the 1,464 depth-short options could reach a complete
  window with a partial send, about 7,000 units, a median of 4 units below the lowest ladder depth.
  Each option was checked separately against the closing ledger, so this overstates the total.
- **Smaller notes:**
  - No sale stock was used (FRESH 11,719, ONLINE NOOS 676).
  - 60 top-ups count JIT as held (114 units). If JIT doesn't land, those stores end below full size.
  - 4 stores got nothing: 159 Goldust Patiala, 161 Punjabi Bagh, 171 Hesaraghatta and 27 CC Mangalore. All four are low-velocity, with mixed reasons.
  - 322 of 565 eligible SKUs moved. The largest store top-up was 443 units (Kankarbagh).

### 7.2 Second run: velocity as a tiebreak only (2026-10-26)

**Decisions:**
- **L15:** the priority score is 50/50 store-fit NEED and lifetime sold, both percentiles within the
  SKU. Recent velocity is only the first tiebreak.
- **L16:** skip-and-continue is agreed.
- Sale stock is already allowed (`exclude_sale_stock=False`, as in fresh). The source changed:
  AV_MASTER held EOSS 20,725 / 20,084 / 19,072 units on 10-12 / 10-16 / 10-21, and **none on 10-26**.
  COLLECTION has also gone and ONLINE_NOOS (11,949) has appeared.

**Run:** `outputs/rpl-jeans-20261026-172405/`. All 22 gates PASS. **994 / 4,560 topped up (21.8%)**,
12,464 units, 129 stores. Fill by held units: 1–2 **11.5%** (was 8.8%), 3–5 18.0%, 6–8 28.7%.

**Topped-up options by the depth they reach:**

| Depth reached | Options | Share | Units sent | Avg held → sent → after | Stores | SKUs |
|---|---|---|---|---|---|---|
| 24 | 211 | 21.2% | 3,967 | 5.8 → 18.8 → 24.6 | 32 | 99 |
| 18 | 476 | 47.9% | 6,070 | 5.8 → 12.8 → 18.5 | 92 | 159 |
| 15 | 155 | 15.6% | 1,427 | 6.2 → 9.2 → 15.4 | 65 | 133 |
| 12 | 152 | 15.3% | 1,000 | 5.8 → 6.6 → 12.4 | 74 | 129 |

Original → reached: 24 stays 24 for 211, steps to 18 for 30, to 15 for 31. 18 stays 18 for 446, steps to
15 for 53, to 12 for 132. 15 stays 15 for 71 and steps to 12 for 20. 910 options land exactly on the
depth inside the window; 84 sit slightly above it because the store already held more than the target
in one size.

**The 1,462 depth-short options at depth 12 / 10 / 8** (same rigid curve, against the closing ledger):

| Best depth reachable | In priority order (realistic) | Each option checked alone (upper bound) |
|---|---|---|
| 12 | 5 (29 u) | 7 |
| 10 | 28 (159 u) | 68 |
| 8 | 91 (341 u) | 162 |
| Not even 8 | 1,338 | 1,225 |

**Lower depth is not the lever: the curve's shape is.** Every one of the 1,462 has every size of
some window available (store + warehouse). The warehouse still holds a median of about 110 units of
the SKU across the window's sizes. They fail because the store's size ratio asks for, say, M = 4
while the warehouse has M = 1 and L = 60. One thin size fails the option at every depth. This is
known-defect hypothesis 3 again, now measured on RPL. **Illustration only, not built:** a curve
that caps each size at what's available and gives the deficit to the sizes that have stock would
fill **734 of the 1,462** in priority order, about 10,500 units. 643 of those land at the original
depth. The cost is a skewed curve: full size, but heavy in the sizes the warehouse has.
**Decision L17 (Kanishk, 2026-10-27): keep the rigid ratio curve for now.** The capped curve is not built.

### 8. Trigger revised: cut size, held ≤ 18, need > 0 (2026-10-27)

**L18 (Kanishk):** replenish only **cut-size** options, using the dashboard definition
(`server_build.full_size_predicate`: full = ≥3 of S/M/L/XL **and** ≥4 of 6 sizes, physical + JIT; cut =
held but not full). The held bar rises to **≤ 18**. Sales history is still required.
**L19:** **NEED > 0 is a gate**, not only a ranking term. Rule version `BOTTOMWEAR_RPL_2026-10-27`; 18 tests.

**Run** on snapshot `BWV2-20261027-112857-56c9f907` → `outputs/rpl-jeans-20261027-150448/`. 22/22 PASS,
WMS 100% feasible, all store names resolve.

Funnel of 18,882 store × SKU rows holding 1–18:

| Outcome | Rows |
|---|---|
| Already full size | 10,219 |
| Never sold at the store | 3,075 |
| Hard-coded excluded store | 2,720 |
| Fit need = 0 | 768 |
| **Eligible** | **2,100** |

**394 topped up (18.8%)**, 3,679 units, 109 stores, 163 on a fallback depth.

| Held | Eligible | Topped up | Fill | Units |
|---|---|---|---|---|
| 1–4 | 1,081 | 96 | 8.9% | 1,498 |
| 5–8 | 594 | 99 | 16.7% | 1,166 |
| 9–12 | 295 | 100 | 33.9% | 716 |
| 13–18 | 130 | 99 | 76.2% | 299 |

Against the 11:35 run (633 options): 159 options are in both. Of the 474 dropped, 380 were already
full size, 83 had need 0, and 11 are eligible but unfilled now.

### 9. Depth cap and thinner-first ranking (2026-10-27)

**L20, cap:** the store total after RPL (held in every size, plus what's sent) may not exceed
effective depth (`RPL_OVER_DEPTH_TOLERANCE = 0`). Units are trimmed one at a time from the window size
with the largest send, never taking a window size below 1. If held stock alone keeps the option over,
it is marked CAP_LIMITED and allowed. New gate `RPL_POST_TOTAL_WITHIN_CAP`.
**L21, ranking:** `RPL_PRIORITY_MODE = HELD_FIRST`, fewest-held bucket first, then the score.
**Never-sold label fixed:** the full-size check now runs before the never-sold check. Of the old 3,075
"never sold", 2,894 were full size and 181 cut.

Measured on snapshot `BWV2-20261027-112857-56c9f907`:

| Variant | Options | Units | Fill at 1–4 / 5–8 / 9–12 / 13–18 held | Above depth |
|---|---|---|---|---|
| Score, no cap (15:04 run) | 394 | 3,679 | 8.9 / 16.7 / 33.9 / 76.2% | 150 |
| Score + cap | 491 | 3,792 | 8.8 / 20.4 / 53.2 / 90.8% | 65 (all cap-limited) |
| **Held-first + cap (adopted)** | **492** | **3,909** | **11.5 / 18.9 / 47.8 / 88.5%** | 64 (all cap-limited) |
| Score with ⅓ low-held + cap | 490 | 3,884 | 10.0 / 19.4 / 50.8 / 90.0% | 67 |

The cap adds about 100 options, because smaller sends fit the stock. Held-first moves 41 options
(+29 at 1–4 held) but leaves the total unchanged: ranking only decides contested SKUs (about 200 options
lost stock to a higher-ranked store). Low fill at 1–4 held is mainly feasibility, not order. Those
options need more units, and the sizes they need are often missing.

**Official run:** `outputs/rpl-jeans-20261027-153253/`. 23/23 PASS, 492 options, 3,909 units, 117 stores.
428 options land exactly on depth. 64 are cap-limited at +1/+2 (median held 13.5, median 1 unit sent),
and none are below depth. 478 units were trimmed across 248 options.

### 9.1 Trimming hits missing sizes (2026-10-27, analysis only, no rule change)

Kanishk's concern: a size the store didn't have that should get 3 units ends up with 1 after trimming.

| Variant | Options | Units | Above depth | Missing sizes trimmed | Missing sizes trimmed down to 1 |
|---|---|---|---|---|---|
| No cap | 399 | 3,757 | 148 (up to +5) | 0 | 0 |
| **Cap at depth, biggest-send trim (current)** | 492 | 3,909 | 64 (+1/+2, cap-limited) | **177** | **83** |
| +2 tolerance, then biggest-send trim | 425 | 3,824 | 179 (+1…+4) | 41 | 28 |
| Cap at depth, held-sizes-first trim (sim) | 490 | 3,936 | 59 (+1/+2) | 58 | **0** |
| +2 tolerance, held-sizes-first trim (sim) | 420 | 3,802 | 170 (+1…+4) | 13 | **0** |

"Held-sizes-first" trims units only from sizes the store already holds. A missing size is cut only if
nothing else can give, and never below min(planned, 2).

**Single-unit sizes in the current run:** 418 missing sizes end with exactly 1 unit (311 options, 106
stores). For 335 of them the curve itself asked for 1 (XXL 257, XS 80, mostly small-share sizes).
**83 were trimmed down to 1.** Among the 64 cap-limited options (49 stores), 93 missing sizes got 1 unit;
for 24 of those, more was planned.

### 9.2 Held-sizes-first trim adopted (L22, 2026-10-27)

`cap_to_depth` now trims held sizes first. A missing size is trimmed only as a last resort, and never
below min(planned, 2). Tests: 23.
**Final run → `outputs/rpl-jeans-20261027-161752/`:** 23/23 PASS, 2,100 eligible → **490 topped up
(23.3%)**, 3,936 units, 117 stores, WMS 100% feasible, all store names resolve.
- **Depth:** 431 options land exactly on depth. 59 are cap-limited at +1/+2, and none are below.
- **Trimming:** 397 units trimmed across 228 options. 58 missing sizes were trimmed, **none to 1**.
- **Missing sizes ending at 1 unit:** 307, all because the curve asked for 1 (XXL 246, XS 58).
- **Never-sold list:** `rpl_never_sold_cut_size_options.csv` (181 rows, physical and JIT per size).
- **Young options:** 64 top-ups are on options first ordered ≤ 15 days ago (median held 15). This is
  the split-delivery pattern; the guard is still open.

### 10. Fresh pass structure and short sends (2026-10-27, built, not yet the official run)

The loop now follows fresh's passes: RPL_SAME_FULL (own zone, 6-size), RPL_CROSS_FULL (other zone, 6-size),
RPL_POOLED (any window), RPL_FALLBACK_1 and RPL_FALLBACK_2. It runs in one of two modes: PASS_FIRST (fresh's
order, each pass over every store) or STORE_FIRST (all passes for one store, then the next).
**Short send:** at depth >= 15, when the warehouse is short of a size's gap, send what there is if every window
size is still covered and the store ends at most 3 under depth (`RPL_SHORTFALL_ALLOWANCE`). New gate
`RPL_SHORTFALL_WITHIN_ALLOWANCE`. Tests: 27. Need is the fresh `calculate_need_v2` + `scope_need`, unchanged.

| Scenario (snapshot 10-27, held <= 18) | Options | Units | 1–4 / 5–8 / 9–12 / 13–18 fill | Depth 24/18/15/12 | 6-size windows | Short sends |
|---|---|---|---|---|---|---|
| Old loop (16:17 run) | 490 | 3,936 | 11.4 / 18.4 / 49.5 / 86.2 | 56/186/119/129 | 46 | – |
| PASS_FIRST, no short | 465 | 3,864 | 9.7 / 17.3 / 48.5 / 87.7 | 59/212/107/87 | 52 | 0 |
| STORE_FIRST, no short | 489 | 3,930 | 11.4 / 18.2 / 49.5 / 86.2 | 56/186/117/130 | 56 | 0 |
| PASS_FIRST, short <= 3 | 631 | 5,524 | 18.1 / 24.6 / 58.6 / 89.2 | 90/388/153/0 | 140 | 465 (1,084 u short) |
| STORE_FIRST, short <= 3 | 661 | 5,761 | 21.9 / 24.9 / 54.9 / 87.7 | 85/356/220/0 | 129 | 503 (1,207 u short) |

Readings:
- **Short sends are the lever** (+140–170 options, +1,600–1,800 units). Mostly M (644–774 u) and S (334–345 u).
  Around 230–270 options end exactly 3 under depth.
- **With short sends on, depth 12 is never reached:** depth 15 short by 3 lands at 12 anyway.
- **PASS_FIRST lets lower-ranked stores take full depth before higher-ranked stores get their fallback.**
  That works against thinnest-first: fill at 1–4 held is 18.1% against 21.9%.
- **STORE_FIRST honours the ranking and fills more options.** PASS_FIRST keeps more options at full depth
  and more 6-size windows.
- **Bug fixed during the comparison:** an allowance of 0 still let a short send through when held stock kept
  the total at depth (40 options). It now means no short sends at all.

### 10.1 Adopted: STORE_FIRST + short <= 3 (L23, Kanishk 2026-10-27)

**Official run → `outputs/rpl-jeans-20261027-192248/`:** 24/24 PASS, 2,100 eligible → **661 topped up (31.5%)**,
5,761 units, 118 stores, WMS 100% feasible, all names resolve.
- **Against depth:** 501 options end 1–3 under depth (by 3: 271, by 2: 162, by 1: 68), 153 land exactly on it,
  and 7 are cap-limited at +1/+2.
- **Short sends:** 503 options, 1,207 units short (M 774, S 334).

### 11. Facility minimum on RPL (L24, Kanishk 2026-11-02; reverses L12)

`apply_rpl_facility_minimum` mirrors the fresh `apply_facility_minimum_order`: orders under 10 are trimmed, 10–14 are
topped up to 15 from stock free in both the live and planning ledgers, and the rest are trimmed; the loop runs to a
fixed point. Differences from fresh:
- The cascade test counts the store's held stock against the option's window.
- `EFFECTIVE_DEPTH` is kept, and the change per size is recorded in `FACMIN_<size>`.
- The order size is read live, not stale. Fresh's audit overstated trims by 140 units on 11-02; its units were correct.

New gate `RPL_FACILITY_MINIMUM_ORDER`. The shortfall and cap gates judge the pre-minimum result. Tests: 30.

**11-02 run (two windows excluded) → `outputs/rpl-jeans-20261102-154900-.../`:** 26/26 PASS. Options 410 → **270**,
units 4,174 → **3,114**, stores 103 → **71**.
- **Orders:** 262 → 111. Of the original orders, 128 were under 10 units and 38 were 10–14.
- **SAPL-WH1:** orders 81 → 18.
- **Options:** 140 dropped, 32 topped up (+103 units), 35 trimmed but kept (−66 units). 24 end 4–9 under depth and 26
  end 1–5 over.

**Cascade rule widened (Kanishk, same day):** after a facility trim, an option survives if store stock plus the
remaining sends cover ANY allowed (non-excluded) window. WINDOW is restated, and TARGET_WINDOW keeps the window the
curve was built for. Rerun → `outputs/rpl-jeans-20261102-160954-.../`: 26/26 PASS, **291 options, 3,264 units, 75
stores**, 118 orders, all ≥ 15. The 270 from 15:49 are all kept, plus 21 new; 13 windows restated.

## 6. Open questions for Kanishk

Q1–Q3 were answered on 2026-10-26 (L8–L11), the score in L14 and RPL/FRESH overlap in L13. Still open:
- Delivery-day filter for RPL (`RPL_ORDER_DAY` exists in the rulebooks). An RPL run with the filter on is refused for now.
- Trousers: the module is category-generic (`--category TROUSERS`) but not yet run on trousers data.
