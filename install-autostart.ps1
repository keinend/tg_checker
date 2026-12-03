[CmdletBinding(SupportsShouldProcess)]
param([switch] $LaunchCodex)
$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot '.data\telegram.session'))) {
    throw 'Run START-WINDOWS.bat and sign in to Telegram first.'
}
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot '.venv\Lib\site-packages\telethon'))) {
    throw 'Run setup.ps1 to install the Python dependencies first.'
}

$compiler = @(
    (Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe')
    (Join-Path $env:SystemRoot 'Microsoft.NET\Framework\v4.0.30319\csc.exe')
) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $compiler) { throw 'The Windows .NET Framework C# compiler is required for autostart.' }

$launcher = Join-Path $PSScriptRoot 'autostart-launcher.exe'
$source = Join-Path $PSScriptRoot 'autostart-launcher.cs'
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$taskName = 'Telegram Codex Autostart'
$actionParameters = @{ Execute = $launcher; WorkingDirectory = $PSScriptRoot }
if (-not $LaunchCodex) { $actionParameters.Argument = '--collector-only' }
$action = New-ScheduledTaskAction @actionParameters
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $account
$retry = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5)
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 2)

if ($PSCmdlet.ShouldProcess($taskName, 'Build the launcher, register and start the scheduled task')) {
    & $compiler /nologo /target:winexe "/out:$launcher" $source
    if ($LASTEXITCODE -ne 0) { throw 'Could not build the autostart launcher.' }

    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($atLogon, $retry) `
        -Principal $principal -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    Write-Host "Installed scheduled task: $taskName"
}
