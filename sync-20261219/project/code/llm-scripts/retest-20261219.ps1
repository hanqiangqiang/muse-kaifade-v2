$ErrorActionPreference = 'Continue'
$dir = 'C:\llm\retest-20261219'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$prompt = 'C:\llm\models\qwen35-4b\long-prompt.txt'
$llama = (Get-Command llama-cli.exe -ErrorAction Stop).Source

function Get-GpuUsedMiB {
    try {
        $v = & nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>$null
        return [int]($v | Select-Object -First 1)
    } catch { return -1 }
}

function Invoke-Test {
    param([string]$Label, [string]$Model, [string[]]$Extra)
    $out = Join-Path $dir "$Label.out.txt"
    $err = Join-Path $dir "$Label.err.txt"
    $meta = Join-Path $dir "$Label.meta.txt"
    $args = @('-m', $Model, '-fit', 'on', '-fa', 'on', '-c', '4096',
        '-ctk', 'q8_0', '-ctv', 'q8_0', '-b', '1024', '-ub', '256',
        '-t', '6', '-tb', '6', '-f', $prompt, '--single-turn',
        '--no-display-prompt', '--color', 'off', '--temp', '0',
        '--seed', '42', '-n', '512', '-lv', '3') + $Extra
    $gpuBefore = Get-GpuUsedMiB
    $start = Get-Date
    $p = Start-Process -FilePath $llama -ArgumentList $args -WorkingDirectory $dir `
        -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
    try { $p.PriorityClass = 'BelowNormal' } catch { }
    $peak = $gpuBefore
    $timedOut = $false
    while (-not $p.HasExited) {
        $used = Get-GpuUsedMiB
        if ($used -gt $peak) { $peak = $used }
        if (((Get-Date) - $start).TotalSeconds -gt 300) {
            $timedOut = $true
            try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch { }
            break
        }
        Start-Sleep -Milliseconds 500
        $p.Refresh()
    }
    try { $p.WaitForExit() } catch { }
    $end = Get-Date
    Start-Sleep -Seconds 3
    $gpuAfter = Get-GpuUsedMiB
    @(
        "label=$Label"
        "model=$Model"
        "args=$($args -join ' ')"
        "start=$($start.ToString('o'))"
        "end=$($end.ToString('o'))"
        "elapsed_sec=$([Math]::Round(($end - $start).TotalSeconds, 2))"
        "timeout=$timedOut"
        "gpu_before_mib=$gpuBefore"
        "gpu_peak_mib=$peak"
        "gpu_after_mib=$gpuAfter"
        "out_bytes=$(if (Test-Path $out) { (Get-Item $out).Length } else { 0 })"
    ) | Set-Content -LiteralPath $meta -Encoding UTF8
    Write-Output "$Label done elapsed=$([Math]::Round(($end - $start).TotalSeconds,1))s gpu_before=$gpuBefore peak=$peak after=$gpuAfter timeout=$timedOut"
    Select-String -Path $err -Pattern 'prompt eval time|eval time|total time|accept|draft|error|failed|offload|layers.*GPU|fit' -ErrorAction SilentlyContinue |
        ForEach-Object { Write-Output ("  " + $_.Line.Trim()) }
}

Write-Output "gpu_start=$(Get-GpuUsedMiB) MiB"
Invoke-Test -Label 'qwen3-nothink' -Model 'C:\llm\models\Qwen3-4B-Q4_K_M.gguf' -Extra @('--reasoning', 'off')
Invoke-Test -Label 'qwen35-nothink' -Model 'C:\llm\models\qwen35-4b\Qwen3.5-4B-Q4_K_M.gguf' -Extra @('--reasoning', 'off')
Write-Output "gpu_end=$(Get-GpuUsedMiB) MiB"
