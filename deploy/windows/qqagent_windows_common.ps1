Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-QQAgentRepoRoot {
    return (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
}

function Get-QQAgentLogsDir {
    $path = Join-Path (Get-QQAgentRepoRoot) 'logs\windows'
    if (-not (Test-Path -LiteralPath $path)) {
        New-Item -ItemType Directory -Path $path -Force | Out-Null
    }
    return $path
}

function Resolve-WindowsPython {
    $repoRoot = Get-QQAgentRepoRoot
    $candidates = @(
        $env:QQAGENT_WINDOWS_PYTHON,
        (Join-Path $repoRoot '.venv-windows\Scripts\python.exe'),
        (Join-Path $repoRoot '.venv-win\Scripts\python.exe'),
        (Join-Path $repoRoot '.venv\Scripts\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe')
    ) | Where-Object { $_ }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return @{ FilePath = $candidate; Args = @() }
        }
    }
    $pyLauncher = Join-Path $env:SystemRoot 'py.exe'
    if (Test-Path -LiteralPath $pyLauncher) {
        return @{ FilePath = $pyLauncher; Args = @('-3') }
    }
    return @{ FilePath = 'python.exe'; Args = @() }
}

function Resolve-WindowsNode {
    $repoRoot = Get-QQAgentRepoRoot
    $candidates = @(
        $env:QQAGENT_WINDOWS_NODE,
        (Join-Path $env:ProgramFiles 'nodejs\node.exe'),
        (Join-Path $repoRoot '.tools\node\node.exe')
    ) | Where-Object { $_ }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }
    return 'node.exe'
}

function ConvertTo-QQAgentCmdToken {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyString()][string]$Value
    )

    if ($Value -notmatch '[\s"&|<>^()]') {
        return $Value
    }
    return '"' + ($Value -replace '"', '""') + '"'
}

function Get-QQAgentProcessMatches {
    param(
        [Parameter(Mandatory = $true)][string]$Pattern
    )

    $repoRoot = Get-QQAgentRepoRoot
    $needles = @([Regex]::Escape($repoRoot))
    return @(Get-CimInstance Win32_Process | Where-Object {
        $commandLine = [string]$_.CommandLine
        $rootMatch = @($needles | Where-Object { $commandLine -match $_ }).Count -gt 0
        $commandLine -and $rootMatch -and $commandLine -match $Pattern
    })
}

function Stop-QQAgentProcessByMatch {
    param(
        [Parameter(Mandatory = $true)][string]$Pattern
    )

    $killed = @()
    $processes = Get-QQAgentProcessMatches -Pattern $Pattern
    foreach ($proc in $processes) {
        try {
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop
            $killed += [int]$proc.ProcessId
        } catch {
        }
    }
    return $killed
}

function Wait-QQAgentProcessByMatch {
    param(
        [Parameter(Mandatory = $true)][string]$Pattern,
        [int[]]$ExistingPids = @(),
        [int]$TimeoutSeconds = 10
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        $matches = @(Get-QQAgentProcessMatches -Pattern $Pattern | Where-Object {
            $ExistingPids -notcontains [int]$_.ProcessId
        } | Sort-Object CreationDate -Descending)
        if ($matches.Count -gt 0) {
            return [int]$matches[0].ProcessId
        }
        Start-Sleep -Milliseconds 250
    } while ((Get-Date) -lt $deadline)

    return $null
}

function Write-QQAgentLauncherScript {
    param(
        [Parameter(Mandatory = $true)][string]$Role,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][hashtable]$Environment,
        [Parameter(Mandatory = $true)][string]$StdoutPath,
        [Parameter(Mandatory = $true)][string]$StderrPath
    )

    $logsDir = Get-QQAgentLogsDir
    $repoRoot = Get-QQAgentRepoRoot
    $launcherPath = Join-Path $logsDir ($Role + '.launcher.cmd')
    $lines = [System.Collections.Generic.List[string]]::new()
    $lines.Add('@echo off')
    $lines.Add('setlocal')
    $lines.Add(('cd /d {0}' -f (ConvertTo-QQAgentCmdToken -Value $repoRoot)))
    foreach ($entry in ($Environment.GetEnumerator() | Sort-Object Key)) {
        $lines.Add(('set "{0}={1}"' -f $entry.Key, [string]$entry.Value))
    }
    $command = @((ConvertTo-QQAgentCmdToken -Value $FilePath))
    foreach ($arg in $ArgumentList) {
        $command += (ConvertTo-QQAgentCmdToken -Value $arg)
    }
    $lines.Add(('{0} 1>>{1} 2>>{2}' -f ($command -join ' '), (ConvertTo-QQAgentCmdToken -Value $StdoutPath), (ConvertTo-QQAgentCmdToken -Value $StderrPath)))
    Set-Content -LiteralPath $launcherPath -Value $lines -Encoding ASCII
    return $launcherPath
}

function Start-QQAgentProcess {
    param(
        [Parameter(Mandatory = $true)][string]$Role,
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][hashtable]$Environment,
        [Parameter(Mandatory = $true)][string]$StdoutPath,
        [Parameter(Mandatory = $true)][string]$StderrPath,
        [Parameter(Mandatory = $true)][string]$ProcessMatchPattern
    )

    $repoRoot = Get-QQAgentRepoRoot
    $preExisting = @(Get-QQAgentProcessMatches -Pattern $ProcessMatchPattern | ForEach-Object { [int]$_.ProcessId })
    $launcherPath = Write-QQAgentLauncherScript `
        -Role $Role `
        -FilePath $FilePath `
        -ArgumentList $ArgumentList `
        -Environment $Environment `
        -StdoutPath $StdoutPath `
        -StderrPath $StderrPath
    $launcher = Start-Process `
        -FilePath $env:ComSpec `
        -ArgumentList @('/d', '/c', ('"{0}"' -f $launcherPath)) `
        -WorkingDirectory $repoRoot `
        -WindowStyle Hidden `
        -PassThru
    $processId = Wait-QQAgentProcessByMatch -Pattern $ProcessMatchPattern -ExistingPids $preExisting
    $metadataPath = Join-Path (Get-QQAgentLogsDir) ($Role + '.launch.json')
    [pscustomobject]@{
        role = $Role
        started_at = (Get-Date).ToString('o')
        repo_root = $repoRoot
        launcher_pid = [int]$launcher.Id
        process_id = $processId
        file_path = $FilePath
        arguments = $ArgumentList
        environment = $Environment
        launcher_script = $launcherPath
        stdout = $StdoutPath
        stderr = $StderrPath
    } | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $metadataPath -Encoding UTF8
    return @{
        LauncherPid = [int]$launcher.Id
        ProcessId = $processId
        LauncherScript = $launcherPath
        MetadataPath = $metadataPath
    }
}

function New-QQAgentTaskAction {
    param(
        [Parameter(Mandatory = $true)][string]$ScriptPath
    )

    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $args = @(
        '-NoLogo',
        '-NoProfile',
        '-NonInteractive',
        '-ExecutionPolicy', 'Bypass',
        '-WindowStyle', 'Hidden',
        '-File', ('"{0}"' -f $ScriptPath)
    )
    return New-ScheduledTaskAction -Execute $powershell -Argument ($args -join ' ') -WorkingDirectory (Get-QQAgentRepoRoot)
}

function New-QQAgentTaskSettings {
    return New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Seconds 0)
}

function Wait-QQAgentHttpHealth {
    param(
        [Parameter(Mandatory = $true)][string]$Url,
        [int]$TimeoutSeconds = 30
    )

    $deadline = (Get-Date).AddSeconds([Math]::Max(5, $TimeoutSeconds))
    do {
        try {
            $response = Invoke-RestMethod -Uri $Url -TimeoutSec 3 -ErrorAction Stop
            return @{ Ok = $true; Response = $response }
        } catch {
            $lastError = $_.Exception.Message
        }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
    return @{ Ok = $false; Error = $lastError }
}

function Write-QQAgentHeartbeat {
    param(
        [Parameter(Mandatory = $true)][string]$Role,
        [Parameter(Mandatory = $true)][string]$Status,
        [AllowNull()][object]$ProcessId,
        [Parameter(Mandatory = $true)][string]$HealthUrl,
        [string]$ErrorMessage = ''
    )

    $path = Join-Path (Get-QQAgentLogsDir) ($Role + '.heartbeat.json')
    [pscustomobject]@{
        role = $Role
        status = $Status
        updated_at = (Get-Date).ToString('o')
        process_id = $ProcessId
        health_url = $HealthUrl
        error = $ErrorMessage
    } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $path -Encoding UTF8
    return $path
}
