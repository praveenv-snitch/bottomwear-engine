import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const [bundlePath, outputDirectory] = process.argv.slice(2);
if (!bundlePath || !outputDirectory) {
  throw new Error("Usage: node build_v2_workbooks.mjs <bundle.json> <output-directory>");
}

const bundle = JSON.parse(await fs.readFile(bundlePath, "utf8"));
await fs.mkdir(outputDirectory, { recursive: true });

const sheetNames = {
  run_metadata: "Run Metadata", source_audit: "Source Audit", allocation_overview: "V2 Overview",
  store_reconciliation: "Store Reconciliation", need_components: "Need Components",
  need_comparison: "Need V1 vs V2", allocation_options: "Option Allocations",
  allocation_units: "Size Facility Detail", colour_scorecard: "Colour Scorecard",
  depth_fallback_audit: "Depth Fallback", unfulfilled_need: "Unfulfilment Reasons",
  candidate_evaluations: "Decision Events", filter_audit: "Exclusion Audit",
  flagged_issues: "Flagged Issues", unmapped_fit_corrections: "Unmapped Fits",
  stock_ledger_start: "Starting Stock", stock_ledger_end: "Ending Stock",
  stock_conservation: "Stock Reconciliation", wms_mapping: "WMS Feasible Mapping",
  wms_blocked: "WMS Blocked Rows", validation_results: "Validation Results",
  strategy_comparison: "Strategy Comparison", config_validation: "Config Validation",
  schema_validation: "Schema Validation", priority: "Store Priority", size_ratio: "Size Ratios",
  warehouse_dim: "Warehouse Rules", sku_dim: "SKU Dimension", store_dim: "Store Dimension",
};

const excelColumn = (n) => {
  let s = "";
  while (n > 0) { n -= 1; s = String.fromCharCode(65 + (n % 26)) + s; n = Math.floor(n / 26); }
  return s;
};

function addDatasetSheet(workbook, key, data) {
  const name = (sheetNames[key] || key.replaceAll("_", " ").replace(/\b\w/g, c => c.toUpperCase())).slice(0, 31);
  const sheet = workbook.worksheets.add(name);
  sheet.showGridLines = false;
  const columns = data.columns || [];
  const rows = data.rows || [];
  if (!columns.length) {
    sheet.getRange("A1:B3").values = [[name, ""], ["Status", "No rows generated"], ["Dataset key", key]];
    sheet.getRange("A1:B1").format = { fill: "#17365D", font: { bold: true, color: "#FFFFFF", size: 14 } };
    sheet.getRange("A1:B3").format.columnWidth = 24;
    return sheet;
  }
  const matrix = [columns, ...rows.map(row => row.map(value => value ?? null))];
  const endCol = excelColumn(columns.length);
  const endRow = matrix.length;
  sheet.getRange(`A1:${endCol}${endRow}`).values = matrix;
  sheet.getRange(`A1:${endCol}1`).format = {
    fill: "#17365D", font: { bold: true, color: "#FFFFFF" },
    borders: { preset: "outside", style: "thin", color: "#0D223D" }, wrapText: true,
  };
  if (rows.length) {
    const tableName = `T_${key.replace(/[^A-Za-z0-9]/g, "_").slice(0, 50)}`;
    const table = sheet.tables.add(`A1:${endCol}${endRow}`, true, tableName);
    table.style = "TableStyleMedium2";
    table.showFilterButton = true;
    const statusIndex = columns.findIndex(c => ["STATUS", "RUN_STATUS", "WMS_STATUS", "FULFILMENT_STATUS"].includes(String(c)));
    if (statusIndex >= 0) {
      const statusRange = sheet.getRange(`${excelColumn(statusIndex + 1)}2:${excelColumn(statusIndex + 1)}${endRow}`);
      statusRange.conditionalFormats.add("containsText", { text: "PASS", format: { fill: "#E2F0D9", font: { color: "#006100" } } });
      statusRange.conditionalFormats.add("containsText", { text: "FAIL", format: { fill: "#FCE4D6", font: { color: "#9C0006" } } });
      statusRange.conditionalFormats.add("containsText", { text: "BLOCK", format: { fill: "#F4CCCC", font: { color: "#9C0006" } } });
      statusRange.conditionalFormats.add("containsText", { text: "WARN", format: { fill: "#FFF2CC", font: { color: "#9C6500" } } });
    }
  }
  sheet.freezePanes.freezeRows(1);
  const used = sheet.getRange(`A1:${endCol}${endRow}`);
  used.format.autofitColumns();
  used.format.autofitRows();
  for (let i = 1; i <= columns.length; i++) {
    const col = sheet.getRange(`${excelColumn(i)}1:${excelColumn(i)}${endRow}`);
    const header = String(columns[i - 1]);
    if (header.match(/^CHECK$|DETAIL|REASON|CONFIG|TIMESTAMP|(^|_)TS($|_)|(^|_)DATE($|_)|HASH|EVENT|RAW_|CORRECTION/)) col.format.columnWidth = header === "DETAIL" ? 60 : 42;
    else col.format.columnWidth = Math.min(30, Math.max(header.length + 2, 12, col.format.columnWidth || 12));
    if (header.match(/PCT|MIX|VARIANCE/)) col.format.numberFormat = "0.0%";
    if (header.match(/(^|_)(DATE|TS|TIMESTAMP)($|_)/)) col.format.numberFormat = "yyyy-mm-dd hh:mm:ss";
  }
  return sheet;
}

const workbook = Workbook.create();
const orderedKeys = Object.keys(sheetNames).filter(k => bundle[k]).concat(Object.keys(bundle).filter(k => !sheetNames[k]));
for (const key of orderedKeys) addDatasetSheet(workbook, key, bundle[key]);
const outputPath = path.join(outputDirectory, "Bottomwear_Allocation_V2_Audit.xlsx");
const output = await SpreadsheetFile.exportXlsx(workbook);
await output.save(outputPath);

async function exportLegacyWorkbook(filename, datasets) {
  const wb = Workbook.create();
  for (const [key, data] of datasets) addDatasetSheet(wb, key, data);
  const blob = await SpreadsheetFile.exportXlsx(wb);
  await blob.save(path.join(outputDirectory, filename));
}

const unitData = bundle.allocation_units || { columns: [], rows: [] };
const unitIndex = Object.fromEntries(unitData.columns.map((c, i) => [c, i]));
const whGroups = new Map();
for (const row of unitData.rows) {
  const wh = row[unitIndex.WAREHOUSE_LOCATION];
  const sku = row[unitIndex.SKU_GROUP];
  const size = row[unitIndex.SIZE];
  const qty = Number(row[unitIndex.ALLOCATED_QTY] || 0);
  const key = `${wh}\u0000${sku}`;
  if (!whGroups.has(key)) whGroups.set(key, { wh, sku, XS: 0, S: 0, M: 0, L: 0, XL: 0, XXL: 0 });
  whGroups.get(key)[size] += qty;
}
const warehouseDatasets = [];
for (const wh of [...new Set([...whGroups.values()].map(x => x.wh))].sort()) {
  const columns = ["SKU_GROUP", "UNITS_XS", "UNITS_S", "UNITS_M", "UNITS_L", "UNITS_XL", "UNITS_XXL", "TOTAL_UNITS"];
  const rows = [...whGroups.values()].filter(x => x.wh === wh).sort((a, b) => a.sku.localeCompare(b.sku)).map(x =>
    [x.sku, x.XS, x.S, x.M, x.L, x.XL, x.XXL, x.XS + x.S + x.M + x.L + x.XL + x.XXL]);
  warehouseDatasets.push([`Legacy ${wh}`.slice(0, 31), { columns, rows }]);
}
if (!warehouseDatasets.length) warehouseDatasets.push(["Legacy Warehouse", { columns: [], rows: [] }]);
await exportLegacyWorkbook("sku_allocation_by_warehouse.xlsx", warehouseDatasets);
await exportLegacyWorkbook("store_allocation_splits.xlsx", [["Legacy Store Splits", bundle.legacy_store_splits || { columns: [], rows: [] }]]);
const metadata = bundle.run_metadata || { columns: [], rows: [] };
const metadataIndex = Object.fromEntries(metadata.columns.map((c, i) => [c, i]));
const runAsOf = metadata.rows.length ? String(metadata.rows[0][metadataIndex.RUN_AS_OF_TS] || "") : "";
const parsedRunDate = new Date(runAsOf);
const mappingDate = Number.isNaN(parsedRunDate.getTime())
  ? "undated"
  : `${String(parsedRunDate.getDate()).padStart(2, "0")}-${String(parsedRunDate.getMonth() + 1).padStart(2, "0")}-${String(parsedRunDate.getFullYear()).slice(-2)}`;
// The workbook label is the jeans operational contract and stays "Denims_" unless a
// non-jeans run explicitly overrides it; run_metadata carries no category field, and
// adding one would move an emitted jeans dataset hash.
const workbookLabel = process.env.BOTTOMWEAR_WORKBOOK_LABEL || "Denims_";
await exportLegacyWorkbook(`Store wise mapping - ${workbookLabel} - ${mappingDate}.xlsx`, [["Legacy Mapping", bundle.legacy_mapping || { columns: [], rows: [] }]]);

const verification = await workbook.inspect({ kind: "sheet,table", maxChars: 12000, tableMaxRows: 3, tableMaxCols: 8 });
await fs.writeFile(path.join(outputDirectory, "workbook_inspection.ndjson"), verification.ndjson, "utf8");
const errorScan = await workbook.inspect({ kind: "match", searchTerm: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A|#NUM!|#NULL!|#SPILL!|#CALC!", options: { useRegex: true, maxResults: 300 }, summary: "final formula error scan" });
await fs.writeFile(path.join(outputDirectory, "workbook_formula_errors.ndjson"), errorScan.ndjson, "utf8");
const previewDirectory = path.join(outputDirectory, "workbook_previews");
if (process.env.BOTTOMWEAR_RENDER_WORKBOOK_PREVIEWS === "true") {
  await fs.mkdir(previewDirectory, { recursive: true });
  for (const sheet of workbook.worksheets.items) {
    const preview = await workbook.render({ sheetName: sheet.name, autoCrop: "all", scale: 1, format: "png" });
    await fs.writeFile(path.join(previewDirectory, `${sheet.name.replace(/[^A-Za-z0-9_-]/g, "_")}.png`), new Uint8Array(await preview.arrayBuffer()));
  }
}
console.log(JSON.stringify({ outputPath, sheetCount: workbook.worksheets.items.length, legacyWorkbookCount: 3,
  previewDirectory: process.env.BOTTOMWEAR_RENDER_WORKBOOK_PREVIEWS === "true" ? previewDirectory : null }));
