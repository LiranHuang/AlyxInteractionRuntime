. (Join-Path $PSScriptRoot 'qqagent_windows_common.ps1')

$repoRoot = Get-QQAgentRepoRoot
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings = New-QQAgentTaskSettings

$mainScript = Join-Path $repoRoot 'deploy\windows\restart_qqagent.ps1'
$workerScript = Join-Path $repoRoot 'deploy\windows\restart_qqagent_worker.ps1'

$logonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$tasks = @(
    @{ Name = 'QQAgent Main'; Action = (New-QQAgentTaskAction -ScriptPath $mainScript); Trigger = $logonTrigger; Description = 'Canonical limited user-logon owner for QQAgent.' },
    @{ Name = 'QQAgent Worker Main'; Action = (New-QQAgentTaskAction -ScriptPath $workerScript); Trigger = $logonTrigger; Description = 'Canonical limited user-logon owner for QQAgent worker.' }
)

$registered = @()
foreach ($task in $tasks) {
    Register-ScheduledTask `
        -TaskName $task.Name `
        -Action $task.Action `
        -Trigger $task.Trigger `
        -Principal $principal `
        -Settings $settings `
        -Description $task.Description `
        -Force | Out-Null
    $registered += $task.Name
}

$removedObsoleteTasks = @()
foreach ($obsoleteTask in @('QQAgent Restart', 'QQAgent Worker Restart', 'OpenClaw QQAgent Service', 'OpenClaw QQAgent Worker Service')) {
    if (Get-ScheduledTask -TaskName $obsoleteTask -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $obsoleteTask -Confirm:$false
        $removedObsoleteTasks += $obsoleteTask
    }
}

[pscustomobject]@{
    repo_root = $repoRoot
    registered_tasks = $registered
    removed_obsolete_tasks = $removedObsoleteTasks
    owner = 'interactive_user'
    run_level = 'limited'
} | ConvertTo-Json -Depth 4
