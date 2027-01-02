[CmdletBinding()]
param(
    [string]$BindAddress = '127.0.0.1',
    [ValidateRange(1, 65535)][int]$Port = 8000,
    [string]$DataDir = $(if ($env:HIVE_DATA_DIR) { $env:HIVE_DATA_DIR } else { '.hive/local' }),
    [switch]$NoWorkers,
    [switch]$RebuildWeb
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$projectDirectory = Split-Path -Parent $PSScriptRoot

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Executable failed with exit code $LASTEXITCODE."
    }
}

Push-Location $projectDirectory
try {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw 'uv is required. Install uv and rerun this script.'
    }
    $env:HIVE_WEB_DIR = Join-Path $projectDirectory 'web/dist'
    $env:HIVE_CONSOLE_DIR = Join-Path $projectDirectory 'console/dist-hive'
    $buildArguments = @('run', '--frozen', 'python', 'scripts/build_ui.py')
    if (-not $RebuildWeb) { $buildArguments += '--if-needed' }
    Invoke-Checked 'uv' $buildArguments
    $hiveArguments = @('run', '--frozen', 'hive', 'serve', '--host', $BindAddress, '--port', "$Port", '--data-dir', $DataDir)
    if ($NoWorkers) { $hiveArguments += '--no-workers' }
    Invoke-Checked 'uv' $hiveArguments
}
finally {
    Pop-Location
}
