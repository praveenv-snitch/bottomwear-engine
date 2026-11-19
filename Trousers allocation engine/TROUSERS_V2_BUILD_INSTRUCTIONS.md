# Trousers V2 — build instructions

**Written:** 2026-09-28 · **For:** the session(s) that implement the trousers V2 allocation engine.
**Read this file end to end before writing any code.**

---

## 0. How to start a session against this file

1. Read `BOTTOMWEAR/STATE.md` first (project rule).
2. Read this file end to end.
3. Read `2026-09-28-trousers-v2-data-findings.md` (same directory) — every number this file asserts is
   backed there. **If a run disagrees with a number in that file, stop and investigate. Do not adjust
   the number to match the run.**
4. Read `Code files/2026-09-22-trousers-v2-gap-analysis.md` for the 52-item gap list and the
   trousers-specific invariants. **Its need-formula items #18/#19 and its colour-target proposals are
   superseded** by §7 / §6 of the plan and by this file.
5. Full plan: `C:\Users\Yash\.claude\plans\crystalline-baking-nova.md`.

**Toolchain** (neither is on PATH):
```powershell
$py  = "C:\Users\Yash\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
$git = "C:\Users\Yash\AppData\Local\Programs\Git\cmd\git.exe"
```
Kanishk's terminal is **Windows PowerShell 5.1** — `&&` is a parse error there. Chain with `;`.

---

## 1. Hard rules — violating any of these fails the work

1. **Jeans output must stay byte-identical.** Jeans is in production. Every step is gated on §2.1's
   hash harness. If a jeans hash moves and you did not intend it, revert and find out why.
2. **Snowflake is read-only, one connection attempt, no retry**, `externalbrowser` SSO/Duo.
   No credentials in code or notebooks.
3. **Never bypass a validation gate to produce an output file.** A failing gate blocks the run.
4. **Production imports neither V1 nor the optimizer shadow.**
5. **Frozen snapshots are immutable** and SHA-256 manifest validated. Do not edit or regenerate one to
   make a run pass.
6. **Notebooks are generated, not hand-edited** — edit `generate_v2_notebooks.py` and regenerate.
7. **Never invent a number.** Every figure in a report comes from a file, a query, or a run.
8. **Commit at every checkpoint** in `BOTTOMWEAR\Code files\` (local git, no remote). One commit per
   numbered task below, message prefixed `TR-S<session>.<task>`.

---

## 2. Session plan

The work is too large for one session. Three sessions, each with a hard exit criterion. **Do not start
a session's tasks until the previous session's exit criterion is met and committed.**

| Session | Scope | Risk | Exit criterion |
|---|---|---|---|
| **S1** | Byte-identity harness + `CategorySpec` parameterisation. **No trousers behaviour yet.** | **High** — touches production jeans code | Every jeans dataset hash identical to baseline; all existing tests green |
| **S2** | Trousers spec, first gate-green run, dashboard MP fixes | Medium | Trousers run all-gates-PASS; figures reconcile to the findings doc |
| **S3** | Colour-family rule + depth-fallback family intent | Medium | Family gates green; `OFF` vs `PREFER` measured on one snapshot |
| **S4** | **Production path for trousers** — added 2026-09-29, see §S4 | Medium | A trousers run produces operational output from a live extraction, gates green, WMS file verified |

**S3 exit is not production-ready.** The original three sessions build the *engine*; nothing in them
gives trousers a way to run in production. That gap is now S4 — do not discover it at cutover.

S1 and S3 may each need splitting again — each has internal checkpoints marked **[CP]**. If you reach
a **[CP]** and are running low on context, commit and stop there; the next session resumes at the next
task.

---

# SESSION 1 — Parameterise the engine (jeans unchanged)

**Goal:** `bottomwear_v2_engine.py` and `bottomwear_v2_io.py` take a `CategorySpec`. Jeans behaviour
is bit-for-bit what it is today. **No trousers code in this session.**

### S1.1 — Build the byte-identity harness **[CP]**

Write `Code files/test_category_parity.py`. It must:

- Load a frozen snapshot from `Code files/frozen_snapshots/` (use
  `BWV2-20260925-194459-6dfbca08`, the newest real one).
- Run `run_v2_heuristic` + `enrich_result` for jeans with a fixed `RunConfig`.
- Hash **every** frame in `EngineResult.datasets` with `stable_frame_hash`
  (`bottomwear_v2_engine.py:162`), **plus** every frame from `build_legacy_frames`
  (`bottomwear_v2_io.py:141`).
- Write the baseline to `Code files/jeans_parity_baseline.json` on first run; on later runs compare
  and fail loudly, naming each frame whose hash moved.

Run it now and commit the baseline **before touching anything else**. This is the single most
important artefact in S1.

```powershell
cd "C:\KANISHK\BOTTOMWEAR\Code files"; & $py test_category_parity.py --write-baseline
```

### S1.2 — Introduce `CategorySpec`

Add a frozen dataclass to `bottomwear_v2_engine.py`. Mirror `server_build.py:317-362`, which already
solves this two-category problem.

Fields: `key`, `category`, `warehouse_category`, `ideal_table`, `fit_patterns`, `fit_values`,
`inactive_fits`, `unmapped_fit_fallback`, `colour_rules`, `colour_aliases`, `approved_statuses`,
`excluded_wh_statuses`, `supports_v1_comparison`, `output_prefix`, `dashboard_key`, `rule_version`,
`family_policy`.

Define `JEANS = CategorySpec(...)` carrying **exactly today's constants**. Register specs in a dict
keyed by `category`.

**Pass the spec as an argument. Never a module-level mutable global.** `normalize_fit`,
`normalize_colour`, `is_plus_size_sku`, `_colour_score`, `_colour_start` are imported **by name** by
`bottomwear_v1_baseline.py:12-15`, `bottomwear_optimizer_shadow.py:16-21`,
`bottomwear_ist_engine.py:13` and `generate_v2_notebooks.py:34`. A "current spec" global breaks the
module's purity contract and makes two categories non-reentrant in one process — which is exactly what
`server_build.py:1078` does in a loop. Give the spec-taking functions a default of `JEANS` so the
sibling modules keep working unchanged.

### S1.3 — Thread the spec through the engine **[CP]**

Replace each hardcoded `"JEANS"`:

| Line | What it gates |
|---|---|
| 198 | `RunConfig.category` default |
| **605** | `{"CHECK": "category.JEANS", ...}` — **the hard blocker**; `run_v2_heuristic` raises on any config FAIL. Emit `f"category.{spec.category}"`, which is the identical string for jeans. |
| 463 | metafields → `fit_by_sku` → `sku_dim.NORMALIZED_FIT` |
| 483 | `store_category_delta` → ZONE / CLUSTER / CLUSTER_POC |
| 654-658 | `validate_source_quality`; check name and detail keys are **emitted dataset values** |
| **746** | `_prepare_master` — the main need/inventory filter |
| 940 | `calculate_need_v1` (V1 path only) |

Constants onto the spec: `COLOUR_RULES` (54-60), `FIT_PATTERNS` (61-73), `INACTIVE_FITS` (75),
`COLOUR_ALIASES` (95-101), `RULE_VERSION` (23).

**Stay shared — do not parameterise:** `PLUS_PREFIXES`, `HARDCODED_STORE_EXCLUSIONS`,
`WAREHOUSE_FACILITIES`, `SIZE_WINDOWS`, `SIZE_CODE`, `LONGTAIL_CATEGORIES`, `SALES_WINDOW_COLUMNS`,
`OPP_SALES_WEIGHTS`, `TRIM_ORDER`, `DEFAULT_SIZE_WEIGHTS`.

**Gate off, do not parameterise:** `legacy_v1_fit` (139-154) and the whole V1/controlled path
(`calculate_need_v1`, `build_controlled_legacy_need`, `legacy_six_fit_comparison`, `offline_ideal_v1`,
`V1_COMPARISON_SOURCES`). `supports_v1_comparison=False` must make these **raise**, not silently pass.

#### Five traps that silently move jeans bytes

1. `build_governed_rules` derives `PRIORITY` from `enumerate(FIT_PATTERNS, 1)`. Restructuring the fit
   table into a dict renumbers every `FIT_ALIAS` row, and `governed_rules` is an emitted dataset.
   **Keep it an ordered tuple of tuples.**
2. `RULE_VERSION` is stamped into `governed_rules`, `run_metadata`, `reason_code_catalogue`. Jeans'
   value must not change by even a suffix.
3. Dict iteration order of `COLOUR_RULES` sets `colour_scorecard` and `colour_scorecard_rollups` row
   order, and the key order of `_colour_start` / `colour_state`.
4. `apply_scopes` builds `fit_rows` from `list(FIT_VALUES) + ["OTHERS"]` — sets `filter_audit` order.
5. `"category.JEANS"` (605) and `"OFFLINE_MASTER_JEANS_BRANCH_KEYS_NONBLANK"` (657) are literal
   **values inside emitted datasets**. An f-string that reproduces the same jeans string is fine;
   renaming the check is not.

Run the harness after each sub-step. **Any moved hash means stop.**

### S1.4 — Thread the spec through io

`bottomwear_v2_io.py`: make `SOURCE_QUERIES` spec-derived. **Only two queries change per category** —
`offline_ideal` (line 19) and `warehouse_stock` (line 29). The other six are not category-filtered and
the frozen-snapshot machinery is category-neutral.

**Output naming (326, 337, 340-348) must take `spec.output_prefix`.** Today
`global_ledger_remaining.csv`, `store_level_fulfillment.csv` and `unfulfilled_reasons.csv` are
**unprefixed and would collide** between a jeans and a trousers run in the same directory. Keep the
jeans filenames exactly as they are; add the prefix for non-jeans.

Note `legacy_dashboard_payload` (326) emits `"DENIMS"` while the engine token is `"JEANS"` — that is
why `key`/`dashboard_key` and `category` are separate fields.

### S1.5 — Migrate the test suite **[CP]**

`test_bottomwear_v2.py`: `synthetic_sources()` (lines 20-72) hardcodes the category at 26, 34-37,
40-41, 57. Change the signature to `synthetic_sources(spec=JEANS)`; **every existing call site passes
nothing, so all 45 assertions stay untouched except `test_normalizers` (76-85)**, which asserts
`len(FIT_VALUES) == 11`, `len(ACTIVE_FIT_VALUES) == 10`, `"BARREL" in FIT_VALUES` and the jeans colour
set. Rewrite those as `JEANS.fit_values` / `normalize_fit(x, JEANS)`.

Also update `generate_v2_notebooks.py:82` and `:279` (hardcoded `category="JEANS"` in the emitted
notebook that `test_production_notebook_has_no_baseline_or_optimizer_path` asserts on), and
`build_v2_workbooks.mjs:127` (`Store wise mapping - Denims_`).

### S1 exit criterion

```powershell
cd "C:\KANISHK\BOTTOMWEAR\Code files"
& $py -m unittest test_bottomwear_v2 -v
& $py test_category_parity.py
```
All tests green **and** every jeans frame hash identical to the S1.1 baseline. Commit.

---

# SESSION 2 — Trousers spec and first gate-green run

**Entry:** S1 committed and green. **Goal:** trousers runs end to end, all gates PASS, family policy
still `OFF`.

### S2.1 — Trousers fit normalization **[CP]**

7 fits: `BELLBOTTOM · CUSTOM · BAGGY · CARROT · LOOSE · SLIM · STRAIGHT`, plus `OTHERS`.
This code is **already tested — 17/17 live raw values, 36/36 typo and negative cases.** Use it as-is.

```python
from difflib import SequenceMatcher

# Ordered; first match wins. The order is load-bearing:
#   BELLBOTTOM before BAGGY  -- "BELL BOTTOM BAGGY" is a bellbottom.
#   CUSTOM     before all    -- CUSTOM STRAIGHT / CUSTOM REGULAR are CUSTOM, not STRAIGHT.
#   LOOSE  takes WIDE LEG    -- for trousers. Jeans sends WIDE LEG to BAGGY (engine line 62):
#                               same raw string, different destination per category. This is
#                               exactly why the fit table must live on the spec.
# Each alternate absorbs that word's usual misspellings. TAPERED -> CARROT and any
# CUSTOM * -> CUSTOM are decision D1.
TROUSERS_FIT_PATTERNS = (
    ("BELLBOTTOM", (r"\bB[EA]LL?\s*B[OA]TT?[OA]MS?\b", r"\bBELLBOT+OM\b")),
    ("CUSTOM",     (r"\bCUST[OU]M+\b", r"\bCUSTM\b")),
    ("BAGGY",      (r"\bBAGG?Y\b", r"\bBAGGIE\b", r"\bBAL+O+N\b")),
    ("CARROT",     (r"\bCARR?OTT?\b", r"\bTAP+E?R+E?D\b")),
    ("LOOSE",      (r"\bWIDE\s*LEG\b", r"\bLOO?SSE?\b", r"\bLOOSE\b", r"\bWIDE?E\b", r"\bWIDE\b")),
    ("SLIM",       (r"\bSLIMM?\b",)),
    ("STRAIGHT",   (r"\bSTR[AI]+GH?TT?\b", r"\bSTRAIGHT\b",
                    r"\bR[EA]L+[AE]X+[EA]?D?\b", r"\bREG+UL[AE]RR?\b", r"\bREGLAR\b",
                    r"\bCO[MN]F[OU]RTT?\b")),
)
TROUSERS_FIT_VALUES = tuple(fit for fit, _ in TROUSERS_FIT_PATTERNS)

# Vocabulary for the bounded fuzzy pass. Words shorter than FUZZY_MIN_LEN are never fuzzed --
# at four letters an edit distance of one is a different word, not a typo.
TROUSERS_FIT_VOCAB = {
    "BELLBOTTOM": "BELLBOTTOM", "BELLBOTTOMS": "BELLBOTTOM",
    "CUSTOM": "CUSTOM",
    "BAGGY": "BAGGY", "BALLOON": "BAGGY",
    "CARROT": "CARROT", "TAPERED": "CARROT",
    "LOOSE": "LOOSE", "WIDE": "LOOSE",
    "SLIM": "SLIM",
    "STRAIGHT": "STRAIGHT", "RELAXED": "STRAIGHT",
    "REGULAR": "STRAIGHT", "COMFORT": "STRAIGHT",
}
FUZZY_CUTOFF = 0.82
FUZZY_MIN_LEN = 5
_FIT_NOISE_WORDS = frozenset({"FIT", "FITS", "TROUSER", "TROUSERS", "PANT", "PANTS", "MEN", "MENS"})


def normalize_fit_trousers(value: Any) -> tuple[str, str]:
    """Return (normalized_fit, match_kind).

    match_kind is EXACT | PATTERN | FUZZY:<word>-><fit>(<score>) | UNMAPPED.
    Every FUZZY and UNMAPPED outcome is written to unmapped_fit_corrections -- an
    inferred match must always be visible, and unmapped NEVER silently becomes STRAIGHT.
    """
    token = normalize_token(value)
    if not token:
        return "OTHERS", "UNMAPPED"
    if token in TROUSERS_FIT_VALUES:
        return token, "EXACT"
    for fit, patterns in TROUSERS_FIT_PATTERNS:
        if any(re.search(pattern, token) for pattern in patterns):
            return fit, "PATTERN"
    best_fit = best_word = None
    best_score = 0.0
    for word in token.split():
        if len(word) < FUZZY_MIN_LEN or word in _FIT_NOISE_WORDS:
            continue
        for canonical, fit in TROUSERS_FIT_VOCAB.items():
            score = SequenceMatcher(None, word, canonical).ratio()
            if score > best_score:
                best_fit, best_word, best_score = fit, canonical, score
    if best_fit and best_score >= FUZZY_CUTOFF:
        return best_fit, f"FUZZY:{best_word}->{best_fit}({best_score:.2f})"
    return "OTHERS", "UNMAPPED"
```

**Prerequisite:** widen `normalize_token` (engine:96) to strip accents first —
`unicodedata.normalize("NFKD", …)` then drop combining marks. Behaviour-neutral for jeans' ASCII
inputs; re-run the parity harness to prove it.

**Tests to add:** all 17 live raw values map as in the findings doc §1.1 · `WIDE LEG → LOOSE`
(explicitly **not** jeans' `→ BAGGY`) · `Skinny`, `Bootcut`, `Barrel`, `Flared`, `""`, `"N/A"` all
return `OTHERS`/`UNMAPPED` and **never** `STRAIGHT` · the typo set (`BAGY`, `BALOON`, `BELLBOTOM`,
`CAROT`, `CUSTM`, `LOSSE`, `SLIMM`, `STRAIGT`, `Strait`, `RELAXD`, `REGULER`, `CONFORT`, `TAPPERED`).

### S2.2 — Trousers colour table

```python
TROUSERS_COLOUR_ALIASES = {
    "Beige": {"BEIGE", "CREAM", "OFF WHITE", "WHITE", "KHAKI", "IVORY"},
    "Black": {"BLACK"},
    "Grey":  {"GREY", "CHARCOAL GREY", "LIGHT GREY", "DARK GREY"},
    "Olive": {"OLIVE", "GREEN", "LIGHT GREEN", "DARK GREEN", "SAGE GREEN", "MINT"},
    "Brown": {"BROWN", "LIGHT BROWN", "DARK BROWN"},
    "Blue":  {"NAVY", "BLUE", "LIGHT BLUE", "DARK BLUE", "GREYISH BLUE", "TEAL"},
    # Others (residual): MAROON, LAVENDER, MAUVE, PINK, PURPLE, YELLOW, unmapped
}

TROUSERS_COLOUR_RULES = {
    "Beige":  {"target": 0.30, "lower": 0.27, "upper": 0.33},
    "Black":  {"target": 0.17, "lower": 0.15, "upper": 0.19},
    "Grey":   {"target": 0.15, "lower": 0.13, "upper": 0.17},
    "Olive":  {"target": 0.15, "lower": 0.13, "upper": 0.17},
    "Brown":  {"target": 0.12, "lower": 0.10, "upper": 0.14},
    "Blue":   {"target": 0.10, "lower": 0.08, "upper": 0.12},
    "Others": {"target": 0.01, "lower": 0.00, "upper": 0.02},
}
```

Targets sum to 1.00 — `COLOUR_TARGETS_SUM_TO_ONE` requires it, and **that gate runs regardless of
`enable_colour_guardrail`**. Add a test asserting the sum.

> **Do not "fix" what you will see.** The bands are tight while stock is far from target — Beige is
> ~10pts short in stores, Black ~8pts long in the warehouse. The first runs will show many stores
> persistently `BELOW_RANGE` on Beige and `ABOVE_RANGE` on Olive and Blue. Allocation cannot close a
> gap the warehouse does not hold. That is the guardrail reporting a real buying imbalance. Do not
> widen the bands, and never let colour hard-block a candidate (`COLOUR_NEVER_HARD_BLOCKS`).

### S2.3 — The rest of the trousers spec

| Field | Value |
|---|---|
| `key` / `dashboard_key` | `trousers` |
| `category` | `TROUSERS` |
| `warehouse_category` | `TROUSERS` — note `AV_MASTER_HTMBASE.category` is **mixed-case `'Trousers'`**; normalise, never copy the literal |
| `ideal_table` | `SNITCH_DB.MAPLEMONK.OFFLINE_IDEAL_TROUSERS_V1` — its `"JEANS OPTIONS"` column really holds trousers MOC; **do not rename it** |
| `inactive_fits` | `frozenset()` — all 7 fits active (D14) |
| `unmapped_fit_fallback` | `OTHERS`, quarantined |
| `approved_statuses` | `FRESH, ONLINE NOOS, STORE REPEAT, COLLECTION` (D4 — `Collection` does not occur in jeans) |
| `excluded_wh_statuses` | `BDAY_SALE, EOSS` |
| `supports_v1_comparison` | `False` |
| `output_prefix` | `Trousers_` |
| `family_policy` | `OFF` for now; `PREFER` in S3 |

Also carry over the **trousers-specific size-ratio correction**: the V1 notebook normalised `PCT` over
sizes 28–50 (XS–8XL) while consuming only XS–XXL, so ratios summed to <1 and systematically
under-allocated. `build_size_ratios` already filters to `SIZE_ORDER` **before** computing
`TOTAL_FIT_UNITS` — verify it does, do not reintroduce the bug.

### S2.4 — First trousers run **[CP]**

Run against a frozen snapshot, colour guardrail **ON**, family policy **OFF**.

All gates must PASS, including `LONGTAIL_EXCLUDED_FROM_STORE_TOTALS`, `COLOUR_TARGETS_SUM_TO_ONE`,
`STOCK_CONSERVATION`, `WMS_100_PERCENT_FEASIBLE`, `TERMINAL_REASON_COVERAGE`,
`APPROVED_SIZE_WINDOW_ONLY`, `NO_PLUS_SIZE_ALLOCATION`.

**Reconcile against `2026-09-28-trousers-v2-data-findings.md`:**

- Fit mix within ~1pt of §1.2 (STRAIGHT 59.0 · SLIM 20.0 · BAGGY 14.2 · CUSTOM 4.0 · LOOSE 1.6 ·
  BELLBOTTOM 0.5 · CARROT 0.4).
- Colour families reconcile to §2.2.
- `unmapped_fit_corrections` **empty** once the ideal table carries the new fits. If it is not empty,
  the ideal table has not been updated — say so, do not work around it.
- **BELLBOTTOM will under-fill.** 3 feasible SKU groups from one style family, ~54 S units nationally
  — roughly a dozen options across ~126 stores. Expect permanent `WINDOW_SIZE_STOCK_SHORTAGE` there.
  This is a buying reality (findings §1.4), not a bug. Report it; do not tune around it.

### S2.5 — Dashboard MP fixes and fit-taxonomy alignment

1. `Bottomwear dashboard/server_build.py:356` → `exclude_marketplace=True` on the `TROUSERS` spec;
   delete the "Preserved" comment. **This affects only the Warehouse Totals panel** —
   `fit_totals_metrics` (201-212) already excludes MP unconditionally for both categories.
2. `Bottomwear dashboard/server.py` (D18): 21 MP filters in the jeans section, **0 in trousers**. Add
   `OR UPPER(OM.SKU_GROUP) LIKE 'MP%'` to the trousers section's SKU-exclusion clauses. While there,
   its `print("✅ … complete!")` crashes on a cp1252 console **after** the data file is written, so the
   script exits 1 on every successful run — fix in the same pass.
3. **Align the dashboard's trousers fit normalization with the engine's 7-fit taxonomy**
   (Kanishk, 2026-09-29). `Bottomwear dashboard/server_build.py:136` `TROUSERS_FIT_MAP` is a 6-fit
   **exact-match** table and now disagrees with `TROUSERS_FIT_PATTERNS` (engine, S2.1) on four points:

   | Raw value | Dashboard today | Engine (S2.1) | Scale |
   |---|---|---|---|
   | `BELLBOTTOM FIT` | `BAGGY FIT` | `BELLBOTTOM` (own fit, D14) | 1,361 units, 0.50% |
   | `BALLOON FIT` | `CARROT FIT` | `BAGGY` | inside BAGGY's 38,664 units |
   | `Tapered Fit` | *absent* → `ELSE 'STRAIGHT FIT'` | `CARROT` (D1) | 7 SKUs / 642 units |
   | `Custom Relaxed Fit` | *absent* → `ELSE 'STRAIGHT FIT'` | `CUSTOM` (D1) | 7 SKUs / 510 units |

   **The `ELSE 'STRAIGHT FIT'` fallback is the defect, not just the missing rows** — it is the silent
   absorption of an unmapped value into the largest fit that the engine explicitly forbids
   (`unmapped_fit_fallback = OTHERS`, quarantined). Any future raw value the map does not list is
   invisibly counted as STRAIGHT.

   The dashboard builds its fits in **SQL**, not Python, so this is a port of the pattern table into
   `trousers_fit_case`, not an import. Requirements:
   - Reproduce `TROUSERS_FIT_PATTERNS` order exactly — BELLBOTTOM before BAGGY, CUSTOM before
     everything. A `CASE` is first-match-wins, so the `WHEN` order *is* the pattern order.
   - Match on `_tokenise(FIT)` (padded `LIKE '% WORD %'`), **not `REGEXP_LIKE`** — see
     [[snowflake-regexp-like-gotcha]]: it is full-match only and `\b` becomes a backspace character.
   - Change `ELSE 'STRAIGHT FIT'` to an explicit **`OTHERS`** bucket, and surface it in the Data
     Quality drawer's existing "Others" (unmapped-fit) flag rather than dropping it.
   - The dashboard labels fits `"<FIT> FIT"`; the engine uses the bare token. Keep the dashboard's
     display labels — this is a taxonomy alignment, not a relabelling.
   - `BELLBOTTOM` becoming its own fit **adds a row** to every trousers store's fit breakdown. Expect
     `fits[]` length to change; check `firstFitValue()` (2026-09-24 fix) still behaves.
   - The engine's bounded fuzzy pass is **not** ported. It exists for free-text source typos and is
     last-resort; the dashboard reading a typo as `OTHERS` is correct and visible.
4. Back up `trousers_data.js` first (`Copy-Item trousers_data.js trousers_data.js.prev`), rerun, diff
   with `compare_build_output.py`. **With item 3 included, fit-level rows WILL move** — that is the
   point of the change. What must still **not** move: `catMix`, `metaMix`, `branchCode`, `storeName`,
   `cluster`, `poc`, `storeTotalBaseStock`. Before item 3, only Warehouse Totals figures should move;
   run the MP fixes and the taxonomy change as **two separate diffs** so each is attributable.
5. **Cross-check the two taxonomies after the rerun.** The dashboard's per-fit SKU counts should
   reconcile to the engine's `sku_dim` `NORMALIZED_FIT` counts from the S2.4 run on the same data.
   A residual difference is a finding, not a rounding artefact.
6. Deploying to the live site is a **separate step** — `git push` alone does not update it. Read
   `memory/bottomwear-dashboard-r2-deploy.md` before attempting it.

### S2 status as built (2026-09-29)

**S2.1–S2.5 are DONE and committed.** Read `BOTTOMWEAR/STATE.md` for the full record; the corrections
below matter because this file's instructions were wrong on three points:

1. **§S2.2's colour alias table has no `"Others"` key** — the residual is left as a comment — while
   `TROUSERS_COLOUR_RULES` does have one. Run exactly as written it fails:
   `build_governed_rules raises KeyError: 'Others'`. `Others` is now enumerated as the findings §2.1
   list. A test asserts `set(colour_rules) == set(colour_aliases)` for both categories.
2. **§S2.4's retag detector does not work.** All six old `META1` labels normalise cleanly under the new
   patterns (`SLIM FIT → SLIM`), so an **empty `unmapped_fit_corrections` does NOT prove the ideal
   table was retagged.** The absent BELLBOTTOM row is the real evidence — and as of 2026-09-29 the
   retag has **not** happened.
3. **Three S1 spec-threading defects survived S1** (bare `normalize_fit`/`normalize_colour` calls using
   the jeans tables regardless of spec), plus a test that deleted the registered TROUSERS spec. All
   byte-neutral for jeans, so parity could not see them.

**S2.4 also found a live colour-source defect**: `sku_dim` read colour from `UNICOMMERCE.COLOR`, which
holds a numeric colourway index for 44% of jeans and 60% of trousers rows. Fixed for trousers in S2.4b
(`METAFIELDS_DATA.COLOR`); **jeans is HELD until the trousers build is complete** (Kanishk).

**Still open at S2 exit:** `trousers_data.js` has not been rebuilt, so the live dashboard still shows
the old 6-fit taxonomy. Kanishk is doing that rebuild.

### S2 exit criterion

Trousers run all-gates-PASS, figures reconcile to the findings doc, jeans parity harness still clean,
`trousers_data.js` diff reviewed and accepted, and the dashboard's per-fit counts reconcile to the
engine's `sku_dim`. Commit.

---

# SESSION 3 — Colour-family rule

**Entry:** S2 committed and green. **Goal:** the family rule behind `family_policy`, measured.

### S3.1 — Family keys and audits **[CP]**

- `STYLE_FAMILY` = `SKU_GROUP` up to the final `-<digits>`, derived once on `sku_dim`.
  **1,796 of 1,796 trousers SKU groups parse** — still gate it.
- The rule's key is **(STYLE_FAMILY, NORMALIZED_FIT)** (D10). Style codes are genuinely reused across
  fits — `4MSR5188`, `4MSR5246`, `4MSR5290` are real, not errors.
- Dedupe to **one SKU per (family, fit, normalised colour)**. Tie-break must be deterministic:
  highest residual stock → `LIVE_DATE` desc → `SKU_GROUP`. `4MSR5411` is 9 SKU groups but **5
  colours** (Navy ×3, Black ×2, Beige ×2).
- Carry `FAMILY_RETENTION = effective / catalogue`.

Gates: `FAMILY_KEY_DERIVATION_COVERAGE` (expect 100%) · `FAMILY_FIT_CONSISTENCY` (expect only the
findings §4.1 exceptions) · `FAMILY_COLOUR_DEDUPE_APPLIED` · `FAMILY_NO_OVER_ALLOCATION`.

> **Two corrections from the S3.1 build (2026-09-29).** Both instructions above are slightly wrong as
> written; the code is now the truth about behaviour.
>
> 1. **"expect 100%" has to say 100% *of what*.** `sku_dim` is `OFFLINE_MASTER ∪ warehouse_stock` and
>    therefore spans **every category the master carries**, not just trousers. On snapshot
>    `BWV2-TROUSERS-20260929-153318-20cd4890`, **183 SKU groups do not parse** — shirts and others
>    (`4MSFR0906`…) — and **all 183 are already `IN_SCOPE=False` / `FIT_UNMAPPED_QUARANTINED`**. The
>    gate is scoped to the **allocatable catalogue**, where coverage is **512/512, 100%**, matching
>    findings §3.1. The out-of-scope count travels in `DETAIL`, so a real change there stays visible.
>    Gating on the whole frame fails the run on SKU groups the family rule can never touch.
>
> 2. **There are 14 multi-fit families, not 9 — and the doc is not wrong.** findings §4.1 quotes its
>    splits in **units**, so it was measured over **inventory-bearing** SKU groups; the engine audits
>    the **full allocatable catalogue including zero-stock colourways**. The engine's population is
>    the right one: a zero-stock sibling still fixes which need pool its colourway belongs to. Same
>    cause makes per-family SKU counts read higher (`4MSR5089` is 5/1 in the doc, 8/2 in the run).
>    **Do not "fix" findings §4.1 to say 14** — reconcile against its population instead.
>
>    The five extra are `4MSR5046`, `4MSR5080`, `4MSR5092`, `4MSR5093`, `4MTP0024`, all the same class
>    of source tagging error as the reviewed six (`4MTP0024` is not a real split at all: 4 of its 6
>    SKU groups carry `FIT = NULL` and are already quarantined). They carry
>    `PENDING_SOURCE_RETAG_UNREVIEWED` — **distinct from the reviewed six on purpose, because Kanishk
>    has not ruled on them.** `spec.multi_fit_families` is now a `{family: resolution}` mapping, so
>    naming a family says it has been *classified*, never that it is acceptable; the metrics
>    `family_fit_pending_source_retag` and `family_fit_unreviewed` keep the backlog from going quiet.

### S3.2 — Effective family size

`EFFECTIVE_FAMILY` at a store, for a fit, right now = siblings deduped by colour, **size-curve
feasible against the live ledger at the requested depth**, **not already held** at that store, **not
already used** this run.

**This is the operative number, not catalogue size.** Measured at depth 24: mean catalogue 2.99 → mean
effective **1.23**; 223 of 455 families (49%) have zero feasible siblings; among the 232 live families
mean effective **2.41, median 2**.

### S3.3 — Branch A and Branch B

**Branch A — `need >= effective_size`:** allocate every feasible sibling at **full store depth each**
(D6), one need slot per colour. The common case. **No cap (D12)** — and that is safe because Branch A
only fires when `need >= effective_size`, so a family can never deliver more options than the
store-fit's own `NEED`.

**Branch B — `need < effective_size`:** prefer an exact fit, then pack downward.
**Use greedy-descending, never subset-sum.** "One 3, or a 2 + a 1" is partition enumeration:
exponential in need and non-deterministic, which would break the determinism gate. Repeatedly taking
the largest family with `effective_size <= remaining_need` yields the identical 3 → 2+1 → 1+1+1
sequence, is O(n log n), and is deterministic.

**Terminal fallback** when nothing fits within need: break the **smallest** family that exceeds
remaining need (minimising orphans), choosing colours by guardrail score.

### S3.4 — Sort order, remnant guard, completion bonus

```
(status_rank, family_fit_score, colour_score, residual, live_date_desc, sku)
```

`family_fit_score` sits **below `status_rank`**. If it outranks status, the engine starts preferring
Store Repeat over Fresh **because old stock packs better** — a silent inversion of a commercial
priority. Search within the top status tier first, then relax tier by tier.

**Remnant guard.** Among effective=1 families, mean retention is **0.50** and **37% have catalogue
≥4** — genuine picked-over leftovers. Use `FAMILY_RETENTION` as a tiebreak inside `family_fit_score`.
Keeping `colour_score` above `residual` also stops a leftover Mauve being forced in on packing grounds.

**Completion bonus** — prefer a family the store already partly holds. **Within-fit only (D16):** for
a multi-fit style, colours held under SLIM do not count toward completing its STRAIGHT colours; they
are separate need pools. A sort preference, never a feasibility gate.

### S3.5 — Depth-fallback family intent **[CP]**

`DEPTH_FALLBACK = {24:18, 18:15, 15:12}` is a **single-step lookup, not a chain**, and fires only for
depth-only failures (`GLOBAL_REASONS ⊆ {INSUFFICIENT_TOTAL_DEPTH,
RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE}`). All normal-depth passes complete globally before any
fallback-depth allocation — preserve that.

1. Branch A/B allocates every colour feasible at original depth, consuming one slot each.
2. Each failing colour records `FAMILY_INTENT = (STYLE_FAMILY, NORMALIZED_COLOUR, SKU_GROUP)` plus its
   failure reason on the next unconsumed slot of that store-fit. The slot stays open.
3. **Conditional reservation (D11):** at the normal-depth pooled pass, the slot is skipped by the
   general pool **only if ≥2 siblings of that family are already allocated** at that store-fit.
   Otherwise full depth wins. The count is known at that point in the loop.
4. If the slot reaches the fallback pass still unallocated **and** its failure was depth-only, try
   **the intent SKU first** at the reduced depth, before the general pooled search.

The intent is a preference hint on the existing pass, not a new pass — `NORMAL_DEPTH_PRESERVED_PRIORITY`,
`DEPTH_FALLBACK_HIERARCHY` and `NORMAL_DEPTH_UNCHANGED` all still hold. Mixed depth within one family
(24/24/18) is expected; each option carries its own `EFFECTIVE_DEPTH`.

**Measure D11's cost.** A reserved slot whose intent SKU is *also* infeasible at fallback depth ends
unallocated, having been denied a full-depth option it could have taken. Emit
`FAMILY_INTENT_RESERVED_UNFILLED` for exactly that case and report its count per run.

### S3.6 — Reason codes, metric, and the comparison

Codes: `FAMILY_WHOLE_TAKEN` · `FAMILY_EXACT_FIT` · `FAMILY_GREEDY_PACKED` · `FAMILY_BROKEN_FALLBACK` ·
`FAMILY_SINGLE_ONLY` · `FAMILY_NONE_FEASIBLE` · `FAMILY_INTENT_DEPTH_FALLBACK` ·
`FAMILY_INTENT_RESERVED_UNFILLED`.

**Success metric — colour-completeness of style-at-store** = for each (store, style, fit) with any
allocation, (allocated + held colours) ÷ catalogue colours, reported **by store-rank decile**, run
over run. Expect bimodal early (top-ranked stores complete, tail fragmented); the claim is that it
converges. Report the distribution, not a mean.

Run `family_policy = OFF` and `PREFER` on the **same** frozen snapshot and report: allocated options,
allocated units, unfilled options, colour-range breaches, `FAMILY_INTENT_RESERVED_UNFILLED`, and the
completeness distribution.

### S3 exit criterion

Family gates green, `OFF` vs `PREFER` measured and reported on one snapshot. Commit, then rewrite
`BOTTOMWEAR/STATE.md`.

---

---

# SESSION 4 — Production path for trousers ✅ COMPLETE 2026-10-01

> **Outcome.** All three sub-sessions are done and the exit criterion is met. The authoritative
> record is `BOTTOMWEAR/STATE.md`, §"S4 — the production path, complete". In brief:
>
> - **S4.1 closed.** The three unknowns below were answered favourably by the 2026-09-30 run. The
>   one item that remained — do `Store Name` values resolve in Unicommerce for trousers-only stores —
>   is answered by the new `verify_wms_store_names.py`: **120/120 resolve, 0 ambiguous**, on both the
>   2026-09-30 and 2026-10-01 runs; 8 stores are genuinely trousers-only and all are clean. Kanishk
>   has checked and signed off the WMS file.
> - **S4.2 decision, recorded as this section asked: ONE notebook parameterised by category**, not a
>   second notebook — the recommendation below was taken, for the reason given. `BOTTOMWEAR_CATEGORY`
>   selects it; the change is in `generate_v2_notebooks.py`; the validation notebook regenerates
>   byte-identical and stays jeans-only.
> - **Two real defects were found by doing this, both of the silently-wrong-answer class:**
>   `extract_sources` took no `spec` (a trousers production run would have pulled the *jeans* ideal
>   table), and `write_legacy_outputs` took neither `label` nor `spec` (trousers results would have
>   overwritten jeans' frozen operational filenames). Both now thread `SPEC`. This is exactly the
>   "silent wrong answer" the section below warned to rule out — it was present.
> - **S4.3 confirmed by measurement.** `category_source_queries(TROUSERS)` differs from jeans in
>   exactly two queries and its 11-source production set matches the live snapshot exactly; the
>   snapshot is SHA-256 manifest-validated on load; the Snowflake rules are inherited unchanged.
> - **Exit criterion met.** Both categories run full-estate from live-extracted snapshots with all
>   gates PASS and exact WMS reconciliation; 188 + 24 tests OK; `JEANS PARITY OK`, 51 frames.
>
> §3 below ("Before the first production run") is **partly outstanding**: the BELLBOTTOM `META_MIX`
> item is **not** done — re-measured 2026-10-01, neither the mix (2.34%) nor the supply (0.63%, zero
> XXL) moved. The source corrections are also still outstanding. Neither blocks the engine.
>
> The original text is kept below unchanged, as the record of what was asked.

**Added 2026-09-29 (during S3.1).** Not in the original plan: S1–S3 build the engine, and every
trousers run so far has gone through `run_trousers_s24.py`, a **snapshot-only validation harness**.
Nothing yet lets trousers run in production. These are gaps identified by reading the code, **not
observed failures** — each needs verifying before it is treated as broken or as fine.

**Entry:** S3 committed and green.
**Goal:** a trousers run that produces operational output from a live extraction, with the same
governance jeans has.

### S4.1 — Does the legacy output path work for a category with no V1 baseline? **[CP]**

`write_legacy_outputs` and `legacy_dashboard_payload` **take a `spec`** (and `output_prefix` already
keeps trousers files from colliding with jeans). `build_legacy_frames(result)` and
`validate_legacy_contracts(result, run_id)` **do not**.

Establish, with a run rather than by reading:

- Do those two produce correct frames for `supports_v1_comparison=False`? The V1-path guard raises by
  design, so a silent wrong answer is the thing to rule out — a `require_v1_comparison` call reached
  from here would stop a trousers run dead, and its absence may mean a jeans-shaped frame is being
  built from trousers data.
- Is the **WMS order file** right? It is what moves real stock. `wms_mapping` is already emitted and
  `wms_blocked` is 0 on the trousers snapshot, so the mapping works; the question is the emitted file
  and its column contract.
- `contracts.legacy_schema` is 10 rows for jeans and is part of the production gate set. What is it
  for trousers, and is each row meaningful there?

**Do not** add a `spec` parameter to either function speculatively. Jeans' legacy frames are the frozen
operational contract and these functions are on the parity-hashed path — changing a signature is a
jeans risk. Measure first, then change with the harness watching.

### S4.2 — The production notebook

`Bottomwear_Allocation_Engine_V2.ipynb` is the jeans production notebook. **Notebooks are generated,
not hand-edited** (hard rule 6) — the change belongs in `generate_v2_notebooks.py`.

Decide, and record the decision: **one notebook parameterised by category, or a second notebook?**
Recommendation is one parameterised notebook, for the same reason the engine was not forked — every
invariant that has to land twice eventually lands once.

### S4.3 — Live extraction for production

`extract_trousers_snapshot.py` exists and produces frozen snapshots. The production path needs the
same Snowflake rules jeans runs under: **read-only, one connection attempt, no retry,
`externalbrowser` SSO/Duo, no credentials in code**. Confirm `category_source_queries(TROUSERS)` is
what production should run, and that the snapshot written is manifest-validated on load.

### S4 exit criterion

A trousers run from live extraction to operational output, all gates PASS, the WMS file inspected and
signed off by Kanishk, jeans parity still clean. Commit, then rewrite `BOTTOMWEAR/STATE.md`.

## 3. Before the first production run — two things outside the engine

1. **Apply the source corrections** (findings §4) — the 8 fit retags and the 39 colour retags. The
   engine reports anything still inconsistent via `FAMILY_FIT_CONSISTENCY` and
   `unmapped_fit_corrections`, so an incomplete pass is visible, not silent.
2. **Set BELLBOTTOM's `META_MIX` against the supply ceiling** (findings §1.4).

## 4. Still open

**O1 — "GREYISH BLUE".** `4MSR5101-01`, `4MSR5155-01`, `4MSR5182-05` are named "GREYISH BLUE …" but
carry `COLOR = Grey`. `Greyish Blue` exists as a value (177 rows) and the alias table puts it under
Blue. 3 SKUs, immaterial either way. **Default if unanswered: leave as `Grey`** and record them in the
colour audit, so nothing changes silently.

## 5. If something does not match

- **A jeans hash moved** → revert to the last clean commit and bisect. Never accept a moved jeans hash.
- **A gate fails** → the gate is right until proven otherwise. Do not bypass it to produce output.
- **A figure disagrees with the findings doc** → investigate the run, not the document. The findings
  were measured against named files on 2026-09-28; if the underlying data has since changed, say so
  explicitly and re-measure rather than quietly adopting the new number.
- **An instruction here conflicts with the code** → the code is the current truth about behaviour;
  this file is the truth about intent. Surface the conflict rather than guessing which wins.
