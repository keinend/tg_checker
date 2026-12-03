function Find-CodexPython([switch] $Windowless) {
    $name = if ($Windowless) { 'pythonw.exe' } else { 'python.exe' }
    $packages = @(Get-AppxPackage -Name 'OpenAI.CodexPrimaryRuntime*' -ErrorAction SilentlyContinue |
        Sort-Object Version -Descending)
    foreach ($package in $packages) {
        $candidate = Join-Path $package.InstallLocation "dependencies\python\$name"
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
}

function Get-ProjectPython([switch] $Windowless) {
    $name = if ($Windowless) { 'pythonw.exe' } else { 'python.exe' }
    $configuration = Join-Path $PSScriptRoot '.venv\pyvenv.cfg'
    # A Codex app update can replace the runtime used to create its virtual environment.
    if ((Test-Path -LiteralPath $configuration) -and
        (Select-String -LiteralPath $configuration -Pattern '^home\s*=.*CodexPrimaryRuntime' -Quiet)) {
        $codexPython = Find-CodexPython -Windowless:$Windowless
        if ($codexPython) { return $codexPython }
    }
    $fallback = Join-Path $PSScriptRoot ".venv\Scripts\$name"
    if (Test-Path -LiteralPath $fallback) { return $fallback }
    throw 'Run setup.ps1 to prepare the Python environment.'
}
