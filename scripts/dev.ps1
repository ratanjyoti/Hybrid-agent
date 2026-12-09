# Developer helper for Windows PowerShell. Usage: .\scripts\dev.ps1 <command>
param(
    [Parameter(Position = 0)] [string] $Command = "help",
    [Parameter(Position = 1, ValueFromRemainingArguments = $true)] [string[]] $Rest
)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

function New-Secret([int] $Length = 48) {
    $bytes = New-Object byte[] 48
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $s = [Convert]::ToBase64String($bytes).Replace("+", "-").Replace("/", "_").TrimEnd("=")
    return $s.Substring(0, [Math]::Min($Length, $s.Length))
}

function Set-EnvValue([string] $Key, [string] $Value) {
    $lines = Get-Content .env
    $out = foreach ($line in $lines) {
        if ($line -match "^$Key=\s*(#.*)?$") { "$Key=$Value" } else { $line }
    }
    # .env is read by Docker Compose: write UTF-8 without BOM and LF line endings.
    [System.IO.File]::WriteAllText((Join-Path (Get-Location) ".env"), (($out -join "`n") + "`n"))
}

function Invoke-Init {
    if (Test-Path .env) { Write-Output ".env already exists; leaving it unchanged." }
    else { Copy-Item .env.example .env; Write-Output "Created .env from .env.example." }
    Set-EnvValue "APP_SECRET_KEY" (New-Secret 64)
    Set-EnvValue "POSTGRES_PASSWORD" (New-Secret 32)
    Set-EnvValue "ADMIN_PASSWORD" (New-Secret 20)
    Write-Output "Secrets generated where they were empty (values are not printed)."
    Write-Output "Your admin password is in .env (ADMIN_PASSWORD). Add a model key, or set LLM_MODE=fake for demo mode."
}

$dcDev = @("-f", "docker-compose.yml", "-f", "docker-compose.dev.yml")
switch ($Command) {
    "init" { Invoke-Init }
    "sandbox" { docker compose --profile build build sandbox }
    "up" { docker compose up -d --build }
    "dev" { docker compose @dcDev up --build }
    "down" { docker compose down }
    "logs" { docker compose logs -f api worker }
    "ps" { docker compose ps }
    # Tests run in the worker service: it has the Docker socket the sandbox tests (marker docker) need.
    "test" { docker compose run --rm --no-deps worker pytest -q @Rest }
    "test-all" { docker compose run --rm worker pytest -q -m "not live" @Rest }
    "lint" {
        docker compose run --rm --no-deps api sh -c "ruff check . && ruff format --check . && mypy"
        docker compose @dcDev run --rm --no-deps web sh -c "npm run lint && npm run typecheck && npm test"
    }
    "e2e" {
        # Browser tests need scripted models: run api and worker in demo mode, test, then restore the .env mode.
        $env:LLM_MODE = "fake"
        docker compose up -d --wait --force-recreate api worker
        Remove-Item Env:LLM_MODE
        docker compose --profile e2e run --rm --no-deps e2e npx playwright test @Rest
        $rc = $LASTEXITCODE
        docker compose up -d --wait --force-recreate api worker
        exit $rc
    }
    "gen-api" { docker compose @dcDev run --rm web npm run gen:api }
    "smoke" { & (Join-Path $PSScriptRoot "smoke.ps1") }
    default { Write-Output "Usage: .\scripts\dev.ps1 {init|sandbox|up|dev|down|logs|ps|test|test-all|lint|e2e|gen-api|smoke}" }
}
