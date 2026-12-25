"""Start the office HTTPS supervisor without allocating a Windows Terminal tab."""
import os
from pathlib import Path
import subprocess


if __name__ == '__main__':
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = Path(__file__).resolve().with_suffix('.ps1')
    subprocess.Popen(
        [str(powershell), '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden',
         '-ExecutionPolicy', 'Bypass', '-File', str(script)],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
