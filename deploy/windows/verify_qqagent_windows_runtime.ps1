param(
    [switch]$RunRestart,
    [int]$HealthTimeoutSeconds = 20
)

. (Join-Path $PSScriptRoot 'qqagent_windows_common.ps1')

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repoRoot = Get-QQAgentRepoRoot
$logsDir = Get-QQAgentLogsDir
$canonicalTasks = @(
    'QQAgent Main',
    'QQAgent Worker Main',
    'QQAgent Restart Broker'
)
$legacyTasks = @(
    'QQAgent Restart',
    'QQAgent Worker Restart',
    'OpenClaw QQAgent Service',
    'OpenClaw QQAgent Worker Service'
)
function Get-QQAgentOptionalMemberValue {
    param(
        [Parameter(Mandatory = $true)]$InputObject,
        [Parameter(Mandatory = $true)][string]$MemberName
    )

    $member = $InputObject.PSObject.Properties[$MemberName]
    if ($null -eq $member) {
        return $null
    }
    return $member.Value
}

function Get-QQAgentTaskSnapshot {
    param(
        [Parameter(Mandatory = $true)][string]$TaskName
    )

    try {
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    } catch {
        return [pscustomobject]@{
            task_name = $TaskName
            exists = $false
        }
    }

    return [pscustomobject]@{
        task_name = $TaskName
        exists = $true
        state = [string]$task.State
        description = $task.Description
        principal = [pscustomobject]@{
            user_id = $task.Principal.UserId
            logon_type = [string]$task.Principal.LogonType
            run_level = [string]$task.Principal.RunLevel
        }
        actions = @($task.Actions | ForEach-Object {
            [pscustomobject]@{
                execute = $_.Execute
                arguments = $_.Arguments
                working_directory = $_.WorkingDirectory
            }
        })
        triggers = @($task.Triggers | ForEach-Object {
            [pscustomobject]@{
                type = $_.CimClass.CimClassName
                enabled = Get-QQAgentOptionalMemberValue -InputObject $_ -MemberName 'Enabled'
                user_id = Get-QQAgentOptionalMemberValue -InputObject $_ -MemberName 'UserId'
                start_boundary = Get-QQAgentOptionalMemberValue -InputObject $_ -MemberName 'StartBoundary'
            }
        })
    }
}

function Get-QQAgentOwner {
    param(
        [Parameter(Mandatory = $true)]$Process
    )

    try {
        $owner = Invoke-CimMethod -InputObject $Process -MethodName GetOwner -ErrorAction Stop
        if ($owner.ReturnValue -eq 0) {
            return ('{0}\{1}' -f $owner.Domain, $owner.User)
        }
    } catch {
    }
    return $null
}

function Get-QQAgentProcessSnapshot {
    param(
        [Parameter(Mandatory = $true)][string]$Pattern
    )

    return @(Get-QQAgentProcessMatches -Pattern $Pattern | Sort-Object CreationDate | ForEach-Object {
        [pscustomobject]@{
            process_id = [int]$_.ProcessId
            parent_process_id = [int]$_.ParentProcessId
            name = $_.Name
            executable_path = $_.ExecutablePath
            command_line = $_.CommandLine
            creation_date = $_.CreationDate
            owner = Get-QQAgentOwner -Process $_
        }
    })
}

function Get-QQAgentLaunchMetadata {
    param(
        [Parameter(Mandatory = $true)][string]$Role
    )

    $path = Join-Path $logsDir ($Role + '.launch.json')
    if (-not (Test-Path -LiteralPath $path)) {
        return $null
    }
    try {
        return Get-Content -LiteralPath $path -Raw | ConvertFrom-Json -ErrorAction Stop
    } catch {
        return [pscustomobject]@{
            path = $path
            parse_error = $_.Exception.Message
        }
    }
}

function Test-QQAgentHealth {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Url,
        [int]$TimeoutSeconds = 5
    )

    try {
        $response = Invoke-RestMethod -Uri $Url -TimeoutSec $TimeoutSeconds -ErrorAction Stop
        return [pscustomobject]@{
            name = $Name
            url = $Url
            ok = $true
            response = $response
        }
    } catch {
        return [pscustomobject]@{
            name = $Name
            url = $Url
            ok = $false
            error = $_.Exception.Message
        }
    }
}

function Wait-QQAgentHealth {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Url,
        [Parameter(Mandatory = $true)][datetime]$Deadline
    )

    do {
        $result = Test-QQAgentHealth -Name $Name -Url $Url
        if ($result.ok) {
            return $result
        }
        Start-Sleep -Seconds 1
    } while ((Get-Date) -lt $Deadline)
    return $result
}

$allQQAgentTasks = @(Get-ScheduledTask | Where-Object { $_.TaskName -like 'QQAgent*' -or $_.TaskName -like 'OpenClaw QQAgent*' } | ForEach-Object {
    [pscustomobject]@{
        task_name = $_.TaskName
        path = $_.TaskPath
        user_id = $_.Principal.UserId
        run_level = [string]$_.Principal.RunLevel
        logon_type = [string]$_.Principal.LogonType
    }
})

$canonicalTaskSnapshots = @($canonicalTasks | ForEach-Object { Get-QQAgentTaskSnapshot -TaskName $_ })
$legacyTaskSnapshots = @($legacyTasks | ForEach-Object { Get-QQAgentTaskSnapshot -TaskName $_ })
$processesBefore = [pscustomobject]@{
    qqagent = @(Get-QQAgentProcessSnapshot -Pattern 'uvicorn(\.exe)?\s+app\.main:app' | Where-Object { $_.name -in @('python.exe', 'pythonw.exe') })
    worker = @(Get-QQAgentProcessSnapshot -Pattern 'openclaw_gateway_worker_server\.js' | Where-Object { $_.name -eq 'node.exe' })
}
$healthBefore = @(
    Test-QQAgentHealth -Name 'qqagent' -Url 'http://127.0.0.1:18910/health'
    Test-QQAgentHealth -Name 'qqagent-worker' -Url 'http://127.0.0.1:18916/health'
)

$restartEvidence = $null
if ($RunRestart) {
    $beforeMainPids = @($processesBefore.qqagent | ForEach-Object { $_.process_id })
    $beforeWorkerPids = @($processesBefore.worker | ForEach-Object { $_.process_id })
    $mainRestartScript = Join-Path $PSScriptRoot 'restart_qqagent.ps1'
    $workerRestartScript = Join-Path $PSScriptRoot 'restart_qqagent_worker.ps1'
    $mainRestartOutput = @(& $mainRestartScript | Out-String)
    $workerRestartOutput = @(& $workerRestartScript | Out-String)
    $deadline = (Get-Date).AddSeconds($HealthTimeoutSeconds)
    do {
        $afterMain = @(Get-QQAgentProcessSnapshot -Pattern 'uvicorn(\.exe)?\s+app\.main:app' | Where-Object { $_.name -in @('python.exe', 'pythonw.exe') })
        $afterWorker = @(Get-QQAgentProcessSnapshot -Pattern 'openclaw_gateway_worker_server\.js' | Where-Object { $_.name -eq 'node.exe' })
        $newMain = @($afterMain | Where-Object { $beforeMainPids -notcontains $_.process_id })
        $newWorker = @($afterWorker | Where-Object { $beforeWorkerPids -notcontains $_.process_id })
        if ($newMain.Count -gt 0 -and $newWorker.Count -gt 0) {
            break
        }
        Start-Sleep -Seconds 1
    } while ((Get-Date) -lt $deadline)

    $restartEvidence = [pscustomobject]@{
        before_main_pids = $beforeMainPids
        before_worker_pids = $beforeWorkerPids
        after_main = $afterMain
        after_worker = $afterWorker
        new_main_pids = @($newMain | ForEach-Object { $_.process_id })
        new_worker_pids = @($newWorker | ForEach-Object { $_.process_id })
        health_after_restart = @(
            Wait-QQAgentHealth -Name 'qqagent' -Url 'http://127.0.0.1:18910/health' -Deadline $deadline
            Wait-QQAgentHealth -Name 'qqagent-worker' -Url 'http://127.0.0.1:18916/health' -Deadline $deadline
        )
        direct_restart_scripts = @($mainRestartScript, $workerRestartScript)
        main_restart_output = ($mainRestartOutput -join "`n").Trim()
        worker_restart_output = ($workerRestartOutput -join "`n").Trim()
    }
}

[pscustomobject]@{
    generated_at = (Get-Date).ToString('o')
    repo_root = $repoRoot
    logs_dir = $logsDir
    canonical = [pscustomobject]@{
        qqagent_port = 18910
        worker_port = 18916
        worker_transport = 'in_process_persistent_gateway_client'
        worker_openclaw_dist = (Join-Path $env:APPDATA 'npm\node_modules\openclaw\dist')
    }
    task_definitions = [pscustomobject]@{
        canonical = $canonicalTaskSnapshots
        legacy = $legacyTaskSnapshots
        all_matching_tasks = $allQQAgentTasks
        duplicate_task_names = @($allQQAgentTasks | Group-Object task_name | Where-Object { $_.Count -gt 1 } | ForEach-Object { $_.Name })
    }
    launch_metadata = [pscustomobject]@{
        qqagent = Get-QQAgentLaunchMetadata -Role 'qqagent'
        worker = Get-QQAgentLaunchMetadata -Role 'qqagent-worker'
    }
    process_snapshot = $processesBefore
    health_before_restart = $healthBefore
    restart_evidence = $restartEvidence

} | ConvertTo-Json -Depth 8
