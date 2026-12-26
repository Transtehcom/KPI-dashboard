[CmdletBinding()]
param(
    [ValidateRange(1024,65535)][int]$Port = 18786,
    [string]$Snapshot = (Join-Path $PSScriptRoot '..\data\private-rust'),
    [string]$Python = 'python',
    [switch]$Restart,
    [switch]$Stop,
    [switch]$NativeOnly
)
$ErrorActionPreference = 'Stop'
$root = (Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
if ($Port -in @(8081,8082,443,8443,5555)) { throw 'Reserved service port' }
$bundle = Join-Path $root 'data\rust-runs'
$pointer = Join-Path $bundle ("preview-" + $Port + ".json")
$existing = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
if ($existing.Count) {
    if ((!$Restart -and !$Stop) -or !(Test-Path -LiteralPath $pointer)) {throw 'Port already in use'}
    $old = Get-Content -LiteralPath $pointer -Raw -Encoding UTF8 | ConvertFrom-Json
    $owned = (Get-Process -Id $old.pid -ErrorAction Stop)
    if ($existing.Count -ne 1 -or $existing[0].OwningProcess -ne $owned.Id -or $owned.Path -ne $old.path -or
        !$owned.Path.StartsWith(($bundle+'\'), [System.StringComparison]::OrdinalIgnoreCase) -or
        $owned.Name -ne 'ttk-dashboard' -or $existing[0].LocalAddress -ne '127.0.0.1') {throw 'Port owner changed'}
}
if ($Stop) {
    if ($Restart) { throw 'Choose Stop or Restart' }
    if ($existing.Count) {
        $owned.Kill()
        if (!$owned.WaitForExit(6000)) {throw 'Preview has not exited'}
    }
    return
}
$snapshotPath = (Get-Item -LiteralPath $Snapshot).FullName
$meta = Get-Content -LiteralPath (Join-Path $snapshotPath 'snapshot.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($meta.test_snapshot -ne 1 -or $meta.sellbird_drafts_only -ne $true) {throw 'Expected isolated snapshot only'}
$compilerOutput = Join-Path $PSScriptRoot 'target\release'
$exe = Join-Path $compilerOutput 'ttk-dashboard.exe'
if (!(Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'Build the Rust release first' }
$py = (& $Python -I -c "import sys; print(sys.executable)").Trim()
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $py -PathType Leaf)) { throw 'Python interpreter not found' }
$sqlite = Join-Path (Split-Path -Parent $py) 'DLLs\sqlite3.dll'
if (!(Test-Path -LiteralPath $sqlite)) { $sqlite = Join-Path $env:SQLITE3_LIB_DIR 'sqlite3.dll' }
$release = Join-Path $bundle ([Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $release -Force | Out-Null
foreach ($artifact in @($exe, (Join-Path $compilerOutput 'ttk_dashboard.dll'), $sqlite)) {
    Copy-Item -LiteralPath $artifact -Destination $release
}
$exe = Join-Path $release 'ttk-dashboard.exe'
$arguments = @('--root',('"{0}"' -f $root),'--data',('"{0}"' -f $snapshotPath),'--port',"$Port",'--python',('"{0}"' -f $py))
if ($NativeOnly) { $arguments += '--native-only' }
if ($existing.Count) {
    $owned.Kill()
    if (!$owned.WaitForExit(6000)) {throw 'Previous test process has not exited'}
}
$web = Start-Process -FilePath $exe -ArgumentList $arguments -WindowStyle Hidden -WorkingDirectory $PSScriptRoot -PassThru -RedirectStandardOutput (Join-Path $release 'server.log') -RedirectStandardError (Join-Path $release 'server.err')
$endpoint = "http://127.0.0.1:$Port/"
for ($i=0; $i -lt 100; $i++) {
    if ($web.HasExited) { throw ('Preview exited, code ' + $web.ExitCode + '. See ' + (Join-Path $release 'server.err')) }
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri $endpoint -TimeoutSec 2
        if ($response.StatusCode -eq 200 -and $response.Headers['X-TTK-Engine'] -eq 'rust') {
            @{pid=$web.Id; path=$exe} | ConvertTo-Json | Set-Content -LiteralPath $pointer -Encoding UTF8
            Write-Output ("Verified " + $endpoint + " PID " + $web.Id)
            exit 0
        }
    } catch {}
    Start-Sleep -Milliseconds 180
}
throw 'Preview was not ready in time. Check local server logs.'
