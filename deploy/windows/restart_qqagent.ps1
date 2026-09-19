. (Join-Path $PSScriptRoot 'qqagent_windows_common.ps1')

$repoRoot = Get-QQAgentRepoRoot
$logsDir = Get-QQAgentLogsDir
$python = Resolve-WindowsPython
$stdoutPath = Join-Path $logsDir 'qqagent.stdout.log'
$stderrPath = Join-Path $logsDir 'qqagent.stderr.log'

$killed = Stop-QQAgentProcessByMatch 'uvicorn(\.exe)?\s+app\.main:app.*--port\s+18910'

$envMap = @{
    PYTHONUTF8 = '1'
    PYTHONPATH = $repoRoot
}
$launch = Start-QQAgentProcess `
    -Role 'qqagent' `
    -FilePath $python.FilePath `
    -ArgumentList ($python.Args + @('-m', 'uvicorn', 'app.main:app', '--app-dir', $repoRoot, '--host', '0.0.0.0', '--port', '18910')) `
    -Environment $envMap `
    -StdoutPath $stdoutPath `
    -StderrPath $stderrPath `
    -ProcessMatchPattern 'uvicorn(\.exe)?\s+app\.main:app.*--port\s+18910'

$healthUrl = 'http://127.0.0.1:18910/health'
$health = Wait-QQAgentHttpHealth -Url $healthUrl -TimeoutSeconds 30
$heartbeatStatus = if ($launch.ProcessId -and $health.Ok) { 'healthy' } else { 'blocker' }
$heartbeatError = if ($health.Ok) { '' } else { [string]$health.Error }
$heartbeatPath = Write-QQAgentHeartbeat -Role 'qqagent' -Status $heartbeatStatus -ProcessId $launch.ProcessId -HealthUrl $healthUrl -ErrorMessage $heartbeatError
if (-not $launch.ProcessId -or -not $health.Ok) {
    throw 'qqagent failed startup ownership/health verification; see ' + $heartbeatPath
}

[pscustomobject]@{
    role = 'qqagent'
    repo_root = $repoRoot
    python = $python.FilePath
    pid = $launch.ProcessId
    launcher_pid = $launch.LauncherPid
    killed_pids = $killed
    launcher_script = $launch.LauncherScript
    launch_metadata = $launch.MetadataPath
    heartbeat = $heartbeatPath
    stdout = $stdoutPath
    stderr = $stderrPath
} | ConvertTo-Json -Depth 4
