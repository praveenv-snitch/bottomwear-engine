// ═══════════════════════════════════════════════════════════
//  ALLOCATION INTELLIGENCE — allocation_script.js
//  Handles the entire Allocation Intelligence page:
//    - Page / tab switching
//    - Cross-directional cascading filters (Overview + Mapping)
//    - KPI cards, donut chart
//    - Store allocation table (sortable + expandable)
//    - Fulfillment breakdown stacked bar
//    - FIT Requirements donut + mini filled/unfilled bars
//    - Warehouse Dispatch (3 panels, local fit filter, SKU search, sort)
//    - Unfulfilled drawer
//    - Store Mapping tab (cascading filters + detailed table + KPIs)
// ═══════════════════════════════════════════════════════════



// ─── Colours ───────────────────────────────────────────────
const FIT_COLORS = ['#4c3fc7','#7c6ff7','#a9a0f5','#c4bef8','#10b981','#f59e0b'];
const BREAKDOWN_COLORS = { l1_same:'#4c3fc7', l1_cross:'#7c6ff7', l2_same:'#a9a0f5', l2_cross:'#c4bef8', unfilled:'#fca5a5' };
const DENIM_FITS_AL   = ['STRAIGHT FIT','BAGGY FIT','SLIM FIT','CARROT FIT','BOOTCUT','SKINNY FIT'];
const TROUSER_FITS_AL = ['STRAIGHT FIT','SLIM FIT','BAGGY FIT','CARROT FIT','CUSTOM FIT','LOOSE FIT'];

// ─── State ─────────────────────────────────────────────────
let allocCat    = 'denims';   // 'denims' | 'trousers'
let allocPageTab = 'overview'; // 'overview' | 'mapping'
let allocData   = null;        // current category's data object
let whSortCol   = 'total_units';
let whSortDir   = -1;          // -1 = desc, 1 = asc
let whViewMode  = 'dispatch';  // 'dispatch' | 'residual'
let storeSortCol = 'priority_rank';
let storeSortDir = 1; // 1 = asc, -1 = desc
let cardSortState = {}; // local in-card sorting: { storeName: { col: 'fit', dir: 1 } }
let flippedStores = new Set(); // store names currently flipped to back
let globalCardSortCol = 'priority_rank';
let globalCardSortDir = 1;
let drawerSortCol = 'store_name';
let drawerSortDir = 1;
let drawerUnfilledSortCol = 'store_name';
let drawerUnfilledSortDir = 1;

// MultiSelect instances — Overview filters
let ms_af_zone, ms_af_cluster, ms_af_poc, ms_af_store, ms_af_fit, ms_af_status, ms_af_pass;
// MultiSelect instances — Mapping filters
let ms_mf_zone, ms_mf_cluster, ms_mf_poc, ms_mf_store, ms_mf_facility, ms_mf_inv, ms_mf_fit;
let mappingAlertRows = [];

// ─── Helpers ───────────────────────────────────────────────
function shortStoreName(name) {
    if (!name) return '';
    let res = name;
    // Remove "Snitch - " if present
    if (res.toUpperCase().startsWith('SNITCH - ')) {
        res = res.substring(9);
    }
    // Remove "COCO - ", "FOCO - ", "COFO - ", "SIS - " if present
    const prefixes = ['COCO - ', 'FOCO - ', 'COFO - ', 'SIS - '];
    for (const prefix of prefixes) {
        if (res.toUpperCase().startsWith(prefix)) {
            res = res.substring(prefix.length);
            break;
        }
    }
    return res.trim();
}
function pct(a, b) { return b === 0 ? 0 : Math.round((a / b) * 100); }
function currentFitList() { return allocCat === 'trousers' ? TROUSER_FITS_AL : DENIM_FITS_AL; }

// ─── MultiSelect wrapper using existing class ───────────────
function buildMS(el) {
    // Remove any old custom-multiselect wrapper if present (for tab switching)
    const existing = el.previousElementSibling;
    if (existing && existing.classList.contains('custom-multiselect')) existing.remove();
    // MultiSelect constructor handles hiding the select element
    return new MultiSelect(el);
}

function getVals(ms) {
    return (ms && ms.selectedValues) ? Array.from(ms.selectedValues) : [];
}

function populateMS(ms, vals) {
    ms.updateOptions(vals.sort());
}

// ─── Cross-directional cascade ─────────────────────────────
function buildCascade(storeList, msZone, msCluster, msPoc, msStore) {
    function refresh() {
        const selZone    = getVals(msZone);
        const selCluster = getVals(msCluster);
        const selPoc     = getVals(msPoc);
        const selStore   = msStore ? getVals(msStore) : [];

        const validZ = new Set(), validC = new Set(), validP = new Set(), validS = new Set();
        storeList.forEach(s => {
            const mC = selCluster.length === 0 || selCluster.includes(s.cluster);
            const mP = selPoc.length === 0     || selPoc.includes(s.poc);
            const mS = selStore.length === 0   || selStore.includes(s.store_name);
            const mZ = selZone.length === 0    || selZone.includes(s.zone);

            if (mC && mP && mS) validZ.add(s.zone);
            if (mZ && mP && mS) validC.add(s.cluster);
            if (mZ && mC && mS) validP.add(s.poc);
            if (mZ && mC && mP) validS.add(s.store_name);
        });
        msZone.updateOptions(Array.from(validZ).sort());
        msCluster.updateOptions(Array.from(validC).sort());
        msPoc.updateOptions(Array.from(validP).sort());
        if (msStore) msStore.updateOptions(Array.from(validS).sort());
    }
    [msZone, msCluster, msPoc, ...(msStore ? [msStore] : [])].forEach(ms => {
        ms.selectElement.addEventListener('change', refresh);
    });
    return refresh;
}

// ─── Populate filters once data is loaded ──────────────────
function populateOverviewFilters() {
    const stores = allocData.stores;
    const zones    = [...new Set(stores.map(s => s.zone))].sort();
    const clusters = [...new Set(stores.map(s => s.cluster))].sort();
    const pocs     = [...new Set(stores.map(s => s.poc))].sort();
    const names    = [...new Set(stores.map(s => s.store_name))].sort();

    // Rebuild selects
    ['af-zone','af-cluster','af-poc','af-store','af-fit'].forEach(id => {
        document.getElementById(id).innerHTML = '';
    });
    zones.forEach(v => document.getElementById('af-zone').add(new Option(v,v)));
    clusters.forEach(v => document.getElementById('af-cluster').add(new Option(v,v)));
    pocs.forEach(v => document.getElementById('af-poc').add(new Option(v,v)));
    names.forEach(v => document.getElementById('af-store').add(new Option(v,v)));
    currentFitList().forEach(v => document.getElementById('af-fit').add(new Option(v,v)));

    // Remove old wrappers and rebuild
    document.querySelectorAll('#alloc-filter-bar-overview .custom-multiselect').forEach(el => el.remove());

    ms_af_zone    = buildMS(document.getElementById('af-zone'));
    ms_af_cluster = buildMS(document.getElementById('af-cluster'));
    ms_af_poc     = buildMS(document.getElementById('af-poc'));
    ms_af_store   = buildMS(document.getElementById('af-store'));
    ms_af_fit     = buildMS(document.getElementById('af-fit'));
    ms_af_status  = buildMS(document.getElementById('af-status'));
    ms_af_pass    = buildMS(document.getElementById('af-pass'));

    buildCascade(stores, ms_af_zone, ms_af_cluster, ms_af_poc, ms_af_store);

    // Re-render on any filter change
    [ms_af_zone, ms_af_cluster, ms_af_poc, ms_af_store, ms_af_fit, ms_af_status, ms_af_pass].forEach(ms => {
        ms.selectElement.addEventListener('change', renderOverview);
    });
}

function populateMappingFilters() {
    const rows = allocData.mapping || [];
    const zones    = [...new Set(rows.map(r => r.zone))].sort();
    const clusters = [...new Set(rows.map(r => r.cluster))].sort();
    const pocs     = [...new Set(rows.map(r => r.poc))].sort();
    const names    = [...new Set(rows.map(r => r.store_name))].sort();

    ['mf-zone','mf-cluster','mf-poc','mf-store','mf-fit'].forEach(id => {
        document.getElementById(id).innerHTML = '';
    });
    zones.forEach(v => document.getElementById('mf-zone').add(new Option(v,v)));
    clusters.forEach(v => document.getElementById('mf-cluster').add(new Option(v,v)));
    pocs.forEach(v => document.getElementById('mf-poc').add(new Option(v,v)));
    names.forEach(v => document.getElementById('mf-store').add(new Option(v,v)));
    currentFitList().forEach(v => document.getElementById('mf-fit').add(new Option(v,v)));

    // Remove old wrappers and rebuild
    document.querySelectorAll('#alloc-filter-bar-mapping .custom-multiselect').forEach(el => el.remove());

    ms_mf_zone     = buildMS(document.getElementById('mf-zone'));
    ms_mf_cluster  = buildMS(document.getElementById('mf-cluster'));
    ms_mf_poc      = buildMS(document.getElementById('mf-poc'));
    ms_mf_store    = buildMS(document.getElementById('mf-store'));
    ms_mf_facility = buildMS(document.getElementById('mf-facility'));
    ms_mf_inv      = buildMS(document.getElementById('mf-inv-status'));
    ms_mf_fit      = buildMS(document.getElementById('mf-fit'));

    // Build the mapping-specific store list for cascade
    const storeList = [...new Map(rows.map(r => [r.store_name, { zone: r.zone, cluster: r.cluster, poc: r.poc, store_name: r.store_name }])).values()];
    buildCascade(storeList, ms_mf_zone, ms_mf_cluster, ms_mf_poc, ms_mf_store);

    [ms_mf_zone, ms_mf_cluster, ms_mf_poc, ms_mf_store, ms_mf_facility, ms_mf_inv, ms_mf_fit].forEach(ms => {
        ms.selectElement.addEventListener('change', renderMapping);
    });
}

function patchSizesHitOnLoad(data) {
    if (!data || !data.stores || !data.mapping) return;
    
    const mappingSizes = {};
    data.mapping.forEach(m => {
        const branch = (m.branch_code || '').toString().trim();
        const fit = (m.fit || '').toString().trim();
        const sh = m.sizes_hit;
        if (sh !== undefined && sh !== null && sh !== '' && sh !== '--') {
            const key = `${branch}|${fit}`;
            if (!mappingSizes[key]) mappingSizes[key] = {};
            const parsed = parseInt(sh, 10);
            mappingSizes[key][m.sku_group] = isNaN(parsed) ? sh : parsed;
        }
    });
    
    data.stores.forEach(store => {
        const branch = (store.branch_code || '').toString().trim();
        (store.fits || []).forEach(f => {
            const fitName = (f.fit || '').toString().trim();
            const key = `${branch}|${fitName}`;
            if (mappingSizes[key]) {
                const values = Object.values(mappingSizes[key]);
                if (values.length > 0) {
                    const uniqueVals = [...new Set(values)].sort((a, b) => a - b);
                    if (uniqueVals.length === 1) {
                        f.sizes_hit = uniqueVals[0];
                    } else {
                        f.sizes_hit = `${uniqueVals[0]}-${uniqueVals[uniqueVals.length - 1]}`;
                    }
                }
            }
        });
    });
}

function updateHeaderRunDate() {
    const badge = document.getElementById('alloc-run-date-badge');
    if (!badge) return;

    const activePageBtn = document.querySelector('.nav-link.active');
    const activePage = activePageBtn ? activePageBtn.dataset.page : 'store-health';

    const activeCatBtn = document.querySelector('.alloc-cat-btn.active');
    const cat = activeCatBtn ? activeCatBtn.dataset.cat : 'denims';

    let dateStr = '';
    if (activePage === 'store-health') {
        // Store Health tab: take date from data.js (BACKEND_MOCK_DATA) or trousers_data.js (TROUSERS_MOCK_DATA)
        const healthData = (cat === 'trousers' || cat === 'trouser') 
            ? (typeof TROUSERS_MOCK_DATA !== 'undefined' ? TROUSERS_MOCK_DATA : null)
            : (typeof BACKEND_MOCK_DATA !== 'undefined' ? BACKEND_MOCK_DATA : null);
        
        if (healthData && healthData.run_date) {
            dateStr = healthData.run_date;
        } else if (typeof allocData !== 'undefined' && allocData && allocData.run_date) {
            dateStr = allocData.run_date;
        }
    } else {
        // Other two tabs (Allocation Intelligence & Store Mapping): take date from existing allocation files
        if (typeof allocData !== 'undefined' && allocData && allocData.run_date) {
            dateStr = allocData.run_date;
        } else if (typeof ALLOCATION_DATA !== 'undefined' && ALLOCATION_DATA && ALLOCATION_DATA[cat]) {
            dateStr = ALLOCATION_DATA[cat].run_date;
        }
    }

    badge.textContent = dateStr ? `Run: ${dateStr}` : '';
}

function loadAllocCategory(cat) {
    allocCat  = cat;
    allocData = ALLOCATION_DATA[cat];

    if (allocData) {
        patchSizesHitOnLoad(allocData);
        const storeMap = {};
        (allocData.stores || []).forEach(s => {
            if (s.store_name) {
                storeMap[s.store_name.trim().toUpperCase()] = {
                    cluster: s.cluster || '',
                    poc: s.poc || ''
                };
            }
        });
        (allocData.mapping || []).forEach(r => {
            if (r.store_name) {
                const info = storeMap[r.store_name.trim().toUpperCase()];
                if (info) {
                    if (!r.cluster) r.cluster = info.cluster;
                    if (!r.poc) r.poc = info.poc;
                }
            }
        });
    }

    // Update run date badge
    updateHeaderRunDate();

    // Populate WH fit filter
    const whFitSel = document.getElementById('wh-fit-filter');
    whFitSel.innerHTML = '<option value="">All Fits</option>';
    currentFitList().forEach(f => whFitSel.add(new Option(f, f)));

    populateOverviewFilters();
    populateMappingFilters();
    renderOverview();
    renderMapping();
}

// ═══ OVERVIEW TAB RENDERING ════════════════════════════════
function getFilteredOverviewStores() {
    const selZone    = getVals(ms_af_zone);
    const selCluster = getVals(ms_af_cluster);
    const selPoc     = getVals(ms_af_poc);
    const selStore   = getVals(ms_af_store);
    const selFit     = getVals(ms_af_fit);

    return allocData.stores.filter(s => {
        if (selZone.length    && !selZone.includes(s.zone))       return false;
        if (selCluster.length && !selCluster.includes(s.cluster)) return false;
        if (selPoc.length     && !selPoc.includes(s.poc))         return false;
        if (selStore.length   && !selStore.includes(s.store_name)) return false;
        // If fit filter active, only include stores that have at least one matching fit
        if (selFit.length) {
            const hasFit = s.fits.some(f => selFit.includes(f.fit.toUpperCase()));
            if (!hasFit) return false;
        }
        return true;
    }).map(s => {
        if (!selFit.length) return s;
        
        const filteredFits = s.fits.filter(f => selFit.includes(f.fit.toUpperCase()));
        
        // Recalculate top-level store metrics based on the filtered fits
        let newNeed = 0, newL1 = 0, newL2 = 0;
        filteredFits.forEach(f => {
            newNeed += (f.need || 0);
            newL1 += (f.l1_alloc || 0);
            newL2 += (f.l2_alloc || 0);
        });
        const newTotalAlloc = newL1 + newL2;
        const newUnfilled = Math.max(0, newNeed - newTotalAlloc);

        return { 
            ...s, 
            fits: filteredFits,
            need: newNeed,
            l1_allocated: newL1,
            l2_allocated: newL2,
            total_allocated: newTotalAlloc,
            unfilled: newUnfilled
        };
    });
}

function updateFilterBadges(containerId, filtersList) {
    const container = document.getElementById(containerId);
    if (!container) return;
    container.innerHTML = '';
    
    filtersList.forEach(item => {
        const ms = item.ms;
        const label = item.label;
        if (ms && ms.selectedValues && ms.selectedValues.size > 0) {
            const vals = Array.from(ms.selectedValues);
            let displayVal = vals.join(', ');
            if (vals.length > 2) {
                displayVal = `${vals.slice(0, 2).join(', ')} (+${vals.length - 2} more)`;
            }
            container.innerHTML += `
                <span class="filter-badge" style="background:#f1f5f9; color:#475569; padding:0.25rem 0.65rem; border-radius:9999px; font-size:0.72rem; font-weight:600; border:1px solid var(--panel-border); display:inline-flex; align-items:center;">
                    ${label}: ${displayVal}
                </span>
            `;
        }
    });
}

function renderOverview() {
    if (!allocData) return;
    const stores = getFilteredOverviewStores();

    // Update active filters badges
    updateFilterBadges('overview-active-badges', [
        { ms: ms_af_zone, label: 'Zone' },
        { ms: ms_af_cluster, label: 'Cluster' },
        { ms: ms_af_poc, label: 'POC' },
        { ms: ms_af_store, label: 'Store' },
        { ms: ms_af_fit, label: 'Fit' },
        { ms: ms_af_status, label: 'Status' },
        { ms: ms_af_pass, label: 'Pass' }
    ]);

    // Aggregate
    let totNeed=0, totAlloc=0, totUnfill=0, totL1=0, totL2=0;
    stores.forEach(s => {
        totNeed   += s.need;
        totAlloc  += s.total_allocated;
        totUnfill += s.unfilled;
        totL1     += s.l1_allocated;
        totL2     += s.l2_allocated;
    });
    const storesUnfill = stores.filter(s => s.unfilled > 0).length;
    const fulfillPct = pct(totAlloc, totNeed);

    // KPI Cards
    document.getElementById('kv-need').textContent = totNeed;
    document.getElementById('ks-need').textContent = `Across ${stores.length} stores`;
    document.getElementById('kv-fulfilled').textContent = totAlloc;
    document.getElementById('ks-fulfilled').textContent = `${fulfillPct}% fulfillment rate`;
    document.getElementById('kv-unfilled').textContent = totUnfill;
    document.getElementById('ks-unfilled').textContent = `${storesUnfill} stores affected`;

    const eligibleList = getEligibleStoresToday();
    const days = ['SUNDAY', 'MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY', 'SATURDAY'];
    const todayName = days[new Date().getDay()];
    const elKpiVal = document.getElementById('kv-eligible');
    if (elKpiVal) elKpiVal.textContent = eligibleList.length;
    const elKpiSub = document.getElementById('ks-eligible');
    if (elKpiSub) elKpiSub.textContent = `Today is ${todayName}`;

    // Mini donut on fulfilled card
    drawMiniDonut('kpi-donut', fulfillPct);

    renderStoreTable(stores);
    renderBreakdownChart();
    renderFitRequirements(stores);
    renderWarehouseDispatch();
    renderUnfulfilledDrawer();
}

function getEligibleStoresToday() {
    const list = (allocData && allocData.eligible_stores) ? allocData.eligible_stores : (typeof ELIGIBLE_STORES !== 'undefined' ? ELIGIBLE_STORES : []);
    const days = ['SUNDAY', 'MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY', 'SATURDAY'];
    const todayName = days[new Date().getDay()];
    return list.filter(s => {
        const sched = (s.scheduled_day || '').trim().toUpperCase();
        return sched === todayName || s.has_override === 'YES';
    });
}

let drawerEligibleSortCol = 'store_name';
let drawerEligibleSortAsc = true;

function renderEligibleDrawer() {
    const tbody = document.getElementById('eligible-drawer-tbody');
    if (!tbody) return;
    
    let list = getEligibleStoresToday();
    
    const searchInput = document.getElementById('eligible-search');
    const query = searchInput ? searchInput.value.toLowerCase().trim() : '';
    if (query) {
        list = list.filter(s => 
            (s.store_name || '').toLowerCase().includes(query) || 
            (s.branch_code || '').toLowerCase().includes(query) ||
            (s.scheduled_day || '').toLowerCase().includes(query)
        );
    }
    
    list.sort((a, b) => {
        let valA = a[drawerEligibleSortCol] || '';
        let valB = b[drawerEligibleSortCol] || '';
        
        if (drawerEligibleSortCol === 'branch_code') {
            const numA = parseFloat(valA) || 0;
            const numB = parseFloat(valB) || 0;
            return drawerEligibleSortAsc ? numA - numB : numB - numA;
        }
        
        valA = valA.toString().toLowerCase();
        valB = valB.toString().toLowerCase();
        
        if (valA < valB) return drawerEligibleSortAsc ? -1 : 1;
        if (valA > valB) return drawerEligibleSortAsc ? 1 : -1;
        return 0;
    });
    
    document.querySelectorAll('.drawer-eligible-sort').forEach(th => {
        const col = th.getAttribute('data-col');
        const icon = th.querySelector('.sort-icon');
        if (col === drawerEligibleSortCol) {
            th.classList.add('active-sort');
            if (icon) icon.innerHTML = drawerEligibleSortAsc ? ' ▲' : ' ▼';
        } else {
            th.classList.remove('active-sort');
            if (icon) icon.innerHTML = '';
        }
    });
    
    tbody.innerHTML = '';
    if (list.length === 0) {
        tbody.innerHTML = `<tr><td colspan="3" style="text-align:center;color:var(--text-muted);padding:2rem;">No eligible stores found for today.</td></tr>`;
        return;
    }
    
    list.forEach(s => {
        const displayName = shortStoreName(s.store_name);
            
        const row = document.createElement('tr');
        row.innerHTML = `
            <td>${s.branch_code}</td>
            <td style="font-weight: 600;">${displayName}</td>
            <td>${s.scheduled_day}</td>
        `;
        tbody.appendChild(row);
    });
}

// ─── Mini Donut (KPI card) ──────────────────────────────────
function drawMiniDonut(canvasId, pctVal) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = 64 * dpr;
    canvas.height = 64 * dpr;
    canvas.style.width = '64px';
    canvas.style.height = '64px';
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    const cx = 32, cy = 32, r = 26, lw = 7;
    ctx.clearRect(0, 0, 64, 64);
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.strokeStyle = '#e2e8f0'; ctx.lineWidth = lw; ctx.stroke();
    const angle = (pctVal / 100) * Math.PI * 2 - Math.PI / 2;
    ctx.beginPath();
    ctx.arc(cx, cy, r, -Math.PI / 2, angle);
    ctx.strokeStyle = '#10b981'; ctx.lineWidth = lw; ctx.lineCap = 'round'; ctx.stroke();
}


// ─── Store Allocation Table ─────────────────────────────────
function renderStoreTable(stores) {
    let sorted = [...stores];
    sorted.sort((a, b) => {
        let valA, valB;
        if (storeSortCol === 'pct' || storeSortCol === 'status') {
            valA = pct(a.total_allocated, a.need);
            valB = pct(b.total_allocated, b.need);
        } else if (storeSortCol === 'store_name' || storeSortCol === 'zone') {
            valA = (a[storeSortCol] || '').toUpperCase();
            valB = (b[storeSortCol] || '').toUpperCase();
            return valA.localeCompare(valB) * storeSortDir;
        } else {
            valA = a[storeSortCol] || 0;
            valB = b[storeSortCol] || 0;
        }
        return (valA - valB) * storeSortDir;
    });

    // Update sort headers
    document.querySelectorAll('.sortable-col').forEach(th => {
        const col = th.dataset.col;
        const icon = th.querySelector('.sort-icon');
        if (icon) {
            if (col === storeSortCol) {
                icon.innerHTML = storeSortDir === 1 ? '▲' : '▼';
                icon.style.color = '#000000';
            } else {
                icon.innerHTML = '▲▼';
                icon.style.color = '#cbd5e1';
            }
        }
    });

    const tbody = document.getElementById('alloc-store-tbody');
    tbody.innerHTML = '';

    sorted.forEach((store, i) => {
        const fulfPct  = pct(store.total_allocated, store.need);
        const zoneClass = store.zone === 'NORTH' ? 'zone-n' : 'zone-s';
        const statusClass = fulfPct === 100 ? 'status-full' : fulfPct === 0 ? 'status-none' : 'status-partial';
        const statusLabel = fulfPct === 100 ? 'FULL' : fulfPct === 0 ? 'NONE' : 'PARTIAL';
        const barClass    = fulfPct === 100 ? 'bar-full' : fulfPct === 0 ? 'bar-none' : 'bar-partial';
        const short       = shortStoreName(store.store_name);

        const mainRow = document.createElement('tr');
        mainRow.id = `store-row-${i}`;
        mainRow.innerHTML = `
            <td style="color:var(--text-muted);font-size:0.7rem;">${store.priority_rank}</td>
            <td>
                <div class="store-name-cell" data-idx="${i}">
                    <span class="expand-arrow" id="arrow-${i}">▶</span>
                    ${short}
                </div>
            </td>
            <td><span class="zone-badge ${zoneClass}">${store.zone[0]}</span></td>
            <td style="font-weight:600;">${store.need}</td>
            <td style="color:#4c3fc7;">${store.l1_allocated}</td>
            <td style="color:#a9a0f5;">${store.l2_allocated}</td>
            <td style="color:${store.unfilled > 0 ? 'var(--al-red)' : 'var(--text-muted)'}; font-weight:${store.unfilled > 0 ? '700' : '400'};">${store.unfilled}</td>
            <td>
                <div class="fulfil-bar-wrap">
                    <div class="fulfil-bar-track"><div class="fulfil-bar-fill ${barClass}" style="width:${fulfPct}%;"></div></div>
                    <span class="fulfil-pct">${fulfPct}%</span>
                </div>
            </td>
            <td><span class="status-badge ${statusClass}">${statusLabel}</span></td>
        `;
        tbody.appendChild(mainRow);

        // Expand row (hidden by default)
        const detailRow = document.createElement('tr');
        detailRow.className = 'store-expand-detail';
        detailRow.style.display = 'none';
        detailRow.id = `detail-row-${i}`;
        const fits = store.fits;
        let fitRowsHtml = `
            <table class="fit-sub-table">
                <thead><tr><th>Fit</th><th>Ideal</th><th>Actual</th><th>Need</th><th>L1</th><th>L2</th><th>Sizes Hit</th><th>Remark</th></tr></thead>
                <tbody>
        `;
        fits.forEach(f => {
            const fitRemarkShort = (f.remark || '').length > 40 ? f.remark.slice(0,38)+'…' : (f.remark || '—');
            fitRowsHtml += `<tr>
                <td style="font-weight:600;">${f.fit}</td>
                <td>${f.ideal_options}</td><td>${f.actual_options}</td>
                <td style="font-weight:600;">${f.need}</td>
                <td style="color:#4c3fc7;">${f.l1_alloc}</td>
                <td style="color:#a9a0f5;">${f.l2_alloc}</td>
                <td style="text-align:center;">${f.sizes_hit || '—'}</td>
                <td style="font-size:0.65rem;color:var(--text-muted);" title="${f.remark||''}">${fitRemarkShort}</td>
            </tr>`;
        });
        fitRowsHtml += '</tbody></table>';
        detailRow.innerHTML = `<td colspan="9" style="padding:0.5rem 0.5rem 0.75rem 1.5rem;">${fitRowsHtml}</td>`;
        tbody.appendChild(detailRow);

        // Toggle on click
        mainRow.querySelector('.store-name-cell').addEventListener('click', () => {
            const arrow = document.getElementById(`arrow-${i}`);
            const dr    = document.getElementById(`detail-row-${i}`);
            const open  = dr.style.display !== 'none';
            dr.style.display = open ? 'none' : '';
            arrow.classList.toggle('open', !open);
            mainRow.classList.toggle('expanded-row', !open);
        });
    });
}

// ─── Fulfillment Breakdown Stacked Bar ─────────────────────
function renderBreakdownChart() {
    const container = document.getElementById('breakdown-chart');
    container.innerHTML = '';
    const bd = allocData.fulfillment_breakdown;
    bd.forEach(row => {
        const total = row.l1_same + row.l1_cross + row.l2_same + row.l2_cross + row.unfilled || 1;
        const segs  = [
            { key:'l1_same', val:row.l1_same, color:BREAKDOWN_COLORS.l1_same },
            { key:'l1_cross',val:row.l1_cross,color:BREAKDOWN_COLORS.l1_cross },
            { key:'l2_same', val:row.l2_same, color:BREAKDOWN_COLORS.l2_same },
            { key:'l2_cross',val:row.l2_cross,color:BREAKDOWN_COLORS.l2_cross },
            { key:'unfilled',val:row.unfilled, color:BREAKDOWN_COLORS.unfilled }
        ];
        const barInner = segs.map(s =>
            `<div class="breakdown-seg" title="${s.key.replace('_',' ')}: ${s.val}" style="width:${(s.val/total*100).toFixed(1)}%;background:${s.color};"></div>`
        ).join('');
        container.innerHTML += `
            <div class="breakdown-row">
                <div class="breakdown-zone-label">${row.zone}</div>
                <div class="breakdown-bar-track">${barInner}</div>
                <div style="font-size:0.68rem;color:var(--text-muted);margin-top:0.1rem;">
                    L1S:${row.l1_same} | L1X:${row.l1_cross} | L2S:${row.l2_same} | L2X:${row.l2_cross} | Unfil:${row.unfilled}
                </div>
            </div>`;
    });
}

// ─── FIT Requirements Donut + mini bars ────────────────────
function renderFitRequirements(filteredStores) {
    const canvas = document.getElementById('fit-donut');
    const legend = document.getElementById('fit-legend');
    if (!canvas || !legend) return;

    // ── CRITICAL FIX ──────────────────────────────────────────
    // Always compute fit totals from the per-store fits arrays
    // so active filters (zone, fit, store, etc.) are reflected.
    // The global allocData.fit_requirements is run-wide and ignores filters.
    const fitMap = {};
    filteredStores.forEach(s => {
        (s.fits || []).forEach(f => {
            const key = f.fit;
            if (!fitMap[key]) fitMap[key] = { fit: key, total_need: 0, allocated: 0, unfilled: 0 };
            fitMap[key].total_need += (f.need      || 0);
            fitMap[key].allocated  += (f.l1_alloc  || 0) + (f.l2_alloc || 0);
        });
    });
    // Compute unfilled for each fit
    Object.values(fitMap).forEach(f => { f.unfilled = Math.max(0, f.total_need - f.allocated); });

    // Preserve canonical fit order
    const fitOrder = currentFitList();
    const raw = fitOrder
        .filter(fitName => fitMap[fitName])
        .map(fitName => fitMap[fitName]);

    // Also include any fits not in the canonical list (edge-case)
    Object.keys(fitMap).forEach(k => {
        if (!fitOrder.includes(k)) raw.push(fitMap[k]);
    });
    // ─────────────────────────────────────────────────────────

    const dpr = window.devicePixelRatio || 1;
    canvas.width = 130 * dpr;
    canvas.height = 130 * dpr;
    canvas.style.width = '130px';
    canvas.style.height = '130px';
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    const cx = 65, cy = 65, outerR = 55, lw = 18;
    ctx.clearRect(0, 0, 130, 130);

    const total = raw.reduce((a,f) => a + f.total_need, 0) || 1;
    let startAngle = -Math.PI / 2;

    legend.innerHTML = '';
    raw.forEach((f, i) => {
        const color = FIT_COLORS[i % FIT_COLORS.length];
        const sweep = (f.total_need / total) * Math.PI * 2;

        // Draw outer arc (total need)
        ctx.beginPath();
        ctx.arc(cx, cy, outerR, startAngle, startAngle + sweep);
        ctx.strokeStyle = color; ctx.lineWidth = lw; ctx.lineCap = 'butt'; ctx.stroke();

        // Draw inner fill arc (allocated portion)
        const fillSweep = (f.allocated / total) * Math.PI * 2;
        ctx.beginPath();
        ctx.arc(cx, cy, outerR - 6, startAngle, startAngle + fillSweep);
        ctx.strokeStyle = color; ctx.lineWidth = 5; ctx.globalAlpha = 0.35; ctx.stroke();
        ctx.globalAlpha = 1;

        startAngle += sweep;

        const needPct  = ((f.total_need / total) * 100).toFixed(1);
        const fillPct  = pct(f.allocated, f.total_need);
        const fillW    = fillPct;
        const fitShort = f.fit.replace(' FIT','').replace('STRAIGHT','STR').replace('BAGGY','BGY')
                           .replace('CUSTOM','CST').replace('CARROT','CRT').replace('BOOTCUT','BTC')
                           .replace('SKINNY','SKN').replace('LOOSE','LSE').replace('SLIM','SLM');

        // Highlight fits with unfilled needs
        const hasUnfilled = f.unfilled > 0;
        legend.innerHTML += `
            <div class="fit-legend-item">
                <div class="fit-legend-row">
                    <span class="fit-legend-dot" style="background:${color};"></span>
                    <span class="fit-legend-name">${fitShort}</span>
                    <span class="fit-legend-nums">${f.total_need} (${needPct}%)</span>
                </div>
                <div class="fit-fill-bar-track" style="position:relative;overflow:hidden;">
                    <div class="fit-fill-bar-fill" style="width:${fillW}%;background:${color};position:absolute;top:0;left:0;bottom:0;"></div>
                    <div style="width:100%;height:4px;"></div>
                </div>
                <div style="font-size:0.63rem;color:${hasUnfilled ? 'var(--al-red)' : 'var(--text-muted)'};"
                     title="${f.allocated} filled, ${f.unfilled} unfilled out of ${f.total_need} need">
                    ${f.allocated} filled · <strong>${f.unfilled}</strong> unfilled · ${fillPct}% rate
                </div>
            </div>`;
    });

    // Centre label
    ctx.font = 'bold 18px Inter,sans-serif';
    ctx.fillStyle = '#1e293b';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(total, cx, cy - 7);
    ctx.font = '10px Inter,sans-serif';
    ctx.fillStyle = '#64748b';
    ctx.fillText('options', cx, cy + 9);
}

// ─── Warehouse Dispatch ─────────────────────────────────────
const WH_LABELS = {
    NORTH:      { title: 'NORTH WH', sub: '' },
    SOUTH_WH1:  { title: 'SOUTH WH1', sub: 'SAPL-WH1' },
    SOUTH_WH2:  { title: 'SOUTH WH2', sub: 'SAPL-WH2' }
};

function renderWarehouseDispatch() {
    const panels = document.getElementById('wh-panels');
    if (!panels) return;
    panels.innerHTML = '';

    const fitFilter = document.getElementById('wh-fit-filter').value.toUpperCase();
    const skuSearch = (document.getElementById('wh-sku-search').value || '').toUpperCase();
    
    // Group and structure whData depending on view mode
    let whData;
    if (whViewMode === 'residual') {
        whData = {};
        // Initialize default warehouses from dispatch to keep consistent UI columns
        Object.keys(allocData.warehouses || {}).forEach(k => {
            whData[k] = [];
        });

        const residualList = allocData.residual || [];
        residualList.forEach(item => {
            const rawWh = item.warehouse || '';
            let matchedKey = Object.keys(whData).find(k => 
                k.toUpperCase() === rawWh.toUpperCase() || 
                rawWh.toUpperCase().includes(k.toUpperCase())
            );
            if (!matchedKey) {
                matchedKey = rawWh.toUpperCase() || 'UNKNOWN';
                if (!whData[matchedKey]) whData[matchedKey] = [];
            }
            whData[matchedKey].push({
                sku_group: item.sku_group,
                fit: item.fit || '',
                xs: item.xs || 0,
                s: item.s || 0,
                m: item.m || 0,
                l: item.l || 0,
                xl: item.xl || 0,
                xxl: item.xxl || 0,
                total_units: item.total_units || 0,
                stores_served: '—',
                alloc_status: 'Residual'
            });
        });
    } else {
        whData = allocData.warehouses;
    }

    Object.keys(whData).forEach(whKey => {
        let rows = [...(whData[whKey] || [])];

        // Apply filters
        if (fitFilter) rows = rows.filter(r => r.fit.toUpperCase() === fitFilter);
        if (skuSearch) rows = rows.filter(r => r.sku_group.toUpperCase().includes(skuSearch));

        // Sort generic columns
        rows.sort((a, b) => {
            let valA = a[whSortCol];
            let valB = b[whSortCol];
            
            if (typeof valA === 'string') {
                valA = valA.toUpperCase();
                valB = (valB || '').toUpperCase();
                return valA.localeCompare(valB) * whSortDir;
            } else {
                valA = typeof valA === 'number' ? valA : 0;
                valB = typeof valB === 'number' ? valB : 0;
                return (valA - valB) * whSortDir;
            }
        });

        const label = WH_LABELS[whKey] || { title: whKey, sub: '' };

        const sizes = ['xs','s','m','l','xl','xxl'];
        const sizeLabels = ['XS','S','M','L','XL','XXL'];

        const sortArrow = (col, currentSortCol, currentSortDir) => {
            if (col === currentSortCol) {
                return currentSortDir === 1 ? ' <span style="font-size: 0.65rem; color: #000;">▲</span>' : ' <span style="font-size: 0.65rem; color: #000;">▼</span>';
            }
            return ' <span style="font-size: 0.65rem; color: #cbd5e1; font-weight: normal;">▲▼</span>';
        };

        let rowsHtml = rows.map(r => {
            const sizeHtml = sizes.map(sz => {
                const v = r[sz] ?? 0;
                const cls = whViewMode === 'residual' && v === 0 ? 'depleted' : v === 0 ? 'zero-val' : '';
                return `<td class="${cls}">${v === 0 ? '–' : v}</td>`;
            }).join('');
            const statusKey = (r.alloc_status || '').toLowerCase().replace(' ','');
            const abClass = statusKey === 'fresh' ? 'ab-fresh' : statusKey === 'onlinenoos' ? 'ab-noos' : statusKey === 'storerepeat' ? 'ab-repeat' : statusKey === 'residual' ? 'ab-repeat' : 'ab-eoss';
            return `<tr>
                <td style="font-family:monospace;font-size:0.68rem;">${r.sku_group}</td>
                <td><span style="font-size:0.65rem;font-weight:600;">${r.fit.replace(' FIT','')}</span></td>
                ${sizeHtml}
                <td style="font-weight:700;">${r.total_units}</td>
                <td>${r.stores_served}</td>
                <td><span class="alloc-badge ${abClass}">${r.alloc_status || '—'}</span></td>
            </tr>`;
        }).join('');

        // Totals row
        const totUnits = rows.reduce((a,r) => a+r.total_units, 0);
        const totStores = rows.length > 0 ? Math.round(rows.reduce((a,r) => a + (typeof r.stores_served === 'number' ? r.stores_served : 0), 0)/rows.length) : 0;
        const sizeTots = sizes.map(sz => rows.reduce((a,r) => a + (r[sz]||0), 0));
        const sizeTotsHtml = sizeTots.map(v => `<td style="font-weight:700;">${v}</td>`).join('');
        
        const avgStoresText = whViewMode === 'residual' ? '—' : `~${totStores} avg`;
        rowsHtml += `<tr class="wh-total-row">
            <td colspan="2">TOTAL (${rows.length} SKUs)</td>
            ${sizeTotsHtml}
            <td>${totUnits}</td>
            <td>${avgStoresText}</td>
            <td></td>
        </tr>`;

        const headerTitle = whViewMode === 'residual' ? `${label.title} — Residual Stock` : label.title;

        const panelHtml = `
            <div class="wh-panel">
                <div class="wh-panel-header">
                    <div class="wh-panel-title">${headerTitle}</div>
                    ${label.sub ? `<div class="wh-panel-sub">${label.sub}</div>` : ''}
                </div>
                <div class="wh-table-wrap">
                    <table class="wh-table">
                        <thead><tr>
                            <th style="cursor:pointer;" data-col="sku_group">SKU${sortArrow('sku_group', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="fit">Fit${sortArrow('fit', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="xs">XS${sortArrow('xs', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="s">S${sortArrow('s', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="m">M${sortArrow('m', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="l">L${sortArrow('l', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="xl">XL${sortArrow('xl', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="xxl">XXL${sortArrow('xxl', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="total_units">Total${sortArrow('total_units', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="stores_served">Stores${sortArrow('stores_served', whSortCol, whSortDir)}</th>
                            <th style="cursor:pointer;" data-col="alloc_status">Type${sortArrow('alloc_status', whSortCol, whSortDir)}</th>
                        </tr></thead>
                        <tbody>${rowsHtml}</tbody>
                    </table>
                </div>
            </div>`;
        panels.innerHTML += panelHtml;
    });

    // Attach sort listeners
    panels.querySelectorAll('[data-col]').forEach(th => {
        th.addEventListener('click', () => {
            const col = th.dataset.col;
            if (whSortCol === col) whSortDir *= -1;
            else { 
                whSortCol = col; 
                whSortDir = ['sku_group', 'fit', 'alloc_status'].includes(col) ? 1 : -1;
            }
            renderWarehouseDispatch();
        });
    });
}

// ─── Unfulfilled drawer ─────────────────────────────────────
function renderUnfulfilledDrawer() {
    const rawRows = allocData.unfulfilled || [];
    const tbody = document.getElementById('unfulfilled-tbody');
    tbody.innerHTML = '';
    
    // Filter to only include stores and fits that are currently visible
    const filteredStores = getFilteredOverviewStores();
    const validStoreFits = new Set();
    const needMap = {};
    filteredStores.forEach(s => {
        (s.fits || []).forEach(f => {
            const key = s.branch_code + '|' + f.fit;
            validStoreFits.add(key);
            needMap[key] = f.need || 0;
        });
    });

    let displayRows = rawRows.filter(r => validStoreFits.has(r.branch_code + '|' + r.fit));

    // Search filter
    const searchInput = document.getElementById('unfulfilled-search');
    const searchTerm = (searchInput?.value || '').toLowerCase();
    if (searchTerm) {
        displayRows = displayRows.filter(r => 
            (r.store_name || '').toLowerCase().includes(searchTerm) || 
            (r.fit || '').toLowerCase().includes(searchTerm)
        );
    }

    // Sort displayRows dynamically
    displayRows.sort((a, b) => {
        let valA, valB;
        if (drawerUnfilledSortCol === 'need') {
            valA = needMap[a.branch_code + '|' + a.fit] || 0;
            valB = needMap[b.branch_code + '|' + b.fit] || 0;
        } else if (drawerUnfilledSortCol === 'store_name' || drawerUnfilledSortCol === 'fit' || drawerUnfilledSortCol === 'reason') {
            valA = (a[drawerUnfilledSortCol] || '').toUpperCase();
            valB = (b[drawerUnfilledSortCol] || '').toUpperCase();
            return valA.localeCompare(valB) * drawerUnfilledSortDir;
        } else {
            valA = a[drawerUnfilledSortCol] || 0;
            valB = b[drawerUnfilledSortCol] || 0;
        }
        return (valA - valB) * drawerUnfilledSortDir;
    });

    // Update sort headers in unfulfilled table
    document.querySelectorAll('.drawer-unfilled-sort').forEach(th => {
        const col = th.dataset.col;
        const icon = th.querySelector('.sort-icon');
        if (icon) {
            if (col === drawerUnfilledSortCol) {
                icon.innerHTML = drawerUnfilledSortDir === 1 ? '▲' : '▼';
                icon.style.color = '#000000';
            } else {
                icon.innerHTML = '▲▼';
                icon.style.color = '#cbd5e1';
            }
        }
    });

    if (displayRows.length === 0) {
        tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;padding:2rem;color:var(--text-muted);">No unfulfilled needs match the current filters.</td></tr>';
        return;
    }

    displayRows.forEach(r => {
        const reason = r.reason || '';
        const rClass = reason.includes('No more') ? 'reason-no-sku' : reason.includes('Depth') ? 'reason-depth' : 'reason-frag';
        const rShort = reason.includes('No more') ? 'No eligible SKUs' : reason.includes('Depth') ? 'Insufficient Depth' : 'Size Fragmentation';
        const needVal = needMap[r.branch_code + '|' + r.fit] ?? '—';
        tbody.innerHTML += `<tr>
            <td style="font-weight:600;color:#000000 !important;">${shortStoreName(r.store_name)}</td>
            <td>${shortFitName(r.fit)}</td>
            <td style="font-weight:700;">${needVal}</td>
            <td style="font-weight:700;color:var(--al-red);">${r.unfilled_need}</td>
            <td style="text-align:center;">${r.depth_required}</td>
            <td><span class="reason-badge ${rClass}" title="${reason}">${rShort}</span></td>
        </tr>`;
    });
}

// ═══ STORE MAPPING TAB ════════════════════════════════════
function getFilteredMappingRows() {
    const selZone = getVals(ms_mf_zone);
    const selCluster = getVals(ms_mf_cluster);
    const selPoc  = getVals(ms_mf_poc);
    const selStore = getVals(ms_mf_store);
    const selFac  = getVals(ms_mf_facility);
    const selInv  = getVals(ms_mf_inv);
    const selFit  = getVals(ms_mf_fit);

    return (allocData.mapping || []).filter(r => {
        if (selZone.length    && !selZone.includes(r.zone))       return false;
        if (selCluster.length && !selCluster.includes(r.cluster)) return false;
        if (selPoc.length     && !selPoc.includes(r.poc))         return false;
        if (selStore.length   && !selStore.includes(r.store_name)) return false;
        if (selFac.length     && !selFac.includes(r.facility))    return false;
        if (selFit.length     && !selFit.includes(r.fit.toUpperCase())) return false;
        if (selInv.length) {
            const status = getInvStatus(r.allocated_qty, r.live_inventory);
            if (!selInv.includes(status)) return false;
        }
        return true;
    });
}

function getInvStatus(allocated, live) {
    if (live < allocated) return 'short';
    if (live < allocated * 1.25) return 'tight';
    return 'sufficient';
}

function invStatusDisplay(allocated, live) {
    const st = getInvStatus(allocated, live);
    if (st === 'short')      return `<span class="inv-short" style="color:#000000 !important; font-weight:700;">🔴 Short</span>`;
    if (st === 'tight')      return `<span class="inv-tight" style="color:#000000 !important; font-weight:700;">⚠️ Tight</span>`;
    return `<span class="inv-sufficient" style="color:#000000 !important; font-weight:600;">✅ OK</span>`;
}

function facilityBadge(fac) {
    const f = (fac || '').toUpperCase();
    let label = '';
    let cls = '';
    if (f.includes('NORTH')) {
        label = 'N-WH';
        cls = 'fac-north';
    } else if (f.includes('WH2')) {
        label = 'S-WH2';
        cls = 'fac-wh2';
    } else {
        label = 'S-WH1';
        cls = 'fac-wh1';
    }
    return `<span class="facility-badge ${cls}">${label}</span>`;
}

function shortFitName(fit) {
    if (!fit) return '';
    const upper = fit.toUpperCase().trim();
    const map = {
        'STRAIGHT FIT': 'STR', 'STRAIGHT': 'STR',
        'BAGGY FIT': 'BGY', 'BAGGY': 'BGY',
        'BOOTCUT': 'BTC', 'BOOTCUT FIT': 'BTC',
        'CARROT FIT': 'CRT', 'CARROT': 'CRT',
        'SLIM FIT': 'SLM', 'SLIM': 'SLM',
        'SKINNY FIT': 'SKN', 'SKINNY': 'SKN',
        'CUSTOM FIT': 'CST', 'CUSTOM': 'CST',
        'LOOSE FIT': 'LSE', 'LOOSE': 'LSE'
    };
    return map[upper] || upper.substring(0, 3);
}

function passBadge(pass, zone, facility) {
    const p = pass || '';
    let label = '';
    let cls = '';
    
    if (p.includes('LOOP1_SAME')) {
        label = 'L1 S';
        cls = 'pass-l1same';
    } else if (p.includes('LOOP1_CROSS')) {
        label = 'L1 X';
        cls = 'pass-l1cross';
    } else if (p.includes('LOOP2')) {
        // Determine Same or Cross for L2
        const storeZone = (zone || '').toUpperCase();
        const fac = (facility || '').toUpperCase();
        const facZone = fac.includes('NORTH') ? 'NORTH' : 'SOUTH';
        
        if (storeZone === facZone) {
            label = 'L2 S';
            cls = 'pass-l2';
        } else {
            label = 'L2 X';
            cls = 'pass-l2cross';
        }
    } else {
        label = p.replace('LOOP1_SAME','L1 S').replace('LOOP1_CROSS','L1 X').replace('LOOP2_GLOBAL','L2');
        cls = 'pass-l2';
    }
    
    return `<span class="pass-badge ${cls}">${label}</span>`;
}

function sortDrawerRows(rows) {
    return [...rows].sort((a, b) => {
        let valA, valB;
        if (drawerSortCol === 'store_name') {
            valA = a.store_name || '';
            valB = b.store_name || '';
            return valA.localeCompare(valB) * drawerSortDir;
        } else if (drawerSortCol === 'fit') {
            valA = a.fit || '';
            valB = b.fit || '';
            return valA.localeCompare(valB) * drawerSortDir;
        } else if (drawerSortCol === 'item_skucode') {
            valA = a.item_skucode || '';
            valB = b.item_skucode || '';
            return valA.localeCompare(valB) * drawerSortDir;
        } else if (drawerSortCol === 'allocated_qty') {
            valA = a.allocated_qty || 0;
            valB = b.allocated_qty || 0;
            return (valA - valB) * drawerSortDir;
        } else if (drawerSortCol === 'live_inventory') {
            valA = a.live_inventory || 0;
            valB = b.live_inventory || 0;
            return (valA - valB) * drawerSortDir;
        } else if (drawerSortCol === 'status') {
            valA = getInvStatus(a.allocated_qty, a.live_inventory);
            valB = getInvStatus(b.allocated_qty, b.live_inventory);
            const order = { 'short': 1, 'tight': 2 };
            return (order[valA] - order[valB]) * drawerSortDir;
        }
        return 0;
    });
}

function drawerSortHeader(label, colKey) {
    const isSorted = drawerSortCol === colKey;
    const icon = isSorted ? (drawerSortDir === 1 ? '▲' : '▼') : '↕';
    const color = isSorted ? '#000000' : '#cbd5e1';
    return `
        <th class="drawer-sort-col" data-col="${colKey}" style="cursor:pointer; user-select:none; white-space:nowrap; color:#000000 !important;">
            ${label} <span style="font-size:0.6rem; color:${color}; margin-left:0.15rem;">${icon}</span>
        </th>
    `;
}

function renderAlertDrawer() {
    const tbody = document.getElementById('mapping-alert-tbody');
    if (!tbody) return;
    tbody.innerHTML = '';
    
    const searchVal = (document.getElementById('alert-drawer-search')?.value || '').toLowerCase();
    
    let filtered = mappingAlertRows.filter(r => {
        const st = getInvStatus(r.allocated_qty, r.live_inventory);
        if (st !== 'short' && st !== 'tight') return false;
        
        if (searchVal) {
            return (r.store_name || '').toLowerCase().includes(searchVal) ||
                   (r.item_skucode || '').toLowerCase().includes(searchVal) ||
                   (r.fit || '').toLowerCase().includes(searchVal);
        }
        return true;
    });
    
    // Render sorted table headers
    const thead = document.getElementById('mapping-alert-thead');
    if (thead) {
        thead.innerHTML = `
            ${drawerSortHeader('Store', 'store_name')}
            ${drawerSortHeader('Fit', 'fit')}
            ${drawerSortHeader('SKU Code', 'item_skucode')}
            ${drawerSortHeader('Alloc', 'allocated_qty')}
            ${drawerSortHeader('Inv', 'live_inventory')}
            ${drawerSortHeader('Status', 'status')}
        `;
    }

    if (filtered.length === 0) {
        tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;padding:2rem;color:var(--text-muted);">No tight or short SKUs in the current filtered set.</td></tr>';
        return;
    }
    
    const sorted = sortDrawerRows(filtered);
    
    const rowsHtml = sorted.map(r => {
        const st = getInvStatus(r.allocated_qty, r.live_inventory);
        const statusLabel = st === 'short' ? '🔴 Short' : '⚠️ Tight';
        const storeShort = shortStoreName(r.store_name);
        
        return `
            <tr>
                <td style="font-weight:600;color:#000000 !important;">${storeShort}</td>
                <td>${shortFitName(r.fit)}</td>
                <td style="font-family:monospace;font-size:0.68rem;">${r.item_skucode}</td>
                <td style="text-align:center;font-weight:700;">${r.allocated_qty}</td>
                <td style="text-align:center;">${r.live_inventory}</td>
                <td><span class="inv-${st}" style="font-size:0.7rem;font-weight:700;">${statusLabel}</span></td>
            </tr>
        `;
    }).join('');
    
    tbody.innerHTML = rowsHtml;
}

window.openMappingAlertDrawer = function() {
    const overlay = document.getElementById('mapping-alert-overlay');
    if (overlay) {
        overlay.classList.remove('hidden');
        renderAlertDrawer();
    }
};

function sortCardRows(rows, storeName) {
    const state = cardSortState[storeName] || { col: 'fit', dir: 1 };
    const col = state.col;
    const dir = state.dir;
    
    return [...rows].sort((a, b) => {
        let valA, valB;
        
        if (col === 'fit') {
            const fitA = (a.fit || '').toUpperCase();
            const fitB = (b.fit || '').toUpperCase();
            if (fitA !== fitB) {
                return fitA.localeCompare(fitB) * dir;
            }
            return (a.item_skucode || '').localeCompare(b.item_skucode || '') * dir;
        } else if (col === 'item_skucode') {
            valA = a.item_skucode || '';
            valB = b.item_skucode || '';
            return valA.localeCompare(valB) * dir;
        } else if (col === 'facility') {
            valA = a.facility || '';
            valB = b.facility || '';
            return valA.localeCompare(valB) * dir;
        } else if (col === 'allocated_qty') {
            valA = a.allocated_qty || 0;
            valB = b.allocated_qty || 0;
            return (valA - valB) * dir;
        } else if (col === 'live_inventory') {
            valA = a.live_inventory || 0;
            valB = b.live_inventory || 0;
            return (valA - valB) * dir;
        } else if (col === 'status') {
            valA = getInvStatus(a.allocated_qty, a.live_inventory);
            valB = getInvStatus(b.allocated_qty, b.live_inventory);
            const order = { 'short': 1, 'tight': 2, 'sufficient': 3 };
            return (order[valA] - order[valB]) * dir;
        }
        return 0;
    });
}

function cardSortHeader(label, colKey, storeName) {
    const state = cardSortState[storeName] || { col: 'fit', dir: 1 };
    const isSorted = state.col === colKey;
    const icon = isSorted ? (state.dir === 1 ? '▲' : '▼') : '↕';
    const color = isSorted ? '#000000' : '#cbd5e1';
    return `
        <th class="card-sort-col" data-col="${colKey}" data-store="${storeName}" style="cursor:pointer; user-select:none; white-space:nowrap; color:#000000 !important;">
            ${label} <span style="font-size:0.6rem; color:${color}; margin-left:0.15rem;">${icon}</span>
        </th>
    `;
}

function renderMapping() {
    if (!allocData) return;
    const rows = getFilteredMappingRows();
    mappingAlertRows = rows; // Keep reference for alert drawer search

    // Update active filters badges
    updateFilterBadges('mapping-active-badges', [
        { ms: ms_mf_zone, label: 'Zone' },
        { ms: ms_mf_cluster, label: 'Cluster' },
        { ms: ms_mf_poc, label: 'POC' },
        { ms: ms_mf_store, label: 'Store' },
        { ms: ms_mf_facility, label: 'Facility' },
        { ms: ms_mf_inv, label: 'Inv Status' },
        { ms: ms_mf_fit, label: 'Fit' }
    ]);

    // Group by store first
    const byStore = {};
    rows.forEach(r => {
        if (!byStore[r.store_name]) byStore[r.store_name] = [];
        byStore[r.store_name].push(r);
    });

    // KPI calculations
    const storeCount = Object.keys(byStore).length;
    const totalAlloc = rows.reduce((sum, r) => sum + (r.allocated_qty || 0), 0);
    const totalSKUOpts = new Set(rows.map(r => r.sku_group || r.item_skucode)).size;
    const shortCount = rows.filter(r => getInvStatus(r.allocated_qty, r.live_inventory) === 'short').length;
    const tightCount = rows.filter(r => getInvStatus(r.allocated_qty, r.live_inventory) === 'tight').length;
    const alertCount = shortCount + tightCount;

    const kpiRow = document.getElementById('mapping-kpi-row');
    kpiRow.innerHTML = `
        <div class="map-kpi-card kpi-total">
            <div class="map-kpi-label">Total Stores</div>
            <div class="map-kpi-value">${storeCount}</div>
            <div class="map-kpi-sub">Across filtered locations</div>
        </div>
        <div class="map-kpi-card kpi-suf">
            <div class="map-kpi-label">Total Allocated Qty</div>
            <div class="map-kpi-value" style="color:var(--al-green);">${totalAlloc.toLocaleString()}</div>
            <div class="map-kpi-sub" style="font-weight:600; text-transform:none; letter-spacing:normal;">${totalSKUOpts} SKU Options</div>
        </div>
        <div class="map-kpi-card kpi-warn" id="kpi-mapping-alerts" style="cursor:pointer;" onclick="openMappingAlertDrawer()" title="Click to view alert SKUs drawer">
            <div class="map-kpi-label">Alert SKU Codes</div>
            <div class="map-kpi-value" style="color:var(--al-red);">${alertCount}</div>
            <div class="map-kpi-sub" style="font-weight:600; text-transform:none; letter-spacing:normal; color:#dc2626;">🔴 Short: ${shortCount} &nbsp;&nbsp;&nbsp; ⚠️ Tight: ${tightCount}</div>
        </div>
    `;

    const cardsContainer = document.getElementById('mapping-store-cards');
    if (!cardsContainer) return;
    cardsContainer.innerHTML = '';

    Object.keys(byStore).sort((a,b) => {
        const rowsA = byStore[a];
        const rowsB = byStore[b];
        const rA = rowsA[0];
        const rB = rowsB[0];
        
        let valA, valB;
        if (globalCardSortCol === 'priority_rank') {
            valA = rA.priority_rank || 999;
            valB = rB.priority_rank || 999;
            return (valA - valB) * globalCardSortDir;
        } else if (globalCardSortCol === 'total_sku_options') {
            valA = new Set(rowsA.map(r => r.sku_group || r.item_skucode)).size;
            valB = new Set(rowsB.map(r => r.sku_group || r.item_skucode)).size;
            return (valA - valB) * globalCardSortDir;
        } else if (globalCardSortCol === 'total_alloc_qty') {
            valA = rowsA.reduce((sum, r) => sum + (r.allocated_qty || 0), 0);
            valB = rowsB.reduce((sum, r) => sum + (r.allocated_qty || 0), 0);
            return (valA - valB) * globalCardSortDir;
        } else if (globalCardSortCol === 'depth') {
            valA = rA.depth || 0;
            valB = rB.depth || 0;
            return (valA - valB) * globalCardSortDir;
        }
        return 0;
    }).forEach(storeName => {
        const storeRows = byStore[storeName];
        const r0 = storeRows[0];
        const short_ = shortStoreName(storeName);
        const zoneClass = r0.zone === 'NORTH' ? 'zone-n' : 'zone-s';

        // Calculate fit-wise summary (front table)
        const currentFits = allocCat === 'trousers' ? TROUSER_FITS_AL : DENIM_FITS_AL;
        const fitsSummary = {};
        currentFits.forEach(f => {
            fitsSummary[f] = { skuGroups: new Set(), totalQty: 0 };
        });
        storeRows.forEach(r => {
            const f = r.fit;
            if (fitsSummary[f]) {
                if (r.sku_group) fitsSummary[f].skuGroups.add(r.sku_group);
                fitsSummary[f].totalQty += (r.allocated_qty || 0);
            }
        });

        const totalSkuOptions = Object.values(fitsSummary).reduce((sum, s) => sum + s.skuGroups.size, 0);
        const totalQty = Object.values(fitsSummary).reduce((sum, s) => sum + s.totalQty, 0);

        const frontTableRowsHtml = currentFits.map(f => {
            const summary = fitsSummary[f];
            const shortFit = shortFitName(f);
            return `
                <tr>
                    <td style="font-weight:600;color:#000000 !important;">${shortFit}</td>
                    <td class="num-cell" style="text-align:center;">${summary.skuGroups.size}</td>
                    <td class="num-cell" style="text-align:center;font-weight:700;color:#4c3fc7;">${summary.totalQty}</td>
                </tr>
            `;
        }).join('');

        const finalFrontHtml = frontTableRowsHtml + `
            <tr style="font-weight:700; background:#f8fafc; border-top:1.5px solid var(--panel-border);">
                <td>TOTAL</td>
                <td class="num-cell" style="text-align:center;">${totalSkuOptions}</td>
                <td class="num-cell" style="text-align:center; color:#4c3fc7;">${totalQty}</td>
            </tr>
        `;

        // Sort rows inside this card dynamically based on local cardSortState
        const sortedRows = sortCardRows(storeRows, storeName);

        // Back table rows (SKU code wise table)
        const backTableRowsHtml = sortedRows.map(r => `
            <tr>
                <td><span style="font-weight:600;color:#000000 !important;">${shortFitName(r.fit)}</span></td>
                <td style="font-family:monospace;font-size:0.68rem;letter-spacing:-0.01em;">${r.item_skucode}</td>
                <td>${facilityBadge(r.facility)}</td>
                <td class="num-cell" style="text-align:center;font-weight:700;">${r.allocated_qty}</td>
                <td class="num-cell" style="text-align:center;">${r.live_inventory}</td>
                <td>${invStatusDisplay(r.allocated_qty, r.live_inventory)}</td>
                <td>${passBadge(r.pass, r0.zone, r.facility)}</td>
            </tr>
        `).join('');

        const isFlipped = flippedStores.has(storeName);
        const cardClass = isFlipped ? 'store-card is-flipped' : 'store-card';

        const cardHtml = `
            <div class="${cardClass}" data-store="${storeName}" style="cursor:pointer;">
                <div class="store-card-inner">
                    <!-- FRONT SIDE -->
                    <div class="store-card-front">
                        <div class="store-card-header">
                            <div class="left-section" style="display:flex; justify-content:space-between; align-items:center; width:100%;">
                                <div class="store-badge" style="background:#f1f5f9; color:#000000; padding:0.2rem 0.5rem; border-radius:6px; display:inline-flex; align-items:center; gap:0.45rem;">
                                    <span style="color:#000000; font-weight:700; font-size:0.78rem;">${r0.branch_code}</span>
                                    <span class="store-title" style="font-size:0.78rem; font-weight:700; color:#000000;">${short_}</span>
                                </div>
                                <span class="zone-badge ${zoneClass}">${r0.zone}</span>
                            </div>
                            <div class="right-section" style="display:flex; justify-content:space-between; align-items:center; width:100%; font-size:0.68rem; color:var(--text-muted); margin-top: 0.35rem;">
                                <span>${r0.cluster} · ${r0.poc}</span>
                                <div style="display:flex; align-items:center; gap:0.3rem;">
                                    <span class="prio-tag" style="background:#e0e7ff; color:#4338ca; padding:0.15rem 0.45rem; border-radius:4px; font-weight:600; font-size:0.65rem;">#${r0.priority_rank}</span>
                                    <span class="depth-badge" style="background:#e0f2fe; color:#0369a1; padding:0.15rem 0.45rem; border-radius:4px; font-weight:600; font-size:0.65rem;">Depth: ${r0.depth || 0}</span>
                                </div>
                            </div>
                        </div>
                        <div class="store-card-body" style="padding:0.35rem 0.65rem;">
                            <table class="store-card-table front-summary-table">
                                <thead>
                                    <tr>
                                        <th>Fit</th>
                                        <th style="text-align:center;">SKU Options</th>
                                        <th style="text-align:center;">Alloc Qty</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    ${finalFrontHtml}
                                </tbody>
                            </table>
                        </div>
                    </div>
                    <!-- BACK SIDE -->
                    <div class="store-card-back">
                        <div class="store-card-header">
                            <div class="left-section" style="display:flex; justify-content:space-between; align-items:center; width:100%;">
                                <div class="store-badge" style="background:#f1f5f9; color:#000000; padding:0.2rem 0.5rem; border-radius:6px; display:inline-flex; align-items:center; gap:0.45rem;">
                                    <span style="color:#000000; font-weight:700; font-size:0.78rem;">${r0.branch_code}</span>
                                    <span class="store-title" style="font-size:0.78rem; font-weight:700; color:#000000;">${short_}</span>
                                </div>
                                <span class="zone-badge ${zoneClass}">${r0.zone}</span>
                            </div>
                            <div class="right-section" style="display:flex; justify-content:space-between; align-items:center; width:100%; font-size:0.68rem; color:var(--text-muted); margin-top: 0.35rem;">
                                <span>${r0.cluster} · ${r0.poc}</span>
                                <div style="display:flex; align-items:center; gap:0.3rem;">
                                    <span class="prio-tag" style="background:#e0e7ff; color:#4338ca; padding:0.15rem 0.45rem; border-radius:4px; font-weight:600; font-size:0.65rem;">#${r0.priority_rank}</span>
                                    <span style="font-weight:600; font-size:0.65rem; color:#6d28d9; background:#ede9fe; padding:0.15rem 0.45rem; border-radius:4px;">${storeRows.length} Mapped SKU Codes</span>
                                </div>
                            </div>
                        </div>
                        <div class="store-card-body back-table-wrap" style="height:270px; overflow-y:auto; padding: 0;">
                            <table class="store-card-table">
                                <thead>
                                    <tr>
                                        ${cardSortHeader('Fit', 'fit', storeName)}
                                        ${cardSortHeader('SKU Code', 'item_skucode', storeName)}
                                        ${cardSortHeader('WH', 'facility', storeName)}
                                        ${cardSortHeader('Alloc', 'allocated_qty', storeName)}
                                        ${cardSortHeader('Inv', 'live_inventory', storeName)}
                                        ${cardSortHeader('Status', 'status', storeName)}
                                        <th>Pass</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    ${backTableRowsHtml}
                                </tbody>
                            </table>
                        </div>
                    </div>
                </div>
            </div>
        `;
        
        // Append card and setup click flip handler
        const tempDiv = document.createElement('div');
        tempDiv.innerHTML = cardHtml.trim();
        const cardNode = tempDiv.firstElementChild;
        
        cardNode.addEventListener('click', (e) => {
            if (e.target.closest('.card-sort-col')) {
                return;
            }
            const wasFlipped = cardNode.classList.contains('is-flipped');
            if (wasFlipped) {
                cardNode.classList.remove('is-flipped');
                flippedStores.delete(storeName);
                const scrollWrap = cardNode.querySelector('.back-table-wrap');
                if (scrollWrap) scrollWrap.scrollTop = 0;
            } else {
                cardNode.classList.add('is-flipped');
                flippedStores.add(storeName);
            }
        });
        
        cardsContainer.appendChild(cardNode);
    });

    // Synchronize left and right scrollbars heights and positions
    const leftScroll = document.getElementById('dummy-left-scroll');
    const leftContent = document.getElementById('dummy-left-content');
    const rightScroll = document.getElementById('mapping-store-cards');
    
    if (leftScroll && leftContent && rightScroll) {
        setTimeout(() => {
            leftContent.style.height = `${rightScroll.scrollHeight}px`;
            leftScroll.scrollTop = rightScroll.scrollTop; // sync initial
        }, 100);
        
        let isSyncing = false;
        leftScroll.onscroll = () => {
            if (!isSyncing) {
                isSyncing = true;
                rightScroll.scrollTop = leftScroll.scrollTop;
                isSyncing = false;
            }
        };
        rightScroll.onscroll = () => {
            if (!isSyncing) {
                isSyncing = true;
                leftScroll.scrollTop = rightScroll.scrollTop;
                isSyncing = false;
            }
        };
    }
}

// ═══ INIT ══════════════════════════════════════════════════
function initAllocation() {
    // Page nav
    document.querySelectorAll('.nav-link').forEach(btn => {
        btn.addEventListener('click', () => {
            const page = btn.dataset.page;
            document.querySelectorAll('.nav-link').forEach(b => b.classList.toggle('active', b === btn));
            document.querySelectorAll('.page-wrapper').forEach(p => p.classList.toggle('active-page', p.id === `page-${page}`));
            updateHeaderRunDate();
        });
    });

    // Category toggle (Global)
    document.querySelectorAll('.alloc-cat-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            document.querySelectorAll('.alloc-cat-btn').forEach(b => b.classList.toggle('active', b === btn));
            
            const cat = btn.dataset.cat;
            
            // 1. Update Allocation & Mapping Data
            flippedStores.clear();
            cardSortState = {};
            loadAllocCategory(cat);
            
            // 2. Update Store Health Data
            if (typeof switchTab === 'function') {
                // switchTab expects "denim" or "trousers"
                switchTab(cat === 'denims' ? 'denim' : 'trousers');
            }

            updateHeaderRunDate();
        });
    });

    // WH view toggle
    document.getElementById('wh-view-dispatch').addEventListener('click', () => {
        whViewMode = 'dispatch';
        document.getElementById('wh-view-dispatch').classList.add('active');
        document.getElementById('wh-view-residual').classList.remove('active');
        renderWarehouseDispatch();
    });
    document.getElementById('wh-view-residual').addEventListener('click', () => {
        whViewMode = 'residual';
        document.getElementById('wh-view-residual').classList.add('active');
        document.getElementById('wh-view-dispatch').classList.remove('active');
        renderWarehouseDispatch();
    });

    // WH local filters
    document.getElementById('wh-fit-filter').addEventListener('change', renderWarehouseDispatch);
    document.getElementById('wh-sku-search').addEventListener('input', renderWarehouseDispatch);

    // Store Table sort headers
    document.querySelectorAll('.sortable-col').forEach(th => {
        th.addEventListener('click', () => {
            const col = th.dataset.col;
            if (storeSortCol === col) {
                storeSortDir *= -1; // toggle
            } else {
                storeSortCol = col;
                // Default directions: rank/pct/store_name/zone asc (1), others desc (-1)
                storeSortDir = ['pct', 'priority_rank', 'store_name', 'zone'].includes(col) ? 1 : -1;
            }
            renderStoreTable(getFilteredOverviewStores());
        });
    });

    // Unfulfilled Drawer sort headers
    document.querySelectorAll('.drawer-unfilled-sort').forEach(th => {
        th.addEventListener('click', () => {
            const col = th.dataset.col;
            if (drawerUnfilledSortCol === col) {
                drawerUnfilledSortDir *= -1;
            } else {
                drawerUnfilledSortCol = col;
                drawerUnfilledSortDir = ['store_name', 'fit', 'reason'].includes(col) ? 1 : -1;
            }
            renderUnfulfilledDrawer();
        });
    });

    // Clear filter buttons
    document.getElementById('alloc-clear-filters').addEventListener('click', () => {
        const filters = [ms_af_zone, ms_af_cluster, ms_af_poc, ms_af_store, ms_af_fit, ms_af_status, ms_af_pass];
        filters.forEach(ms => ms && ms.clear());
        filters.forEach(ms => {
            if (ms && ms.selectElement) {
                ms.selectElement.dispatchEvent(new Event('change', { bubbles: true }));
            }
        });
    });
    document.getElementById('mapping-clear-filters').addEventListener('click', () => {
        const filters = [ms_mf_zone, ms_mf_cluster, ms_mf_poc, ms_mf_store, ms_mf_facility, ms_mf_inv, ms_mf_fit];
        filters.forEach(ms => ms && ms.clear());
        filters.forEach(ms => {
            if (ms && ms.selectElement) {
                ms.selectElement.dispatchEvent(new Event('change', { bubbles: true }));
            }
        });
    });

    // Unfulfilled drawer
    document.getElementById('kpi-unfulfilled').addEventListener('click', () => {
        document.getElementById('unfulfilled-overlay').classList.remove('hidden');
    });
    document.getElementById('drawer-close').addEventListener('click', () => {
        document.getElementById('unfulfilled-overlay').classList.add('hidden');
    });
    document.getElementById('unfulfilled-overlay').addEventListener('click', e => {
        if (e.target === e.currentTarget) document.getElementById('unfulfilled-overlay').classList.add('hidden');
    });
    const unfulfilledSearch = document.getElementById('unfulfilled-search');
    if (unfulfilledSearch) {
        unfulfilledSearch.addEventListener('input', renderUnfulfilledDrawer);
    }

    // Eligible stores drawer
    const kpiEligible = document.getElementById('kpi-eligible');
    if (kpiEligible) {
        kpiEligible.addEventListener('click', () => {
            renderEligibleDrawer();
            document.getElementById('eligible-overlay').classList.remove('hidden');
        });
    }
    const eligibleClose = document.getElementById('eligible-drawer-close');
    if (eligibleClose) {
        eligibleClose.addEventListener('click', () => {
            document.getElementById('eligible-overlay').classList.add('hidden');
        });
    }
    const eligibleOverlay = document.getElementById('eligible-overlay');
    if (eligibleOverlay) {
        eligibleOverlay.addEventListener('click', e => {
            if (e.target === e.currentTarget) eligibleOverlay.classList.add('hidden');
        });
    }
    const eligibleSearch = document.getElementById('eligible-search');
    if (eligibleSearch) {
        eligibleSearch.addEventListener('input', renderEligibleDrawer);
    }
    
    // Eligible drawer sorting headers listener
    document.querySelectorAll('.drawer-eligible-sort').forEach(th => {
        th.addEventListener('click', () => {
            const col = th.getAttribute('data-col');
            if (drawerEligibleSortCol === col) {
                drawerEligibleSortAsc = !drawerEligibleSortAsc;
            } else {
                drawerEligibleSortCol = col;
                drawerEligibleSortAsc = true;
            }
            renderEligibleDrawer();
        });
    });

    // Mapping alert drawer close & search listeners
    document.getElementById('alert-drawer-close').addEventListener('click', () => {
        document.getElementById('mapping-alert-overlay').classList.add('hidden');
    });
    document.getElementById('mapping-alert-overlay').addEventListener('click', e => {
        if (e.target === e.currentTarget) document.getElementById('mapping-alert-overlay').classList.add('hidden');
    });
    const alertSearch = document.getElementById('alert-drawer-search');
    if (alertSearch) {
        alertSearch.addEventListener('input', renderAlertDrawer);
    }

    // Mapping alert drawer column sorting delegation
    const drawerOverlay = document.getElementById('mapping-alert-overlay');
    if (drawerOverlay) {
        drawerOverlay.addEventListener('click', (e) => {
            const th = e.target.closest('.drawer-sort-col');
            if (th) {
                const col = th.dataset.col;
                if (drawerSortCol === col) {
                    drawerSortDir *= -1; // toggle direction
                } else {
                    drawerSortCol = col;
                    drawerSortDir = (col === 'allocated_qty' || col === 'live_inventory') ? -1 : 1;
                }
                renderAlertDrawer();
            }
        });
    }

    // Mapping Card batch flip controls
    const btnFlipFront = document.getElementById('btn-flip-front');
    const btnFlipBack = document.getElementById('btn-flip-back');
    if (btnFlipFront) {
        btnFlipFront.addEventListener('click', () => {
            flippedStores.clear();
            document.querySelectorAll('#mapping-store-cards .store-card').forEach(card => {
                card.classList.remove('is-flipped');
                const scrollWrap = card.querySelector('.back-table-wrap');
                if (scrollWrap) scrollWrap.scrollTop = 0;
            });
        });
    }
    if (btnFlipBack) {
        btnFlipBack.addEventListener('click', () => {
            document.querySelectorAll('#mapping-store-cards .store-card').forEach(card => {
                card.classList.add('is-flipped');
                const sName = card.dataset.store;
                if (sName) flippedStores.add(sName);
            });
        });
    }

    // Card table header click sorting delegation (local sorting)
    const cardsContainer = document.getElementById('mapping-store-cards');
    if (cardsContainer) {
        cardsContainer.addEventListener('click', (e) => {
            const th = e.target.closest('.card-sort-col');
            if (th) {
                e.stopPropagation(); // Prevent card from flipping!
                const col = th.dataset.col;
                const storeName = th.dataset.store;
                
                if (!cardSortState[storeName]) {
                    cardSortState[storeName] = { col: 'fit', dir: 1 };
                }
                
                if (cardSortState[storeName].col === col) {
                    cardSortState[storeName].dir *= -1; // toggle direction
                } else {
                    cardSortState[storeName].col = col;
                    cardSortState[storeName].dir = (col === 'allocated_qty' || col === 'live_inventory') ? -1 : 1;
                }
                renderMapping();
            }
        });
    }

    // Global card sort change listeners
    const globalColSel = document.getElementById('global-card-sort-col');
    const globalDirSel = document.getElementById('global-card-sort-dir');
    if (globalColSel && globalDirSel) {
        globalColSel.addEventListener('change', (e) => {
            globalCardSortCol = e.target.value;
            renderMapping();
        });
        globalDirSel.addEventListener('change', (e) => {
            globalCardSortDir = parseInt(e.target.value);
            renderMapping();
        });
    }

    // Load default
    if (typeof ALLOCATION_DATA !== 'undefined') {
        loadAllocCategory('denims');
    } else {
        console.warn('allocation_data.js not loaded. Run the allocation engine to generate it.');
    }
}

document.addEventListener('DOMContentLoaded', initAllocation);
