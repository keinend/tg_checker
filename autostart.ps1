param([switch] $CollectorOnly)
$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$data = Join-Path $project '.data'
New-Item -ItemType Directory -Force -Path $data | Out-Null
$logPath = Join-Path $data 'autostart.log'
function Write-Status([string] $Message) {
    if ((Test-Path -LiteralPath $logPath) -and (Get-Item -LiteralPath $logPath).Length -gt 1000000) {
        Clear-Content -LiteralPath $logPath
    }
    Add-Content -LiteralPath $logPath -Encoding UTF8 -Value ("{0} {1}" -f (Get-Date -Format o), $Message)
}

try {
    if (-not $CollectorOnly) {
        try {
            $codex = Get-CimInstance Win32_Process -Filter "Name='ChatGPT.exe'" |
                Where-Object { $_.ExecutablePath -like '*\OpenAI.Codex_*\app\ChatGPT.exe' } |
                Select-Object -First 1
            if (-not $codex) {
                $app = Get-StartApps | Where-Object { $_.AppID -like 'OpenAI.Codex_*!App' } |
                    Select-Object -First 1
                if ($app) {
                    Start-Process -FilePath 'explorer.exe' -ArgumentList "shell:AppsFolder\$($app.AppID)" -WindowStyle Hidden
                    Write-Status 'Started Codex.'
                }
            }
        }
        catch {
            Write-Status ("Could not start Codex: {0}" -f $_.Exception.GetType().Name)
        }
    }

    if (-not (Test-Path -LiteralPath (Join-Path $data 'telegram.session'))) { exit 0 }
    $lockPath = Join-Path $data 'collector.lock'
    $lock = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::OpenOrCreate,
        [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::ReadWrite)
    $running = $false
    try {
        try { $lock.Lock(0, 1); $lock.Unlock(0, 1) }
        catch [System.IO.IOException] { $running = $true }
    }
    finally { $lock.Dispose() }
    if ($running) { exit 0 }

    . (Join-Path $project 'runtime.ps1')
    $sitePackages = Join-Path $project '.venv\Lib\site-packages'
    if (-not (Test-Path -LiteralPath $sitePackages)) { throw 'Python dependencies not found.' }
    $env:PYTHONPATH = $sitePackages
    $python = Get-ProjectPython -Windowless
    $collector = Join-Path $project 'collector.py'
    $arguments = '"{0}" --watch --non-interactive' -f $collector
    Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $project -WindowStyle Hidden
    Write-Status 'Started Telegram collector.'
    exit 0
}
catch {
    Write-Status ("Autostart error: {0}" -f $_.Exception.GetType().Name)
    exit 1
}
