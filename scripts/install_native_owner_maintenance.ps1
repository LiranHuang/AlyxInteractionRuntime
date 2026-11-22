param(
    [string]$Python = 'C:\Users\53461\AppData\Local\Programs\Python\Python313\pythonw.exe'
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$launcher = Join-Path $repo 'scripts\arsenal_catalog_update_scan.py'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Python executable missing' }
$name = 'Alyx Native Desktop Timeout Recovery'
$existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
if ($existing) {
    if ($existing.Actions.Execute -ne $Python -or $existing.Actions.Arguments -ne ('"' + $launcher + '" --maintenance-only')) {
        throw 'Existing maintenance task has a different owner; inspect before replacing'
    }
}
$action = New-ScheduledTaskAction -Execute $Python -Argument ('"' + $launcher + '" --maintenance-only') -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddSeconds(30)) -RepetitionInterval (New-TimeSpan -Minutes 1)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -Hidden `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'Reclaim idle arsenal and recharge native tasks through the lifecycle owner; preserves unresolved calls.' -Force |
    Select-Object TaskName, State
