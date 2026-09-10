param(
    [ValidateSet("SNOWFLAKE", "SNAPSHOT", "SYNTHETIC")]
    [string]$InputMode = "SNOWFLAKE",
    [string]$ConfigPath = "$PSScriptRoot\snowflake_config.json",
    [string]$SnapshotDir = "$PSScriptRoot\frozen_snapshots\validation-current",
    [string]$OutputDir = "$PSScriptRoot\outputs\validation-current",
    [string]$V1ExpectedMetricsPath = "",
    [switch]$RunOptimizerShadow,
    [switch]$BuildWorkbook
)

$ErrorActionPreference = "Stop"
$env:BOTTOMWEAR_INPUT_MODE = $InputMode
$env:BOTTOMWEAR_SNAPSHOT_DIR = $SnapshotDir
$env:BOTTOMWEAR_OUTPUT_DIR = $OutputDir
$env:BOTTOMWEAR_RUN_OPTIMIZER_SHADOW = if ($RunOptimizerShadow) { "true" } else { "false" }
$env:BOTTOMWEAR_BUILD_WORKBOOK = if ($BuildWorkbook) { "true" } else { "false" }
if ($InputMode -eq "SNOWFLAKE") {
    if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
        throw "Create snowflake_config.json from snowflake_config.example.json before running Snowflake mode."
    }
    $env:BOTTOMWEAR_SNOWFLAKE_CONFIG = (Resolve-Path -LiteralPath $ConfigPath).Path
}
if ($V1ExpectedMetricsPath) {
    $env:V1_EXPECTED_METRICS_JSON = (Resolve-Path -LiteralPath $V1ExpectedMetricsPath).Path
} else {
    Remove-Item Env:V1_EXPECTED_METRICS_JSON -ErrorAction SilentlyContinue
}

$python = "C:\Users\Yash\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { $python = "python" }
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
Push-Location $PSScriptRoot
try {
    & $python "$PSScriptRoot\execute_notebook.py" "$PSScriptRoot\Bottomwear_Allocation_V2_Validation.ipynb" "$OutputDir\Bottomwear_Allocation_V2_Validation.executed.ipynb"
} finally {
    Pop-Location
}
if ($LASTEXITCODE -ne 0) { throw "Validation notebook failed with exit code $LASTEXITCODE. No retry was attempted." }
