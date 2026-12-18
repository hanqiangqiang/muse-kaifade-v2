$ErrorActionPreference = 'Continue'
$bin = 'C:\Users\18501\AppData\Local\Microsoft\WinGet\Packages\ggml.llamacpp_Microsoft.Winget.Source_8wekyb3d8bbwe'
$model = 'C:\llm\models\qwen35-2b\Qwen3.5-2B-Q4_K_M.gguf'
$mmproj = 'C:\llm\models\qwen35-2b\mmproj-Qwen3.5-2B-Q8_0.gguf'
$outDir = 'C:\llm\test-shots\results'
New-Item -ItemType Directory -Force $outDir | Out-Null
$prompt = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('6K+35YiG5p6Q6L+Z5byg5oiq5Zu+77yM5Y+q6L6T5Ye65LiA5LiqIEpTT07vvIzkuI3opoHku7vkvZXop6Pph4rjgIJQYWdlIHR5cGUgbXVzdCBiZSBvbmUgb2Y6IOemj+iii+WPguWKoOmhtSAvIOebtOaSremXtCAvIOWIl+ihqCAvIOWFtuS7luOAglJlYWQgdGhlIHByaXplIG5hbWUsIHRoZSBjb3VudGRvd24gdGltZSByZW1haW5pbmcgYmVmb3JlIHRoZSBkcmF3IChtbTpzcyksIGFuZCB0aGUgcGFydGljaXBhdGlvbiBzdGF0dXMgKOW3suWPguWKoC/ku7vliqHlt7LlrozmiJDnrYnlvoXlvIDlpZYv5pyq5Y+C5YqgL+eci+S4jea4hSkuIOazqOaEj+aIquWbvumHjOWPr+iDveacieWkmuS4quWAkuiuoeaXtu+8jOWPquWPluemj+iii+mdouadv+mHjOKAnOWQjuW8gOWlluKAneWJjemdoueahOmCo+S4qu+8m+S4jeimgeaKiuWFtuS7luS9jee9rueahOaVsOWtl+W9k+WAkuiuoeaXtuOAguWPqui+k+WHuiBKU09OLCBrZXlzOiBwYWdlX3R5cGUsIHByaXplLCBjb3VudGRvd24sIHN0YXR1c+OAgg=='))

function Invoke-WithVram($exe, $argList, $tag) {
  $stdout = Join-Path $outDir "$tag.stdout.txt"
  $stderr = Join-Path $outDir "$tag.stderr.txt"
  $vramFile = Join-Path $outDir "$tag.vram.txt"
  '' | Out-File $vramFile -Encoding ascii
  $job = Start-Job -ScriptBlock {
    param($f)
    while ($true) {
      $v = & nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>$null
      if ($v) { Add-Content -Path $f -Value $v.Trim() }
      Start-Sleep -Milliseconds 400
    }
  } -ArgumentList $vramFile
  $sw = [Diagnostics.Stopwatch]::StartNew()
  $p = Start-Process -FilePath $exe -ArgumentList $argList -NoNewWindow -Wait -PassThru -RedirectStandardOutput $stdout -RedirectStandardError $stderr
  $sw.Stop()
  Stop-Job $job -ErrorAction SilentlyContinue; Remove-Job $job -Force -ErrorAction SilentlyContinue
  $vals = Get-Content $vramFile -ErrorAction SilentlyContinue | Where-Object { $_ -match '^\d+$' } | ForEach-Object { [int]$_ }
  $peak = if ($vals) { ($vals | Measure-Object -Maximum).Maximum } else { -1 }
  $base = if ($vals) { $vals[0] } else { -1 }
  Write-Host ("RESULT tag={0} exit={1} sec={2:N2} vram_base={3} vram_peak={4} samples={5}" -f $tag, $p.ExitCode, $sw.Elapsed.TotalSeconds, $base, $peak, @($vals).Count)
  Write-Host "---STDOUT $tag---"
  Get-Content $stdout -Encoding UTF8 -ErrorAction SilentlyContinue | Write-Host
  Write-Host "---STDERR-TAIL $tag---"
  Get-Content $stderr -Encoding UTF8 -ErrorAction SilentlyContinue | Select-Object -Last 25 | Write-Host
}

Write-Host "VRAM_BEFORE:"
& nvidia-smi --query-gpu=memory.total,memory.used,utilization.gpu --format=csv
$imgs = Get-ChildItem 'C:\llm\test-shots\*.jpg' | Sort-Object Name
foreach ($img in $imgs) {
  $tag = [IO.Path]::GetFileNameWithoutExtension($img.Name)
  Invoke-WithVram "$bin\llama-mtmd-cli.exe" @('-m', $model, '--mmproj', $mmproj, '--image', $img.FullName, '-ngl', '99', '-c', '4096', '-t', '4', '--prio', '-1', '--temp', '0', '-n', '256', '--perf', '-p', "`"$prompt`"") $tag
}
# pure text speed
$textPrompt = 'Write a short paragraph in Chinese about why people join livestream lucky draws, then list three tips.'
if ($false) { Invoke-WithVram "$bin\llama-cli.exe" @('-m', $model, '-ngl', '99', '-c', '4096', '-t', '4', '--prio', '-1', '--temp', '0.7', '-n', '256', '-st', '--no-display-prompt', '--perf', '-p', "`"$textPrompt`"") 'text-speed' }
Write-Host "VRAM_AFTER:"
& nvidia-smi --query-gpu=memory.total,memory.used,utilization.gpu --format=csv
Write-Host "ALL_DONE"
