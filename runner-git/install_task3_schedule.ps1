# Task3 metrics scheduled mount. Idempotent: re-running replaces the task.
# Runs outside golden windows only (15:10 after daytime, 01:40 after evening,
# 07:35 before morning). task3_run.py also self-skips inside golden windows.
# Read-only over logs; does not restart runner or touch phones.
$ErrorActionPreference = 'Stop'
$pythonw = 'C:\Users\18501\AppData\Local\Programs\Python\Python312\pythonw.exe'
$action = New-ScheduledTaskAction -Execute $pythonw `
    -Argument 'C:\fudai\runner\task3_run.py' -WorkingDirectory 'C:\fudai\runner'
$triggers = @(
    (New-ScheduledTaskTrigger -Daily -At '15:10'),
    (New-ScheduledTaskTrigger -Daily -At '01:40'),
    (New-ScheduledTaskTrigger -Daily -At '07:35')
)
$principal = New-ScheduledTaskPrincipal -UserId '18501' -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10) `
    -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName 'FudaiTask3Metrics' -Action $action `
    -Trigger $triggers -Principal $principal -Settings $settings `
    -Description 'Task3: record-screenshot binding + usable-time efficiency (read-only, outside golden windows)' `
    -Force | Out-Null
Get-ScheduledTask -TaskName 'FudaiTask3Metrics' | ForEach-Object {
    "task=$($_.TaskName) state=$($_.State)"
    $_.Triggers | ForEach-Object { "trigger start=$($_.StartBoundary)" }
    $_.Actions | ForEach-Object { "exec=$($_.Execute) args=$($_.Arguments) wd=$($_.WorkingDirectory)" }
}
Get-ScheduledTaskInfo -TaskName 'FudaiTask3Metrics' | ForEach-Object { "next=$($_.NextRunTime)" }
