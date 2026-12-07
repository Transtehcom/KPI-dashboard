$ErrorActionPreference = 'Stop'
$petRoot = Split-Path $PSScriptRoot
$petBuild = Join-Path $petRoot 'build'
$framework = [Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory()
if (!(Test-Path (Join-Path $framework 'WPF/PresentationCore.dll'))) {
    $framework = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319'
}
$references = @('WindowsBase','PresentationCore','PresentationFramework','UIAutomationClient','UIAutomationTypes') | ForEach-Object {
    '/reference:' + (Join-Path $framework "WPF/$_.dll")
}
$payload = Join-Path $petBuild 'goat.zip'
if (!(Test-Path $payload)) { throw 'Generate build/goat.zip with art/render.py first.' }
$zig = Join-Path $petBuild 'compiler/ziglang/zig.exe'
if (!(Test-Path $zig)) { $zig = (Get-Command zig -ErrorAction Stop).Source }
$env:ZIG_GLOBAL_CACHE_DIR = Join-Path $petBuild 'zig-cache'
$scene = Join-Path $petRoot 'scene'
$dll = Join-Path $petBuild 'TTKScene.dll'
& $zig cc -target x86_64-windows-gnu -shared -O2 -ffast-math -s -o $dll (Join-Path $scene 'draw.c') (Join-Path $scene 'goat.c')
if ($LASTEXITCODE) { throw "3D compiler returned $LASTEXITCODE" }
& (Join-Path $framework 'csc.exe') /nologo /platform:x64 /target:winexe /optimize+ /utf8output $references /reference:System.IO.Compression.dll /reference:System.Xaml.dll "/resource:$payload,goat.zip" "/resource:$dll,TTKScene.dll" "/out:$petBuild/TTK-Goat-3D.exe" (Join-Path $PSScriptRoot 'Goat.cs') (Join-Path $PSScriptRoot 'NativeScene.cs') (Join-Path $PSScriptRoot 'KeyCaps.cs')
if ($LASTEXITCODE) { throw "Compiler returned $LASTEXITCODE" }
