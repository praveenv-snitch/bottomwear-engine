# Trousers V2 — measured data findings

**Date:** 2026-09-28 · **Status:** evidence file. Every number here came from a run against a named
file; nothing is estimated. This is the backing for the decisions in
`TROUSERS_V2_BUILD_INSTRUCTIONS.md` and the plan at
`C:\Users\Yash\.claude\plans\crystalline-baking-nova.md`.

## Sources used

| File / table | Rows | Used for |
|---|---|---|
| `BOTTOMWEAR/Trousers allocation/Trousers inventory.csv` (`AV_MASTER_HTMBASE`, 2026-09-28) | 3,154 rows / 1,796 SKU groups | warehouse supply, size-curve feasibility, style families |
| `BOTTOMWEAR/Trousers allocation/Meta fields data.csv` (`METAFIELDS_DATA`, 2026-09-28) | 2,417 trousers SKUs | colour, fit, product name |
| `BOTTOMWEAR/Trousers allocation/offline master.csv` (`OFFLINE_MASTER`, 2026-09-28) | 69,771 trousers rows / 2,439 SKUs / 140 branches | L30 sales, store inventory, colour |
| `BOTTOMWEAR/Trousers allocation/STORE FACT ITEM OFFLINE.csv` (`STORE_FACT_ITEMS_OFFLINE`, 2026-09-28) | 851,840 trousers rows, orders 2024-11-18 → 2026-09-27 | till-date sell-through |
| `Code files/frozen_snapshots/BWV2-20260925-194459-6dfbca08/` | — | jeans comparison figures |

Unless stated otherwise, **plus-size prefixes and `MP-` SKUs are excluded** from every figure.

---

## 1. Fit taxonomy

### 1.1 Raw `FIT` values present (inventory + metafields agree 100%, 0 disagreements in 3,148 joined rows)

17 distinct values. Under the 2026-09-28 normalization all 17 map cleanly:

| Raw | → | Raw | → |
|---|---|---|---|
| Baggy Fit | BAGGY | Loose Fit | LOOSE |
| Balloon Fit | BAGGY | Regular Fit | STRAIGHT |
| Bellbottom Fit | BELLBOTTOM | Relaxed Fit | STRAIGHT |
| Carrot Fit | CARROT | Slim Fit | SLIM |
| Comfort Fit | STRAIGHT | Straight Fit | STRAIGHT |
| Custom Fit | CUSTOM | **Tapered Fit** | **CARROT** (D1) |
| Custom Regular Fit | CUSTOM | Wide Fit | LOOSE |
| **Custom Relaxed Fit** | **CUSTOM** (D1) | Wide Leg | LOOSE |
| Custom Straight Fit | CUSTOM | | |

`Tapered Fit` (7 SKUs, 642 units) and `Custom Relaxed Fit` (7 SKUs, 510 units) were **not** in the
supplied mapping screenshot; D1 assigns them.

### 1.2 Resulting live mix (XS–XXL units, warehouse)

> **⚠️ Corrected 2026-09-29 — this table predates decision D1.** Its CARROT and CUSTOM rows
> were computed **before** `Tapered Fit → CARROT` and `Custom Relaxed Fit → CUSTOM` were
> assigned, so they understate both fits. The arithmetic reconciles exactly against §1.3,
> which *is* D1-consistent:
>
> | Fit | §1.2 (pre-D1) | + D1 reassignment | = §1.3 (post-D1) |
> |---|---|---|---|
> | CARROT | 20 SKUs / 1,038 u | Tapered 7 SKUs / 642 u | **27 SKUs / 1,680 u** ✓ |
> | CUSTOM | 41 SKUs / 10,969 u | Custom Relaxed 7 SKUs / 510 u | **48 SKUs / 11,479 u** ✓ |
>
> **Reconcile a run against §1.3, not §1.2, for CARROT and CUSTOM.** The other six rows are
> unaffected. Confirmed by the S2.4 run on snapshot `BWV2-TROUSERS-20260929-124246-e29c4a61`,
> which applies D1 and lands CARROT at 0.63% and CUSTOM at 4.26%.

| Fit | rows | SKUs | units | % |
|---|---|---|---|---|
| STRAIGHT | 1,705 | 951 | 161,087 | 59.00 |
| SLIM | 884 | 548 | 54,521 | 19.97 |
| BAGGY | 318 | 163 | 38,664 | 14.16 |
| CUSTOM | 75 | 41 | 10,969 | 4.02 |
| LOOSE | 92 | 49 | 4,241 | 1.55 |
| BELLBOTTOM | 8 | 4 | 1,361 | 0.50 |
| CARROT | 38 | 20 | 1,038 | 0.38 |
| OTHERS | 0 | 0 | 0 | 0.00 |

### 1.3 Feasible supply by fit (any approved window, before any allocation)

| Fit | SKU groups | units | feasible @24 | @18 | @15 |
|---|---|---|---|---|---|
| STRAIGHT | 951 | 161,087 | 350 | 368 | 378 |
| SLIM | 548 | 54,521 | 129 | 139 | 145 |
| BAGGY | 163 | 38,664 | 93 | 94 | 97 |
| CUSTOM | 48 | 11,479 | 27 | 30 | 30 |
| LOOSE | 49 | 4,241 | 22 | 23 | 23 |
| CARROT | 27 | 1,680 | 15 | 15 | 17 |
| **BELLBOTTOM** | **4** | **1,361** | **3** | **3** | **3** |

### 1.4 BELLBOTTOM cannot fill a meaningful `META_MIX`

All four BELLBOTTOM SKU groups are **one style family, `4TR007`**, and **none holds a single XXL unit**:

| SKU | XS | S | M | L | XL | XXL | feasible @24 |
|---|---|---|---|---|---|---|---|
| `4TR007-01` | 16 | 2 | 78 | 166 | 41 | 0 | yes |
| `4TR007-02` | 50 | 50 | 204 | 222 | 83 | 0 | yes |
| `4TR007-03` | 24 | 2 | 135 | 150 | 35 | 0 | yes |
| `4TR007-04` | 1 | 1 | 0 | 91 | 10 | 0 | no |

So BELLBOTTOM can only ever use `XS-S-M-L-XL`, `S-M-L-XL` or `XS-S-M-L`, never the full six. The
binding constraint is **S: 54 units nationally across the three feasible SKUs**. At 3–5 S units per
24-depth option, national supply supports **roughly a dozen options across ~126 stores.**

**Consequence:** any non-trivial BELLBOTTOM `META_MIX` produces structurally unfillable need, and
because all four colours are one family the colour-family rule will send all three feasible colours to
the first store whose BELLBOTTOM need is ≥3. Neither is an engine defect. Set the `META_MIX` knowing
the ceiling.

---

## 2. Colour

### 2.1 Family taxonomy (D2 — Option B, Khaki with Beige)

29 distinct raw colours in the warehouse extract; 5 further values (`Mauve`, `Yellow`, `Purple`,
`Dark Grey`, `Ivory`) appear only in the 2026-09-28 `OFFLINE_MASTER`.

```
Beige : BEIGE, CREAM, OFF WHITE, WHITE, KHAKI, IVORY
Black : BLACK
Grey  : GREY, CHARCOAL GREY, LIGHT GREY, DARK GREY
Olive : OLIVE, GREEN, LIGHT GREEN, DARK GREEN, SAGE GREEN, MINT
Brown : BROWN, LIGHT BROWN, DARK BROWN
Blue  : NAVY, BLUE, LIGHT BLUE, DARK BLUE, GREYISH BLUE, TEAL
Others: MAROON, LAVENDER, MAUVE, PINK, PURPLE, YELLOW, unmapped
```

`Off-White` and `Off White` both normalise to `OFF WHITE`; no duplicate alias needed.

### 2.2 The four mixes, and the imbalance they show

| Family | Target (D8) | Band | Till-date sales (stores) | L30 sales | Store inv | WH supply |
|---|---|---|---|---|---|---|
| Beige | 30% | 27–33 | **29.64%** | **29.51%** | 19.39% | 21.24% |
| Black | 17% | 15–19 | 22.08% | 17.58% | 16.27% | **24.96%** |
| Grey | 15% | 13–17 | 14.44% | 14.78% | 14.19% | 12.55% |
| Olive | 15% | 13–17 | 12.11% | 15.74% | **22.74%** | 19.57% |
| Brown | 12% | 10–14 | 10.04% | 12.42% | 10.88% | 7.79% |
| Blue | 10% | 8–12 | 11.35% | 9.68% | 15.67% | 13.31% |
| Others | 1% | 0–2 | 0.35% | 0.30% | 0.86% | 0.57% |

Unit bases: till-date stores 755,207 · L30 37,433 · store inv 126,060 · WH supply 268,226.

**Beige is the demand leader on both horizons and is short ~10pts in stores and ~8pts in the
warehouse. Black is the mirror image** — 25% of warehouse supply against 17.6% of L30 sales, the
single largest over-buy. Olive and Blue are over-stocked in stores by 6–7pts. Grey is the only family
roughly in balance everywhere.

**Trend (L30 vs till-date):** Olive +3.6pts, Brown +2.4pts, Black −4.5pts. Black's over-supply is
getting worse; Olive sells better recently than its two-year average.

**Expected consequence of the tight bands:** early runs will show many stores persistently
`BELOW_RANGE` on Beige and `ABOVE_RANGE` on Olive and Blue. Allocation cannot close a gap the warehouse
does not hold. That is the guardrail reporting a real buying imbalance — do not widen the bands.

### 2.3 Data-quality notes on the sales sources

- **`STORE_FACT_ITEMS_OFFLINE` is not store-only.** 17.4% of till-date quantity ships from warehouse
  and B2B channels (`SNITCH - WH - YELHANKA 2` 59.6k, `SNITCH - WH - B2B` 51.1k, `- YELHANKA`,
  `- NORTH`, plus state WH rows). Excluded from the figures above; including them moves each family by
  under 1.5pts. **The jeans engine reads this table unfiltered in `build_size_ratios`, so today's
  jeans size curves are built partly on warehouse dispatch rather than store sell-through.** Not
  investigated; logged here because it is a live jeans question, not a trousers one.
- **Its `COLOR` column is 100% empty for trousers** (851,840 rows, zero populated). Colour must be
  joined from `OFFLINE_MASTER` or metafields on `SKU_GROUP`.
- **377 SKU groups in till-date sales have no colour in any source** — 9,175 units after the plus/MP
  guard (1.2% of store sell-through), 86% of it historical warehouse volume from discontinued styles.
  Report as `UNMAPPED`; never bucket into `Others`.

---

## 3. Style families

### 3.1 Key derivation

`SKU_GROUP` = `<STYLE>-<2 digits>`. **1,796 of 1,796 parse** — no exceptions, sequence always exactly
two digits. **485 style families.**

### 3.2 Colour count per family (catalogue, deduped by SKU group)

| colours | 1 | 2 | 3 | **4** | 5 | 6 | 7 | 8 | 9 | 10 | 11 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| families | 61 | 80 | 88 | **110** | 72 | 40 | 15 | 10 | 5 | 3 | 1 |
| % | 12.6 | 16.5 | 18.1 | 22.7 | 14.8 | 8.2 | 3.1 | 2.1 | 1.0 | 0.6 | 0.2 |

**Mean 3.70 colours/family, max 11, only 12.6% single-colour** — against jeans' 2.45 mean and 40%
single-colour (measured on jeans run `BWV2-20260918-173502-817ef327`: 514 families / 1,261 SKU groups).

**134 of 485 families have duplicate colourways** (fewer distinct `COLOR` values than SKU groups).
`4MSR5411` is the clearest case: 9 SKU groups, 5 colours — Navy ×3, Black ×2, Beige ×2. This is why
the family rule must dedupe to one SKU per (family, fit, colour).

### 3.3 Families with more than 8 colour SKU groups (9 families)

| Family | SKUs | distinct colours | units | note |
|---|---|---|---|---|
| `4MSR5225` | 11 | 11 | 34 | only clean one |
| `4MSR5168` | 10 | 8 | 3,306 | Grey ×3 |
| `4MSR5455` | 10 | 7 | 247 | Beige ×2, Grey ×2, Green ×2 |
| `4MBGSR1005` | 10 | 5 | 0 | plus-size, zero core stock |
| `4MSR5411` | 9 | 5 | 744 | Navy ×3, Black ×2, Beige ×2 |
| `4MSC4019` | 9 | 8 | 156 | Grey ×2 |
| `4MSR5424` | 9 | 6 | 84 | White ×2, Olive ×2, Grey ×2 |
| `4MSR5076` | 9 | 8 | 60 | Navy ×2; sequence has gaps (01,02,05,07,08,09,10,12,14) |
| `4MBGSR1015` | 9 | 8 | 0 | plus-size, zero core stock |

Exactly 8: `4MBGSR1010, 4MSR5026, 4MSR5087, 4MSR5246, 4MSR5247, 4MSR5248, 4MSR5374, 4MSR5381,
4MSR5481, 4MSR5538`.

### 3.4 Effective family size — the number the rule actually uses

`EFFECTIVE` = distinct colours with ≥1 size-curve-feasible sibling, pooled warehouses, depth 24.

| effective size | 0 | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|---|
| families | **223** | 78 | 57 | 46 | 33 | 12 | 6 |

- **mean catalogue 2.99 → mean effective 1.23**
- **223 of 455 families (49%) have zero feasible siblings**
- among the **232 live** families: mean effective **2.41, median 2**

**Sibling-level feasibility:** 35.6% of SKU groups at depth 24, 37.4% at 18, 38.6% at 15.

### 3.5 Why STRICT all-or-nothing was rejected

Across the 424 multi-colour families at depth 24, **every sibling is feasible in only 19.3%**, and
**205 (48%) have zero feasible siblings**. Of the 639 feasible options in the whole pool, a strict
rule would permit **322 and discard 317 — half the usable inventory** — because feasibility compounds
multiplicatively across a family averaging 3.70 siblings.

### 3.6 Exact-fit availability (supports Branch B)

| need | exact-fit families | families ≤ need |
|---|---|---|
| 1 | 78 (33.6%) | 78 (33.6%) |
| 2 | 57 (24.6%) | 135 (58.2%) |
| 3 | 46 (19.8%) | 181 (78.0%) |
| 4 | 33 (14.2%) | 214 (92.2%) |
| 5 | 12 (5.2%) | 226 (97.4%) |

### 3.7 Remnant risk — why the guard is needed

A family is small either because it was a small drop or because a large family was picked over.

| effective size | families | mean catalogue size | mean retention | share with catalogue ≥4 |
|---|---|---|---|---|
| 1 | 78 | 2.76 | **0.50** | **37%** |
| 2 | 57 | 3.02 | 0.74 | 32% |
| 3 | 46 | 3.41 | 0.90 | 35% |
| 4 | 33 | 4.15 | 0.97 | 100% |

So roughly a third of the smallest families are genuine leftovers. Carrying
`FAMILY_RETENTION = effective / catalogue` as a tiebreak stops "prefer the smallest family" from
becoming "prefer the colours nobody wanted".

---

## 4. Source data corrections required

### 4.1 Multi-fit style families — 9 found, all now resolved

**476 of 485 families (98.1%) are single-fit.** The 9 that are not cover 47 SKU groups and 7,559
units (2.8% of inventory).

| Family | Split (units) | Resolution | Action |
|---|---|---|---|
| `4J0002` | LOOSE 3 (982) / STRAIGHT 1 (534) | name + majority agree | → LOOSE; retag `-04` |
| `4MSR5089` | SLIM 5 (136) / STRAIGHT 1 (1) | majority | → SLIM; retag `-06` |
| `4MSR5188` | SLIM 5 (216) / STRAIGHT 2 (18) | **genuine multi-fit** | keep both |
| `4MSR5246` | SLIM 2 (191) / STRAIGHT 6 (34) | **genuine multi-fit** | keep both |
| `4MSR5290` | SLIM 3 (130) / STRAIGHT 2 (7) | **genuine multi-fit** | keep both |
| `4MSR5326` | CUSTOM 3 (825) / STRAIGHT 2 (354) | majority (3-2, weak) | → CUSTOM; retag `-01`, `-05` |
| `4TR033` | CUSTOM 6 (3,559) / STRAIGHT 1 (384) | majority | → CUSTOM; retag `-05` |
| `4MSR5545` | STRAIGHT 2 (133) / LOOSE 1 (52) | **name wins (D13)** | → BAGGY; retag **all 3** |
| `4MSR5084` | STRAIGHT 1 (2) / LOOSE 1 (1) | manual (D17) | → LOOSE; retag `-01` |

`4MSR5188` / `4MSR5246` / `4MSR5290` are **not errors** — the style code is genuinely reused across two
fits and the product name agrees with the tag on every row. This is why the family key must be
(STYLE_FAMILY, NORMALIZED_FIT).

`4MSR5545` is the awkward one: all three are named "BALLOON FIT … TROUSERS" but tagged `Relaxed Fit`
×2 and `Wide Leg` ×1, so **none** reaches BAGGY under any mapping. All three need retagging.

### 4.2 Colour tagging — 39 name-verifiable errors

Full list: **`2026-09-28-trousers-colour-tag-errors.csv`** (this directory).

Method: of 2,417 trousers SKUs, 1,196 have exactly one unambiguous colour word in `PRODUCT_NAME`; 39
of those contradict their `COLOR` tag at family level. This is deliberately conservative — SKUs whose
name carries two colour words or none were not tested, so the true count is higher.

Most common: Grey→Blue ×7, Beige→Grey ×5, Grey→Black ×5, Brown→Olive ×4. Examples:
`4MSR5050-04` "STEPPE **BLACK** TROUSER" tagged Brown · `4MSC4006-03` "TYLER **CREAM** CHINO" tagged
Brown · `4MSR5089-03` "ASTRAL **ASH GREY** TROUSER" tagged Brown.

**Impact on the colour mix is negligible: 37 L30 units (0.09%) and 149 inventory units (0.12%)**,
because most are old or discontinued SKUs. The §2.2 targets do not need revisiting.

**3 of the 39 are a judgement call, not an error:** `4MSR5101-01`, `4MSR5155-01`, `4MSR5182-05` are
named "GREYISH BLUE …" and tagged `Grey`; the alias table puts `GREYISH BLUE` under Blue. Open —
default is to leave them as `Grey` and record them in the colour audit.

### 4.3 Other exclusions, quantified

| | rows | SKUs | XS–XXL units | % of 273,045 |
|---|---|---|---|---|
| Marketplace (`MP-`) | 46 | 24 | 4,799 | 1.76% |
| Plus-size prefix (`4BCH`, `4BTR`, `4MBG`) | 188 | 109 | 10 | 0.00% |
| `ALLOCATION_STATUS` EOSS + Collection | 42 | 23 | 14,506 | 5.31% |

Plus-size prefixes carry essentially no core-size stock — their 2,365 units sit in 3XL–8XL — so the
shared `PLUS_PREFIXES` rule is correct and cheap here.

`ALLOCATION_STATUS = "Collection"` (9 rows, 5,556 units) does not occur in jeans. D4 keeps it
allocatable, treated as Fresh.

---

## 5. Cross-reference

- Decisions D1–D18 and the full build spec: `TROUSERS_V2_BUILD_INSTRUCTIONS.md` (this directory) and
  `C:\Users\Yash\.claude\plans\crystalline-baking-nova.md`.
- The 52-item gap list of the V1 trousers notebook vs the jeans V2 engine, and the trousers-specific
  invariants: `Code files/2026-09-22-trousers-v2-gap-analysis.md`. Its need-formula items #18/#19 and
  its colour-target proposals are **superseded** by this file and the build instructions.
