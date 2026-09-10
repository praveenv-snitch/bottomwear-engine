# Bottomwear Allocation Engine V2 — Acceptance Audit

> **Superseded for status. Read `BOTTOMWEAR/STATE.md` instead.**
>
> This file records what has been *certified* and what external evidence is still
> outstanding for cutover. It does not carry run results or current status.
>
> Refreshed 2026-09-10 (CP3). Original audit 2026-09-04.

---

## Scope in force

Ideal mix reads `SNITCH_DB.MAPLEMONK.GS__IDEAL_JEANS_V2`; ten fits active. `BARREL` is recognized for data-quality reporting but is on business hold and excluded from need and allocation.

The validation harness additionally extracts `OFFLINE_IDEAL_JEANS_V1` for the legacy baseline, and runs a controlled V2 comparison on V1's exact six-fit demand from the same frozen snapshot, so allocation behaviour can be reviewed separately from demand-model differences. Since CP3 the production notebook does not extract that source.

## Implemented and verified

- Separate validation and production notebooks; production imports neither V1 nor optimizer code (enforced by test).
- Immutable snapshot save/load with SHA-256 manifest validation; hash mismatch raises rather than warning (enforced by test since CP3). One extraction shared through deep copies.
- Governed fit/colour normalization, plus-size exclusion, canonical dimensions, combined selectors, delivery rules against both rulebooks, and explicit South-facility validation.
- V2 full-option need — **scoped to the selected stores since CP2**, with estate need retained for reporting.
- Target fallback ordering, transactional option/unit ledgers, exact-depth size curves over six continuous windows, Loop 1, Loop 2, and governed depth fallback.
- Colour guardrail and scorecard. The guardrail orders candidates and **never hard-blocks** a sole feasible candidate (gate `COLOUR_NEVER_HARD_BLOCKS`, enforced by test since CP3).
- Traceable unfulfilment evidence since CP1: every unfilled row carries a specific terminal `PRIMARY_REASON` and at least one `CONTRIBUTING_REASONS` entry; the coverage gate rejects an opaque bucket code.
- WMS item/facility feasibility, row-level blocking, and reconciliation gates.
- Legacy CSV/JavaScript output contracts.
- Validation-only isolated V1 adapter and independent global beam-search optimizer shadow. **The optimizer is diagnostic and explicitly does not claim mathematical optimality.**
- Snowflake credentials absent from V2 code and notebooks; one-shot launcher performs no authentication retry.

## Automated evidence

The regression suite is the standing evidence; its current pass count and the current gate results are recorded in `STATE.md`, not here, so this file cannot go stale against them.

The suite covers, as of CP3: normalizers and fit taxonomy, authorized branch overrides, zero-meta-mix need and the `BARREL` hold, size-curve exact depth, engine reconciliation and source isolation, depth-fallback hierarchy and its exhaustion precondition, V1 adapter and optimizer-shadow independence, legacy dashboard contract, production-notebook purity, selector validation, WMS shortfall blocking, store-universe retention, determinism, unfulfilment traceability, blank-zone specific cause, exclude selectors, colour guardrail non-blocking, delivery filtering across both rulebooks, snapshot round-trip and hash-mismatch rejection, continuous-window exact-depth allocation, need scoping (the CP2 guard), and four-size window ordering.

## External readiness evidence still required

Cutover still cannot be certified from synthetic data alone. Outstanding:

1. **The frozen V1 parity fixture** — `v1_expected_metrics.json` has never been supplied; only the placeholder `.example.json` exists. The validation notebook therefore closes `BLOCKED_BY_VALIDATION` on that single check. This is a **regression tripwire for the V1 yardstick, not a measure of V2 quality**; the three comparative gates it guards already hold on real data. Judged a ten-minute task at cutover, not current work.
2. **Review of real Unicommerce item/facility coverage** and any blocked WMS rows.

Note that CP2 changed V2's need denominator but left the V1 adapter untouched, so producing the parity fixture after CP2 is still valid.

Real-source runs have now been executed against frozen snapshots — see `STATE.md` for which snapshot, which gates, and the numbers. The 2026-09-04 wording of this file, which predated any real run, is withdrawn.
