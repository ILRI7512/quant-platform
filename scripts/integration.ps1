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
        npx vitest run
        if ($LASTEXITCODE -ne 0) { throw 'Web suite failed' }
    }
    finally { Pop-Location }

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

    Write-Stage 'All integration stages passed'
}
finally {
    Stop-Engine
}
