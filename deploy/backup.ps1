param(
    [string]$Destination = 'data/backups',
    [string]$ComposeFile = 'compose.yaml',
    [string]$EnvironmentFile = '.env',
    [string]$Project = '',
    [string]$Service = 'postgres'
)

$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $taskRoot
$taskCompose = (Resolve-Path -LiteralPath $ComposeFile).Path
$taskEnvironment = (Resolve-Path -LiteralPath $EnvironmentFile).Path
$taskComposeArguments = @('compose', '--file', $taskCompose, '--env-file', $taskEnvironment)
if ($Project) {
    $taskComposeArguments += @('--project-name', $Project)
}

function Invoke-BackupCompose {
    param([string[]]$Arguments)
    & docker @taskComposeArguments @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Docker operation failed (exit $LASTEXITCODE). Backup is incomplete."
    }
}

$taskStamp = [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss')
$taskId = [Guid]::NewGuid().ToString('N')
$taskFolder = Join-Path $Destination "$taskStamp-$taskId"
$taskContainerDump = "/tmp/shopbot-backup-$taskId.dump"
New-Item -ItemType Directory -Path $taskFolder -ErrorAction Stop | Out-Null
$taskFolder = (Resolve-Path -LiteralPath $taskFolder).Path
try {
    # Write the binary archive inside the container: PowerShell 5 redirection corrupts it.
    Invoke-BackupCompose -Arguments @(
        'exec', '-T', $Service, 'pg_dump', '-U', 'postgres', '-d', 'playerok',
        '--format=custom', '--file', $taskContainerDump
    )
    Invoke-BackupCompose -Arguments @(
        'exec', '-T', $Service, 'pg_restore', '--list', $taskContainerDump
    ) | Out-Null
    Invoke-BackupCompose -Arguments @(
        'cp', "${Service}:$taskContainerDump", (Join-Path $taskFolder 'database.dump')
    )
    if ((Get-Item -LiteralPath (Join-Path $taskFolder 'database.dump')).Length -eq 0) {
        throw 'Database archive is empty. Backup is incomplete.'
    }
    Copy-Item -LiteralPath $taskEnvironment -Destination (Join-Path $taskFolder 'config.env')
    @{
        completed_at_utc = [DateTime]::UtcNow.ToString('o')
        database = 'playerok'
        format = 'pg_dump custom'
        config = 'config.env'
    } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskFolder 'complete.json') -Encoding UTF8
    Write-Host "Backup complete: $taskFolder"
    Write-Host 'Keep this folder private: config.env contains credentials and the inventory key.'
} finally {
    # Only the unique temporary dump created by this invocation is removed.
    & docker @taskComposeArguments exec -T $Service rm -f -- $taskContainerDump
    if ($LASTEXITCODE -ne 0) {
        Write-Warning 'Could not remove the temporary dump inside the container.'
    }
}
