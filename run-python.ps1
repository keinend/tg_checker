$ErrorActionPreference = 'Stop'
$pythonArguments = $args
if (-not $pythonArguments) { throw 'Pass a Python script or Python arguments.' }
. (Join-Path $PSScriptRoot 'runtime.ps1')
$env:PYTHONPATH = Join-Path $PSScriptRoot '.venv\Lib\site-packages'
$python = Get-ProjectPython
& $python @pythonArguments
exit $LASTEXITCODE
