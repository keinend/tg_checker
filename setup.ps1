$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'runtime.ps1')

$environment = Join-Path $PSScriptRoot '.venv'
$environmentPython = Join-Path $environment 'Scripts\python.exe'

function Test-PythonVersion([string] $Executable, [string[]] $Options = @()) {
    # Windows may expose a Microsoft Store alias even when Python is absent.
    $ErrorActionPreference = 'Continue'
    & $Executable @Options -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>$null
    return $LASTEXITCODE -eq 0
}

if (-not (Test-Path -LiteralPath $environmentPython)) {
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    $systemPython = Get-Command python.exe -ErrorAction SilentlyContinue
    $python = $null
    $pythonArguments = @()

    if ($launcher -and (Test-PythonVersion $launcher.Source @('-3'))) {
        $python = $launcher.Source
        $pythonArguments = @('-3')
    }
    if (-not $python -and $systemPython -and (Test-PythonVersion $systemPython.Source)) {
        $python = $systemPython.Source
    }
    if (-not $python) { $python = Find-CodexPython }
    if (-not $python) { throw 'Install Python 3.10 or later and run setup again.' }

    & $python @pythonArguments -m venv $environment
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
}

$codexPython = Get-ProjectPython
if (-not (Test-PythonVersion $environmentPython)) {
    if ($codexPython -eq $environmentPython) {
        throw 'The existing .venv cannot run Python 3.10 or later. Rename it and run setup again.'
    }
    & $codexPython -m venv --upgrade $environment
    if ($LASTEXITCODE -ne 0) { throw 'Could not update the Python environment.' }
}

$requirements = Join-Path $PSScriptRoot 'requirements.txt'
& $environmentPython -m pip --disable-pip-version-check install -r $requirements
if ($LASTEXITCODE -ne 0) { throw 'Could not install Python dependencies.' }

$config = Join-Path $PSScriptRoot '.env'
if (-not (Test-Path -LiteralPath $config)) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot '.env.example') -Destination $config
    Write-Host 'Created .env. Fill in your Telegram credentials before the first sign-in.'
}
