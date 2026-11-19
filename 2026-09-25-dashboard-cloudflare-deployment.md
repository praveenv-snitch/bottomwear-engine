# 2026-09-25 — Dashboard live on Cloudflare, one-click Snowflake refresh

**Objective:** stop the manual "run script → hand-embed into HTML → manual Cloudflare upload"
cycle for the Store Health dashboard. Kanishk wanted a "Refresh Data" button in the dashboard
itself that pulls fresh Snowflake data and republishes, without him touching a terminal.

**Result: done, live, verified end-to-end.** Live at
`https://bottomwearallocation.snitch-offline.com` (custom domain) /
`bottomwearallocation.anish-d.workers.dev`, gated by Cloudflare Access (not public).

## Architecture (why it looks like this)

`Code files/Bottomwear dashboard/` is now a **scoped git repo** (a deliberate, narrow exception
to the project's "not a git repo" rule — only this subfolder, nothing else) pushing to
`github.com/Kanishk-snitch/bottomwear-dashboard`. See [[bottomwear-dashboard-git-workflow]] for
the push mechanics (PAT location, safe push pattern).

The site is **one Cloudflare Worker**, not Cloudflare Pages — Kanishk deploys it by pasting
`src/worker.js` directly into the Cloudflare dashboard's Worker editor (no Node.js/wrangler on
his machine), so the architecture had to fit a copy-paste-one-file deploy model:

- **Everything is served from R2** (bucket `bottomwear-allocation`), not from git and not from
  a wrangler `assets` binding — both the static site (`public/*.html/css/js`, under an R2
  `site/` prefix) and the Snowflake data (`denims.json`, `trousers.json`,
  `allocation-denims.json`, `allocation-trousers.json` at the bucket root). This means a code
  change needs two steps: push to GitHub (source of truth) **and** re-upload to R2
  (`r2_upload_site.py`) for it to actually go live — git alone does nothing to the live site.
- `src/worker.js` has three routes: `/api/data/*` (reads R2, returns JSON), `/api/trigger-refresh`
  (relays to a GitHub Actions `workflow_dispatch`), `/api/refresh-status` (polls the real GitHub
  Actions run status so the button shows genuine progress, not a canned message).
- `public/data-loader.js` fetches the 4 JSON datasets, sets them as the same global variable
  names (`STORE_HEALTH_DATA_DENIMS` etc.) the existing `script.js`/`allocation_script.js`
  already expect, **then** dynamically injects those two scripts — so none of their many
  existing `typeof X !== 'undefined'` call sites needed auditing or touching.
- **Two separate refresh paths, only one automated.** `server_build.py` (Store Health:
  `data.js`/`trousers_data.js`) is a clean script — automated via GitHub Actions
  (`.github/workflows/refresh-data.yml`, `workflow_dispatch`) → Snowflake → `r2_upload.py` → R2.
  The Allocation tab's data (`allocation_data_denims.js`/`allocation_data_trousers.js`) comes
  from **Jupyter notebooks** (`Denims_allocation_denimfest.ipynb` etc.) run interactively — **not
  automated**, deliberate scope decision (Kanishk confirmed: Store Health only, for now). Those
  two files still get refreshed manually — run the notebooks, then `python r2_upload.py` by hand.
- `.github/workflows/deploy.yml` (`wrangler deploy` on push to `main`) exists but **is currently
  unused** — Kanishk deploys by pasting into the dashboard instead, since the `CLOUDFLARE_API_TOKEN`
  permission issue was never resolved (see Open items). Flagging so a future session doesn't
  assume push-to-deploy is live.

## Credentials (all outside the git repo, all git-ignored)

- `PAT TOKEN.txt` — GitHub PAT (Contents + Workflows + Actions: Read/write), used for git push
  and by the Worker (`GITHUB_PAT` secret, `wrangler secret put` — done, via dashboard) to fire
  `workflow_dispatch`.
- `Kanishk_Creds.xlsx` — Cloudflare API Token, Account ID (`797bb146c331909ba8b5398cf5aa6d65`),
  R2 Access Key ID, R2 Secret Access Key. **Was briefly saved inside the git repo folder by
  accident, caught before any commit/push — moved out, `.gitignore` hardened against
  `*.xlsx`/`*creds*`/`*token*`/`*.pem` patterns as defense in depth.**
- GitHub Actions repo secrets (13, all confirmed set): `CLOUDFLARE_API_TOKEN`,
  `CLOUDFLARE_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `WORKER_GITHUB_PAT`,
  `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, `SNOWFLAKE_PRIVATE_KEY`,
  `SNOWFLAKE_PRIVATE_KEY_PASSPHRASE`, `SNOWFLAKE_WAREHOUSE`, `SNOWFLAKE_DATABASE`,
  `SNOWFLAKE_SCHEMA`, `SNOWFLAKE_ROLE`.
- **Snowflake auth for CI is a service account using RSA key-pair auth (no Duo)** — confirmed
  working end-to-end. `server_build.py`'s `get_snowflake_conn()` now: (a) no longer imports
  `bottomwear_v2_io.py` from outside this repo (vendored the settings-loader logic in, since a
  GitHub Actions checkout only has this one repo); (b) supports key-pair auth via
  `SNOWFLAKE_PRIVATE_KEY`/`SNOWFLAKE_PRIVATE_KEY_PASSPHRASE` env vars, converting PEM → DER
  bytes as the connector requires. Local runs (password-based `snowflake_config.json`,
  unchanged) and CI runs (key-pair, env-var-only) both go through the same function now.

## Real bugs found and fixed this session

1. **R2 SigV4 auth failure** — a trailing newline in a pasted GitHub secret (`R2_ACCESS_KEY_ID`,
   clipboard artifact from Excel) broke the auth header (`Invalid header value`). Fixed by
   `.strip()`-ing every R2 credential in `r2_upload.py`/`r2_upload_site.py`, not just that one
   secret — defensive against the same class of paste artifact recurring.
2. **Store Health table not filling vertical space** under the new `zoom: 0.75` (see below).
   First attempt fixed a `getBoundingClientRect()`/`window.innerHeight` coordinate mismatch in
   `sizeStoreHealthTable()` — didn't fully resolve it. Second attempt replaced the JS
   height-computation entirely with CSS flexbox (`#panel-a` → `.store-health-table-container` →
   `.store-health-table-wrap`, each `flex: 1 1 auto`) — no JS px math left to go stale under
   zoom, font-load timing, or future layout changes. Confirmed fixed by Kanishk.

## UI changes this session (Store Health tab)

- **Refresh Data button** moved from the Store Health tab's own toolbar to the global header,
  next to Export Excel — visible from any tab. Click → polls `/api/refresh-status` for real
  progress (`Refreshing… (12s)` → auto-reload on success, or a real failure reason + link to
  the GitHub Actions run) instead of a static "started" message.
- **Run badge** now shows time, not just date (`server_build.py` emits `run_time` alongside
  `run_date`) — degrades to date-only for older R2 data built before this field existed.
- **Layout baked in at 75% zoom** (`html { zoom: 0.75 }` in `styles.css`) — Kanishk's own
  preferred view is now the default at native 100% browser zoom, not something every viewer has
  to remember to set. Chrome/Edge/modern Firefox/Safari only; unsupported browsers just render
  at true 100%, not broken.
- **New "Opp Sales Mix" column**, store-level, next to Sales Mix (L30) — exposes
  `OPP_SALES_MIX_CAT`, the 60/25/15-weighted 7/15/30-day sales-mix blend that Delta % is built
  from (`server_build.py:850`: `DELTA = ((OPP_SALES_MIX_CAT + CAT_MIX)/2 - CAT_FULL_SIZE_INV_MIX)
  * 100`). Was computed and discarded before; now exported as `oppSalesMixCat`. Degrades to `—`
  for older data.
- **Inv units now shown in CURRENT/FULL SIZE cells** at both store and fit-row grain — e.g.
  `53 · 1,982 (11.6%)` (opts · inv units (inv %)), same single line as before, no row-height
  change. `m.currentInv`/`m.fullSizeInv` already existed (used only for the % before); this is
  a pure rendering change, no new backend field needed. Units styled muted/smaller than the
  bold opts count so it reads as a secondary annotation.
- SALES MIX (L30) / OPP SALES MIX headers wrap to two lines (`sh-th-wrap` class, manual `<br>`)
  — the table has no fixed column widths anywhere, so this alone freed auto-layout width for
  CURRENT/FULL SIZE without any manual width tuning.

## Open items / not done

- **`deploy.yml` is dead code right now** — Kanishk deploys manually via dashboard paste. Either
  fix the `CLOUDFLARE_API_TOKEN` permissions and switch to push-to-deploy, or remove the workflow
  file so it doesn't mislead a future reader into thinking pushes auto-deploy.
- **Allocation tab data (`allocation_data_denims.js`/`allocation_data_trousers.js`) is stale**
  relative to today's `oppSalesMixCat`/`run_time` additions — those two files were last generated
  before this session and aren't touched by the automated refresh at all (see above). Re-run the
  notebooks + `r2_upload.py` whenever that data needs refreshing.
- **Fit-level `OPP_SALES_MIX_FIT`** (the Gap Mix analogue of what got exposed at category level)
  is not exposed anywhere — only the store-level `OPP_SALES_MIX_CAT`. Not asked for; flagging in
  case it's wanted for the Fit breakdown drawer later.
- Server-side R2 bucket name is `bottomwear-allocation` — an earlier draft of this plan assumed
  `bottomwear-data` before the real bucket name was confirmed; both `wrangler.toml` and
  `r2_upload*.py`'s defaults now correctly say `bottomwear-allocation`.

## Exact next action

None blocking — system is live, refresh button verified working end-to-end (Snowflake pull →
R2 upload → live data), UI changes verified live. Next natural step, if Kanishk wants it: decide
`deploy.yml`'s fate (fix or remove), or extend the same R2-upload pattern to the allocation
notebooks' output if that refresh also becomes worth automating later.
