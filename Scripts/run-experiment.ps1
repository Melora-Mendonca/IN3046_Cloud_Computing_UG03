# Runs one experiment configuration from end to end:
# Loads -> results CSVs -> memory from Prometheus -> uploads to GCS.
# One command per configuration keeps the runs identical

# The inputs for the script
param(
    [Parameter(Mandatory)] [ValidateSet("A","B","C")] [string]$Config,
    [Parameter(Mandatory)] [int]$Run
)

# This is the safety switch and it turns any cmdlet error into an immediate halt instead of printing the error and continuing.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)   # repo root, wherever it's cloned locally

# Stores the timestamp, formatted to match the schema's run-id rule.
$stamp  = Get-Date -Format "yyyyMMdd-HHmm"
$runId  = "${stamp}-${Config}-run${Run}"
$outDir = "results\$runId"
# Creates a new folder locally for the run
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

# Step 1: generates load 
Write-Host "==> [$runId] Starting Locust (5 users, 2 min)" -ForegroundColor Cyan
# Calls the external load-generator
locust -f Locust/placeholder_test.py --headless -u 5 -r 1 -t 2m --csv "$outDir/locust"
# A guard for external commands, so that the script doesn't produce invalid code
if ($LASTEXITCODE -ne 0) { throw "locust failed" }

# Step 2: per-function memory from Prometheus 
# Prometheus doesn't scrape container memory, so read metrics-server instead.
kubectl top pods -n openfaas-fn --no-headers | ForEach-Object {
    $parts = $_ -split '\s+'
    $pod   = $parts[0]

    # pod name = <function>-<replicaset>-<random>
    # Function names contain dashes, so match against the known list rather than counting tokens
    $functions = "low-cpu-use","medium-cpu","heavy-cpu","variable-work"
    foreach ($f in $functions) {
        if ($pod -like "$f-*") {
            [PSCustomObject]@{
                function  = $f
                memory_mb = [math]::Round([int]($parts[2] -replace 'Mi', ''), 2)
                timestamp = Get-Date -Format "o"
            }
            break
        }
    }
} | Export-Csv "$outDir/memory.csv" -NoTypeInformation

# Throws a warning if the memory.csv is empty, don't upload an empty measurement
$rows = Import-Csv "$outDir/memory.csv"
if (-not $rows) { throw "memory.csv is empty - no function pods matched" }
if ($rows.Count -lt 4) { Write-Host "Warning: only $($rows.Count) function(s) matched" -ForegroundColor Yellow }

# Step 3: upload to GCS 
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