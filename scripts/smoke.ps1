# Smoke check of a running stack: health through the proxy. Never calls models.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$port = 3400
if (Test-Path .env) {
    $line = Select-String -Path .env -Pattern '^APP_PORT=(\d+)' | Select-Object -First 1
    if ($line) { $port = [int]$line.Matches[0].Groups[1].Value }
}
$base = "http://localhost:$port"
foreach ($path in @("/api/v1/healthz", "/api/v1/readyz")) {
    $r = Invoke-WebRequest -UseBasicParsing "$base$path"
    Write-Output "GET $path -> $($r.StatusCode) $($r.Content)"
}
$r = Invoke-WebRequest -UseBasicParsing "$base/"
Write-Output "GET / -> $($r.StatusCode)"
docker compose ps --format "table {{.Service}}\t{{.Status}}"
