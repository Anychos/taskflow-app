param(
    [Parameter(Mandatory)]
    [ValidateSet('generate-corpus', 'generate-dataset', 'validate-dataset', 'seed-knowledge-base',
                 'index-knowledge-base', 'rebuild-index', 'check-ai-health', 'reset-ai-lab')]
    [string]$Command,
    [int]$Seed = 42,
    [int]$WaitSeconds = 0,
    [string]$ConfigurationId,
    [switch]$Accounts,
    [switch]$ConfirmReset
)

$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $containerOutput = '/home/taskflow/ai-artifacts'
    $cliArgs = @($Command, '--seed', $Seed, '--output', $containerOutput)
    if ($WaitSeconds -gt 0) { $cliArgs += @('--wait', $WaitSeconds) }
    if ($ConfigurationId) { $cliArgs += @('--configuration-id', $ConfigurationId) }
    if ($Accounts) { $cliArgs += '--accounts' }
    if ($ConfirmReset) { $cliArgs += '--confirm-local-reset' }

    docker compose exec -T backend python -m app.ai.cli @cliArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if ($Command -in @('generate-corpus', 'generate-dataset') -or ($Command -eq 'seed-knowledge-base' -and $Accounts)) {
        $container = docker compose ps -q backend
        if (!$container) { throw 'Backend TaskFlow недоступен.' }
        $folder = Join-Path (Get-Location) 'ai-artifacts'
        New-Item -ItemType Directory -Force $folder | Out-Null
        docker cp "${container}:${containerOutput}/." $folder
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
} finally {
    Pop-Location
}
