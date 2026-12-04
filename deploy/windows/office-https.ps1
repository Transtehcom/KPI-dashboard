param(
    [string]$ListenAddress = '192.168.10.21',
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'TTK-Office-HTTPS')
)
$ErrorActionPreference = 'Stop'
$caddy = Join-Path $InstallDir 'bin\caddy.exe'
$config = Join-Path $PSScriptRoot 'office.Caddyfile'
$env:TTK_OFFICE_BIND = $ListenAddress
$env:TTK_OFFICE_CERT_DIR = (Join-Path $InstallDir 'certs').Replace('\', '/')
$cert = Join-Path $env:TTK_OFFICE_CERT_DIR 'fullchain.pem'
$key = Join-Path $env:TTK_OFFICE_CERT_DIR 'privkey.pem'
if (-not (Test-Path -LiteralPath $caddy)) { throw "Caddy executable missing: $caddy" }

$mutex = [Threading.Mutex]::new($false, 'Local\TTK-Office-HTTPS')
try { $ownsMutex = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
if (-not $ownsMutex) { $mutex.Dispose(); exit 0 }
try {
    while ($true) {
        $pending = Join-Path $PSScriptRoot 'office-pending.Caddyfile'
        $proxy = Start-Process -FilePath $caddy -ArgumentList @('run', '--config', ('"{0}"' -f $pending), '--adapter', 'caddyfile') `
            -WindowStyle Hidden -RedirectStandardError (Join-Path $InstallDir 'caddy.log') -PassThru
        try {
            # Only activate the application routes once the signed certificate can be loaded.
            while (-not $proxy.HasExited) {
                if ((Test-Path -LiteralPath $cert) -and (Test-Path -LiteralPath $key)) {
                    $reload = Start-Process -FilePath $caddy -ArgumentList @('reload', '--address', '127.0.0.1:2029', '--config', ('"{0}"' -f $config), '--adapter', 'caddyfile') `
                        -WindowStyle Hidden -Wait -PassThru -RedirectStandardError (Join-Path $InstallDir 'reload.log')
                    if ($reload.ExitCode -eq 0) { $proxy.WaitForExit(); break }
                }
                if ($proxy.WaitForExit(30000)) { break }
            }
        } finally {
            $proxy.Dispose()
        }
        Start-Sleep -Seconds 30
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
