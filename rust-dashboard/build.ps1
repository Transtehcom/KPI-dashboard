[CmdletBinding()]
param(
    [string]$Toolchain,
    [string]$Python = 'python',
    [switch]$Verify,
    [switch]$Offline
)
$ErrorActionPreference = 'Stop'
$before = @{}
foreach ($name in 'PATH','CARGO_HOME','SQLITE3_LIB_DIR','PYTHONUTF8','TTK_PROFILE') {
    $before[$name] = [Environment]::GetEnvironmentVariable($name,'Process')
}
Push-Location -LiteralPath $PSScriptRoot
try {
    if (!$Toolchain -and !(Get-Command cargo -ErrorAction SilentlyContinue)) {
        $common = git rev-parse --path-format=absolute --git-common-dir
        if ($LASTEXITCODE -ne 0) { throw 'Specify -Toolchain or add Cargo to PATH' }
        $Toolchain = Join-Path (Split-Path -Parent $common) 'data\rust-proof-tools'
    }
    if ($Toolchain) {
        $base = (Get-Item -LiteralPath $Toolchain).FullName
        $bin = Join-Path $base 'native\bin'
        if (!(Test-Path -LiteralPath (Join-Path $bin 'cargo.exe'))) { throw 'Invalid portable toolchain' }
        $env:CARGO_HOME = Join-Path $base 'cargo-home'
        $env:PATH = "$bin;$bin\..\lib\rustlib\x86_64-pc-windows-gnu\bin\self-contained;$env:PATH"
    }
    $py = (& $Python -I -c "import sys; print(sys.executable)").Trim()
    if (!$env:SQLITE3_LIB_DIR) { $env:SQLITE3_LIB_DIR = Join-Path (Split-Path -Parent $py) 'DLLs' }
    $env:PATH = "$env:SQLITE3_LIB_DIR;$(Split-Path -Parent $py);$env:PATH"
    $env:PYTHONUTF8 = '1'
    $env:TTK_PROFILE = 'release'
    $flags = @('--locked','--release')
    if ($Offline) { $flags += '--offline' }
    & cargo build @flags --lib --bin ttk-dashboard
    if ($LASTEXITCODE -ne 0) { throw 'The dashboard was not built' }
    if ($Verify) {
        & cargo test @flags --quiet
        if ($LASTEXITCODE -ne 0) { throw 'Rust tests failed' }
        & $py -B -m unittest discover -s tests -p 'test_*.py' -q
        if ($LASTEXITCODE -ne 0) { throw 'HTTP or snapshot test failed' }
    }
} finally {
    Pop-Location
    foreach ($key in $before.Keys) {
        [Environment]::SetEnvironmentVariable($key,$before[$key],'Process')
    }
}
