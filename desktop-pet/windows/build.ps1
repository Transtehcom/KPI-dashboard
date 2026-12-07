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
& (Join-Path $framework 'csc.exe') /nologo /target:winexe /optimize+ /utf8output $references /reference:System.IO.Compression.dll /reference:System.Xaml.dll "/resource:$payload,goat.zip" "/out:$petBuild/TTK-Goat.exe" (Join-Path $PSScriptRoot 'Goat.cs')
if ($LASTEXITCODE) { throw "Compiler returned $LASTEXITCODE" }
