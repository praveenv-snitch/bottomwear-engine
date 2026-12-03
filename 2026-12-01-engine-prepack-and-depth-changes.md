# Engine changes — in-engine prepack swap, short-window depth cap, selectable size windows

**Date:** 2026-12-01 · **Requested by:** Kanishk · **Scope:** `bottomwear_v2_engine.py` (fresh engine) + `bottomwear_v2_io.py` + `test_bottomwear_v2.py`

Three changes, implemented in this order because each is independently testable and the
later ones depend on the earlier ones' plumbing.

---

## Decisions taken (Kanishk, 2026-12-01)

1. **Short-window depth cap applies to the FRESH engine only.** `bottomwear_rpl_engine.py`
   imports the same `build_size_curve`; the cap must be opt-in at the call site so RPL,
   the optimizer shadow and `bottomwear_v1_baseline` are untouched.
2. **The facility minimum counts LOOSE units only.** Kanishk, restated 2026-12-01 after
   an implementation that counted packs in the total was shown to him and rejected:

   > "when checking for less than 15, only loose units will be counted in that, so if from
   > one wh the loose units to one store is 15 or greater and still xs/xxl sizes are going
   > then no issue bcz other size in prepacks. if loose units are less than 15, then
   > trimming and top up will happen while keeping in consideration that 4 sizes have gone
   > in prepack also. units in prepack will have no role in total count, it will have role
   > in total sizes gone."

   So: **pack units play no part in the unit total**, and only loose rows are ever trimmed
   or topped up (packs are indivisible and are never rows in `wms_mapping` at all). Where
   packs *do* count is the **size** question — the window-survival test counts the four
   sizes a pack delivers, which is what stops a trim cascading.

   **Accepted consequence:** a line whose whole core went into packs leaves 2 loose units
   (XS and XXL), which is under the floor, so those edges are trimmed. On the test fixture
   that is 4 of 4 lines, `TRIMMED_CASE1`, 2 → 0. The trim stays Case 1 — it never cascades
   — because the pack keeps `S-M-L-XL` covered. The "never delete XS/XXL" rule governs the
   **swap**, which never removes them; the minimum is a separate pass and may.
3. **Prepack codes go to a separate sheet/dataset**, not into `wms_mapping`. The WMS frame
   only *loses* the swapped S/M/L/XL rows, exactly as `- ex-prepack.csv` does today.
4. **A prepack counts as its sizes for window tests.** 1 pack = S1 M2 L2 XL1, so a line with
   a pack plus loose XS and XXL covers all six sizes and must read as a full
   `XS-S-M-L-XL-XXL` window, not as "no sizes present".
5. **Size windows become selectable per run** — an allowlist of approved windows.
6. **Code reuse is decided by the fresh inventory pull, not by the register.** Kanishk,
   2026-12-01: a code handed out two or three days ago that still shows in today's
   inventory was never actually dispatched — that order was not placed — so it is free to
   use again. The register still *records* every code handed out; what it does not do is
   veto one. The only hold-back is a **24-hour** safety margin, because a pull may not yet
   reflect an order placed hours ago.

---

## Change 1 — selectable size windows (fresh)

Mirrors the idiom `bottomwear_rpl_engine.run_replenishment` already uses
(`excluded_windows`, lines 392-405), so the two engines read the same way.

- `RunConfig.included_windows: tuple = ()` — allowlist, empty means all six.
  `RunConfig.excluded_windows: tuple = ()` — denylist, applied after the allowlist.
  Both validated against `{"-".join(w) for w in SIZE_WINDOWS}`; a selection that empties
  the set raises. Both carried through `normalized()` (the field-by-field rebuild silently
  drops anything not named there — the trap the `minimum_facility_order_units` comment
  already documents).
- `run_v2_heuristic` resolves `windows_allowed` once, in canonical `SIZE_WINDOWS` order
  (the 4-size preference order is a business decision, so a run selects *which* windows,
  never *what order*), and threads it into `attempt` → `build_size_curve`.
- Non-pooled passes (LOOP1_SAME / LOOP1_CROSS) use `(SIZE_ORDER,)` today. They become
  `(SIZE_ORDER,) if SIZE_ORDER in windows_allowed else ()`, so excluding the 6-size window
  correctly makes loop 1 allocate nothing rather than ignoring the exclusion.
- `_window_survives` and the facility-minimum window restatement take the run's allowed
  set instead of module-level `SIZE_WINDOWS`.
- New gate `NO_EXCLUDED_SIZE_WINDOW`, mirroring RPL's `RPL_NO_EXCLUDED_WINDOW`.
  `APPROVED_SIZE_WINDOW_ONLY` is unchanged — the allowlist is a subset of approved.
- Recorded in `metrics["allowed_size_windows"]` and, via `CONFIG_JSON`, in `run_metadata`.

## Change 2 — short-window depth cap (fresh only)

**Rule:** when the chosen size window has 4 sizes, a store at depth 18 or 24 is served at
depth 15 (jeans) / 12 (trousers) instead.

- `CategorySpec.short_window_depth_cap: Mapping[int, int]` — jeans `{18: 15, 24: 15}`,
  trousers `{18: 12, 24: 12}`. Both target values already exist in the depth universe
  (`DEPTH_FALLBACK = {24: 18, 18: 15, 15: 12}`), so no new depth is being invented.
- `build_size_curve` gains `short_window_depth_cap: Mapping | None = None`. **Default None
  reproduces today's behaviour exactly**, which is what keeps RPL, the optimizer shadow and
  V1 untouched without editing them. Only the fresh engine passes the spec's table.
- Inside the window loop, a 4-size window uses the capped depth for its ratio split, trim
  loop, short top-up and shortfall test. `SizeCurveResult` gains `depth_used: int`.
- The caller stamps `EFFECTIVE_DEPTH = curve.depth_used`, records
  `SHORT_WINDOW_DEPTH_DELTA = curve.depth_used - depth`, and uses `curve.depth_used` for
  `TOTAL_UNITS` and for the colour-guardrail accumulator (both read the slot depth today
  and would otherwise over-count a capped option by 3 to 9 units).
- **Gates that must learn about the delta, or they fail on every capped option:**
  - `NORMAL_DEPTH_UNCHANGED` (line 3605) asserts
    `ORIGINAL_DEPTH + FACILITY_MINIMUM_DEPTH_DELTA == EFFECTIVE_DEPTH`. Fold in
    `SHORT_WINDOW_DEPTH_DELTA`.
  - The depth-fallback gate (line 3549) compares `ORIGINAL_DEPTH.map(DEPTH_FALLBACK)`
    against `EFFECTIVE_DEPTH`. A 24-slot that falls back to 18 and *then* lands on a 4-size
    window is capped to 15, so the comparison takes the delta out first.
  - `ALLOCATED_UNITS_EQUAL_EFFECTIVE_DEPTH` passes unchanged once EFFECTIVE_DEPTH carries
    the capped value.
- **Cap reads the depth being requested, not the original.** A 24 → 18 fallback that lands
  on a 4-size window is capped to 15 for jeans. This follows from Kanishk's wording ("stores
  with depth of 18 and 24") applied at the point the curve is built.

**Expected behavioural effect, to be measured not assumed:** a lower depth makes 4-size
windows *easier* to satisfy, so options that today fail all six windows will start filling
at 4 sizes and the 4-size share of the run will rise. Window order is unchanged, so a store
that can take 18 across 6 sizes still gets 18 — the cap only bites where the engine was
already dropping to 4 sizes. Measure on a dry run before it is a default.

## Change 3 — prepack swap inside the engine

Moves the logic of `run_prepack_swap.py` into `enrich_result`, **after**
`map_wms_feasibility` and **immediately before** `apply_facility_minimum_order`
(line 3726). At that point `wms` and `allocation_units` are the frames the legacy CSVs are
written from, and every field the script uses — `BRANCH_CODE`, `SKU_GROUP`, `SIZE`,
`WMS_FEASIBLE_QTY`, `FACILITY`, `SP`, `TARGET_RANK`, `ZONE` — is already present.

- **Opt-in.** `RunConfig.enable_prepack_swap: bool = False` plus `prepack_cap: int = 3`,
  `prepack_facilities: tuple = ()` (empty = zone preference order),
  `prepack_code_last_used: Mapping = {}` and `prepack_reuse_hours: int = 24`.
  Default off keeps every existing run byte-identical.
- **Codes are already in-process**: the engine extracts `unicommerce` and
  `map_wms_feasibility` consumes it. Filter `ITEM_SKUCODE` starting `PP`, `INVENTORY == 1`,
  allowed facilities. **The register file is NOT read inside the engine** — the runner
  reads `prepack_used_files.txt` and passes the codes in, which keeps the engine's purity
  contract (no file I/O, no hidden state).
- **Reuse (decision 6).** `prepack_code_last_used` is `{code: timestamp}`. A code is held
  back only when that timestamp is within `prepack_reuse_hours` of the run; otherwise
  `INVENTORY == 1` alone decides, so a code back in stock is back in the pool. An
  unparseable timestamp is treated as "just used" — reusing a box that may already be on a
  truck is the expensive error, so the failure is deliberately one-sided.
  `prepack_used_codes` survives as an *unconditional* blocklist for codes known to be
  dispatched whatever the pull says; it is empty by default and the timestamped register
  is the normal path. Every emitted pack row carries `USED_AT`, which is what the next
  run's register is built from. Reported in `prepack_codes_held_back_recent`,
  `prepack_codes_blocklisted` and `prepack_codes_reused_still_in_stock`.
- Standing rules carried over unchanged: 1 pack = 6 units S1 M2 L2 XL1; packs = closest
  multiple of 6 with **ties rounding up**; cap 3 per SKU per store; XS/XXL never removed;
  short stock served in `TARGET_RANK` order with the rest left loose; cp = SP × 6.
- **Outputs:** new datasets `prepack_allocation` (branch code, store name, sku code, qty,
  cp, facility — the separate sheet), `prepack_line_audit`, `prepack_sku_stock`.
  `wms_mapping` and `allocation_units` come back with the swapped loose rows removed or
  reduced to the remainder.
- **Facility minimum**: `order_totals` counts loose `WMS_FEASIBLE_QTY` only (decision 2).
  Pack rows never enter `wms_mapping`, so they are never trimmed, never topped up, and
  never add to the total. A facility sending packs and nothing loose simply does not
  appear in the test.
- **`_window_survives` must count pack sizes (decision 4).** A `(store, sku) -> {S,M,L,XL}`
  map is passed into `apply_facility_minimum_order` and unioned into the sizes a store is
  seen to receive. Without this, every pack-converted store reads as having no sizes and
  the cascade trims its loose remainder away.
- **Ledger reconciliation is the real work.** A line with 9 core units becomes 2 packs =
  12 units: 3 units that were never allocated and never left the warehouse. Outside the
  engine that is invisible; inside it, `STOCK_CONSERVATION` and `NO_NEGATIVE_STOCK` fire.
  The swapped loose units are returned to the catalogue ledger via `_apply_ledger_delta`,
  exactly as the facility minimum already does; pack consumption is tracked against the PP
  code pool, which is separate inventory and not in the loose ledger. Stock conserves on
  both sides.
- **`EFFECTIVE_DEPTH` keeps meaning "what the store receives".** Option rows gain
  `PREPACK_PACKS` and `PREPACK_UNITS`, and `ALLOCATED_UNITS_EQUAL_EFFECTIVE_DEPTH` compares
  `sum(UNITS_*) + PREPACK_UNITS` against it. Restating EFFECTIVE_DEPTH down to the loose
  residue would make a store that received 14 units look like it received 2.

---

---

## What was built (status 2026-12-01)

All three changes are implemented in `Code files/bottomwear_v2_engine.py` and covered by
tests in `test_bottomwear_v2.py`. **312 tests pass** across `test_bottomwear_v2`,
`test_bottomwear_rpl`, `test_category_parity` and `test_bottomwear_ist`
(226 existed before; 60 are new here).

`cp` per pack is **the same SP the loose order uses** — the one
`map_wms_feasibility` writes on every WMS row (cost price, ×1.25 for a FOCO store) and
that the legacy `wms_format` SP column carries. The swap reads that line's own SP and
multiplies by 6, exactly as `run_prepack_swap.py` reads `w.SP` from the WMS CSV.

New engine surface:

| Name | Where | What |
|---|---|---|
| `RunConfig.included_windows` / `.excluded_windows` | config | per-run window selection |
| `RunConfig.enable_prepack_swap`, `.prepack_cap`, `.prepack_facilities` | config | the swap, off by default |
| `RunConfig.prepack_code_last_used`, `.prepack_reuse_hours`, `.prepack_used_codes` | config | reuse register, 24h guard, hard blocklist |
| `CategorySpec.short_window_depth_cap`, `.short_window_size` | spec | jeans `{18:15, 24:15}`, trousers `{18:12, 24:12}` |
| `resolve_allowed_windows()` | engine | validates and orders the selection |
| `apply_prepack_swap()` | engine | the swap, called from `enrich_result` |
| `SizeCurveResult.depth_used` | engine | the depth the curve was actually built to |
| `SHORT_WINDOW_DEPTH_DELTA`, `PREPACK_UNITS`, `PREPACK_SIZES` | `allocation_options` | audited columns the gates read |
| `NO_EXCLUDED_SIZE_WINDOW` | gates | new gate |
| `prepack_allocation`, `prepack_line_audit`, `prepack_sku_stock` | datasets | the separate sheets; they reach the workbook bundle automatically |

One inherited defect fixed on the way: `run_prepack_swap.py` extracts a code's SKU group
with `^PP\d+-([A-Z0-9]+-\d+)-`, which hard-codes the shape of a SKU group and yields
*nothing* — silently, with no error — for any group shaped differently. The in-engine
version matches each code against the run's own SKU groups instead, so there is no format
dependency. Same answer on current data.

Verified on the end-to-end fixture: legacy `wms_format` carries only the loose XS/XXL,
the packs sit in `prepack_allocation`, and every gate passes — the same contract the
`- ex-prepack.csv` post-process produces today.

---

## Depth cap measured — jeans dry run, 2026-12-01

Snapshot `BWV2-20261125-154530-78a9b252` (hash `78a9b252`), default config, cap OFF vs ON.
Full log: `2026-12-01-depth-cap-dryrun-jeans.txt`.

| | cap OFF | cap ON | delta |
|---|---:|---:|---:|
| need (options) | 1,739 | 1,739 | 0 |
| allocated options | 693 | **723** | **+30** |
| unfilled | 1,046 | 1,016 | −30 |
| fill % | 39.85 | **41.58** | **+1.73 pt** |
| units | 12,863 | **11,932** | **−931 (−7.2%)** |
| stores served | 132 | **130** | **−2** |
| SKUs used | 219 | 225 | +6 |

**Window mix** — 4-size share 49.8% → 53.9%:

| window | OFF | ON | delta |
|---|---:|---:|---:|
| `M-L-XL-XXL` | 321 | 343 | +22 |
| `S-M-L-XL` | 19 | 41 | +22 |
| `XS-S-M-L` | 5 | 6 | +1 |
| 5-size (both) | 20 | 13 | −7 |
| `XS-S-M-L-XL-XXL` | 328 | 320 | −8 |

343 options capped, 1,719 units removed by the cap. It lands overwhelmingly on
`M-L-XL-XXL` (197 at depth 18, 83 at 24) rather than `S-M-L-XL` (12 and 22) — the
XXL-bearing four-size window is where jeans already falls through, consistent with the
known XXL buy-side gap.

**What it buys and what it costs:**

- `WINDOW_SIZE_STOCK_SHORTAGE` unfilled 1,029 → 986 (−43): slots that could not be filled
  at any window now fill at four sizes. Gains concentrate in STRAIGHT (+18) and
  LOOSE (+13); BAGGY gives up 8.
- The facility minimum gets materially worse: orders below 15 go 69 → 73, small-order
  trims 250 → 281, and **the cascade jumps 159 → 262 (+103)**. Shallower options mean more
  facility orders under 15, and the cascade is the larger half of the cost — the pattern
  the runbook already warns about. `FACILITY_MINIMUM_ORDER_TRIM` unfilled 17 → 30.
- **Two stores drop to zero.** Not yet diagnosed; almost certainly the minimum cascade.
  This needs a name-and-reason check before the cap ships as a default.
- Second-order effect worth knowing: six-size options *fall* by 8. The cap does not only
  add four-size options, it changes which candidates win the ledger, so the mix shifts in
  both directions.

Net: **+30 options and +1.73 pt fill for −931 units and −2 stores.** More breadth, less
depth — which is what the rule is for. Whether that trade is right is a commercial call,
not something the run settles.

`FAMILY_FIT_CONSISTENCY` fails in **both** runs (2 unclassified of 10 multi-fit families):
pre-existing in the snapshot, not caused by any of this. All 34 other gates pass in both.

### Still to do

- **Trousers is unmeasured.** Its cap is deeper (12, not 15), so expect a larger unit
  reduction than jeans' −7.2%. Same harness, snapshot
  `BWV2-TROUSERS-20261125-162045-343ce4a4`.
- **The two zero-stores need naming**, with the reason, before the cap is a default.
- **The prepack swap is unmeasured on real data** — the dry run covered the depth cap only.
- `run_prepack_swap.py` still exists and is unchanged. It remains the path for swapping an
  already-written run; the in-engine pass is for new runs. The used-codes register is
  shared, so a run must not be swapped both ways.
- No CLI flag yet on the notebook / `run_trousers_live.py` for the new config fields; they
  are set through `RunConfig` (and therefore `BOTTOMWEAR_*` config JSON) only.
- `summarise_run.py` does not yet report the prepack or short-window metrics.

## Risks and what is deliberately NOT changed

- `bottomwear_rpl_engine.py`, `bottomwear_optimizer_shadow.py` and
  `bottomwear_v1_baseline.py` are untouched. Change 2 reaches them only through
  `build_size_curve`'s new keyword, which defaults to off.
- **Merge debt — ACTION NEEDED.** Before this work all three of `bottomwear_v2_engine.py`,
  `bottomwear_v2_io.py` and `test_bottomwear_v2.py` were byte-identical between
  `Code files` and `Code files - REHAUL` (verified 2026-12-01). **They are no longer.**
  `bottomwear_v2_engine.py` and `test_bottomwear_v2.py` now differ; `bottomwear_v2_io.py`
  is untouched and still identical.

  Nothing was written into the rehaul copy: [[dashboard-rehaul-workspace]] says P0c is a
  file-by-file merge with Kanishk's approval, never a folder copy, so these changes stay in
  the production tree until he decides. `test_bottomwear_v2.py` is one of the five P0c
  files, so the merge is now slightly larger than it was. `generate_v2_notebooks.py` and
  `run_trousers_live.py` already differed and were not touched here.
- Not a git repository — changes are additive, defaults preserve current behaviour, and the
  frozen snapshots are not written to.
