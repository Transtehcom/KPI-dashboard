# Следит за локальным приложением. Обратный SSH-туннель включается только явным параметром -Vps.
param(
    [string]$Vps,
    [string]$TunnelUser = "kpitunnel",
    [int]$RemotePort = 18081,
    [string]$Key = "$env:USERPROFILE\.ssh\kpi_tunnel_ed25519",
    [int]$RunningDashboardId = 0
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $root
$log = Join-Path $root "data\office-autostart.log"
New-Item -ItemType Directory -Force (Join-Path $root "data") | Out-Null

function Log($msg) {
    $line = "{0:yyyy-MM-dd HH:mm:ss} {1}" -f (Get-Date), $msg
    if ((Test-Path $log) -and (Get-Item $log).Length -gt 1MB) { Move-Item $log "$log.old" -Force }
    try { Add-Content -Path $log -Value $line -Encoding UTF8 } catch {}  # занятый журнал не должен останавливать сторожа
}

# Один сторож на локальный дашборд
$mutex = New-Object System.Threading.Mutex($false, "Local\kpi-dashboard-office")
try { $ownsMutex = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $ownsMutex = $true }
if (!$ownsMutex) { $mutex.Dispose(); exit 0 }

$port = (Get-Content (Join-Path $root "config.json") -Raw -Encoding UTF8 | ConvertFrom-Json).server.port
if (-not $port) { $port = 8080 }

# настоящий Python: «python» из WindowsApps — заглушка Магазина (после обновления Windows она отвечает кодом 9009), её пропускаем
function Find-Python {
    $cand = @(Join-Path $root "python\python.exe")
    $cand += @(Get-ChildItem "$env:LOCALAPPDATA\Python\pythoncore-*\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
               "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName })
    $cand += @(Get-Command python -All -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
    foreach ($c in $cand) {
        if (-not $c -or -not (Test-Path $c) -or $c -match "\\WindowsApps\\") { continue }
        & $c --version *> $null
        if ($LASTEXITCODE -eq 0) { return $c }
    }
    throw "Python не найден: установите Python 3 или положите его в папку python\"
}
$py = Find-Python
$ssh = Join-Path $env:SystemRoot "System32\OpenSSH\ssh.exe"

# без обращения к Handle PowerShell не узнает код завершения процесса
function Keep-Handle { process { $null = $_.Handle; $_ } }

function Start-Dashboard {
    Log "запускаю дашборд: $py manage.py run"
    Start-Process -FilePath $py -ArgumentList "manage.py", "run" -WorkingDirectory $root -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $root "data\dashboard.out.log") -RedirectStandardError (Join-Path $root "data\dashboard.err.log") | Keep-Handle
}

function Start-Tunnel {
    Log "открываю туннель: ${Vps}:127.0.0.1:$RemotePort -> 127.0.0.1:$port"
    $a = @("-N", "-i", "`"$Key`"", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
           "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3", "-o", "StrictHostKeyChecking=yes",
           "-R", "127.0.0.1:${RemotePort}:127.0.0.1:$port", "$TunnelUser@$Vps")
    Start-Process -FilePath $ssh -ArgumentList $a -WindowStyle Hidden -PassThru `
        -RedirectStandardError (Join-Path $root "data\tunnel.err.log") | Keep-Handle
}

Log "старт"
if ($RunningDashboardId) {
    # При замене туннеля продолжаем следить за уже работающим веб-сервером.
    $dash = Get-Process -Id $RunningDashboardId -ErrorAction Stop | Keep-Handle
    $listener = Get-NetTCPConnection -State Listen -LocalPort $port -OwningProcess $RunningDashboardId -ErrorAction Stop
    if (!$listener -or $dash.Path -ne $py) { throw 'Указанный процесс не является веб-сервером дашборда' }
} else {
    $dash = Start-Dashboard
    Start-Sleep -Seconds 3
}
if ($Vps) { $tun = Start-Tunnel }
while ($true) {
    Start-Sleep -Seconds 15
    # любая ошибка внутри цикла (занят журнал, сбой запуска) не должна молча завершать сторожа
    try {
        if ($dash.HasExited) { Log "дашборд остановился (код $($dash.ExitCode)), перезапуск"; $dash = Start-Dashboard }
        if ($Vps -and $tun.HasExited) { Log "туннель закрылся (код $($tun.ExitCode)), переподключение"; $tun = Start-Tunnel }
    } catch {
        try { Log "ошибка сторожа: $($_.Exception.Message)" } catch {}
    }
}
