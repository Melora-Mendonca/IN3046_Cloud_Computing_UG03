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
Write-Host "==> [$runId] Querying Prometheus for per-function memory" -ForegroundColor Cyan
# A Prometheus instant query in PromQL.
$query = 'max by (faas_function) (container_memory_working_set_bytes{namespace="openfaas-fn"})'
# Creates the body for the request in the style that prometheus's API expects
$body  = @{ query = $query } | ConvertTo-Json
# Does a HTTP call to the port-forwarded prometheus. It is sent and the JSON response is automatically parsed into powershell objects
$resp  = Invoke-RestMethod -Uri "http://127.0.0.1:9090/api/v1/query" `
    -Method Post -ContentType "application/json" -Body $body

# Builds the response shape, with one clean row-object per function, All row objects then get written into one CSV
$resp.data.result | ForEach-Object {
    [PSCustomObject]@{
        function  = $_.metric.faas_function
        memory_mb = [math]::Round($_.value[1] / 1MB, 2)
        timestamp = Get-Date -Format "o"
    }
} | Export-Csv "$outDir/memory.csv" -NoTypeInformation 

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