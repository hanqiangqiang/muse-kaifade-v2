$py = (Get-Command python).Source
$a1 = New-ScheduledTaskAction -Execute $py -Argument 'C:\fudai-board\board_preprocess.py'
$t1 = New-ScheduledTaskTrigger -AtLogOn
$s1 = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit (New-TimeSpan -Days 365)
$p1 = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType S4U
Register-ScheduledTask -TaskName FudaiBoardPreprocess -Action $a1 -Trigger $t1 -Settings $s1 -Principal $p1 -Force | Out-Null
$a2 = New-ScheduledTaskAction -Execute $py -Argument 'C:\fudai-board\qwen_suggest.py'
$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddHours(1) -RepetitionInterval (New-TimeSpan -Hours 6)
$s2 = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName FudaiBoardQwenSuggest -Action $a2 -Trigger $t2 -Settings $s2 -Principal $p1 -Force | Out-Null
Start-ScheduledTask FudaiBoardPreprocess
Start-Sleep 3
Get-ScheduledTask FudaiBoardPreprocess,FudaiBoardQwenSuggest | Select TaskName,State
Get-Content C:\fudai-board\preprocess.log -Tail 2
