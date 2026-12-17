$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

$LogDirectory = Join-Path $ProjectRoot "test-logs"
New-Item -ItemType Directory -Force -Path $LogDirectory | Out-Null
$Timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$LogPath = Join-Path $LogDirectory "windows-tests-$Timestamp.log"
$Failed = $false

Start-Transcript -Path $LogPath -Force | Out-Null
try {
    Write-Host "=== Telegram Bot Store: Windows test run ==="
    Write-Host "Project: $ProjectRoot"
    Write-Host "Log: $LogPath"
    Write-Host "The test runner uses only the dedicated telegram_store_test database."

    $Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $Python)) {
        throw "Virtual environment not found. Create it with: py -3.12 -m venv .venv"
    }

    Write-Host "[Preflight] Checking Python version..."
    & $Python -c "import sys; print('Python ' + sys.version.split()[0]); raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)"
    if ($LASTEXITCODE -ne 0) {
        throw "Python 3.12 is required by pyproject.toml. Recreate .venv with: py -3.12 -m venv .venv"
    }

    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "Docker CLI not found. Install/start Docker Desktop and retry."
    }

    Write-Host "[Preflight] Checking Docker Compose..."
    docker compose version
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose v2 is required. Update Docker Desktop and retry."
    }

    Write-Host ""
    Write-Host "[1/5] Starting PostgreSQL test service..."
    docker compose up -d postgres
    if ($LASTEXITCODE -ne 0) { throw "Could not start the PostgreSQL container." }

    Write-Host "Waiting for PostgreSQL readiness..."
    $PostgresReady = $false
    for ($Attempt = 1; $Attempt -le 30; $Attempt++) {
        docker compose exec -T postgres pg_isready -U store -d store *> $null
        if ($LASTEXITCODE -eq 0) {
            $PostgresReady = $true
            break
        }
        Start-Sleep -Seconds 2
    }
    if (-not $PostgresReady) {
        throw "PostgreSQL did not become ready within 60 seconds."
    }

    $Password = "store_dev_password"
    $EnvFile = Join-Path $ProjectRoot ".env"
    if (Test-Path $EnvFile) {
        $PasswordLine = Get-Content $EnvFile | Where-Object { $_ -match '^\s*POSTGRES_PASSWORD=' } | Select-Object -Last 1
        if ($PasswordLine) {
            $Password = ($PasswordLine -split '=', 2)[1].Trim().Trim('"').Trim("'")
        }
    }
    $EncodedPassword = [System.Uri]::EscapeDataString($Password)

    Write-Host ""
    Write-Host "[2/5] Ensuring dedicated test database exists..."
    $DatabaseExists = docker compose exec -T postgres psql -U store -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = 'telegram_store_test';"
    if ($LASTEXITCODE -ne 0) { throw "Could not query PostgreSQL for the test database." }
    if (-not ($DatabaseExists -match '1')) {
        docker compose exec -T postgres createdb -U store telegram_store_test
        if ($LASTEXITCODE -ne 0) { throw "Could not create telegram_store_test." }
    }

    $env:TEST_DATABASE_URL = "postgresql+asyncpg://store:$EncodedPassword@localhost:5432/telegram_store_test"
    if ($env:TEST_DATABASE_URL -notmatch '/telegram_store_test$') {
        throw "Safety check failed: TEST_DATABASE_URL is not the dedicated test database."
    }

    $env:DATABASE_URL = $env:TEST_DATABASE_URL

    Write-Host ""
    Write-Host "[3/5] Checking Python test dependencies..."
    & $Python -c "import pytest, ruff, alembic, sqlalchemy, mypy" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Installing development dependencies..."
        & $Python -m pip install -e ".[dev]"
        if ($LASTEXITCODE -ne 0) { throw "Could not install development dependencies." }
    }

    Write-Host ""
    Write-Host "[4/5] Applying Alembic migrations to the dedicated test database..."
    & $Python -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "Alembic migrations failed against telegram_store_test." }
    $HeadLines = & $Python -m alembic heads 2>$null | Where-Object { $_.Trim() -ne "" }
    if ($LASTEXITCODE -ne 0) { throw "Could not read Alembic heads." }
    if (($HeadLines | Measure-Object -Line).Lines -ne 1) { throw "Expected exactly one Alembic head." }

    Write-Host ""
    Write-Host "[5/5] Running Ruff and mypy..."
    & $Python -m ruff check .
    if ($LASTEXITCODE -ne 0) { $Failed = $true }
    & $Python -m mypy app
    if ($LASTEXITCODE -ne 0) { $Failed = $true }

    Write-Host ""
    Write-Host "Running pytest against telegram_store_test..."
    & $Python -m pytest -q
    if ($LASTEXITCODE -ne 0) { $Failed = $true }

    $FrontendRoot = Join-Path $ProjectRoot "admin-web"
    $FrontendPackage = Join-Path $FrontendRoot "package.json"
    if (Test-Path $FrontendPackage) {
        Write-Host ""
        Write-Host "[6/7] Checking Node.js and npm for the admin frontend..."
        if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
            throw "Node.js is required to validate admin-web. Install the current Node.js LTS release and retry."
        }
        if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
            throw "npm was not found. Reinstall Node.js with npm included and retry."
        }
        node --version
        if ($LASTEXITCODE -ne 0) { throw "Could not read the Node.js version." }
        npm --version
        if ($LASTEXITCODE -ne 0) { throw "Could not read the npm version." }

        Push-Location $FrontendRoot
        try {
            Write-Host ""
            Write-Host "[7/7] Installing frontend dependencies and running lint/build..."
            $FrontendLock = Join-Path $FrontendRoot "package-lock.json"
            if (-not (Test-Path $FrontendLock)) {
                throw "admin-web/package-lock.json is missing. Run 'npm install --package-lock-only' in admin-web and commit the generated lock file before running the release checks."
            }
            npm ci --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw "Could not install admin frontend dependencies." }

            npm run lint
            if ($LASTEXITCODE -ne 0) { $Failed = $true }

            npm run build
            if ($LASTEXITCODE -ne 0) { $Failed = $true }
        }
        finally {
            Pop-Location
        }
    }
    else {
        $FrontendSkipped = $true
        Write-Host "Frontend checks skipped: admin-web/package.json is not present on this branch."
    }

    if ($Failed) {
        Write-Host "RESULT: FAILED. Review the log."
        exit 1
    }

    Write-Host "RESULT: PASSED. Ruff, mypy and pytest completed successfully."
}
catch {
    $Failed = $true
    Write-Host "ERROR: $($_.Exception.Message)"
    Write-Host "RESULT: FAILED."
    exit 1
}
finally {
    Stop-Transcript | Out-Null
    Write-Host "Test log saved to: $LogPath"
}
