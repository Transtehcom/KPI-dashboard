"""Start only the local Sellbird test service after a sign-out or reboot."""
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import build_opener, ProxyHandler
from tkinter import messagebox
import json
import webbrowser

ORIGIN = "http://127.0.0.1:18157/"


def running():
    try:
        with build_opener(ProxyHandler({})).open(ORIGIN+"health", timeout=1) as r:
            info=json.load(r)
            return info.get("draftsOnly") is True and "updating" in info and "stage" in info
    except (OSError,ValueError,AttributeError):
        return False


def start():
    if not running():
        base=Path(__file__).resolve().parents[2]
        dashboard=Path.home()/"Documents"/"Cl"/"kpi-dashboard-repo"
        data=Path(os.environ["LOCALAPPDATA"])/"TTK"/"Sellbird-Pilot-1228"
        if not (dashboard/"config.json").is_file() or not (base/"app"/"sellbird_pilot.py").is_file():
            raise OSError("Проверьте папку дашборда и отдельную копию Sellbird.")
        proc=subprocess.Popen([str(Path(sys.executable).with_name("pythonw.exe")),
            "-B","-m","app.sellbird_pilot","--dashboard",str(dashboard),"--data",str(data)],
            cwd=base,creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(25):
            time.sleep(.2)
            if running():
                break
            if proc.poll() is not None:
                break
        if not running():
            raise OSError("Проверьте доступность локального порта 18157 и базы дашборда.")
    webbrowser.open(ORIGIN)


if __name__=="__main__":
    try:
        start()
    except OSError as error:
        messagebox.showerror("Тестовый Sellbird",str(error))
