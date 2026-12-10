<#
.SYNOPSIS
    One-button integration run for M0 (Windows).

.DESCRIPTION
    The PowerShell counterpart of scripts/integration.sh. Boots a real engine
    process, runs the three suites against it, hard-kills it, restarts it and
    verifies recovery.

.PARAMETER RustOnly
    Run only the hermetic Rust suite, skipping the live-engine stages.

.EXAMPLE
    pwsh -File scripts/integration.ps1
#>
[CmdletBinding()]
param(
    [switch]$RustOnly
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root

$config = if ($env:QUANT_CONFIG) { $env:QUANT_CONFIG } else { 'config/dev.toml' }
# Remember what the caller asked for. Dedicated stages below switch the
# configuration and must return to this value, not to a hard-coded default.
$originalConfig = $config
$grpcPort = if ($env:QUANT_GRPC_PORT) { $env:QUANT_GRPC_PORT } else { 50051 }
$pushPort = if ($env:QUANT_PUSH_PORT) { $env:QUANT_PUSH_PORT } else { 50052 }
$engineUrl = "http://127.0.0.1:$grpcPort"
$pushUrl = "ws://127.0.0.1:$pushPort/ws"
$logFile = Join-Path ([System.IO.Path]::GetTempPath()) 'quant-engine-integration.log'

$script:engine = $null

function Write-Stage([string]$name) {
    Write-Host ""
    Write-Host "== $name ==" -ForegroundColor Cyan
}

function Start-Engine {
    if (Test-Path $logFile) { Remove-Item $logFile -Force }
    $script:engine = Start-Process -FilePath './target/debug/quant-engine.exe' `
        -ArgumentList '--config', $config `
        -RedirectStandardOutput $logFile `
        -RedirectStandardError "$logFile.err" `
        -PassThru -NoNewWindow

    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline) {
        if ($script:engine.HasExited) {
            Write-Host 'engine exited early; last log lines:' -ForegroundColor Red
            if (Test-Path $logFile) { Get-Content $logFile -Tail 30 }
            if (Test-Path "$logFile.err") { Get-Content "$logFile.err" -Tail 30 }
            throw 'engine failed to start'
        }
        # Any HTTP answer means the gRPC listener is up; a plain GET is not a
        # valid gRPC request, which is exactly why 400/415 counts as ready.
        $grpcUp = Test-NetConnection -ComputerName 127.0.0.1 -Port $grpcPort `
            -InformationLevel Quiet -WarningAction SilentlyContinue
        $pushUp = Test-NetConnection -ComputerName 127.0.0.1 -Port $pushPort `
            -InformationLevel Quiet -WarningAction SilentlyContinue
        if ($grpcUp -and $pushUp) { return }
        Start-Sleep -Milliseconds 250
    }
    throw 'engine did not become ready within 60s'
}

function Stop-Engine {
    if ($null -ne $script:engine -and -not $script:engine.HasExited) {
        $script:engine.Kill()
        $script:engine.WaitForExit()
    }
    $script:engine = $null
}

try {
    Write-Stage 'Building Rust workspace'
    cargo build --workspace
    if ($LASTEXITCODE -ne 0) { throw 'cargo build failed' }

    Write-Stage 'Rust unit and integration tests (no network)'
    cargo test --workspace
    if ($LASTEXITCODE -ne 0) { throw 'cargo test failed' }

    if ($RustOnly) {
        Write-Stage 'Rust-only run complete'
        exit 0
    }

    Write-Stage 'Starting engine'
    Start-Engine
    Write-Host "engine pid $($script:engine.Id), log $logFile"

    Write-Stage 'Python runtime against a live engine'
    Push-Location 'python/quant_runtime'
    try {
        $env:QUANT_GRPC_ENDPOINT = "127.0.0.1:$grpcPort"
        python -m pytest tests -q
        if ($LASTEXITCODE -ne 0) { throw 'Python suite failed' }
    }
    finally { Pop-Location }

    Write-Stage 'Web transports against a live engine'
    Push-Location 'web'
    try {
        $env:QUANT_ENGINE_URL = $engineUrl
        $env:QUANT_PUSH_URL = $pushUrl
        # `npx vitest` bypasses the npm `pretest` hook, so on a fresh checkout
        # the generated protocol bindings do not exist yet and every test file
        # fails to resolve its imports. Generate them here, idempotently.
        node scripts/gen-proto.mjs --if-needed
        if ($LASTEXITCODE -ne 0) { throw 'Web protocol generation failed' }
        npx vitest run
        if ($LASTEXITCODE -ne 0) { throw 'Web suite failed' }
    }
    finally { Pop-Location }

    # -----------------------------------------------------------------------
    # Journal eviction and scope expansion (D-30-D C-27/C-28)
    #
    # A dedicated engine with a four-frame journal is the only deterministic
    # way to force eviction. The normal engine is stopped first and the
    # caller's configuration is restored afterwards, whether the stage passes
    # or fails, so the test-only config cannot leak into the crash recovery or
    # authentication stages.
    # -----------------------------------------------------------------------
    Write-Stage 'Web journal eviction and scope expansion'
    Stop-Engine

    $config = 'config/journal-small.toml'
    $env:QUANT_JOURNAL_TEST = '1'
    try {
        Start-Engine
        Push-Location 'web'
        try {
            $env:QUANT_ENGINE_URL = $engineUrl
            $env:QUANT_PUSH_URL = $pushUrl
            npx vitest run src/api/liveJournal.test.ts
            if ($LASTEXITCODE -ne 0) { throw 'Web journal suite failed' }
        }
        finally { Pop-Location }
    }
    finally {
        Remove-Item Env:QUANT_JOURNAL_TEST -ErrorAction SilentlyContinue
        Stop-Engine
        $config = $originalConfig
    }

    Start-Engine
    Write-Host "restored the configured engine as pid $($script:engine.Id)"

    # Crash and recovery: a hard kill leaves no chance to run cleanup, which is
    # the case a graceful-restart test would hide.
    Write-Stage 'Server crash and recovery'
    $script:engine.Kill()
    $script:engine.WaitForExit()
    $script:engine = $null

    Start-Engine
    Write-Host "engine restarted as pid $($script:engine.Id)"

    Push-Location 'web'
    try {
        $env:QUANT_ENGINE_URL = $engineUrl
        $env:QUANT_PUSH_URL = $pushUrl
        npx vitest run src/api/live.test.ts
        if ($LASTEXITCODE -ne 0) { throw 'post-restart Web suite failed' }
    }
    finally { Pop-Location }

    # -----------------------------------------------------------------------
    # Authentication
    #
    # A second engine, identical to the first except that the shared-secret gate
    # is on. The suites below skip themselves unless QUANT_AUTH_TOKEN is set, so
    # the open-policy stages above are unaffected; what this adds is the mirror
    # assertion, that a caller with the credential is actually admitted.
    # -----------------------------------------------------------------------
    Write-Stage 'Authentication gate (enforcing engine)'
    Stop-Engine

    $authToken = 'integration-test-token-0123456789'
    $env:QUANT_AUTH_TOKEN = $authToken

    $config = 'config/auth.toml'
    Start-Engine
    Write-Host "authenticated engine pid $($script:engine.Id), log $logFile"

    # gRPC-Web keeps the HTTP status at 200 and reports the outcome in a
    # `grpc-status` trailer, so asserting on the HTTP status here would pass a
    # server that refused nobody.
    #
    # Two traps, both of which cost a debugging round on CI:
    #
    #   1. The body must be a real, empty gRPC-Web frame (five zero bytes), not
    #      an empty body. An empty body never reaches the handler -- the server
    #      fails while decoding it and answers INTERNAL (13), which a broken
    #      gate would produce just as readily as a working one.
    #   2. A refusal carries `grpc-status` in the response *headers*, but a
    #      success carries it in a trailing frame inside the *body*. Reading
    #      only the headers reports a successful call as "no status".
    $emptyFrame = [byte[]]@(0, 0, 0, 0, 0)

    function Get-GrpcStatus([string]$method, [string]$token) {
        $headers = @{
            'content-type' = 'application/grpc-web+proto'
            'x-grpc-web'   = '1'
        }
        if ($token) { $headers['x-quant-token'] = $token }
        $uri = "$engineUrl/quant.v1.system.SystemService/$method"
        try {
            $response = Invoke-WebRequest -Method Post -Uri $uri -Headers $headers `
                -Body $emptyFrame -UseBasicParsing
        }
        catch {
            if (-not $_.Exception.Response) { return $null }
            $response = $_.Exception.Response
        }

        $fromHeader = @($response.Headers['grpc-status']) | Select-Object -First 1
        if ($fromHeader) { return $fromHeader }

        # The trailer is unframed HTTP/1 header text inside the last frame, so a
        # byte scan is exact and avoids putting a protobuf decoder in PowerShell.
        $stream = $response.RawContentStream
        if (-not $stream) { return $null }
        $body = [System.Text.Encoding]::Latin1.GetString($stream.ToArray())
        $match = [regex]::Match($body, 'grpc-status:\s*([0-9]+)')
        if ($match.Success) { return $match.Groups[1].Value }
        return $null
    }

    $denied = Get-GrpcStatus 'GetHealth' ''
    if ($denied -ne '16') {
        throw "an unauthenticated call should be refused with grpc-status 16, got '$denied'"
    }

    $allowed = Get-GrpcStatus 'GetHealth' $authToken
    if ($allowed -ne '0') {
        throw "a credentialed call should succeed with grpc-status 0, got '$allowed'"
    }

    # Ping stays open by design: a readiness probe cannot hold a secret.
    $alive = Get-GrpcStatus 'Ping' ''
    if ($alive -ne '0') {
        throw "the exempt liveness probe should answer without a token, got '$alive'"
    }

    Push-Location 'python/quant_runtime'
    try {
        $env:QUANT_GRPC_ENDPOINT = "127.0.0.1:$grpcPort"
        python -m pytest tests -q -m integration
        if ($LASTEXITCODE -ne 0) { throw 'Python authenticated suite failed' }
    }
    finally { Pop-Location }

    Push-Location 'web'
    try {
        $env:QUANT_ENGINE_URL = $engineUrl
        $env:QUANT_PUSH_URL = $pushUrl
        npx vitest run src/api/live.test.ts
        if ($LASTEXITCODE -ne 0) { throw 'Web authenticated suite failed' }
    }
    finally { Pop-Location }

    Remove-Item Env:QUANT_AUTH_TOKEN -ErrorAction SilentlyContinue
    Stop-Engine
    $config = $originalConfig
    Start-Engine
    Write-Host "restored the configured engine as pid $($script:engine.Id)"

    Write-Stage 'All integration stages passed'
}
finally {
    Stop-Engine
}
