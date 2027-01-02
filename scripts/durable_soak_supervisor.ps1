# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string]$RepositoryRoot,
    [Parameter(Mandatory = $true)] [string]$InitialLogPath,
    [string]$PythonPath = "D:\CaldrexaGoalPackage20270101\venv\Scripts\python.exe",
    [double]$Hours = 24,
    [double]$IntervalSeconds = 60,
    [int]$PollSeconds = 30,
    [int]$MaxRestarts = 2
)

$ErrorActionPreference = "Stop"
$RepositoryRoot = [System.IO.Path]::GetFullPath($RepositoryRoot)
$InitialLogPath = [System.IO.Path]::GetFullPath($InitialLogPath)
$PythonPath = [System.IO.Path]::GetFullPath($PythonPath)
$ArtifactsDirectory = Join-Path $RepositoryRoot "docs\validation_artifacts"
$SupervisorDirectory = Join-Path $ArtifactsDirectory "soak_supervisor"
$StatePath = Join-Path $SupervisorDirectory "state.json"
$EventLogPath = Join-Path $SupervisorDirectory "events.jsonl"
$StdoutPath = Join-Path $SupervisorDirectory "soak.stdout.log"
$StderrPath = Join-Path $SupervisorDirectory "soak.stderr.log"
$NamedMutex = "Local\Caldrexa24HourSoakSupervisor"

if (-not (Test-Path -LiteralPath $RepositoryRoot -PathType Container)) { throw "RepositoryRoot does not exist: $RepositoryRoot" }
if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) { throw "PythonPath does not exist: $PythonPath" }
New-Item -ItemType Directory -Force -Path $SupervisorDirectory | Out-Null

$createdNew = $false
$mutex = [System.Threading.Mutex]::new($true, $NamedMutex, [ref]$createdNew)
if (-not $createdNew) { exit 0 }

function Write-Event([string]$Type, [hashtable]$Data = @{}) {
    $record = [ordered]@{ timestamp_utc = [DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ'); type = $Type }
    foreach ($key in $Data.Keys) { $record[$key] = $Data[$key] }
    Add-Content -LiteralPath $EventLogPath -Value ($record | ConvertTo-Json -Compress -Depth 5) -Encoding utf8
}

function Write-State([hashtable]$Data) {
    $Data.updated_utc = [DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    $temporary = "$StatePath.$PID.tmp"
    $Data | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $temporary -Encoding utf8
    Move-Item -LiteralPath $temporary -Destination $StatePath -Force
}

function Read-Run([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try {
        $first = Get-Content -LiteralPath $Path -TotalCount 1 | ConvertFrom-Json
        $last = Get-Content -LiteralPath $Path -Tail 1 | ConvertFrom-Json
        [pscustomobject]@{ first = $first; last = $last; last_write = (Get-Item -LiteralPath $Path).LastWriteTimeUtc }
    } catch { return $null }
}

function Find-RunProcesses([string]$LogPath) {
    $leaf = [System.IO.Path]::GetFileName($LogPath)
    @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match '^python(?:\.exe)?$' -and
        $_.CommandLine -match 'soak_test_24_72h\.py' -and
        $_.CommandLine -like "*$leaf*"
    })
}

$activeLog = $InitialLogPath
$restartCount = 0
if (Test-Path -LiteralPath $StatePath -PathType Leaf) {
    try {
        $previous = Get-Content -LiteralPath $StatePath -Raw | ConvertFrom-Json
        if ($previous.status -eq 'duration_and_log_complete') { exit 0 }
        if ($previous.active_log -and (Test-Path -LiteralPath $previous.active_log -PathType Leaf)) {
            $activeLog = [System.IO.Path]::GetFullPath($previous.active_log)
        }
        $restartCount = [int]$previous.restarts
    } catch {
        Write-Event 'prior_state_unreadable' @{ message = $_.Exception.Message }
    }
}
$state = @{ supervisor_pid = $PID; repository_root = $RepositoryRoot; active_log = $activeLog; restarts = $restartCount; status = 'adopting_or_starting' }
Write-Event 'supervisor_started' @{ initial_log = $activeLog }

while ($true) {
    $processes = Find-RunProcesses $activeLog
    if ($processes.Count -gt 0) {
        $run = Read-Run $activeLog
        $state.status = 'running'
        $state.active_log = $activeLog
        $state.process_ids = @($processes | ForEach-Object { $_.ProcessId })
        if ($run) {
            $state.last_cycle = $run.last.cycle
            $state.last_cycle_utc = $run.last.timestamp_utc
            $state.cumulative_failures = $run.last.cumulative_failures
        }
        Write-State $state
        Start-Sleep -Seconds $PollSeconds
        continue
    }

    $run = Read-Run $activeLog
    if ($run) {
        $observedSeconds = ([DateTimeOffset]::Parse($run.last.timestamp_utc) - [DateTimeOffset]::Parse($run.first.timestamp_utc)).TotalSeconds
        $allOk = [bool]$run.last.ok -and [int]$run.last.cumulative_failures -eq 0
        if ($observedSeconds -ge ($Hours * 3600.0 - 120.0) -and $allOk) {
            $state.status = 'duration_and_log_complete'
            $state.completed_log = $activeLog
            $state.last_cycle = $run.last.cycle
            $state.observed_seconds = [Math]::Round($observedSeconds, 1)
            Write-State $state
            Write-Event 'soak_duration_and_log_complete' @{ log = $activeLog; cycles = $run.last.cycle; observed_seconds = $state.observed_seconds }
            break
        }
        $ageSeconds = ([DateTimeOffset]::UtcNow - [DateTimeOffset]$run.last_write).TotalSeconds
        if ($ageSeconds -lt 120) {
            $state.status = 'waiting_for_process_transition'
            Write-State $state
            Start-Sleep -Seconds $PollSeconds
            continue
        }
        Write-Event 'run_interrupted' @{ log = $activeLog; last_cycle = $run.last.cycle; last_cycle_utc = $run.last.timestamp_utc; age_seconds = [Math]::Round($ageSeconds, 1); failures = $run.last.cumulative_failures }
    } elseif ($activeLog -ne $InitialLogPath) {
        Write-Event 'run_log_missing' @{ log = $activeLog }
    }

    if ($restartCount -ge $MaxRestarts) {
        $state.status = 'stopped_after_restart_limit'
        $state.restarts = $restartCount
        Write-State $state
        Write-Event 'restart_limit_reached' @{ active_log = $activeLog; restarts = $restartCount }
        break
    }

    $restartCount++
    $activeLog = Join-Path $ArtifactsDirectory ("soak_24h_supervised_retry_{0}.jsonl" -f [DateTimeOffset]::UtcNow.ToString('yyyyMMddTHHmmssZ'))
    $state.status = 'starting_replacement_run'
    $state.restarts = $restartCount
    $state.active_log = $activeLog
    Write-State $state
    Write-Event 'starting_replacement_run' @{ log = $activeLog; restart = $restartCount }
    $scriptPath = Join-Path $RepositoryRoot 'scripts\soak_test_24_72h.py'
    $arguments = @($scriptPath, '--hours', "$Hours", '--interval-seconds', "$IntervalSeconds", '--out', $activeLog)
    $runStdout = "$activeLog.stdout.log"
    $runStderr = "$activeLog.stderr.log"
    $launched = Start-Process -FilePath $PythonPath -ArgumentList $arguments -WorkingDirectory $RepositoryRoot -WindowStyle Hidden -RedirectStandardOutput $runStdout -RedirectStandardError $runStderr -PassThru
    Write-Event 'replacement_process_started' @{ log = $activeLog; process_id = $launched.Id }
    Start-Sleep -Seconds $PollSeconds
}

$mutex.ReleaseMutex()
$mutex.Dispose()
