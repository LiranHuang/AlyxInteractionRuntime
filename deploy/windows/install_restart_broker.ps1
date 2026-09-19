. (Join-Path $PSScriptRoot 'qqagent_windows_common.ps1')

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = Get-QQAgentRepoRoot
$python = Resolve-WindowsPython
$brokerScript = Join-Path $repoRoot 'scripts\qqagent_restart_broker.py'
$taskName = 'QQAgent Restart Broker'
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings = New-QQAgentTaskSettings
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$arguments = @($python.Args + @($brokerScript)) | ForEach-Object { ConvertTo-QQAgentCmdToken -Value ([string]$_) }
$action = New-ScheduledTaskAction `
    -Execute $python.FilePath `
    -Argument ($arguments -join ' ') `
    -WorkingDirectory $repoRoot

if (-not (Test-Path -LiteralPath $brokerScript)) {
    throw "Missing restart broker: $brokerScript"
}

$killedBrokerPids = Stop-QQAgentProcessByMatch 'qqagent_restart_broker\.py'

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description 'Limited fixed-action broker for the canonical QQAgent pair restart.' `
    -Force | Out-Null

$removedTasks = @()
$obsoleteTaskRemovalFailures = @()
foreach ($obsoleteTask in @('QQAgent Restart', 'QQAgent Worker Restart', 'OpenClaw QQAgent Service', 'OpenClaw QQAgent Worker Service')) {
    if (Get-ScheduledTask -TaskName $obsoleteTask -ErrorAction SilentlyContinue) {
        try {
            Unregister-ScheduledTask -TaskName $obsoleteTask -Confirm:$false -ErrorAction Stop
            $removedTasks += $obsoleteTask
        } catch {
            $obsoleteTaskRemovalFailures += [pscustomobject]@{
                task_name = $obsoleteTask
                error = $_.Exception.Message
            }
        }
    }
}

Start-ScheduledTask -TaskName $taskName
$deadline = (Get-Date).AddSeconds(15)
do {
    $brokerProcess = @(Get-QQAgentProcessMatches -Pattern 'qqagent_restart_broker\.py' | Sort-Object CreationDate -Descending | Select-Object -First 1)
    if ($brokerProcess.Count -gt 0) {
        break
    }
    Start-Sleep -Milliseconds 250
} while ((Get-Date) -lt $deadline)

if ($brokerProcess.Count -eq 0) {
    throw 'Restart broker task was registered but its process did not start.'
}

$task = Get-ScheduledTask -TaskName $taskName
$installMarker = Join-Path $repoRoot 'state\restart_broker\install.json'
$installMarkerParent = Split-Path -Parent $installMarker
if (-not (Test-Path -LiteralPath $installMarkerParent)) {
    New-Item -ItemType Directory -Path $installMarkerParent -Force | Out-Null
}
$installResult = [pscustomobject]@{
    ok = $true
    installed_at = (Get-Date).ToString('o')
    task_name = $taskName
    task_state = [string]$task.State
    broker_pid = [int]$brokerProcess[0].ProcessId
    action = 'restart_qqagent_pair_only'
}
$installResult | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $installMarker -Encoding UTF8
[pscustomobject]@{
    ok = $true
    task_name = $taskName
    task_state = [string]$task.State
    broker_pid = [int]$brokerProcess[0].ProcessId
    broker_command_line = $brokerProcess[0].CommandLine
    python = $python.FilePath
    broker_script = $brokerScript
    killed_broker_pids = $killedBrokerPids
    removed_obsolete_tasks = $removedTasks
    obsolete_task_removal_failures = $obsoleteTaskRemovalFailures
    run_level = 'limited'
    action = 'restart_qqagent_pair_only'
    install_marker = $installMarker
} | ConvertTo-Json -Depth 5
