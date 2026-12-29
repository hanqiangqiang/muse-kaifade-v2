# FudaiBootRecovery 2026-12-18
# Purpose: after Windows reboot, recover drawing stack WITHOUT waiting for user logon.
# Root cause 2026-12-18 05:21 reboot: bridge/runner/watchdog tasks were LogonTrigger+Interactive
# only, so nothing started until logon 08:12 (Huawei stopped ~2h56m). Tailscale daemon itself
# DID auto-start 05:22 (session 0); GameViewerService was not Automatic until 08:17.
# This script only STARTS things and clears provably-stale locks. It never kills a live process,
# never touches a phone screen, never clears a lock held by a live runner/watchdog.
# UU-FIRST RULE (user 2026-12-18): before any planned Windows restart, first confirm UU
# (GameViewer) is logged in and the user can actually remote-connect; after restart, confirm
# UU connects + phones reconnect + drawing resumed before calling it recovered.
param([switch]$DryRun)
$ErrorActionPreference = 'Continue'
$LogDir = 'C:\fudai\logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir ("boot-recovery-{0}.log" -f (Get-Date -Format 'yyyyMMdd'))
function Log($msg) {
  $line = "{0} {1}{2}" -f (Get-Date -Format 'yyyy-MM-ddTHH:mm:ssK'), $(if($DryRun){'[dryrun] '}else{''}), $msg
  Write-Host $line
  Add-Content -Path $LogFile -Value $line -Encoding UTF8
}
function Ensure-ServiceAuto($name) {
  $svc = Get-Service -Name $name -ErrorAction SilentlyContinue
  if (-not $svc) { Log "service $name NOT FOUND"; return $false }
  Log "service $name status=$($svc.Status) startType=$($svc.StartType)"
  if ($DryRun) { return ($svc.Status -eq 'Running') }
  if ($svc.StartType -ne 'Automatic') {
    try { Set-Service -Name $name -StartupType Automatic; Log "service $name set Automatic" }
    catch { Log "service $name set Automatic FAILED: $($_.Exception.Message)" }
  }
  if ($svc.Status -ne 'Running') {
    try { Start-Service -Name $name; Log "service $name start requested" }
    catch { Log "service $name start FAILED: $($_.Exception.Message)" }
    for ($i=0; $i -lt 30; $i++) {
      Start-Sleep -Seconds 1
      if ((Get-Service -Name $name).Status -eq 'Running') { break }
    }
  }
  $ok = ((Get-Service -Name $name).Status -eq 'Running')
  Log "service $name final running=$ok"
  return $ok
}
function Resolve-Adb {
  $c = Get-Command adb -ErrorAction SilentlyContinue
  if ($c) { return $c.Source }
  $p = 'C:\Users\18501\AppData\Local\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe\platform-tools\adb.exe'
  if (Test-Path $p) { return $p }
  return $null
}
function Adb-Connect($adb, $serial) {
  if (-not $adb) { Log "adb not found, cannot connect $serial"; return $false }
  for ($try=1; $try -le 3; $try++) {
    $out = & $adb connect $serial 2>&1 | Out-String
    $echo = & $adb -s $serial shell echo ok 2>&1 | Out-String
    $ok = ($echo.Trim() -eq 'ok')
    Log "adb connect $serial try=$try ok=$ok out=$($out.Trim())"
    if ($ok -or $DryRun) { return $ok }
    Start-Sleep -Seconds 10
  }
  return $false
}
function Proc-Cmdline($pidVal) {
  try {
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$pidVal" -ErrorAction Stop
    if ($p) { return [string]$p.CommandLine }
  } catch {}
  return $null
}
function Clear-StaleRunnerLock($path, $label) {
  if (-not (Test-Path $path)) { Log "$label runner.lock absent"; return }
  $raw = (Get-Content $path -Raw -ErrorAction SilentlyContinue)
  $pidVal = 0; [void][int]::TryParse(($raw -as [string]).Trim(), [ref]$pidVal)
  $cmd = if ($pidVal -gt 0) { Proc-Cmdline $pidVal } else { $null }
  if ($cmd -and $cmd -match 'runner\.py') {
    Log "$label runner.lock pid=$pidVal LIVE runner, keep"; return
  }
  # Dead pid, or pid reused by unrelated process (Huawei runner only checked pid existence,
  # so a reused pid after reboot = permanent 'another runner running' exit loop).
  Log "$label runner.lock pid=$pidVal stale (cmdline=$cmd), clearing"
  if (-not $DryRun) { Remove-Item $path -Force -ErrorAction SilentlyContinue }
}
function Clear-StaleDeviceLock($path, $label) {
  if (-not (Test-Path $path)) { Log "$label device_lock absent"; return }
  try { $lk = Get-Content $path -Raw | ConvertFrom-Json } catch { Log "$label device_lock unparsable, keep"; return }
  $hbAge = [DateTimeOffset]::Now.ToUnixTimeSeconds() - [double]$lk.heartbeat_at
  $cmd = if ([int]$lk.pid -gt 0) { Proc-Cmdline ([int]$lk.pid) } else { $null }
  if ($cmd -and $cmd -match 'runner\.py|watchdog\.py') {
    Log "$label device_lock owner=$($lk.owner) pid=$($lk.pid) LIVE, keep"; return
  }
  if ($hbAge -le 120) {
    Log "$label device_lock owner=$($lk.owner) pid=$($lk.pid) heartbeat fresh (${hbAge}s, maybe cloud maintenance), keep"; return
  }
  Log "$label device_lock owner=$($lk.owner) pid=$($lk.pid) stale heartbeat ${hbAge}s cmdline=$cmd, clearing"
  if (-not $DryRun) { Remove-Item $path -Force -ErrorAction SilentlyContinue }
}
function Test-Bridge($port) {
  try {
    $r = Invoke-WebRequest -Uri "http://127.0.0.1:$port/health" -TimeoutSec 5 -UseBasicParsing
    return $true
  } catch {
    # 401 = bridge alive, auth required (no token sent here on purpose)
    if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { return $true }
    return $false
  }
}
function Ensure-Task($name) {
  $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
  if (-not $t) { Log "task $name NOT FOUND"; return $false }
  Log "task $name state=$($t.State)"
  if ($t.State -eq 'Running') { return $true }
  if ($DryRun) { return $false }
  if (-not (Test-StartAllowed $name)) { Log "blocked $name"; return $false }
  try { Start-ScheduledTask -TaskName $name; Log "task $name start requested" }
  catch { Log "task $name start FAILED: $($_.Exception.Message)"; return $false }
  Start-Sleep -Seconds 3
  $ok = ((Get-ScheduledTask -TaskName $name).State -eq 'Running')
  Log "task $name final running=$ok"
  return $ok
}

Log "=== boot_recovery start user=$(whoami) session=$((Get-Process -Id $PID).SessionId) dryrun=$DryRun ==="
function Test-StartAllowed([string]$TaskName) {
  $root = if ($TaskName -like '*Xiaomi*') { 'C:\fudai-xiaomi' } else { 'C:\fudai' }
  $gate = Join-Path $root 'runner\startup_gate.py'
  if (-not (Test-Path -LiteralPath $gate)) { return $false }
  try {
    & python -B $gate
    return ($LASTEXITCODE -eq 0)
  } catch { return $false }
}
$results = @{}
$results['tailscale'] = Ensure-ServiceAuto 'Tailscale'
$results['gameviewer'] = Ensure-ServiceAuto 'GameViewerService'
$adb = Resolve-Adb
Log "adb=$adb"
if (Test-StartAllowed 'FudaiRunner') { $results['adb_huawei'] = Adb-Connect $adb '192.168.31.219:5555' }
if (Test-StartAllowed 'FudaiXiaomiRunner') { $results['adb_xiaomi'] = Adb-Connect $adb '192.168.31.200:5555' }
if (Test-StartAllowed 'FudaiRunner') { Clear-StaleRunnerLock 'C:\fudai\state\runner.lock' 'huawei' }
if (Test-StartAllowed 'FudaiXiaomiRunner') { Clear-StaleRunnerLock 'C:\fudai-xiaomi\state\runner.lock' 'xiaomi' }
if (Test-StartAllowed 'FudaiRunner') { Clear-StaleDeviceLock 'C:\fudai\state\device_lock.json' 'huawei' }
if (Test-StartAllowed 'FudaiXiaomiRunner') { Clear-StaleDeviceLock 'C:\fudai-xiaomi\state\device_lock.json' 'xiaomi' }
foreach ($pair in @(@(8765,'FudaiBridge'), @(8766,'FudaiXiaomiBridge'))) {
  $port = $pair[0]; $task = $pair[1]
  $alive = Test-Bridge $port
  Log "bridge port=$port alive=$alive"
if (Test-StartAllowed $task) {   if (-not $alive) { [void](Ensure-Task $task) } }
  if (-not $DryRun) {
    for ($i=0; $i -lt 12 -and -not (Test-Bridge $port); $i++) { Start-Sleep -Seconds 5 }
  }
  $results["bridge_$port"] = Test-Bridge $port
  Log "bridge port=$port final alive=$($results["bridge_$port"])"
}
foreach ($task in 'FudaiWatchdog','FudaiXiaomiWatchdog') {
if (Test-StartAllowed $task) {   $results[$task] = Ensure-Task $task }
}
# Runner task State can be Ready while runner process is alive (launcher exited after
# seeing live lock, observed 2026-12-18 16:50 xiaomi). Check live lock pid first so we
# do not churn task starts against a running runner.
foreach ($pair in @(@('FudaiRunner','C:\fudai\state\runner.lock'), @('FudaiXiaomiRunner','C:\fudai-xiaomi\state\runner.lock'))) {
  $task = $pair[0]; $lockPath = $pair[1]; $live = $false
  if (Test-Path $lockPath) {
    $pidVal = 0; [void][int]::TryParse(((Get-Content $lockPath -Raw) -as [string]).Trim(), [ref]$pidVal)
    $cmd = if ($pidVal -gt 0) { Proc-Cmdline $pidVal } else { $null }
    $live = [bool]($cmd -and $cmd -match 'runner\.py')
    Log "task $task live-runner-check pid=$pidVal live=$live"
  }
if (Test-StartAllowed $task) {   if ($live) { $results[$task] = $true } else { $results[$task] = Ensure-Task $task } }
}
$summary = ($results.GetEnumerator() | Sort-Object Name | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join ' '
Log "=== boot_recovery done $summary ==="
# Xiaomi adb may legitimately be absent (mother phone away/unplugged): do not fail on it.
$critical = $results['tailscale'] -and $results['bridge_8765'] -and $results['FudaiWatchdog'] -and $results['FudaiRunner']
if ($DryRun) { exit 0 }
if ($critical) { exit 0 } else { exit 1 }
