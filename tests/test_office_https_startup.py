import os
from pathlib import Path
import runpy
import subprocess
from unittest import TestCase, mock


class OfficeHTTPSStartup(TestCase):
    def test_runs_existing_supervisor_without_a_console(self):
        launcher = Path(__file__).resolve().parents[1] / 'deploy' / 'windows' / 'office-https.pyw'
        with mock.patch.dict(os.environ, {'SystemRoot': 'C:/Windows'}), \
                mock.patch.object(subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True), \
                mock.patch.object(subprocess, 'Popen') as start:
            runpy.run_path(str(launcher), run_name='__main__')
        start.assert_called_once()
        args = start.call_args.args[0]
        self.assertEqual(Path(args[0]), Path('C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'))
        self.assertEqual(args[-2:], ['-File', str(launcher.with_suffix('.ps1'))])
        self.assertIn('-NonInteractive', args)
        self.assertEqual(start.call_args.kwargs['creationflags'], 0x08000000)
        for fd in ('stdin', 'stdout', 'stderr'):
            self.assertEqual(start.call_args.kwargs[fd], subprocess.DEVNULL)
