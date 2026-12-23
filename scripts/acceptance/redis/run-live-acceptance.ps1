$ErrorActionPreference = "Stop"

$repoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\..\.."))
$apiRoot = Join-Path $repoRoot "apps\api"
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
$wslDistro = "Ubuntu"
$runId = [guid]::NewGuid().ToString("N")
$wslInstanceDir = "/tmp/atlasops-rate-acceptance-$runId"
$windowsRunDir = Join-Path ([System.IO.Path]::GetFullPath($env:TEMP)) "atlasops-rate-acceptance-$runId"
$pytestBaseTemp = Join-Path $windowsRunDir "pytest-tmp"
$wslHelper = Join-Path $PSScriptRoot "redis-instance.sh"

$environmentNames = @(
    "APP_ENV",
    "AUTH_MODE",
    "DATABASE_URL",
    "RATE_LIMIT_REDIS_URL",
    "RATE_LIMIT_KEY_SECRET",
    "RATE_LIMIT_AUTH_LOGIN_LIMIT",
    "RATE_LIMIT_AUTH_LOGIN_WINDOW_SECONDS",
    "FORWARDED_ALLOW_IPS",
    "ATLASOPS_WORKER_ID",
    "ATLASOPS_WORKER_POLL_SECONDS",
    "ATLASOPS_WORKER_HEARTBEAT_SECONDS",
    "ATLASOPS_WORKER_STALE_SECONDS",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "ATLASOPS_ACCEPTANCE_TMP",
    "ATLASOPS_ACCEPTANCE_RUN_ID",
    "ATLASOPS_ACCEPTANCE_REDIS_DIR",
    "ATLASOPS_ACCEPTANCE_REDIS_HELPER",
    "ATLASOPS_ACCEPTANCE_BAD_CA",
    "ATLASOPS_ACCEPTANCE_API_PORT_ONE",
    "ATLASOPS_ACCEPTANCE_API_PORT_TWO"
)
$previousEnvironment = @{}
foreach ($name in $environmentNames) {
    $previousEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}

$random = [Security.Cryptography.RandomNumberGenerator]::Create()
$keyBytes = New-Object byte[] 48
$random.GetBytes($keyBytes)
$testKey = [Convert]::ToBase64String($keyBytes)
$redisCreated = $false
$testResult = 1
$windowsRunDirCreated = $false
$baseline6379 = @()
$currentStage = "preflight"

function Get-WslRedis6379Bindings {
    $lines = @(& wsl.exe -d $wslDistro -- ss -H -ltn sport = :6379 2>$null)
    if ($LASTEXITCODE -ne 0) {
        throw "Cannot inspect the existing WSL Redis listener."
    }
    $addresses = @()
    foreach ($line in $lines) {
        $columns = ([string]$line).Trim() -split "\s+"
        if ($columns.Count -ge 4) {
            $addresses += $columns[3]
        }
    }
    return @($addresses | Sort-Object -Unique)
}

function Invoke-RedisHarness([string]$Action) {
    $output = @(
        & wsl.exe -d $wslDistro -- bash $wslHelperLinux $Action $wslInstanceDir $runId 2>$null
    )
    if ($LASTEXITCODE -ne 0) {
        throw "Isolated Redis harness action failed: $Action"
    }
    return ($output -join "`n")
}

try {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        throw "Repository Python virtual environment is unavailable."
    }
    if (-not (Test-Path -LiteralPath $wslHelper -PathType Leaf)) {
        throw "Redis harness helper is unavailable."
    }
    if (Test-Path -LiteralPath $windowsRunDir) {
        throw "Unique temporary run directory unexpectedly exists."
    }

    $baseline6379 = Get-WslRedis6379Bindings
    if ($baseline6379 -notcontains "127.0.0.1:6379") {
        throw "Existing WSL Redis is not confirmed on 127.0.0.1:6379."
    }

    $wslListeners = @(& wsl.exe -d $wslDistro -- ss -H -ltn 2>$null)
    if ($LASTEXITCODE -ne 0) {
        throw "Cannot inspect WSL TCP listeners."
    }
    foreach ($line in $wslListeners) {
        if ([string]$line -match "[:.]16379\s") {
            throw "Dedicated WSL Redis port 16379 is already occupied."
        }
    }

    foreach ($port in @(16379, 8001, 8002)) {
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
        if ($listeners.Count -gt 0) {
            throw "A required Windows harness port is already occupied."
        }
    }

    $distroCheck = @(& wsl.exe -d $wslDistro -- sh -c "command -v redis-server && command -v openssl && command -v ss" 2>$null)
    if ($LASTEXITCODE -ne 0 -or $distroCheck.Count -lt 3) {
        throw "WSL Redis, OpenSSL, or socket inspection tools are unavailable."
    }
    $tlsCliCheck = @(& wsl.exe -d $wslDistro -- sh -c "redis-cli --help 2>&1 | grep -q -- --tls" 2>$null)
    if ($LASTEXITCODE -ne 0) {
        throw "WSL redis-cli TLS support is unavailable."
    }

    New-Item -ItemType Directory -Path $windowsRunDir | Out-Null
    $windowsRunDirCreated = $true
    Set-Content -LiteralPath (Join-Path $windowsRunDir ".atlasops-acceptance") -Value $runId -NoNewline

    $helperLinuxOutput = @(& wsl.exe -d $wslDistro -- wslpath -u $wslHelper 2>$null)
    if ($LASTEXITCODE -ne 0 -or $helperLinuxOutput.Count -eq 0) {
        throw "Cannot resolve the WSL path to the isolated Redis helper."
    }
    $wslHelperLinux = ([string]$helperLinuxOutput[-1]).Trim()

    $currentStage = "unit_tests"
    Write-Output "unit_tests=START"
    Push-Location -LiteralPath $apiRoot
    try {
        & $python -m pytest -q -p no:cacheprovider `
            --basetemp $pytestBaseTemp `
            tests\test_rate_limiting.py tests\test_deployment_config.py tests\test_health.py
        $unitResult = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
    if ($unitResult -ne 0) {
        throw "Focused existing unit tests failed; live acceptance was not started."
    }
    Write-Output "unit_tests=PASS"

    $currentStage = "redis_startup"
    Write-Output "isolated_redis=START"
    $redisCreated = $true
    $startResult = Invoke-RedisHarness "start"
    if ($startResult -notmatch "redis_start=PASS") {
        throw "Dedicated Redis did not pass its isolated TLS startup check."
    }
    $statusResult = Invoke-RedisHarness "status"
    if ($statusResult -notmatch "redis_instance_isolated=PASS") {
        throw "Dedicated Redis process or loopback binding could not be verified."
    }
    Write-Output "isolated_redis=PASS"

    $caLinuxPath = "$wslInstanceDir/ca.crt"
    $badCaLinuxPath = "$wslInstanceDir/untrusted-ca.crt"
    $caWindowsPath = @(& wsl.exe -d $wslDistro -- wslpath -w $caLinuxPath 2>$null)
    if ($LASTEXITCODE -ne 0 -or $caWindowsPath.Count -eq 0) {
        throw "Cannot resolve the temporary test CA path for Windows Python."
    }
    $badCaWindowsPath = @(& wsl.exe -d $wslDistro -- wslpath -w $badCaLinuxPath 2>$null)
    if ($LASTEXITCODE -ne 0 -or $badCaWindowsPath.Count -eq 0) {
        throw "Cannot resolve the untrusted test CA path for Windows Python."
    }
    $caWindowsPath = ([string]$caWindowsPath[-1]).Trim()
    $badCaWindowsPath = ([string]$badCaWindowsPath[-1]).Trim()
    if (-not (Test-Path -LiteralPath $caWindowsPath -PathType Leaf) -or
        -not (Test-Path -LiteralPath $badCaWindowsPath -PathType Leaf)) {
        throw "Windows Python cannot access the WSL test certificates."
    }

    $env:APP_ENV = "staging"
    $env:AUTH_MODE = "staging"
    $env:DATABASE_URL = "sqlite:///$($windowsRunDir.Replace('\', '/'))/acceptance.sqlite"
    $env:RATE_LIMIT_REDIS_URL = "rediss://localhost:16379/0"
    $env:RATE_LIMIT_KEY_SECRET = $testKey
    $env:RATE_LIMIT_AUTH_LOGIN_LIMIT = "8"
    $env:RATE_LIMIT_AUTH_LOGIN_WINDOW_SECONDS = "300"
    $env:FORWARDED_ALLOW_IPS = "127.0.0.1/32"
    $env:ATLASOPS_WORKER_ID = "acceptance-$runId"
    $env:ATLASOPS_WORKER_POLL_SECONDS = "0.25"
    $env:ATLASOPS_WORKER_HEARTBEAT_SECONDS = "5"
    $env:ATLASOPS_WORKER_STALE_SECONDS = "30"
    $env:SSL_CERT_FILE = $caWindowsPath
    Remove-Item Env:SSL_CERT_DIR -ErrorAction SilentlyContinue
    $env:ATLASOPS_ACCEPTANCE_TMP = $windowsRunDir
    $env:ATLASOPS_ACCEPTANCE_RUN_ID = $runId
    $env:ATLASOPS_ACCEPTANCE_REDIS_DIR = $wslInstanceDir
    $env:ATLASOPS_ACCEPTANCE_REDIS_HELPER = $wslHelperLinux
    $env:ATLASOPS_ACCEPTANCE_BAD_CA = $badCaWindowsPath
    $env:ATLASOPS_ACCEPTANCE_API_PORT_ONE = "8001"
    $env:ATLASOPS_ACCEPTANCE_API_PORT_TWO = "8002"

    $currentStage = "live_acceptance"
    Write-Output "live_acceptance=START"
    Push-Location -LiteralPath $apiRoot
    try {
        & $python -m pytest -q -s -p no:cacheprovider `
            --basetemp (Join-Path $windowsRunDir "live-pytest-tmp") `
            tests\integration\redis_live_acceptance.py
        $testResult = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
    if ($testResult -ne 0) {
        throw "One or more live Redis acceptance checks failed."
    }
    Write-Output "live_acceptance=PASS"
}
catch {
    Write-Output "harness_result=FAIL stage=$currentStage category=precondition_or_test_failure"
}
finally {
    foreach ($name in $environmentNames) {
        if ($null -eq $previousEnvironment[$name]) {
            Remove-Item "Env:$name" -ErrorAction SilentlyContinue
        }
        else {
            [Environment]::SetEnvironmentVariable($name, $previousEnvironment[$name], "Process")
        }
    }
    $random.Dispose()
    [Array]::Clear($keyBytes, 0, $keyBytes.Length)
    $testKey = $null

    $cleanupPassed = $true
    if ($redisCreated) {
        try {
            $stopResult = Invoke-RedisHarness "stop"
            if ($stopResult -notmatch "redis_cleanup=PASS" -and $stopResult -notmatch "redis_cleanup=NO_INSTANCE") {
                $cleanupPassed = $false
            }
        }
        catch {
            $cleanupPassed = $false
        }
    }

    try {
        $final6379 = Get-WslRedis6379Bindings
        if (Compare-Object -ReferenceObject $baseline6379 -DifferenceObject $final6379) {
            Write-Output "existing_redis_6379_unchanged=FAIL"
            $cleanupPassed = $false
        }
        else {
            Write-Output "existing_redis_6379_unchanged=PASS"
        }
    }
    catch {
        Write-Output "existing_redis_6379_unchanged=UNVERIFIED"
        $cleanupPassed = $false
    }

    if ($windowsRunDirCreated -and
        (Test-Path -LiteralPath (Join-Path $windowsRunDir ".atlasops-acceptance") -PathType Leaf)) {
        $marker = Get-Content -LiteralPath (Join-Path $windowsRunDir ".atlasops-acceptance") -Raw
        if ($marker -eq $runId) {
            [System.IO.Directory]::Delete([System.IO.Path]::GetFullPath($windowsRunDir), $true)
            Write-Output "temporary_files_cleanup=PASS"
        }
        else {
            Write-Output "temporary_files_cleanup=REFUSED_UNOWNED_DIRECTORY"
            $cleanupPassed = $false
        }
    }

    if (-not $cleanupPassed) {
        Write-Output "cleanup=INCOMPLETE inspect_only_harness_resources"
        $testResult = 1
    }
}

if ($testResult -ne 0) {
    exit 1
}
exit 0
