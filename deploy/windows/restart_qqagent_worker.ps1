. (Join-Path $PSScriptRoot 'qqagent_windows_common.ps1')

$repoRoot = Get-QQAgentRepoRoot
$logsDir = Get-QQAgentLogsDir
$nodePath = Resolve-WindowsNode
$openClawDist = Join-Path $env:APPDATA 'npm\node_modules\openclaw\dist'
$workerScript = Join-Path $repoRoot 'qq_agent_service\node_helpers\openclaw_gateway_worker_server.js'
$stdoutPath = Join-Path $logsDir 'qqagent-worker.stdout.log'
$stderrPath = Join-Path $logsDir 'qqagent-worker.stderr.log'

$killed = Stop-QQAgentProcessByMatch 'openclaw_gateway_worker_server\.js'

$activeAgentId = 'leon'

$envMap = @{
    QQAGENT_REPO_ROOT = $repoRoot
    QQAGENT_OPENCLAW_DIST = $openClawDist
    QQAGENT_GATEWAY_URL = 'ws://127.0.0.1:18789'
    QQAGENT_WORKER_HOST = '127.0.0.1'
    QQAGENT_WORKER_PORT = '18916'
    QQAGENT_WORKER_SESSION_KEY = 'agent:qqmanageragent:main'
}
$launch = Start-QQAgentProcess `
    -Role 'qqagent-worker' `
    -FilePath $nodePath `
    -ArgumentList @($workerScript) `
    -Environment $envMap `
    -StdoutPath $stdoutPath `
    -StderrPath $stderrPath `
    -ProcessMatchPattern 'openclaw_gateway_worker_server\.js'

$healthUrl = 'http://127.0.0.1:18916/health'
$health = Wait-QQAgentHttpHealth -Url $healthUrl -TimeoutSeconds 30
$heartbeatStatus = if ($launch.ProcessId -and $health.Ok) { 'healthy' } else { 'blocker' }
$heartbeatError = if ($health.Ok) { '' } else { [string]$health.Error }
$heartbeatPath = Write-QQAgentHeartbeat -Role 'qqagent-worker' -Status $heartbeatStatus -ProcessId $launch.ProcessId -HealthUrl $healthUrl -ErrorMessage $heartbeatError
if (-not $launch.ProcessId -or -not $health.Ok) {
    throw 'qqagent-worker failed startup ownership/health verification; see ' + $heartbeatPath
}

[pscustomobject]@{
    role = 'qqagent-worker'
    repo_root = $repoRoot
    node = $nodePath
    openclaw_dist = $openClawDist
    pid = $launch.ProcessId
    launcher_pid = $launch.LauncherPid
    killed_pids = $killed
    launcher_script = $launch.LauncherScript
    launch_metadata = $launch.MetadataPath
    heartbeat = $heartbeatPath
    stdout = $stdoutPath
    stderr = $stderrPath
} | ConvertTo-Json -Depth 4
