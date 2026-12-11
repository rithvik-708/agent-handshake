# One command to run the demo locally: .\run.ps1   (or .\run.ps1 -Port 8001)
# Starts Postgres (Docker), applies migrations, seeds the demo founders if the DB is empty,
# and serves the app on http://localhost:8000. Mock mode by default (see .env).
param([int]$Port = 8000)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "Created .env from .env.example (mock mode)" }

docker compose up -d --wait
if ($LASTEXITCODE -ne 0) { throw "docker compose failed; is Docker Desktop running?" }

uv sync
uv run alembic upgrade head
if ($LASTEXITCODE -ne 0) { throw "migration failed" }

$env:AUTO_SEED = "true"   # seeds only when the agents table is empty
Write-Host "Open http://localhost:$Port"
uv run uvicorn app.main:app --port $Port
