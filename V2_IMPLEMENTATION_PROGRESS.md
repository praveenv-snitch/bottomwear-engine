# Bottomwear Allocation Engine V2 — Implementation Progress

> **Superseded for status. Read `BOTTOMWEAR/STATE.md` instead.**
>
> This file is a build record of what was implemented and why. It is **not** the
> status of the project and must not be cited as such. Live status, verified
> numbers, open decisions and the next action live in `STATE.md` only.
>
> Refreshed 2026-09-10 (CP3). Everything below the line is current as of that date.

---

## What this module set is

| File | Role |
|---|---|
| `bottomwear_v2_engine.py` | Governed V2 heuristic — dimensions, need, ledgers, allocation passes, colour/fallback rules, unfulfilment reasons, WMS feasibility, validation gates. |
| `bottomwear_v2_io.py` | Single-pass read-only extraction, secure config loading, immutable snapshots, output contracts. |
| `bottomwear_v1_baseline.py` | Isolated validation-only V1 adapter. |
| `bottomwear_optimizer_shadow.py` | Validation-only global beam-search shadow. **Diagnostic; claims no optimality.** |
| `Bottomwear_Allocation_Engine_V2.ipynb` | Production notebook — defaults to frozen snapshot, contains no V1/optimizer path. |
| `Bottomwear_Allocation_V2_Validation.ipynb` | Shared-snapshot V1/V2/optimizer comparison and parity gate. |
| `generate_v2_notebooks.py` | Reviewed notebook source generator. **Both notebooks are generated from it** — edit the generator, then regenerate; do not hand-edit the `.ipynb` files. |
| `execute_notebook.py` | One-pass local notebook executor; no Jupyter install required. |
| `build_v2_workbooks.mjs` | Audit/legacy workbook builder. See the note on workbooks below. |
| `test_bottomwear_v2.py` | Unit and contract regression suite. |
| `run_v2_validation.ps1`, `snowflake_config.example.json`, `SNOWFLAKE_RUN_GUIDE.md` | No-retry SSO/2FA operator path. |

## Business-input decisions in force

- **Ideal mix source** is `SNITCH_DB.MAPLEMONK.GS__IDEAL_JEANS_V2` (2026-09-04). Ten fits active; `BARREL` is normalized and audited but excluded from need, active-fit mix denominators, and allocation while on business hold.
- **V1 comparison sources** (`OFFLINE_IDEAL_JEANS_V1`) are extracted by the validation notebook only. Since CP3 the production notebook passes `INCLUDE_V1_COMPARISON_SOURCES = False`, so production no longer queries or freezes a frame it never reads.
- **Blank `BRANCH_CODE` in `OFFLINE_MASTER`** is mapped only for `SNITCH - COCO - BOULEWARD WALK` → `150` and `SNITCH - COCO - HAIDERPUR` → `146`, each written to `source_override_audit`. No other blank branch is inferred.
- **Size windows** (2026-09-09, amended CP3) are six continuous windows; every size in the selected window is mandatory. The four-size windows are ordered `S-M-L-XL` before `XS-S-M-L`, matching `DEFAULT_SIZE_WEIGHTS` (dropping XS costs less than dropping XL).
- **Need is scoped** (CP2). Out-of-scope stores and fits produce `NEED = 0`; the estate figure is retained as `ESTATE_NEED` with `IN_SCOPE` and `EXCLUSION_REASON` on `need_components` for reporting.

## Checkpoint history

Original build checkpoints 1 and 3–10 were completed 2026-09-04/05 against synthetic data. Checkpoint 2 (frozen V1 parity fixture) has never been supplied and remains open — see the acceptance audit.

Repair checkpoints, executed 2026-09-10 under `plans/read-the-bottomwear-code-files-bottomwea-quirky-russell.md`:

| CP | Content | Commit |
|---|---|---|
| CP0 | `git init` on `Code files/`, baseline commit, `.gitignore` extended | `7d3b682` |
| CP1 | Traceable unfulfilment reasons (`_ineligible_causes`, `INELIGIBLE_PRECEDENCE`), stale size-curve label fixed, `TERMINAL_REASON_COVERAGE` made non-vacuous | `71b5501` |
| CP2 | Need scoped to selected stores (`scope_need`), priority built from in-scope branches, four-size window order fixed | `b32cd49` |
| CP3 | Remaining regression tests, minor defect cleanup, this doc refresh | this commit |

## Security and operational controls

- No Snowflake secret in any V2 file; `snowflake_config.json` is git-ignored.
- `externalbrowser` SSO/Duo supported without a password; **one connection attempt, no retry**.
- Production rejects synthetic input unless an explicit test-only flag is set.
- Official output creation is blocked when any hard gate fails.
- Snapshots are immutable and SHA-256 manifest validated; one extraction is shared through deep copies.

## A note on the audit workbook

The consolidated audit workbook is **dropped by decision** — the dashboard phase will define its own export format. Earlier revisions of this file claimed specific production/validation sheet counts; those counts were never re-verified after the dataset map grew and should not be trusted or cited. Runs since 07-09 set `BOTTOMWEAR_BUILD_WORKBOOK=false`.

## Current verification

Live gate and test results belong in `STATE.md` and are deliberately not duplicated here.
