# Run in an interactive Windows PowerShell STA session with the built executable.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class PetTestKeyboard {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern void keybd_event(byte key, byte scan, uint flags, UIntPtr info);
}
'@
$exe = (Resolve-Path (Join-Path $PSScriptRoot '../build/TTK-Goat-3D.exe')).Path
$type = [Reflection.Assembly]::LoadFile($exe).GetType('Goat')
$flags = [Reflection.BindingFlags]'Instance,NonPublic'
$pet = [Activator]::CreateInstance($type,$true)
$field = $type.GetField('current',$flags)
$hostWindow = New-Object Windows.Window
$hostWindow.Title = 'TTK Goat release check'
$hostWindow.SizeToContent = 'WidthAndHeight'
$stack = New-Object Windows.Controls.StackPanel
$ordinary = New-Object Windows.Controls.TextBox
$ordinary.Width = 210
$secret = New-Object Windows.Controls.PasswordBox
[void]$stack.Children.Add($ordinary)
[void]$stack.Children.Add($secret)
$hostWindow.Content = $stack
function Wait-Pose([string[]]$Names, [int]$Timeout = 3500) {
    $start = [Diagnostics.Stopwatch]::StartNew()
    do {
        $pet.Dispatcher.Invoke([Windows.Threading.DispatcherPriority]::Background,[Action]{})
        if ($Names -contains $field.GetValue($pet)) { return }
        Start-Sleep -Milliseconds 10
    } while ($start.ElapsedMilliseconds -lt $Timeout)
    throw "Expected $Names, got $($field.GetValue($pet))"
}
try {
    $pet.Show()
    $hostWindow.Show()
    [void]$hostWindow.Activate()
    $handle = (New-Object Windows.Interop.WindowInteropHelper $hostWindow).Handle
    $waitForActivation = [Diagnostics.Stopwatch]::StartNew()
    while ([PetTestKeyboard]::GetForegroundWindow() -ne $handle) {
        if ($waitForActivation.Elapsed.TotalSeconds -gt 90) { throw 'Test window must be in the foreground.' }
        $hostWindow.Dispatcher.Invoke([Windows.Threading.DispatcherPriority]::Background,[Action]{})
        Start-Sleep -Milliseconds 20
    }
    [void]$secret.Focus()
    if (!$secret.IsKeyboardFocused) { throw 'Test password field did not obtain focus.' }
    Wait-Pose @('hide')
    [void]$ordinary.Focus()
    Wait-Pose @('idle','blink','breathe')
    if ([PetTestKeyboard]::GetForegroundWindow() -ne $handle -or !$ordinary.IsKeyboardFocused) {
        throw 'Test field did not obtain focus.'
    }
    try {
        [PetTestKeyboard]::keybd_event(65,0,0,[UIntPtr]::Zero)
        Wait-Pose @('k65')
    } finally { [PetTestKeyboard]::keybd_event(65,0,2,[UIntPtr]::Zero) }
    Write-Output 'PASS: protected field, ordinary field, A key frame, nonactivating overlay.'
} finally {
    $pet.Close()
    $hostWindow.Close()
}
