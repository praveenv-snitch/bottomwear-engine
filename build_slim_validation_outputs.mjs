import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";

const [bundlePath, outputDirectory] = process.argv.slice(2);
if (!bundlePath || !outputDirectory) {
  throw new Error("Usage: node build_slim_validation_outputs.mjs <bundle.json> <output-directory>");
}

const bundle = JSON.parse(await fs.readFile(bundlePath, "utf8"));
await fs.mkdir(outputDirectory, { recursive: true });

const excelColumn = (n) => {
  let s = "";
  while (n > 0) {
    n -= 1;
    s = String.fromCharCode(65 + (n % 26)) + s;
    n = Math.floor(n / 26);
  }
  return s;
};

const tableFromBundle = (key) => {
  const data = bundle[key] || { columns: [], rows: [] };
  return { columns: data.columns || [], rows: data.rows || [] };
};

const idx = (columns, name) => columns.indexOf(name);

function filterRows(table, predicate) {
  return { columns: table.columns, rows: table.rows.filter((row) => predicate(Object.fromEntries(table.columns.map((c, i) => [c, row[i]])))) };
}

function pickColumns(table, wanted) {
  const positions = wanted.map((name) => idx(table.columns, name)).filter((i) => i >= 0);
  return {
    columns: positions.map((i) => table.columns[i]),
    rows: table.rows.map((row) => positions.map((i) => row[i] ?? null)),
  };
}

function toCsv(table) {
  const escape = (value) => {
    if (value === null || value === undefined) return "";
    const text = String(value);
    return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
  };
  return [table.columns, ...table.rows].map((row) => row.map(escape).join(",")).join("\r\n") + "\r\n";
}

function addSheet(workbook, sheetName, table) {
  const sheet = workbook.worksheets.add(sheetName.slice(0, 31));
  sheet.showGridLines = false;
  const columns = table.columns || [];
  const rows = table.rows || [];
  if (!columns.length) {
    sheet.getRange("A1:B2").values = [[sheetName, ""], ["Rows", 0]];
    sheet.getRange("A1:B1").format = { font: { bold: true, color: "#FFFFFF" }, fill: "#1F4E78" };
    return sheet;
  }
  const matrix = [columns, ...rows.map((row) => row.map((value) => value ?? null))];
  const endCol = excelColumn(columns.length);
  const endRow = matrix.length;
  sheet.getRange(`A1:${endCol}${endRow}`).values = matrix;
  sheet.getRange(`A1:${endCol}1`).format = {
    fill: "#1F4E78",
    font: { bold: true, color: "#FFFFFF" },
    wrapText: true,
  };
  if (rows.length) {
    const tableName = `T_${sheetName.replace(/[^A-Za-z0-9]/g, "_").slice(0, 40)}`;
    const excelTable = sheet.tables.add(`A1:${endCol}${endRow}`, true, tableName);
    excelTable.style = "TableStyleMedium2";
    excelTable.showFilterButton = true;
  }
  sheet.freezePanes.freezeRows(1);
  sheet.getRange(`A1:${endCol}${endRow}`).format.autofitColumns();
  sheet.getRange(`A1:${endCol}${endRow}`).format.autofitRows();
  columns.forEach((column, i) => {
    const col = sheet.getRange(`${excelColumn(i + 1)}1:${excelColumn(i + 1)}${endRow}`);
    if (/PCT|MIX|VARIANCE|TARGET/i.test(column)) col.format.numberFormat = "0.0%";
    if (/UNITS|OPTIONS|COUNT|SECONDS|QTY|DEPTH|ROW/i.test(column)) col.format.numberFormat = "#,##0";
    if (/DETAIL|REASON|CONFIG|HASH|SOURCE_VALUE/i.test(column)) col.format.columnWidth = 44;
    else col.format.columnWidth = Math.min(28, Math.max(12, String(column).length + 2));
  });
  return sheet;
}

const strategy = tableFromBundle("strategy_run_summary");
const strategyComparison = pickColumns(tableFromBundle("strategy_comparison"), [
  "STRATEGY", "BRANCH_CODE", "FIT", "NEED_OPTIONS", "ALLOCATED_OPTIONS", "ALLOCATED_UNITS",
  "UNFILLED_OPTIONS", "WMS_FEASIBLE_UNITS", "WMS_FEASIBLE_PCT", "COLOUR_FAMILIES_WITHIN_RANGE",
  "COLOUR_DISTANCE_TO_TARGET", "CLUSTER", "TARGET_RANK",
]);
const validation = tableFromBundle("validation_results");
const failedChecks = filterRows(validation, (row) => row.STATUS === "FAIL");
const colour = pickColumns(tableFromBundle("colour_scorecard"), [
  "BRANCH_CODE", "NORMALIZED_COLOUR", "START_UNITS", "TARGET_PCT", "LOWER_PCT", "UPPER_PCT",
  "ALLOCATED_UNITS", "POST_ALLOCATION_PCT", "VARIANCE_TO_TARGET", "STATUS", "MISS_REASON",
]);
const sourceMappings = tableFromBundle("source_override_audit");
const wmsBlocked = tableFromBundle("wms_blocked");
const wmsSummary = {
  columns: ["METRIC", "VALUE"],
  rows: [
    ["WMS blocked rows", wmsBlocked.rows.length],
    ["WMS blocked units", wmsBlocked.rows.reduce((sum, row) => sum + Number(row[idx(wmsBlocked.columns, "BLOCKED_QTY")] || 0), 0)],
  ],
};
const colourUse = {
  columns: ["ITEM", "VALUE"],
  rows: [
    ["Color guardrail used", "Yes"],
    ["Optimizer shadow used", "No"],
    ["Meaning", "V2 heuristic used color scoring as a guardrail; the optional global optimizer was not run."],
  ],
};

const outputs = [
  ["Overview", strategy],
  ["Strategy Comparison", strategyComparison],
  ["Failed Checks", failedChecks],
  ["Validation Checks", validation],
  ["Color Use", colourUse],
  ["Color Mix Status", colour],
  ["Source Mappings", sourceMappings],
  ["WMS Block Check", wmsSummary],
];

const csvOnlyOutputs = [
  ["v2_allocation_options", tableFromBundle("allocation_options")],
  ["v2_allocation_units", tableFromBundle("allocation_units")],
  ["v2_wms_feasible_mapping", tableFromBundle("wms_mapping")],
  ["v2_unfulfilled_need", tableFromBundle("unfulfilled_need")],
  ["v2_need_comparison", tableFromBundle("need_comparison")],
];

const workbook = Workbook.create();
for (const [name, table] of outputs) addSheet(workbook, name, table);

for (const [name, table] of outputs) {
  const fileName = name.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "") + ".csv";
  await fs.writeFile(path.join(outputDirectory, fileName), toCsv(table), "utf8");
}
for (const [name, table] of csvOnlyOutputs) {
  await fs.writeFile(path.join(outputDirectory, `${name}.csv`), toCsv(table), "utf8");
}

const xlsxPath = path.join(outputDirectory, "Slim_Validation_Comparison.xlsx");
const preview = await workbook.render({ sheetName: "Overview", autoCrop: "all", scale: 1, format: "png" });
await fs.writeFile(path.join(outputDirectory, "overview_preview.png"), new Uint8Array(await preview.arrayBuffer()));
const output = await SpreadsheetFile.exportXlsx(workbook);
await output.save(xlsxPath);
console.log(JSON.stringify({ xlsxPath, outputDirectory, sheets: outputs.map(([name]) => name) }, null, 2));
