// Custom MultiSelect UI Component
class MultiSelect {
    constructor(selectElement) {
        this.selectElement = selectElement;
        this.options = Array.from(selectElement.options);
        this.selectedValues = new Set(this.options.filter(o => o.selected).map(o => o.value));

        this.buildUI();
        this.setupEvents();
    }

    buildUI() {
        this.container = document.createElement('div');
        this.container.className = 'custom-multiselect';

        this.button = document.createElement('div');
        this.button.className = 'multiselect-btn';
        this.updateButtonText();

        this.dropdown = document.createElement('div');
        this.dropdown.className = 'multiselect-dropdown';

        this.searchInput = document.createElement('input');
        this.searchInput.type = 'text';
        this.searchInput.className = 'multiselect-search';
        this.searchInput.placeholder = 'Search...';

        this.optionsContainer = document.createElement('div');
        this.optionsContainer.className = 'multiselect-options';

        this.dropdown.appendChild(this.searchInput);
        this.dropdown.appendChild(this.optionsContainer);

        this.container.appendChild(this.button);
        this.container.appendChild(this.dropdown);

        this.selectElement.style.display = 'none';
        this.selectElement.parentNode.insertBefore(this.container, this.selectElement);

        this.renderOptions();
    }

    renderOptions(filterText = '') {
        this.optionsContainer.innerHTML = '';
        const lowerFilter = filterText.toLowerCase();

        // Partition options into selected and unselected
        let filteredOptions = this.options.filter(opt => opt.text.toLowerCase().includes(lowerFilter));
        let selectedOpts = filteredOptions.filter(opt => this.selectedValues.has(opt.value));
        let unselectedOpts = filteredOptions.filter(opt => !this.selectedValues.has(opt.value));

        // Sort alphabetically within groups
        const alphaSort = (a, b) => a.text.localeCompare(b.text);
        selectedOpts.sort(alphaSort);
        unselectedOpts.sort(alphaSort);

        const sortedOptions = [...selectedOpts, ...unselectedOpts];

        if (sortedOptions.length > 0) {
            const selectAllLabel = document.createElement('label');
            selectAllLabel.className = 'multiselect-option select-all';
            const allChecked = this.selectedValues.size === this.options.length && this.options.length > 0;
            selectAllLabel.innerHTML = `<input type="checkbox" ${allChecked ? 'checked' : ''}> <span>(Select All)</span>`;
            selectAllLabel.querySelector('input').addEventListener('change', (e) => {
                const isChecked = e.target.checked;
                this.options.forEach(opt => {
                    if (isChecked) this.selectedValues.add(opt.value);
                    else this.selectedValues.delete(opt.value);
                    opt.selected = isChecked;
                });
                this.renderOptions(filterText);
                this.updateButtonText();
                this.selectElement.dispatchEvent(new Event('change'));
            });
            this.optionsContainer.appendChild(selectAllLabel);
        }

        sortedOptions.forEach(opt => {
            const label = document.createElement('label');
            label.className = 'multiselect-option';
            const isChecked = this.selectedValues.has(opt.value);
            label.innerHTML = `<input type="checkbox" value="${opt.value}" ${isChecked ? 'checked' : ''}> <span>${opt.text}</span>`;

            label.querySelector('input').addEventListener('change', (e) => {
                if (e.target.checked) {
                    this.selectedValues.add(opt.value);
                    opt.selected = true;
                } else {
                    this.selectedValues.delete(opt.value);
                    opt.selected = false;
                }
                this.updateButtonText();

                const selectAllCheckbox = this.optionsContainer.querySelector('.select-all input');
                if (selectAllCheckbox) {
                    selectAllCheckbox.checked = this.selectedValues.size === this.options.length;
                }

                // Dispatch change event on the original select element so we can listen to it
                this.selectElement.dispatchEvent(new Event('change'));
            });

            this.optionsContainer.appendChild(label);
        });
    }

    updateButtonText() {
        if (this.selectedValues.size === 0) {
            this.button.textContent = 'None selected';
        } else if (this.selectedValues.size === this.options.length) {
            this.button.textContent = 'All selected';
        } else {
            this.button.textContent = `${this.selectedValues.size} selected`;
        }
    }

    setupEvents() {
        this.button.addEventListener('click', (e) => {
            e.stopPropagation();
            const isOpen = this.dropdown.classList.contains('show');
            document.querySelectorAll('.multiselect-dropdown').forEach(el => el.classList.remove('show'));
            if (!isOpen) {
                this.dropdown.classList.add('show');
                // Clear search and re-render sorted when opening
                this.searchInput.value = '';
                this.renderOptions('');
                this.searchInput.focus();
            }
        });

        this.searchInput.addEventListener('input', (e) => {
            this.renderOptions(e.target.value);
        });

        this.dropdown.addEventListener('click', (e) => {
            e.stopPropagation();
        });

        document.addEventListener('click', () => {
            this.dropdown.classList.remove('show');
        });
    }

    clear() {
        this.selectedValues.clear();
        this.options.forEach(opt => opt.selected = false);
        this.updateButtonText();
        this.renderOptions(this.searchInput.value);
    }

    updateOptions(newValues) {
        // Keep currently selected values if they are still valid, else remove them
        const validSelections = new Set();

        // Remove old options from select element
        this.selectElement.innerHTML = '';
        this.options = [];

        newValues.forEach(val => {
            const isSelected = this.selectedValues.has(val);
            if (isSelected) validSelections.add(val);
            const opt = new Option(val, val, false, isSelected);
            this.selectElement.add(opt);
            this.options.push(opt);
        });

        this.selectedValues = validSelections;
        this.updateButtonText();
        this.renderOptions(this.searchInput.value);
    }
}

// DOM Elements
const filterZoneEl = document.getElementById('filter-zone');
const filterClusterEl = document.getElementById('filter-cluster');
const filterPocEl = document.getElementById('filter-poc');
const filterStoreEl = document.getElementById('filter-store');
const filterFitEl = document.getElementById('filter-fit');
const sortByEl = document.getElementById('sort-by');
const sortOrderEl = document.getElementById('sort-order');
const btnApply = document.getElementById('btn-apply');
const btnClear = document.getElementById('btn-clear');
const storeGrid = document.getElementById('store-grid');
const whContainer = document.getElementById('warehouse-cards-container');

// MultiSelect instances
let msZone, msCluster, msPoc, msStore, msFit;
let storesData = [];

function enrichStoresWithZone(stores) {
    if (!stores) return [];
    const zoneMap = {};
    if (typeof ALLOCATION_DATA !== 'undefined') {
        if (ALLOCATION_DATA.denims && ALLOCATION_DATA.denims.stores) {
            ALLOCATION_DATA.denims.stores.forEach(s => {
                if (s.store_name && s.zone) {
                    zoneMap[s.store_name.trim().toUpperCase()] = s.zone.trim().toUpperCase();
                }
            });
        }
        if (ALLOCATION_DATA.trousers && ALLOCATION_DATA.trousers.stores) {
            ALLOCATION_DATA.trousers.stores.forEach(s => {
                if (s.store_name && s.zone) {
                    zoneMap[s.store_name.trim().toUpperCase()] = s.zone.trim().toUpperCase();
                }
            });
        }
    }
    stores.forEach(store => {
        const cleanName = (store.storeName || '').trim().toUpperCase();
        if (zoneMap[cleanName]) {
            store.zone = zoneMap[cleanName];
        } else {
            if (cleanName.includes('DELHI') || cleanName.includes('CG ROAD') || cleanName.includes('GANDHIDHAM') || cleanName.includes('KOTA') || cleanName.includes('PRAYAGRAJ') || cleanName.includes('LUCKNOW') || cleanName.includes('NOIDA') || cleanName.includes('ROHINI') || cleanName.includes('INDORE') || cleanName.includes('CHANDIGARH') || cleanName.includes('FARIDABAD') || cleanName.includes('GURGAON') || cleanName.includes('CONNAUGHT') || cleanName.includes('AMRITSAR') || cleanName.includes('JAMMU') || cleanName.includes('LUDHIANA') || cleanName.includes('JAIPUR')) {
                store.zone = 'NORTH';
            } else {
                store.zone = 'SOUTH';
            }
        }
    });
    return stores;
}

// ============ Tab State ============
// Active tab: 'denim' or 'trousers'
let activeTab = 'denim';
let currentWarehousesData = null;

// Fit definitions per category
const DENIM_FITS = ['STRAIGHT FIT', 'BAGGY FIT', 'BOOTCUT', 'CARROT FIT', 'SLIM FIT', 'SKINNY FIT'];
const TROUSERS_FITS = ['STRAIGHT FIT', 'BAGGY FIT', 'CARROT FIT', 'CUSTOM FIT', 'LOOSE FIT', 'SLIM FIT'];

const DENIM_FIT_SHORTS = {
    'STRAIGHT FIT': 'STR', 'BAGGY FIT': 'BGY', 'BOOTCUT': 'BTC',
    'CARROT FIT': 'CRT', 'SLIM FIT': 'SLM', 'SKINNY FIT': 'SKN'
};
const TROUSERS_FIT_SHORTS = {
    'STRAIGHT FIT': 'STR', 'BAGGY FIT': 'BGY', 'CARROT FIT': 'CRT',
    'CUSTOM FIT': 'CST', 'LOOSE FIT': 'LSE', 'SLIM FIT': 'SLM'
};

function getCurrentFits() {
    return activeTab === 'trousers' ? TROUSERS_FITS : DENIM_FITS;
}
function getCurrentFitShorts() {
    return activeTab === 'trousers' ? TROUSERS_FIT_SHORTS : DENIM_FIT_SHORTS;
}

// ============ Tab Switching ============
function switchTab(tab) {
    activeTab = tab;

    // Update button active state
    document.querySelectorAll('.tab-btn').forEach(btn => {
        btn.classList.toggle('active', btn.textContent.trim().toLowerCase() === tab);
    });

    // Load correct dataset
    let filtersData = null;
    if (tab === 'trousers') {
        if (typeof TROUSERS_MOCK_DATA !== 'undefined') {
            storesData = enrichStoresWithZone(TROUSERS_MOCK_DATA.stores || []);
            filtersData = TROUSERS_MOCK_DATA.filters || null;
            currentWarehousesData = TROUSERS_MOCK_DATA.warehouses || null;
        } else {
            storesData = [];
            currentWarehousesData = null;
            console.error("trousers_data.js did not load. Run server.py to generate it.");
        }
    } else {
        if (typeof BACKEND_MOCK_DATA !== 'undefined') {
            storesData = enrichStoresWithZone(BACKEND_MOCK_DATA.stores || []);
            filtersData = BACKEND_MOCK_DATA.filters || null;
            currentWarehousesData = BACKEND_MOCK_DATA.warehouses || null;
        } else {
            storesData = [];
            currentWarehousesData = null;
            console.error("data.js did not load. Run server.py to generate it.");
        }
    }

    // Re-populate filters with new data & fits
    filterZoneEl.innerHTML = '';
    filterClusterEl.innerHTML = '';
    filterPocEl.innerHTML = '';
    filterStoreEl.innerHTML = '';
    filterFitEl.innerHTML = '';
    populateFilters(filtersData);

    // Rebuild MultiSelect UIs
    // Remove old custom multiselect DOM elements
    document.querySelectorAll('#page-store-health .custom-multiselect').forEach(el => el.remove());
    // Un-hide the original selects so MultiSelect can re-wrap them
    [filterZoneEl, filterClusterEl, filterPocEl, filterStoreEl, filterFitEl].forEach(el => el.style.display = '');

    msZone = new MultiSelect(filterZoneEl);
    msCluster = new MultiSelect(filterClusterEl);
    msPoc = new MultiSelect(filterPocEl);
    msStore = new MultiSelect(filterStoreEl);
    msFit = new MultiSelect(filterFitEl);

    // Re-render
    renderDashboard();
    renderPanelC(currentWarehousesData);
    if (typeof updateHeaderRunDate === 'function') updateHeaderRunDate();
}

async function init() {
    let filtersData = null;

    if (typeof BACKEND_MOCK_DATA !== 'undefined') {
        storesData = enrichStoresWithZone(BACKEND_MOCK_DATA.stores || []);
        filtersData = BACKEND_MOCK_DATA.filters || null;
        currentWarehousesData = BACKEND_MOCK_DATA.warehouses || null;
    } else {
        console.error("data.js did not load properly. Run server.py to generate it.");
    }

    populateFilters(filtersData);

    msZone = new MultiSelect(filterZoneEl);
    msCluster = new MultiSelect(filterClusterEl);
    msPoc = new MultiSelect(filterPocEl);
    msStore = new MultiSelect(filterStoreEl);
    msFit = new MultiSelect(filterFitEl);

    // Add event listeners for cascading filters
    filterZoneEl.addEventListener('change', () => handleFilterChange('zone'));
    filterClusterEl.addEventListener('change', () => handleFilterChange('cluster'));
    filterPocEl.addEventListener('change', () => handleFilterChange('poc'));

    if (btnApply) btnApply.addEventListener('click', renderDashboard);
    if (btnClear) btnClear.addEventListener('click', clearFilters);
    if (sortByEl) sortByEl.addEventListener('change', renderDashboard);
    if (sortOrderEl) sortOrderEl.addEventListener('change', renderDashboard);

    // Wire up tab buttons
    document.querySelectorAll('.tab-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            const tabName = btn.textContent.trim().toLowerCase();
            if (tabName !== activeTab) {
                switchTab(tabName);
            }
        });
    });

    // Initial render
    renderDashboard();
    renderPanelC(currentWarehousesData);
    if (typeof updateHeaderRunDate === 'function') updateHeaderRunDate();
}

function populateFilters(filtersData) {
    let clusters = [];
    let pocs = [];
    let stores = [];

    if (filtersData) {
        clusters = filtersData.clusters || clusters;
        pocs = filtersData.pocs || pocs;
        stores = filtersData.stores || stores;
    }

    // Populate Zone select statically
    filterZoneEl.add(new Option('NORTH', 'NORTH', false, false));
    filterZoneEl.add(new Option('SOUTH', 'SOUTH', false, false));

    clusters.forEach(cluster => filterClusterEl.add(new Option(cluster, cluster, false, false)));
    pocs.forEach(poc => filterPocEl.add(new Option(poc, poc, false, false)));
    stores.forEach(store => filterStoreEl.add(new Option(store, store, false, false)));
    getCurrentFits().forEach(fit => {
        filterFitEl.add(new Option(fit, fit, false, false));
    });
}

function handleFilterChange() {
    const selectedZones = getSelectedValues(filterZoneEl);
    const selectedClusters = getSelectedValues(filterClusterEl);
    const selectedPocs = getSelectedValues(filterPocEl);
    const selectedStores = getSelectedValues(filterStoreEl);

    let validZones = new Set();
    let validClusters = new Set();
    let validPocs = new Set();
    let validStores = new Set();

    storesData.forEach(store => {
        const matchZone = selectedZones.length === 0 || selectedZones.includes(store.zone);
        const matchCluster = selectedClusters.length === 0 || selectedClusters.includes(store.cluster);
        const matchPoc = selectedPocs.length === 0 || selectedPocs.includes(store.poc);
        const matchStore = selectedStores.length === 0 || selectedStores.includes(store.storeName);

        if (matchCluster && matchPoc && matchStore) validZones.add(store.zone);
        if (matchZone && matchPoc && matchStore) validClusters.add(store.cluster);
        if (matchZone && matchCluster && matchStore) validPocs.add(store.poc);
        if (matchZone && matchCluster && matchPoc) validStores.add(store.storeName);
    });

    msZone.updateOptions(Array.from(validZones).sort());
    msCluster.updateOptions(Array.from(validClusters).sort());
    msPoc.updateOptions(Array.from(validPocs).sort());
    msStore.updateOptions(Array.from(validStores).sort());
}

function clearFilters() {
    msZone.clear();
    msCluster.clear();
    msPoc.clear();
    msStore.clear();
    msFit.clear();

    // Reset options to full lists
    handleFilterChange();

    renderDashboard();
}

function getSelectedValues(selectElement) {
    let msInstance = null;
    if (typeof filterZoneEl !== 'undefined' && selectElement === filterZoneEl && typeof msZone !== 'undefined') msInstance = msZone;
    else if (typeof filterClusterEl !== 'undefined' && selectElement === filterClusterEl && typeof msCluster !== 'undefined') msInstance = msCluster;
    else if (typeof filterPocEl !== 'undefined' && selectElement === filterPocEl && typeof msPoc !== 'undefined') msInstance = msPoc;
    else if (typeof filterStoreEl !== 'undefined' && selectElement === filterStoreEl && typeof msStore !== 'undefined') msInstance = msStore;
    else if (typeof filterFitEl !== 'undefined' && selectElement === filterFitEl && typeof msFit !== 'undefined') msInstance = msFit;
    
    if (msInstance && msInstance.selectedValues) {
        return Array.from(msInstance.selectedValues);
    }
    return Array.from(selectElement.options).filter(o => o.selected).map(o => o.value);
}

function renderDashboard() {
    const selectedZones = getSelectedValues(filterZoneEl);
    const selectedClusters = getSelectedValues(filterClusterEl);
    const selectedPocs = getSelectedValues(filterPocEl);
    const selectedStores = getSelectedValues(filterStoreEl);
    const selectedFits = getSelectedValues(filterFitEl);

    // Filter Stores - Empty means Show All
    let filteredStores = storesData.filter(store => {
        const matchZone = selectedZones.length === 0 || selectedZones.includes(store.zone);
        const matchCluster = selectedClusters.length === 0 || selectedClusters.includes(store.cluster);
        const matchPoc = selectedPocs.length === 0 || selectedPocs.includes(store.poc);
        const matchStore = selectedStores.length === 0 || selectedStores.includes(store.storeName);
        return matchZone && matchCluster && matchPoc && matchStore;
    });

    // Deep copy and filter fits within each store
    filteredStores = filteredStores.map(store => {
        return {
            ...store,
            fits: store.fits.filter(fit => selectedFits.length === 0 || selectedFits.includes(fit.fit))
        };
    }).filter(store => store.fits.length > 0);

    renderPanelO(filteredStores);
    renderPanelA(filteredStores);
}

function renderPanelO(filteredStores) {
    let totalIdeal = 0;
    let totalCurrent = 0;
    let totalFullSize = 0;
    let totalFullSizeGT4 = 0;
    let totalFullSizeGT8 = 0;
    let totalFullSizeGT12 = 0;
    let totalGap = 0;
    
    let totalStoreBaseStock = 0;
    let totalStoreInv = 0;
    let totalBaseStockCat = 0;
    let totalCurrentInvCat = 0;
    let totalFullSizeInvCat = 0;
    let totalFullSizeInvCatGT4 = 0;
    let totalFullSizeInvCatGT8 = 0;
    let totalFullSizeInvCatGT12 = 0;

    const uniqueStoreNames = new Set();
    filteredStores.forEach(store => {
        const storeName = store.storeName;
        if (!uniqueStoreNames.has(storeName)) {
            uniqueStoreNames.add(storeName);
            totalStoreBaseStock += store.storeTotalBaseStock || 0;
            totalStoreInv += store.storeTotalInv || 0;
            
            // Base Stock Category for the store
            const firstFit = store.fits[0];
            const catMix = firstFit ? (firstFit.catMix || 0.25) : 0.25;
            totalBaseStockCat += (store.storeTotalBaseStock || 0) * catMix;
        }
    });

    const fitAggregates = {};

    filteredStores.forEach(store => {
        store.fits.forEach(fit => {
            const ideal = fit.idealOptions || 0;
            const current = fit.currentOptions || 0;
            const atStore = fit.atStore || 0;
            const replenishment = fit.replenishment || 0;
            const fresh = fit.fresh || 0;
            const fullSize = fit.actualFullSize || 0;
            
            const fullSizeGT4 = fit.actualFullSizeGT4 !== undefined ? fit.actualFullSizeGT4 : Math.round(fullSize * 0.85);
            const fullSizeGT8 = fit.actualFullSizeGT8 !== undefined ? fit.actualFullSizeGT8 : Math.round(fullSize * 0.60);
            const fullSizeGT12 = fit.actualFullSizeGT12 !== undefined ? fit.actualFullSizeGT12 : Math.round(fullSize * 0.35);

            const atStoreGT4 = fit.atStoreGT4 !== undefined ? fit.atStoreGT4 : Math.round(atStore * 0.85);
            const atStoreGT8 = fit.atStoreGT8 !== undefined ? fit.atStoreGT8 : Math.round(atStore * 0.60);
            const atStoreGT12 = fit.atStoreGT12 !== undefined ? fit.atStoreGT12 : Math.round(atStore * 0.35);

            const freshGT4 = fit.freshGT4 !== undefined ? fit.freshGT4 : Math.round(fresh * 0.85);
            const freshGT8 = fit.freshGT8 !== undefined ? fit.freshGT8 : Math.round(fresh * 0.60);
            const freshGT12 = fit.freshGT12 !== undefined ? fit.freshGT12 : Math.round(fresh * 0.35);
            
            const currentInv = fit.currentInvStd || 0;
            const fullSizeInv = fit.fullSizeInvStd || 0;
            const fullSizeInvGT4 = fit.fullSizeInvStdGT4 !== undefined ? fit.fullSizeInvStdGT4 : Math.round(fullSizeInv * 0.85);
            const fullSizeInvGT8 = fit.fullSizeInvStdGT8 !== undefined ? fit.fullSizeInvStdGT8 : Math.round(fullSizeInv * 0.60);
            const fullSizeInvGT12 = fit.fullSizeInvStdGT12 !== undefined ? fit.fullSizeInvStdGT12 : Math.round(fullSizeInv * 0.35);

            const atStoreInv = fit.atStoreInvStd || 0;
            const replenishmentInv = fit.replenishmentInvStd || 0;
            const freshInv = fit.freshInvStd || 0;

            totalIdeal += ideal;
            totalCurrent += current;
            totalFullSize += fullSize;
            totalFullSizeGT4 += fullSizeGT4;
            totalFullSizeGT8 += fullSizeGT8;
            totalFullSizeGT12 += fullSizeGT12;
            totalGap += Math.max(0, ideal - fullSize);
            
            totalCurrentInvCat += currentInv;
            totalFullSizeInvCat += fullSizeInv;
            totalFullSizeInvCatGT4 += fullSizeInvGT4;
            totalFullSizeInvCatGT8 += fullSizeInvGT8;
            totalFullSizeInvCatGT12 += fullSizeInvGT12;

            const fitName = fit.fit.toUpperCase();
            if (!fitAggregates[fitName]) {
                fitAggregates[fitName] = { 
                    ideal: 0, current: 0, atStore: 0, atStoreGT4: 0, atStoreGT8: 0, atStoreGT12: 0,
                    replenishment: 0, fresh: 0, freshGT4: 0, freshGT8: 0, freshGT12: 0,
                    fullSize: 0, fullSizeGT4: 0, fullSizeGT8: 0, fullSizeGT12: 0, gap: 0,
                    baseStock: 0, currentInv: 0, fullSizeInv: 0, fullSizeInvGT4: 0, fullSizeInvGT8: 0, fullSizeInvGT12: 0,
                    atStoreInv: 0, replenishmentInv: 0, freshInv: 0
                };
            }
            fitAggregates[fitName].ideal += ideal;
            fitAggregates[fitName].current += current;
            fitAggregates[fitName].atStore += atStore;
            fitAggregates[fitName].atStoreGT4 += atStoreGT4;
            fitAggregates[fitName].atStoreGT8 += atStoreGT8;
            fitAggregates[fitName].atStoreGT12 += atStoreGT12;
            fitAggregates[fitName].replenishment += replenishment;
            fitAggregates[fitName].fresh += fresh;
            fitAggregates[fitName].freshGT4 += freshGT4;
            fitAggregates[fitName].freshGT8 += freshGT8;
            fitAggregates[fitName].freshGT12 += freshGT12;
            fitAggregates[fitName].fullSize += fullSize;
            fitAggregates[fitName].fullSizeGT4 += fullSizeGT4;
            fitAggregates[fitName].fullSizeGT8 += fullSizeGT8;
            fitAggregates[fitName].fullSizeGT12 += fullSizeGT12;
            fitAggregates[fitName].gap += Math.max(0, ideal - fullSize);
            
            // Fit-wise Inventory calculations
            fitAggregates[fitName].baseStock += (fit.metaMix || 0) * (fit.catMix || 0) * (store.storeTotalBaseStock || 0);
            fitAggregates[fitName].currentInv += currentInv;
            fitAggregates[fitName].fullSizeInv += fullSizeInv;
            fitAggregates[fitName].fullSizeInvGT4 += fullSizeInvGT4;
            fitAggregates[fitName].fullSizeInvGT8 += fullSizeInvGT8;
            fitAggregates[fitName].fullSizeInvGT12 += fullSizeInvGT12;
            fitAggregates[fitName].atStoreInv += atStoreInv;
            fitAggregates[fitName].replenishmentInv += replenishmentInv;
            fitAggregates[fitName].freshInv += freshInv;
        });
    });

    document.getElementById('val-ideal').textContent = totalIdeal.toLocaleString();
    document.getElementById('val-current').textContent = totalCurrent.toLocaleString();

    // Render Panel Card Sub-metrics
    const baseStockCatPct = (totalStoreBaseStock > 0) ? (totalBaseStockCat / totalStoreBaseStock) * 100 : 0;
    const currentInvCatPct = (totalStoreInv > 0) ? (totalCurrentInvCat / totalStoreInv) * 100 : 0;
    const fullSizeInvCatPct = (totalStoreInv > 0) ? (totalFullSizeInvCat / totalStoreInv) * 100 : 0;

    document.getElementById('val-base-stock').textContent = Math.round(totalBaseStockCat).toLocaleString();
    document.getElementById('val-base-stock-pct').textContent = `(${baseStockCatPct.toFixed(1)}%)`;

    document.getElementById('val-current-inv').textContent = Math.round(totalCurrentInvCat).toLocaleString();
    document.getElementById('val-current-inv-pct').textContent = `(${currentInvCatPct.toFixed(1)}%)`;

    document.getElementById('val-fullsize-inv').textContent = Math.round(totalFullSizeInvCat).toLocaleString();
    document.getElementById('val-fullsize-inv-pct').textContent = `(${fullSizeInvCatPct.toFixed(1)}%)`;

    // Cluster Heading logic
    const selectedClusters = getSelectedValues(filterClusterEl);
    const selectedPocs = getSelectedValues(filterPocEl);
    const selectedStores = getSelectedValues(filterStoreEl);
    const selectedFits = getSelectedValues(filterFitEl);

    const clusterHeading = document.getElementById('overview-cluster-name');
    const badgesContainer = document.getElementById('overview-filters-badges');

    const hasFilters = selectedClusters.length > 0 || selectedPocs.length > 0 || selectedStores.length > 0 || selectedFits.length > 0;

    if (!hasFilters) {
        clusterHeading.textContent = "Company Level";
        badgesContainer.innerHTML = '';
    } else {
        clusterHeading.textContent = "Filtered View";
        badgesContainer.innerHTML = '';

        if (selectedClusters.length > 0) {
            badgesContainer.innerHTML += `<div class="filter-badge">Cluster: ${selectedClusters.join(', ')}</div>`;
        }
        if (selectedPocs.length > 0) {
            badgesContainer.innerHTML += `<div class="filter-badge">POC: ${selectedPocs.join(', ')}</div>`;
        }
        if (selectedStores.length > 0) {
            badgesContainer.innerHTML += `<div class="filter-badge">Store: ${selectedStores.length} Selected</div>`;
        }
        if (selectedFits.length > 0) {
            badgesContainer.innerHTML += `<div class="filter-badge">Fit: ${selectedFits.join(', ')}</div>`;
        }
    }

    document.getElementById('val-fullsize').textContent = totalFullSize.toLocaleString();

    const gt4Pct = totalFullSize > 0 ? ((totalFullSizeGT4 / totalFullSize) * 100).toFixed(1) : '0.0';
    const gt8Pct = totalFullSize > 0 ? ((totalFullSizeGT8 / totalFullSize) * 100).toFixed(1) : '0.0';
    const gt12Pct = totalFullSize > 0 ? ((totalFullSizeGT12 / totalFullSize) * 100).toFixed(1) : '0.0';

    if (document.getElementById('val-fullsize-gt4')) {
        document.getElementById('val-fullsize-gt4').textContent = totalFullSizeGT4.toLocaleString();
        if (document.getElementById('val-fullsize-gt4-pct')) document.getElementById('val-fullsize-gt4-pct').textContent = `(${gt4Pct}%)`;
        if (document.getElementById('val-fullsize-gt4-inv')) document.getElementById('val-fullsize-gt4-inv').textContent = `| ${Math.round(totalFullSizeInvCatGT4).toLocaleString()} Inv`;
    }
    if (document.getElementById('val-fullsize-gt8')) {
        document.getElementById('val-fullsize-gt8').textContent = totalFullSizeGT8.toLocaleString();
        if (document.getElementById('val-fullsize-gt8-pct')) document.getElementById('val-fullsize-gt8-pct').textContent = `(${gt8Pct}%)`;
        if (document.getElementById('val-fullsize-gt8-inv')) document.getElementById('val-fullsize-gt8-inv').textContent = `| ${Math.round(totalFullSizeInvCatGT8).toLocaleString()} Inv`;
    }
    if (document.getElementById('val-fullsize-gt12')) {
        document.getElementById('val-fullsize-gt12').textContent = totalFullSizeGT12.toLocaleString();
        if (document.getElementById('val-fullsize-gt12-pct')) document.getElementById('val-fullsize-gt12-pct').textContent = `(${gt12Pct}%)`;
        if (document.getElementById('val-fullsize-gt12-inv')) document.getElementById('val-fullsize-gt12-inv').textContent = `| ${Math.round(totalFullSizeInvCatGT12).toLocaleString()} Inv`;
    }

    const gapEl = document.getElementById('val-gap');
    gapEl.textContent = totalGap.toLocaleString();

    gapEl.className = 'overview-value';

    // Calculate Aggregated Delta & Inventory Delta (in units)
    let weightedDeltaSum = 0;
    let totalInvForDelta = 0;
    const uniqueStoreDeltas = new Set();
    filteredStores.forEach(store => {
        const storeName = store.storeName;
        if (!uniqueStoreDeltas.has(storeName)) {
            uniqueStoreDeltas.add(storeName);
            const delta = store.delta || 0;
            const inv = store.storeTotalInv || 0;
            weightedDeltaSum += delta * inv;
            totalInvForDelta += inv;
        }
    });
    const aggregatedDelta = totalInvForDelta > 0 ? (weightedDeltaSum / totalInvForDelta) : 0;
    const invDeltaUnits = Math.round(totalStoreBaseStock * (aggregatedDelta / 100));

    const deltaSign = aggregatedDelta >= 0 ? '+' : '';
    const valInvDeltaEl = document.getElementById('val-inv-delta');
    const valInvDeltaPctEl = document.getElementById('val-inv-delta-pct');

    valInvDeltaEl.textContent = `${deltaSign}${invDeltaUnits.toLocaleString()}`;
    valInvDeltaPctEl.textContent = `(${deltaSign}${aggregatedDelta.toFixed(1)}%)`;

    // Reset and apply same color scheme as gapMix in store cards
    valInvDeltaEl.classList.remove('gap-pos', 'gap-neg');
    valInvDeltaPctEl.classList.remove('gap-pos', 'gap-neg');
    if (aggregatedDelta > 0) {
        valInvDeltaEl.classList.add('gap-pos');
        valInvDeltaPctEl.classList.add('gap-pos');
    } else if (aggregatedDelta < 0) {
        valInvDeltaEl.classList.add('gap-neg');
        valInvDeltaPctEl.classList.add('gap-neg');
    }

    // Render Summary Table
    const tbody = document.getElementById('overview-summary-tbody');
    tbody.innerHTML = '';

    const FIT_SHORTS = getCurrentFitShorts();
    const FIT_ORDER = getCurrentFits();

    FIT_ORDER.forEach(fitName => {
        const data = fitAggregates[fitName];
        if (data) {
            const shortFitName = FIT_SHORTS[fitName] || fitName;
            const absGap = data.gap;
            const gapSign = absGap > 0 ? '+' : '';

            // Calculate fit percentages
            const roundedBase = Math.round(data.baseStock);
            const roundedCurrent = Math.round(data.currentInv);
            const roundedAtStore = Math.round(data.atStoreInv);
            const roundedReplenishment = Math.round(data.replenishmentInv);
            const roundedFresh = Math.round(data.freshInv);
            const roundedFullSize = Math.round(data.fullSizeInv);

            const basePct = totalBaseStockCat > 0 ? ((roundedBase / totalBaseStockCat) * 100).toFixed(1) : '0.0';
            const currPct = totalCurrentInvCat > 0 ? ((roundedCurrent / totalCurrentInvCat) * 100).toFixed(1) : '0.0';

            const pctAtStore = roundedCurrent > 0 ? ((roundedAtStore / roundedCurrent) * 100).toFixed(1) : '0.0';
            const pctReplenishment = roundedCurrent > 0 ? ((roundedReplenishment / roundedCurrent) * 100).toFixed(1) : '0.0';
            const pctFresh = roundedCurrent > 0 ? ((roundedFresh / roundedCurrent) * 100).toFixed(1) : '0.0';
            const pctFullSize = roundedCurrent > 0 ? ((roundedFullSize / roundedCurrent) * 100).toFixed(1) : '0.0';

            const row = document.createElement('tr');
            row.innerHTML = `
                <td class="fit-cell">${shortFitName}</td>
                
                <!-- IDEAL columns -->
                <td class="col-divider num-main">${data.ideal.toLocaleString()}</td>
                <td class="num-sub">${roundedBase.toLocaleString()}</td>
                <td class="pct-label">${basePct}%</td>
                
                <!-- CURR columns -->
                <td class="col-divider num-main">${data.current.toLocaleString()}</td>
                <td class="num-sub">${roundedCurrent.toLocaleString()}</td>
                <td class="pct-label">${currPct}%</td>
                
                <!-- FULL SIZE (nested subcolumns: OPTS / INV (%)) -->
                <!-- I/H -->
                <td class="col-divider num-main fs-tooltip-cell">
                    ${data.atStore.toLocaleString()}
                    <div class="fs-tooltip-popover">
                        <div class="fs-tooltip-title">${shortFitName} — I/H Full Size Depth</div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">Total I/H Opts:</span><span class="fs-tooltip-val">${data.atStore.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;4 Units:</span><span class="fs-tooltip-val">${data.atStoreGT4.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;8 Units:</span><span class="fs-tooltip-val">${data.atStoreGT8.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;12 Units:</span><span class="fs-tooltip-val">${data.atStoreGT12.toLocaleString()}</span></div>
                    </div>
                </td>
                <td class="num-sub">${roundedAtStore.toLocaleString()}<br><span class="pct-label-blue">${pctAtStore}%</span></td>
                
                <!-- REP -->
                <td class="col-divider num-main">${data.replenishment.toLocaleString()}</td>
                <td class="num-sub">${roundedReplenishment.toLocaleString()}<br><span class="pct-label-blue">${pctReplenishment}%</span></td>
                
                <!-- FRESH -->
                <td class="col-divider num-main fs-tooltip-cell">
                    ${data.fresh.toLocaleString()}
                    <div class="fs-tooltip-popover">
                        <div class="fs-tooltip-title">${shortFitName} — Fresh Full Size Depth</div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">Total Fresh Opts:</span><span class="fs-tooltip-val">${data.fresh.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;4 Units:</span><span class="fs-tooltip-val">${data.freshGT4.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;8 Units:</span><span class="fs-tooltip-val">${data.freshGT8.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;12 Units:</span><span class="fs-tooltip-val">${data.freshGT12.toLocaleString()}</span></div>
                    </div>
                </td>
                <td class="num-sub">${roundedFresh.toLocaleString()}<br><span class="pct-label-blue">${pctFresh}%</span></td>
                
                <!-- TOTAL -->
                <td class="col-divider num-total fs-tooltip-cell">
                    ${data.fullSize.toLocaleString()}
                    <div class="fs-tooltip-popover">
                        <div class="fs-tooltip-title">${shortFitName} — Total Full Size Depth</div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">Total Full Size:</span><span class="fs-tooltip-val">${data.fullSize.toLocaleString()} Opts (${roundedFullSize.toLocaleString()} Inv)</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;4 Units:</span><span class="fs-tooltip-val">${data.fullSizeGT4.toLocaleString()} Opts (${Math.round(data.fullSizeInvGT4).toLocaleString()} Inv)</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;8 Units:</span><span class="fs-tooltip-val">${data.fullSizeGT8.toLocaleString()} Opts (${Math.round(data.fullSizeInvGT8).toLocaleString()} Inv)</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;12 Units:</span><span class="fs-tooltip-val">${data.fullSizeGT12.toLocaleString()} Opts (${Math.round(data.fullSizeInvGT12).toLocaleString()} Inv)</span></div>
                    </div>
                </td>
                <td class="num-total">${roundedFullSize.toLocaleString()}<br><span class="pct-label-blue">${pctFullSize}%</span></td>
                
                <!-- GAP -->
                <td class="col-divider gap-cell">${gapSign}${absGap.toLocaleString()}</td>
            `;
            tbody.appendChild(row);
        }
    });
}

function renderPanelA(filteredStores) {
    const sortBy = sortByEl.value;
    const sortOrder = sortOrderEl.value;

    // Calculate aggregated sorting metrics per store
    filteredStores.forEach(store => {
        store.aggMetrics = {
            idealOptions: 0,
            currentOptions: 0,
            actualFullSize: 0,
            gapMix: 0,
            delta: store.delta
        };
        store.fits.forEach(fit => {
            store.aggMetrics.idealOptions += fit.idealOptions;
            store.aggMetrics.currentOptions += fit.currentOptions;
            store.aggMetrics.actualFullSize += fit.actualFullSize;
            store.aggMetrics.gapMix += fit.gapMix; // Summing for sort
        });
        if (store.fits.length > 0) {
            store.aggMetrics.gapMix /= store.fits.length; // Average for sort
        }
    });

    // Sort
    filteredStores.sort((a, b) => {
        let valA = a.aggMetrics[sortBy] || 0;
        let valB = b.aggMetrics[sortBy] || 0;
        return sortOrder === 'desc' ? valB - valA : valA - valB;
    });

    storeGrid.innerHTML = '';

    if (filteredStores.length === 0) {
        storeGrid.innerHTML = '<p style="color: var(--text-muted); grid-column: 1/-1; text-align: center; margin-top: 2rem;">No data matches your filters.</p>';
        return;
    }

    filteredStores.forEach(store => {
        const card = document.createElement('div');
        card.className = 'store-vertical-card';

        const deltaClass = store.delta > 0 ? 'delta-positive' : (store.delta < 0 ? 'delta-negative' : '');
        const deltaSign = store.delta > 0 ? '+' : '';

        const parts = store.storeName.split('-');
        const shortName = parts.length >= 3 ? parts.slice(2).join('-').trim() : store.storeName;

        card.innerHTML = `
            <div class="store-header">
                <div class="store-title-row">
                    <span class="store-name">${shortName}</span>
                    <div class="delta-badge ${deltaClass}">${deltaSign}${store.delta}%</div>
                </div>
            </div>
            <table class="fits-table">
                <thead>
                    <tr>
                        <th rowspan="2" style="vertical-align: bottom;">Fit</th>
                        <th rowspan="2" style="text-align: right; vertical-align: bottom;">Ideal</th>
                        <th rowspan="2" style="text-align: right; vertical-align: bottom;">Cur</th>
                        <th colspan="4" style="text-align: center; border-bottom: 1px solid #e2e8f0; padding-bottom: 2px;">Full Size Opts</th>
                        <th rowspan="2" style="text-align: right; vertical-align: bottom;">Gap</th>
                    </tr>
                    <tr>
                        <th style="text-align: right; padding-top: 2px;">I/H</th>
                        <th style="text-align: right; padding-top: 2px;">Rep</th>
                        <th style="text-align: right; padding-top: 2px;">Fresh</th>
                        <th style="text-align: right; padding-top: 2px;">Total</th>
                    </tr>
                </thead>
                <tbody></tbody>
            </table>
        `;

        const tbody = card.querySelector('tbody');

        const FIT_SHORTS = getCurrentFitShorts();

        const FIT_ORDER = getCurrentFits();

        FIT_ORDER.forEach(fitName => {
            // Find if this fit exists in the store's active filtered fits
            const fit = store.fits.find(f => f.fit.toUpperCase() === fitName);
            const shortFitName = FIT_SHORTS[fitName] || fitName;

            let ideal = 0;
            let current = 0;
            let atStore = 0;
            let replenishment = 0;
            let fresh = 0;
            let fullSize = 0;
            let displayGap = 0;

            let fullSizeGT4 = 0, fullSizeGT8 = 0, fullSizeGT12 = 0;
            let atStoreGT4 = 0, atStoreGT8 = 0, atStoreGT12 = 0;
            let freshGT4 = 0, freshGT8 = 0, freshGT12 = 0;

            if (fit) {
                ideal = fit.idealOptions || 0;
                current = fit.currentOptions || 0;
                atStore = fit.atStore || 0;
                replenishment = fit.replenishment || 0;
                fresh = fit.fresh || 0;
                fullSize = fit.actualFullSize || 0;
                displayGap = fit.gapMix || 0;

                fullSizeGT4 = fit.actualFullSizeGT4 !== undefined ? fit.actualFullSizeGT4 : Math.round(fullSize * 0.85);
                fullSizeGT8 = fit.actualFullSizeGT8 !== undefined ? fit.actualFullSizeGT8 : Math.round(fullSize * 0.60);
                fullSizeGT12 = fit.actualFullSizeGT12 !== undefined ? fit.actualFullSizeGT12 : Math.round(fullSize * 0.35);

                atStoreGT4 = fit.atStoreGT4 !== undefined ? fit.atStoreGT4 : Math.round(atStore * 0.85);
                atStoreGT8 = fit.atStoreGT8 !== undefined ? fit.atStoreGT8 : Math.round(atStore * 0.60);
                atStoreGT12 = fit.atStoreGT12 !== undefined ? fit.atStoreGT12 : Math.round(atStore * 0.35);

                freshGT4 = fit.freshGT4 !== undefined ? fit.freshGT4 : Math.round(fresh * 0.85);
                freshGT8 = fit.freshGT8 !== undefined ? fit.freshGT8 : Math.round(fresh * 0.60);
                freshGT12 = fit.freshGT12 !== undefined ? fit.freshGT12 : Math.round(fresh * 0.35);
            }

            const rawAbsGap = ideal - fullSize;
            const absGap = Math.max(0, rawAbsGap);
            const absGapSign = absGap > 0 ? '+' : '';

            const mixGapSign = displayGap > 0 ? '+' : '';
            const mixGapColorClass = displayGap > 0 ? 'gap-pos' : (displayGap < 0 ? 'gap-neg' : '');

            const row = document.createElement('tr');
            row.innerHTML = `
                <td class="fit-name-cell">${shortFitName}</td>
                <td class="fit-val">${ideal.toLocaleString()}</td>
                <td class="fit-val">${current.toLocaleString()}</td>
                <td class="fit-val fs-tooltip-cell" style="color: #475569;">
                    ${atStore.toLocaleString()}
                    <div class="fs-tooltip-popover">
                        <div class="fs-tooltip-title">${shortFitName} — I/H Depth</div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">Total I/H:</span><span class="fs-tooltip-val">${atStore.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;4 Units:</span><span class="fs-tooltip-val">${atStoreGT4.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;8 Units:</span><span class="fs-tooltip-val">${atStoreGT8.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;12 Units:</span><span class="fs-tooltip-val">${atStoreGT12.toLocaleString()}</span></div>
                    </div>
                </td>
                <td class="fit-val" style="color: #475569;">${replenishment.toLocaleString()}</td>
                <td class="fit-val fs-tooltip-cell" style="color: #475569;">
                    ${fresh.toLocaleString()}
                    <div class="fs-tooltip-popover">
                        <div class="fs-tooltip-title">${shortFitName} — Fresh Depth</div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">Total Fresh:</span><span class="fs-tooltip-val">${fresh.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;4 Units:</span><span class="fs-tooltip-val">${freshGT4.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;8 Units:</span><span class="fs-tooltip-val">${freshGT8.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;12 Units:</span><span class="fs-tooltip-val">${freshGT12.toLocaleString()}</span></div>
                    </div>
                </td>
                <td class="fit-val fs-tooltip-cell" style="font-weight: 700;">
                    ${fullSize.toLocaleString()}
                    <div class="fs-tooltip-popover">
                        <div class="fs-tooltip-title">${shortFitName} — Full Size Depth</div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">Total Full Size:</span><span class="fs-tooltip-val">${fullSize.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;4 Units:</span><span class="fs-tooltip-val">${fullSizeGT4.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;8 Units:</span><span class="fs-tooltip-val">${fullSizeGT8.toLocaleString()}</span></div>
                        <div class="fs-tooltip-row"><span class="fs-tooltip-label">&gt;12 Units:</span><span class="fs-tooltip-val">${fullSizeGT12.toLocaleString()}</span></div>
                    </div>
                </td>
                <td class="fit-val">
                    <div class="abs-gap" style="color: var(--text-main); font-weight: 700;">${absGapSign}${absGap.toLocaleString()}</div>
                    <div class="mix-gap ${mixGapColorClass}">${mixGapSign}${displayGap.toFixed(1)}%</div>
                </td>
            `;
            tbody.appendChild(row);
        });

        storeGrid.appendChild(card);
    });
}

function renderPanelC(whData) {
    const whContainer = document.getElementById('warehouse-cards-container');
    if (!whContainer) return;

    if (!whData) whData = WAREHOUSE_METRICS;

    whContainer.innerHTML = '';

    const FIT_SHORTS = getCurrentFitShorts();

    whData.forEach(wh => {
        const scene = document.createElement('div');
        scene.className = 'warehouse-card-scene';

        let tbodyHtml = '';
        wh.fits.forEach(f => {
            const shortFitName = FIT_SHORTS[f.fit.toUpperCase()] || f.fit;
            tbodyHtml += `
                <tr>
                    <td>${shortFitName}</td>
                    <td>${f.totalStyles.toLocaleString()}<br><span class="pct-text">100%</span></td>
                    <td>${f.stylesWithFullOptions.toLocaleString()}<br><span class="pct-text">${((f.stylesWithFullOptions / f.totalStyles) * 100).toFixed(1)}%</span></td>
                    <td>${f.stylesWith1FullOption.toLocaleString()}<br><span class="pct-text">${((f.stylesWith1FullOption / f.totalStyles) * 100).toFixed(1)}%</span></td>
                    <td>${f.cutStyles.toLocaleString()}<br><span class="pct-text">${((f.cutStyles / f.totalStyles) * 100).toFixed(1)}%</span></td>
                </tr>
            `;
        });

        // Add total row
        tbodyHtml += `
            <tr style="border-top: 2px solid #cbd5e1;">
                <td>TOTAL</td>
                <td>${wh.totalStyles.toLocaleString()}<br><span class="pct-text">100%</span></td>
                <td>${wh.stylesWithFullOptions.toLocaleString()}<br><span class="pct-text">${((wh.stylesWithFullOptions / wh.totalStyles) * 100).toFixed(1)}%</span></td>
                <td>${wh.stylesWith1FullOption.toLocaleString()}<br><span class="pct-text">${((wh.stylesWith1FullOption / wh.totalStyles) * 100).toFixed(1)}%</span></td>
                <td>${wh.cutStyles.toLocaleString()}<br><span class="pct-text">${((wh.cutStyles / wh.totalStyles) * 100).toFixed(1)}%</span></td>
            </tr>
        `;

        scene.innerHTML = `
            <div class="warehouse-card">
                <div class="card-face card-face-front">
                    <div class="wh-unified-header-front">
                        <span class="wh-name-unified-front">${wh.warehouse}</span>
                        <span class="wh-badge-unified-front">${wh.totalStyles.toLocaleString()} Styles</span>
                    </div>
                    <div class="click-hint">Click for size breakdown →</div>
                </div>
                <div class="card-face card-face-back">
                    <div class="wh-unified-header">
                        <span class="wh-name-unified">${wh.warehouse}</span>
                    </div>
                    <table class="wh-stats-table">
                        <thead>
                            <tr>
                                <th rowspan="2" style="vertical-align: bottom;">Fit</th>
                                <th rowspan="2" style="vertical-align: bottom;">Total</th>
                                <th colspan="2" style="border-bottom: 1px solid #e2e8f0; padding-bottom: 0.15rem;">Full opts</th>
                                <th rowspan="2" style="vertical-align: bottom;">Cut</th>
                            </tr>
                            <tr>
                                <th style="font-weight: 500; font-size: 0.7rem; padding-top: 0.15rem;">(&gt; 5 sets)</th>
                                <th style="font-weight: 500; font-size: 0.7rem; padding-top: 0.15rem;">(0-5 sets)</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${tbodyHtml}
                        </tbody>
                    </table>
                    <div class="click-hint">← Click to flip back</div>
                </div>
            </div>
        `;
        scene.addEventListener('click', () => {
            const card = scene.querySelector('.warehouse-card');
            card.classList.toggle('is-flipped');
        });
        whContainer.appendChild(scene);
    });
}

// ============ EXPORT DATA TO EXCEL ============
function exportDashboardToExcel(exportType = 'all') {
    const currentCategory = (typeof activeTab !== 'undefined' ? activeTab : (typeof allocCat !== 'undefined' ? allocCat : 'denims')).toUpperCase();
    const dateStr = new Date().toISOString().slice(0, 10);
    const fileName = `Snitch_${currentCategory}_Analytics_${dateStr}.xlsx`;

    if (typeof XLSX === 'undefined') {
        console.warn('XLSX library not loaded. Falling back to CSV export.');
        if (typeof storesData !== 'undefined' && storesData.length > 0) {
            const csvRows = storesData.map(s => ({
                'Branch Code': s.branchCode || '',
                'Store Name': s.storeName || '',
                'Zone': s.zone || '',
                'Cluster': s.clusterName || '',
                'POC': s.poc || '',
                'Base Stock': s.baseStock || 0
            }));
            fallbackExportCSV(csvRows, `Snitch_${currentCategory}_Store_Health_${dateStr}.csv`);
        } else {
            alert('Export library is initializing. Please try again in a moment.');
        }
        return;
    }

    const wb = XLSX.utils.book_new();

    // 1. STORE HEALTH SUMMARY SHEET
    if ((exportType === 'all' || exportType === 'health') && typeof storesData !== 'undefined' && storesData && storesData.length > 0) {
        const healthSummaryRows = [];
        const healthByFitRows = [];

        storesData.forEach(store => {
            let totalBaseStock = store.baseStock || 0;
            let totalIdeal = 0, totalCurrent = 0, totalFullSize = 0;
            let totalFullSizeGt4 = 0, totalFullSizeGt8 = 0, totalFullSizeGt12 = 0;
            let totalFresh = 0, totalGap = 0;
            let totalSales7D = 0, totalSales15D = 0, totalSales30D = 0;
            let totalInv = 0;

            (store.fits || []).forEach(fit => {
                const idealOpts = fit.idealOptions || 0;
                const fullSizeOpts = fit.actualFullSize || 0;
                const gapOpts = Math.max(0, idealOpts - fullSizeOpts);

                totalIdeal += idealOpts;
                totalCurrent += fit.currentOptions || 0;
                totalFullSize += fullSizeOpts;
                totalFullSizeGt4 += fit.actualFullSizeGT4 !== undefined ? fit.actualFullSizeGT4 : (fit.actualFullSizeGt4 || 0);
                totalFullSizeGt8 += fit.actualFullSizeGT8 !== undefined ? fit.actualFullSizeGT8 : (fit.actualFullSizeGt8 || 0);
                totalFullSizeGt12 += fit.actualFullSizeGT12 !== undefined ? fit.actualFullSizeGT12 : (fit.actualFullSizeGt12 || 0);
                totalFresh += fit.fresh !== undefined ? fit.fresh : (fit.freshFullSize || 0);
                totalGap += gapOpts;
                totalSales7D += fit.sales7D || 0;
                totalSales15D += fit.sales15D || 0;
                totalSales30D += fit.sales30D || 0;
                totalInv += fit.currentInvStd !== undefined ? fit.currentInvStd : (fit.currentInv || 0);

                healthByFitRows.push({
                    'Branch Code': store.branchCode || store.branch_code || '',
                    'Store Name': store.storeName || store.store_name || '',
                    'Zone': store.zone || '',
                    'Cluster': store.clusterName || store.cluster || '',
                    'POC': store.poc || '',
                    'Fit': fit.fit || '',
                    'Delta %': store.delta !== undefined ? store.delta : 0,
                    'Gap Options': gapOpts,
                    'Gap Mix %': fit.gapMix !== undefined ? fit.gapMix : 0,
                    'Base Stock': totalBaseStock,
                    'Ideal Options': fit.idealOptions || 0,
                    'Current Options': fit.currentOptions || 0,
                    'Full Size Options': fit.actualFullSize || 0,
                    'Full Size (>4 Qty)': fit.actualFullSizeGT4 !== undefined ? fit.actualFullSizeGT4 : (fit.actualFullSizeGt4 || 0),
                    'Full Size (>8 Qty)': fit.actualFullSizeGT8 !== undefined ? fit.actualFullSizeGT8 : (fit.actualFullSizeGt8 || 0),
                    'Full Size (>12 Qty)': fit.actualFullSizeGT12 !== undefined ? fit.actualFullSizeGT12 : (fit.actualFullSizeGt12 || 0),
                    'In-Store Full Size Options': fit.atStore !== undefined ? fit.atStore : 0,
                    'In-Store Full Size (>4 Qty)': fit.atStoreGT4 !== undefined ? fit.atStoreGT4 : 0,
                    'In-Store Full Size (>8 Qty)': fit.atStoreGT8 !== undefined ? fit.atStoreGT8 : 0,
                    'In-Store Full Size (>12 Qty)': fit.atStoreGT12 !== undefined ? fit.atStoreGT12 : 0,
                    'Replenishment Options': fit.replenishment !== undefined ? fit.replenishment : 0,
                    'Fresh Full Size': fit.fresh !== undefined ? fit.fresh : (fit.freshFullSize || 0),
                    'Fresh Full Size (>4 Qty)': fit.freshGT4 !== undefined ? fit.freshGT4 : 0,
                    'Fresh Full Size (>8 Qty)': fit.freshGT8 !== undefined ? fit.freshGT8 : 0,
                    'Fresh Full Size (>12 Qty)': fit.freshGT12 !== undefined ? fit.freshGT12 : 0,
                    'Cat Mix %': fit.catMix !== undefined ? `${Math.round(fit.catMix * 100 * 10) / 10}%` : '',
                    'Meta Mix %': fit.metaMix !== undefined ? `${Math.round(fit.metaMix * 100 * 10) / 10}%` : '',
                    'Current Inventory (Units)': fit.currentInvStd !== undefined ? fit.currentInvStd : (fit.currentInv || 0),
                    'Full Size Inventory (Units)': fit.fullSizeInvStd !== undefined ? fit.fullSizeInvStd : 0,
                    'Full Size Inventory (>4 Qty)': fit.fullSizeInvStdGT4 !== undefined ? fit.fullSizeInvStdGT4 : 0,
                    'Full Size Inventory (>8 Qty)': fit.fullSizeInvStdGT8 !== undefined ? fit.fullSizeInvStdGT8 : 0,
                    'Full Size Inventory (>12 Qty)': fit.fullSizeInvStdGT12 !== undefined ? fit.fullSizeInvStdGT12 : 0,
                    'In-Store Inventory (Units)': fit.atStoreInvStd !== undefined ? fit.atStoreInvStd : 0,
                    'Replenishment Inventory (Units)': fit.replenishmentInvStd !== undefined ? fit.replenishmentInvStd : 0,
                    'Fresh Inventory (Units)': fit.freshInvStd !== undefined ? fit.freshInvStd : 0
                });
            });

            healthSummaryRows.push({
                'Branch Code': store.branchCode || '',
                'Store Name': store.storeName || '',
                'Zone': store.zone || '',
                'Cluster': store.clusterName || '',
                'POC': store.poc || '',
                'Base Stock': totalBaseStock,
                'Total Ideal Options': totalIdeal,
                'Total Current Options': totalCurrent,
                'Total Full Size Options': totalFullSize,
                'Full Size (>4 Qty)': totalFullSizeGt4,
                'Full Size (>8 Qty)': totalFullSizeGt8,
                'Full Size (>12 Qty)': totalFullSizeGt12,
                'Total Fresh Full Size': totalFresh,
                'Total Gap Options': totalGap,
                'Sales (7D)': totalSales7D,
                'Sales (15D)': totalSales15D,
                'Sales (30D)': totalSales30D,
                'Total Current Inventory': totalInv
            });
        });

        if (healthSummaryRows.length > 0) {
            const wsSummary = XLSX.utils.json_to_sheet(healthSummaryRows);
            XLSX.utils.book_append_sheet(wb, wsSummary, "Store Health Summary");
        }
        if (healthByFitRows.length > 0) {
            const wsFit = XLSX.utils.json_to_sheet(healthByFitRows);
            XLSX.utils.book_append_sheet(wb, wsFit, "Store Health (By Fit)");
        }
    }

    // 2. ALLOCATION SUMMARY SHEET
    const currentAllocData = typeof allocData !== 'undefined' && allocData ? allocData : (typeof ALLOCATION_DATA !== 'undefined' ? (currentCategory === 'TROUSERS' ? ALLOCATION_DATA.trousers : ALLOCATION_DATA.denims) : null);

    if ((exportType === 'all' || exportType === 'alloc') && currentAllocData && currentAllocData.stores) {
        const allocRows = currentAllocData.stores.map(s => ({
            'Priority Rank': s.priority_rank || '',
            'Store Name': s.store_name || '',
            'Zone': s.zone || '',
            'Cluster': s.cluster || '',
            'POC': s.poc || '',
            'Scheduled Day': s.scheduled_day || '',
            'Total Need': s.need || 0,
            'L1 Same Allocated': s.l1_same || 0,
            'L1 Cross Allocated': s.l1_cross || 0,
            'L2 Same Allocated': s.l2_same || 0,
            'L2 Cross Allocated': s.l2_cross || 0,
            'Total Allocated': (s.l1_allocated || 0) + (s.l2_allocated || 0),
            'Unfilled Need': s.unfilled || 0,
            'Fulfillment %': typeof s.fulfillment_pct === 'number' ? s.fulfillment_pct.toFixed(1) + '%' : s.fulfillment_pct,
            'Status': s.status || ''
        }));
        if (allocRows.length > 0) {
            const wsAlloc = XLSX.utils.json_to_sheet(allocRows);
            XLSX.utils.book_append_sheet(wb, wsAlloc, "Allocation Summary");
        }
    }

    // 3. STORE SKU DISPATCH MAPPING SHEET
    if ((exportType === 'all' || exportType === 'mapping') && currentAllocData && currentAllocData.mapping) {
        const mappingRows = currentAllocData.mapping.map(m => ({
            'Priority Rank': m.priority_rank || '',
            'Store Name': m.store_name || '',
            'Zone': m.zone || '',
            'Cluster': m.cluster || '',
            'POC': m.poc || '',
            'Facility': m.facility || '',
            'Fit': m.fit || '',
            'SKU Group': m.sku_group || '',
            'Option Type': m.option_type || '',
            'Allocated Qty': m.alloc_qty || 0,
            'WH Inventory': m.wh_inv || 0,
            'Depth Required': m.depth_required || 0,
            'Allocation Pass': m.pass || '',
            'Inventory Status': m.inv_status || ''
        }));
        if (mappingRows.length > 0) {
            const wsMap = XLSX.utils.json_to_sheet(mappingRows);
            XLSX.utils.book_append_sheet(wb, wsMap, "Dispatch Mapping");
        }
    }

    // 4. WAREHOUSE SKU DISPATCH SHEET
    if ((exportType === 'all' || exportType === 'wh') && currentAllocData && currentAllocData.warehouses) {
        const whRows = [];
        currentAllocData.warehouses.forEach(wh => {
            (wh.skus || []).forEach(sku => {
                whRows.push({
                    'Warehouse': wh.warehouse || '',
                    'SKU Group': sku.sku_group || '',
                    'Fit': sku.fit || '',
                    'Option Type': sku.option_type || '',
                    'Initial WH Inventory': sku.initial_wh_inv || 0,
                    'Allocated Qty': sku.allocated_qty || 0,
                    'Residual WH Inventory': sku.residual_wh_inv || 0
                });
            });
        });
        if (whRows.length > 0) {
            const wsWH = XLSX.utils.json_to_sheet(whRows);
            XLSX.utils.book_append_sheet(wb, wsWH, "Warehouse Dispatch");
        }
    }

    // 5. TODAY ELIGIBLE STORES SHEET
    if (exportType === 'all' && typeof window.ELIGIBLE_STORES !== 'undefined' && window.ELIGIBLE_STORES.length > 0) {
        const eligibleRows = window.ELIGIBLE_STORES.map(e => ({
            'Branch Code': e.branch_code || '',
            'Store Name': e.store_name || '',
            'Scheduled Day': e.scheduled_day || '',
            'Has Override': e.has_override || ''
        }));
        const wsEligible = XLSX.utils.json_to_sheet(eligibleRows);
        XLSX.utils.book_append_sheet(wb, wsEligible, "Eligible Stores");
    }

    if (wb.SheetNames.length === 0) {
        alert('No data available to export.');
        return;
    }

    XLSX.writeFile(wb, fileName);
}

function fallbackExportCSV(dataRows, filename) {
    if (!dataRows || !dataRows.length) return;
    const headers = Object.keys(dataRows[0]);
    const csvLines = [headers.join(',')];
    dataRows.forEach(row => {
        const values = headers.map(h => {
            let val = row[h] === null || row[h] === undefined ? '' : String(row[h]);
            val = val.replace(/"/g, '""');
            if (val.includes(',') || val.includes('"') || val.includes('\n')) {
                val = `"${val}"`;
            }
            return val;
        });
        csvLines.push(values.join(','));
    });
    const blob = new Blob([csvLines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
}

document.addEventListener('DOMContentLoaded', () => {
    init();
    const btnExportExcel = document.getElementById('btn-export-excel');
    if (btnExportExcel) {
        btnExportExcel.addEventListener('click', () => exportDashboardToExcel('all'));
    }
    const btnExportAlloc = document.getElementById('btn-export-alloc');
    if (btnExportAlloc) {
        btnExportAlloc.addEventListener('click', () => exportDashboardToExcel('alloc'));
    }
    const btnExportMapping = document.getElementById('btn-export-mapping');
    if (btnExportMapping) {
        btnExportMapping.addEventListener('click', () => exportDashboardToExcel('mapping'));
    }
});
