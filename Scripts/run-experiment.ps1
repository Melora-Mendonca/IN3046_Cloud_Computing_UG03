# Runs one experiment configuration from end to end:
# Loads -> results CSVs -> memory from Prometheus -> uploads to GCS.
# One command per configuration keeps the runs identical

# The inputs for the script
param(
    [Parameter(Mandatory)] [ValidateSet("A","B","C")] [string]$Config,
    [Parameter(Mandatory)] [int]$Run,
    [Parameter(Mandatory=$false)][string]$HostUrl = "http://127.0.0.1:8080"
)

# This is the safety switch and it turns any cmdlet error into an immediate halt instead of printing the error and continuing.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)   # repo root, wherever it's cloned locally

# Fixed workload: the same seed and speed for every config, so configs A, B and C replay identical traffic
$env:SEED  = "36447"
$env:SPEED = "12"

# Stores the timestamp, formatted to match the schema's run-id rule.
$stamp  = Get-Date -Format "yyyyMMdd-HHmm"
$runId  = "${stamp}-${Config}-run${Run}"
$outDir = Join-Path (Get-Location).Path "results\$runId"
# Creates a new folder locally for the run
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

# Step 1: regenerate the manifest from the fixed seed, then stamp the launch time.
# The stamp is written after the selection but before the replay starts, so the controller can count Azure minutes from 
# the exact moment traffic begins.
Write-Host "==> [$runId] Writing replay manifest" -ForegroundColor Cyan
python Locust/write_manifest.py
if ($LASTEXITCODE -ne 0) { throw "write_manifest failed" }
$manifestPath = "Locust/replay_manifest.json"
$manifest = Get-Content $manifestPath -Raw | ConvertFrom-Json
$manifest | Add-Member -NotePropertyName replay_started_at -NotePropertyValue (Get-Date -Format "o") -Force
$manifest | ConvertTo-Json -Depth 5 | Set-Content $manifestPath

# Step 2: start the SPES controller for configs B and C. Config A does not use SPES as it is a baseline.
# Started before the load so pre-warming decisions exist from the first minute.
# Needs OPENFAAS_PASSWORD set in this session (same env var the replay uses for auth).
$controllerJob = $null
 if (-not $env:OPENFAAS_PASSWORD) { throw "OPENFAAS_PASSWORD not set - needed for the controller and replay auth" }
if ($Config -ne "A") {
    Write-Host "==> [$runId] Starting SPES controller (config $Config)" -ForegroundColor Cyan
       $controllerJob = Start-Job -ScriptBlock {
        Set-Location $using:PWD
        python Controller/controller.py *> "$using:outDir/controller_stdout.txt"
    }
    Start-Sleep -Seconds 15   # let it load the training history before the first request
}

# Step 3: memory sampling during the run. it does one reading per function every 5 seconds, which is written straight to CSV. A single post-run snapshot would miss the scale-up/down cycle.
Write-Host "==> [$runId] Starting memory sampler" -ForegroundColor Cyan
$memJob = Start-Job -ScriptBlock {
    param($csvPath)
    "function,memory_mb,timestamp" | Set-Content $csvPath
    while ($true) {
        kubectl top pods -n openfaas-fn --no-headers 2>$null | ForEach-Object {
            $parts = $_ -split '\s+'
            # Function names contain dashes, so it needs to match against the known list
            foreach ($f in "low-cpu-use","medium-cpu","heavy-cpu","variable-work") {
                if ($parts[0] -like "$f-*") {
                    "$f,$([math]::Round([int]($parts[2] -replace 'Mi',''),2)),$((Get-Date).ToString('o'))" | Add-Content $csvPath
                    break
                }
            }
        }
        Start-Sleep -Seconds 5
    }
} -ArgumentList (Join-Path $outDir "memory.csv")


# Step 4: generates load
# The replay stops itself when the window is done and -t 20m is only a safety cap.
Write-Host "==> [$runId] Starting trace replay" -ForegroundColor Cyan
# Calls the load-generator
# In Step 4:
locust -f Locust/locust_replay.py --headless -u 4 -t 20m --host $HostUrl --csv "$outDir/locust"
if ($LASTEXITCODE -ne 0) { throw "locust failed" }
if (-not (Test-Path "$outDir/locust_stats.csv") -or -not (Import-Csv "$outDir/locust_stats.csv").Count) { throw "locust produced no request data" }


# Throws a warning if the memory.csv is empty, don't upload an empty measurement
$rows = Import-Csv "$outDir/memory.csv"
if (-not $rows) { throw "memory.csv is empty - no function pods matched" }
if ($rows.Count -lt 4) { Write-Host "Warning: only $($rows.Count) function(s) matched" -ForegroundColor Yellow }

# Step 5: stop all the background jobs
Stop-Job $memJob; Remove-Job $memJob
if ($controllerJob) { Stop-Job $controllerJob; Remove-Job $controllerJob }

# Step 6: upload to GCS
Write-Host "==> [$runId] Uploading to GCS" -ForegroundColor Cyan
# Sets the environment variable for this process and it's scripts
$env:GCS_BUCKET = "in3046-ug03-results"
# Calls the uploader with the run id and folder; the same exit-code guard catches auth failures, missing bucket, network errors.
python Scripts/upload_results.py --run-id $runId --dir $outDir
if ($LASTEXITCODE -ne 0) { throw "upload failed" }

# Done 
# Lists the run folder's contents.
Write-Host "==> [$runId] Complete. Files produced:" -ForegroundColor Green
# Get-ChildItem enumerates files and the pipeline prints each name. Every run ends with its id and its artefacts on screen
Get-ChildItem $outDir | ForEach-Object { Write-Host "    $($_.Name)" }