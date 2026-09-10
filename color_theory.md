# Colour Assortment Guardrail for Full-Size Denim Allocation

## Purpose

Use five normalized colour families as a **soft assortment guardrail** for the full-size denim allocation engine. The goal is to bring each store's post-allocation colour mix close to the ideal mix without sacrificing fit requirements, full-size option quality, or dispatch feasibility.

This is an assortment-balancing mechanism, not a standalone "colour theory" demand model. Fit-level demand and the full-size allocation rule remain the foundation of allocation.

## Scope and non-negotiable business rule

This engine allocates **full-size options only**. Replenishment and fragmented-size top-ups are handled by a separate replenishment engine and are explicitly out of scope.

An allocation candidate is full-size only when it has one of the approved size curves:

1. All six sizes available: `XS, S, M, L, XL, XXL`.
2. A continuous five-size curve within that size sequence.
3. The four core sizes: `S, M, L, XL`.

Every candidate passed to the colour optimization has already met one of these full-size rules. The colour objective must never choose a fragmented SKU or relax this rule to improve a store's colour mix.

## Normalized colour families

| Normalized colour | Catalogue colours |
|---|---|
| Blue | Blue, Navy, Dark Blue, Light Blue, Indigo, Greyish Blue |
| Black | Black |
| Grey | Grey, Charcoal Grey, Light Grey, Ash Grey |
| White | White, Off White, Cream |
| Others | Olive, Brown, Beige, Green, Khaki, Rust, Lavender, Light Brown, numeric or invalid colour values |

Keep the raw colour in the SKU master for reporting and merchandising analysis. The five normalized families are the allocation guardrail and executive-reporting layer.

## Store-level ideal mix and tolerances

Apply targets to each store's **post-allocation sellable full-size inventory**:

`eligible full-size store inventory before allocation + allocated full-size units`

Do not target newly allocated units alone. Doing so would over-correct stores that already have the desired assortment.

| Colour | Ideal mix | Preferred operating range | Policy |
|---|---:|---:|---|
| Blue | 65% | 60-70% | Standard +/-5 percentage-point tolerance |
| Black | 10% | 5-15% | Standard +/-5 percentage-point tolerance |
| Grey | 20% | 15-25% | Standard +/-5 percentage-point tolerance |
| White | 2% | 0-5% | Low-share family: target 2%; no forced minimum; 5% cap |
| Others | 3% | 0-6% | Low-share family: target 3%; no forced minimum; 6% cap |

White and Others have lower targets below 5%. Their lower bound is zero because a forced one- or two-unit minimum is often mathematically impossible at small store depths and can create an unnatural assortment. The optimizer should still prefer choices that move toward the 2% and 3% targets when eligible full-size candidates exist.

## Constrained-optimization design

### Decision variable

```text
x[store, fit, SKU, source warehouse] = full-size allocation decision / allocated units
```

### Hard constraints

The optimizer must never violate these constraints:

1. Candidate is an active, eligible SKU and meets the defined full-size rule.
2. Allocation does not exceed warehouse stock by SKU, size, and source facility.
3. Store-fit requirement and store priority remain the structural allocation requirement.
4. A SKU is not duplicated at a store where the existing business rule prohibits it.
5. Region, facility, and WMS mapping are physically feasible.
6. The allocation does not use fragmented inventory; fragmented replenishment belongs to the replenishment engine.

### Soft objectives, in strict priority order

1. Maximize fulfilment of priority store-fit need using full-size options.
2. Maximize dispatchable, commercially usable full-size option coverage.
3. Minimize breaches of the store's colour operating ranges.
4. Minimize distance from the exact colour targets within those ranges.
5. Prefer same-region allocation, Fresh SKUs, then Online NOOS / Store Repeat according to the existing business rules.
6. Preserve scarce complete size curves for the stores where they create the highest value.

This should be implemented as a lexicographic objective or with clearly separated, dominant weights. A colour improvement must never outweigh an unfilled priority fit or the loss of a full-size allocation.

## Colour calculation

For each store `s` and normalized colour `c`:

```text
post_colour_units[s, c] =
    starting_eligible_full_size_units[s, c]
    + allocated_full_size_units[s, c]

post_total_units[s] =
    starting_eligible_full_size_units[s]
    + total_allocated_full_size_units[s]

post_colour_mix[s, c] = post_colour_units[s, c] / post_total_units[s]
```

Create non-negative deviation variables:

```text
under_range[s, c] = max(lower_range[c] - post_colour_mix[s, c], 0)
over_range[s, c]  = max(post_colour_mix[s, c] - upper_range[c], 0)
```

Minimize range breaches strongly. Inside the acceptable range, apply a smaller penalty for distance from the ideal target. This lets the model accept, for example, 63% Blue and 17% Grey, while strongly preferring a feasible Grey option over another Blue option when a store is at 74% Blue and 10% Grey.

## Candidate selection flow

```text
Store-fit need
  -> build only eligible full-size candidates
  -> enforce warehouse, size, and WMS feasibility
  -> compare feasible candidates by improvement to post-store colour mix
  -> apply region, freshness, and residual-stock preferences
  -> allocate and report colour achievement
```

Colour is evaluated only among commercially feasible full-size options. The model should never reject the only feasible full-size SKU required for a high-priority fit merely because it misses a colour target.

## Required allocation outputs

Generate a colour scorecard in every run:

| Store | Colour | Start units | Target % | Target range | Allocated units | Post-allocation % | Variance | Status | Miss reason |
|---|---|---:|---:|---|---:|---:|---:|---|---|
| Store A | Grey | 12 | 20% | 15-25% | 18 | 17% | -3 pp | Within range | - |
| Store A | Blue | 64 | 65% | 60-70% | 10 | 71% | +1 pp | Above range | No feasible Grey full-size SKU |

Use explicit miss reasons:

- No eligible full-size SKU in the required colour.
- No eligible full-size SKU in the required fit and colour combination.
- Warehouse or size-level stock shortage.
- WMS/facility mapping infeasibility.
- Complete size curve reserved or consumed by a higher-priority store.
- Store already holds the SKU and the current store-SKU exclusion rule applies.

## Rollout plan

1. Create and govern the SKU-to-normalized-colour mapping.
2. Run the existing allocation in shadow mode and measure each store's post-allocation mix.
3. Identify only stores outside the specified colour ranges; do not alter allocation yet.
4. Add colour-aware ranking as a soft tie-breaker among eligible full-size candidates.
5. Compare baseline and colour-aware allocations on fit fulfilment, full-size option coverage, sell-through, stock-outs, markdowns, and colour-range compliance.
6. Move to a global constrained optimizer after candidate mapping, WMS feasibility, and run-level reporting are trusted.

## Expected behaviour

When the warehouse network already resembles the ideal mix, the guardrail should make few changes overall. It should selectively correct store-level skew caused by fit availability, complete size-curve availability, warehouse constraints, and greedy allocation order—without attempting to solve fragmented replenishment or override full-size allocation rules.
