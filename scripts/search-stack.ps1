[CmdletBinding()]
param(
    [ValidateSet('Start','Stop','Status','Test')][string]$Action = 'Status',
    [string]$Owner,
    [string]$DataDir = '.hive/local',
    [switch]$Lightweight
)
$ErrorActionPreference = 'Stop'
$projectDirectory = Split-Path -Parent $PSScriptRoot
$dockerCandidates = @(
    (Join-Path $env:LOCALAPPDATA 'Programs/DockerDesktop/resources/bin'),
    'C:/Program Files/Docker/Docker/resources/bin'
)
foreach ($candidate in $dockerCandidates) {
    if (Test-Path -LiteralPath (Join-Path $candidate 'docker.exe')) { $env:Path = "$candidate;$env:Path"; break }
}
function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable exited with code $LASTEXITCODE" }
}
Push-Location $projectDirectory
try {
    $python = Join-Path $projectDirectory '.venv/Scripts/python.exe'
    $env:PYTHONUTF8 = '1'
    $searchCompose = @('compose','--env-file','.hive/integrations/search-stack/.env','-f','integrations/search/compose.yaml')
    $firecrawlCompose = @('compose','-p','hive-firecrawl','-f','.hive/integrations/firecrawl/docker-compose.yaml','-f','integrations/search/firecrawl.override.yaml')
    switch ($Action) {
        'Start' {
            Invoke-Checked $python @('scripts/search_stack.py','configure','--data-dir',$DataDir)
            Invoke-Checked 'docker' ($searchCompose + @('up','-d'))
            if (-not $Lightweight) { Invoke-Checked 'docker' ($firecrawlCompose + @('up','-d','--no-build','api')) }
            Invoke-Checked $python @('scripts/search_stack.py','start')
        }
        'Stop' {
            Invoke-Checked $python @('scripts/search_stack.py','stop')
            Invoke-Checked 'docker' ($searchCompose + @('stop'))
            if (-not $Lightweight) { Invoke-Checked 'docker' ($firecrawlCompose + @('stop')) }
        }
        'Test' {
            if (-not $Owner) { throw 'Test requires -Owner USER_ID' }
            Invoke-Checked $python @('scripts/check_search_stack.py','--owner',$Owner,'--data-dir',$DataDir)
        }
        'Status' { Invoke-Checked $python @('scripts/search_stack.py','status') }
    }
}
finally { Pop-Location }
