# Bottomwear Allocation Engine V2 — Acceptance Audit

Date: 2026-09-04 (Asia/Kolkata)

Current fit scope: the ideal mix source is `SNITCH_DB.MAPLEMONK.GS__IDEAL_JEANS_V2`. Ten fits are active. `BARREL` is recognized for data-quality reporting but is on business hold and excluded from need and allocation.

The validation harness also extracts `OFFLINE_IDEAL_JEANS_V1` for the legacy baseline. A controlled V2 comparison consumes V1's exact six-fit demand from the same frozen snapshot, so allocation behavior can be reviewed independently from demand-model differences.

## Implemented and locally verified

- Separate validation and production notebooks; production imports neither V1 nor optimizer code.
- Immutable snapshot save/load with SHA-256 manifest validation and a single extraction shared through deep copies.
- Governed fit/colour normalization, plus-size exclusion, canonical dimensions, combined selectors, delivery rules, and explicit South-facility validation.
- V2 full-option need, target fallback ordering, transactional option/unit ledgers, exact-depth size curves, core-size minimums, Loop 1, Loop 2, and governed depth fallback.
- Colour guardrail and scorecard, unfulfilled reason evidence, WMS item/facility feasibility, row-level blocking, and reconciliation gates.
- Legacy CSV/JavaScript contracts plus a consolidated audit workbook and three legacy-compatible workbooks.
- Validation-only isolated V1 adapter and independent global beam-search optimizer shadow. The optimizer is diagnostic and explicitly does not claim mathematical optimality.
- Snowflake credentials are absent from V2 code/notebooks. JSON/SSO configuration and one-shot launcher are supplied; the launcher performs no authentication retry.

## Automated evidence

- 13 unit/regression tests pass after the final notebook/config changes.
- Synthetic validation notebook executes end-to-end and intentionally reports `BLOCKED_BY_VALIDATION` only because no matching frozen V1 expected-metrics fixture is supplied.
- Synthetic production test executes end-to-end with explicit test authorization; all V2 hard gates pass.
- Audit workbook inspection reports 30 production sheets / 32 validation sheets, and the expanded formula-error scan reports zero matches.

## External readiness evidence still required

Cutover cannot be honestly certified from synthetic data. The remaining evidence is:

1. A one-time approved Snowflake/SSO extraction (or an approved frozen snapshot) covering all governed sources.
2. A V1 expected-metrics fixture generated from the exact same frozen source snapshot, so the frozen-parity gate can pass.
3. Review of real Unicommerce item/facility coverage and any blocked WMS rows produced by that run.

Until those are supplied and the validation notebook passes, V2 remains implemented but not approved for production cutover.
