$ErrorActionPreference = 'Stop'
$office = Join-Path $env:LOCALAPPDATA 'TTK-Office-HTTPS'
$caddy = Join-Path $office 'bin\caddy.exe'
$config = Join-Path $PSScriptRoot 'office-lan.Caddyfile'
$env:TTK_LAN_DIR = (Join-Path $office 'lan').Replace('\', '/')
$env:TTK_LAN_IP = '192.168.10.119'
$env:TTK_LAN_SUBNET = '192.168.10.0/24'
$mutex = [Threading.Mutex]::new($false, 'Local\TTK-Office-LAN')
try { $owns = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owns = $true }
if (-not $owns) { $mutex.Dispose(); exit 0 }
try {
    while ($true) {
        Start-Process $caddy -ArgumentList @('run', '--config', ('"{0}"' -f $config), '--adapter', 'caddyfile') -WindowStyle Hidden -RedirectStandardError (Join-Path $office 'lan-caddy.log') -Wait
        Start-Sleep -Seconds 10
    }
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
