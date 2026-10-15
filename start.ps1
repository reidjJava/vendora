param([ValidateSet('all', 'telegram', 'playerok', 'miniapp')][string]$Module = 'all')

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $taskPython)) {
    throw 'Сначала создайте .venv и установите зависимости по README.md'
}
if ($Module -eq 'all') {
    & $taskPython -m shopbot run
} else {
    & $taskPython -m shopbot "run-$Module"
}
exit $LASTEXITCODE

