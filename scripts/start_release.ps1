[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-z0-9][a-z0-9-]{2,63}$')][string]$Release,
    [string]$DataDir = '.hive/local',
    [string]$BindAddress = '127.0.0.1',
    [ValidateRange(1,65535)][int]$Port = 8000,
    [switch]$NoWorkers
)
$ErrorActionPreference = 'Stop'
$workspaceRoot = Split-Path -Parent $PSScriptRoot
$releaseRoot = Join-Path $workspaceRoot ".hive/releases/$Release"
$releaseRoot = (Resolve-Path -LiteralPath $releaseRoot).Path
$releaseManifest = Get-Content -LiteralPath (Join-Path $releaseRoot 'release.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($releaseManifest.release -ne $Release) { throw 'Release identity does not match its manifest.' }
foreach ($releaseFile in $releaseManifest.files.PSObject.Properties) {
    $releaseFilePath = [IO.Path]::GetFullPath((Join-Path $releaseRoot $releaseFile.Name))
    if (-not $releaseFilePath.StartsWith(($releaseRoot + [IO.Path]::DirectorySeparatorChar),[StringComparison]::OrdinalIgnoreCase)) { throw 'Manifest file escapes release directory.' }
    if (-not (Test-Path -LiteralPath $releaseFilePath -PathType Leaf)) { throw "Release file is missing: $($releaseFile.Name)" }
    $releaseFileHash = (Get-FileHash -LiteralPath $releaseFilePath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($releaseFileHash -ne $releaseFile.Value) { throw "Release file changed: $($releaseFile.Name)" }
}
$runtimeDataPath = if ([IO.Path]::IsPathRooted($DataDir)) { $DataDir } else { Join-Path $workspaceRoot $DataDir }
$runtimeDataPath = (Resolve-Path -LiteralPath $runtimeDataPath).Path
if (-not (Test-Path -LiteralPath (Join-Path $runtimeDataPath 'hive.db')) -and [string]::IsNullOrWhiteSpace($env:HIVE_DATABASE_URL)) { throw 'An existing database is required; this script never initializes a new workspace.' }
& (Join-Path $workspaceRoot '.venv/Scripts/python.exe') (Join-Path $workspaceRoot 'scripts/check_release_compatibility.py') --manifest (Join-Path $releaseRoot 'release.json') --data-dir $runtimeDataPath
if ($LASTEXITCODE -ne 0) { throw 'Release/database compatibility check failed; the service was not started.' }
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { throw "Port $Port is already in use. Stop only the verified existing service before switching release." }
$runtimeStamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$runtimeStdout = Join-Path $runtimeDataPath "release-$runtimeStamp.stdout.log"
$runtimeStderr = Join-Path $runtimeDataPath "release-$runtimeStamp.stderr.log"
$runtimeLauncher = Join-Path $releaseRoot 'start_runtime.py'
$runtimeArguments = @(('"' + $runtimeLauncher + '"'),'serve','--host',$BindAddress,'--port',"$Port",'--data-dir',('"' + $runtimeDataPath + '"'))
if ($NoWorkers) { $runtimeArguments += '--no-workers' }
$runtimeProcess = Start-Process -FilePath (Join-Path $workspaceRoot '.venv/Scripts/python.exe') -ArgumentList $runtimeArguments -WorkingDirectory $workspaceRoot -WindowStyle Hidden -RedirectStandardOutput $runtimeStdout -RedirectStandardError $runtimeStderr -PassThru
$runtimeHealth = $null
for ($runtimeAttempt = 0; $runtimeAttempt -lt 40; $runtimeAttempt++) {
    try {
        $runtimeHealth = Invoke-RestMethod "http://127.0.0.1:$Port/api/health" -TimeoutSec 1
        if ($runtimeHealth.status -eq 'ok' -and $runtimeHealth.release -eq $Release) { break }
    } catch { $runtimeHealth = $null }
    if ($runtimeProcess.HasExited) { throw "Release process exited. Check $runtimeStderr" }
    Start-Sleep -Milliseconds 500
}
if (-not $runtimeHealth -or $runtimeHealth.release -ne $Release) { throw "Release did not become healthy. Check $runtimeStderr" }
$runtimeListener = Get-NetTCPConnection -LocalPort $Port -State Listen | Select-Object -First 1
$runtimeControl = @{data_dir=$runtimeDataPath;wrapper_pid=$runtimeProcess.Id;server_pid=$runtimeListener.OwningProcess;stdout=$runtimeStdout;stderr=$runtimeStderr;release=$Release;release_root=$releaseRoot;enterprise_entry="http://127.0.0.1:$Port/enterprise"}
$runtimeControlDir = Join-Path $workspaceRoot '.hive/deployment-control'
New-Item -ItemType Directory -Path $runtimeControlDir -Force | Out-Null
$runtimeControlName = if ($Port -eq 8000) { 'current-server.json' } else { "server-$Port.json" }
$runtimeControl | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runtimeControlDir $runtimeControlName) -Encoding UTF8
$runtimeControl | ConvertTo-Json
