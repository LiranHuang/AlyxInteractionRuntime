[CmdletBinding()]
param(
    [switch]$Apply,
    [string]$CatalogTaskName = 'Alyx Arsenal Catalog Update',
    [string]$PythonPath = '',
    [string]$LegacyBrokerTaskName = 'Alyx Windows Runner Broker'
)

$ErrorActionPreference = 'Stop'
$repositoryRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = $PythonPath
if (-not $python) {
    $python = (& py -3.13 -c 'import sys; print(sys.executable)').Trim()
    if ($LASTEXITCODE -ne 0) { throw 'native_python_discovery_failed' }
}
$launcher = Join-Path $repositoryRoot 'scripts\arsenal_catalog_update_scan.py'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'native_python_missing'
}
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) {
    throw 'arsenal_catalog_launcher_missing'
}

$dshHost = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -eq 'DeepSeek Harness.exe' -and $_.CommandLine -like '*dsh-desktop-host*'
} | Select-Object -First 1
if (-not $dshHost) {
    throw 'dsh_desktop_host_not_running'
}

$route = (& $python -c 'from scripts.arsenal_catalog_update_scan import _discover_dsh_url; print(_discover_dsh_url())').Trim()
if (-not $route.StartsWith('http://127.0.0.1:')) {
    throw 'dsh_direct_route_not_loopback'
}
try {
    Invoke-WebRequest -Uri $route -Method Get -UseBasicParsing -TimeoutSec 3 | Out-Null
    throw 'dsh_direct_route_get_unexpected_success'
} catch {
    $statusCode = [int]$_.Exception.Response.StatusCode
    if ($statusCode -ne 405) {
        throw 'dsh_direct_route_not_loaded'
    }
}

$beijing = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTimeOffset]::UtcNow, 'China Standard Time')
$date = $beijing.Date
if ($beijing.TimeOfDay -ge [TimeSpan]::FromHours(15).Add([TimeSpan]::FromMinutes(10))) {
    $date = $date.AddDays(1)
}
$startBoundary = $date.ToString('yyyy-MM-dd') + 'T15:10:00+08:00'

$escapedPython = [Security.SecurityElement]::Escape($python)
$escapedLauncher = [Security.SecurityElement]::Escape($launcher)
$escapedRoot = [Security.SecurityElement]::Escape($repositoryRoot)
$escapedUser = [Security.SecurityElement]::Escape([Security.Principal.WindowsIdentity]::GetCurrent().Name)
$taskXml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Canonical Windows/DSH Arsenal scan owner. Runs daily at 15:10 Beijing and retries failures every five minutes.</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>$startBoundary</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>$escapedUser</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure><Interval>PT5M</Interval><Count>12</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>$escapedPython</Command><Arguments>&quot;$escapedLauncher&quot;</Arguments><WorkingDirectory>$escapedRoot</WorkingDirectory></Exec>
  </Actions>
</Task>
"@

if ($Apply) {
    $legacy = Get-ScheduledTask -TaskName $LegacyBrokerTaskName -ErrorAction SilentlyContinue
    if ($legacy) {
        Unregister-ScheduledTask -TaskName $LegacyBrokerTaskName -Confirm:$false
    }
    Register-ScheduledTask -TaskName $CatalogTaskName -Xml $taskXml -Force | Out-Null
}

[ordered]@{
    mode = $(if ($Apply) { 'applied' } else { 'checked' })
    canonical_owner = 'dsh_host_native_bridge'
    dsh_host_pid = [int]$dshHost.ProcessId
    dsh_direct_route = $route
    catalog_task = $CatalogTaskName
    start_boundary = $startBoundary
    restart_interval = 'PT5M'
    restart_count = 12
    legacy_broker_present = [bool](Get-ScheduledTask -TaskName $LegacyBrokerTaskName -ErrorAction SilentlyContinue)
} | ConvertTo-Json -Compress
