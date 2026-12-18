"""Dedicated Linux Codex profile for Sellbird. No integration with the Windows IDE profile."""
import contextlib
import os
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path("/home/sellbird/app")
RUNTIME = Path("/home/sellbird/.local/share/ttk-sellbird")
PROFILE = RUNTIME / "codex"
WORK = RUNTIME / "operator"
VENV = ROOT / ".venv/bin/python"
CODEX = "/usr/local/bin/codex"


def linux_path(path):
    path=Path(path).resolve()
    if len(path.drive)!=2 or path.drive[1]!=":":
        raise ValueError("Install the dashboard on a local Windows drive.")
    return "/mnt/"+path.drive[0].lower()+path.as_posix()[2:]


def local_profile():
    os.umask(0o077)
    for folder in (RUNTIME,PROFILE,WORK):
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        if folder.is_symlink() or folder.stat().st_uid!=os.getuid() or folder.stat().st_mode & 0o077:
            raise RuntimeError("The dedicated operator folder must be private.")
    os.environ.update(CODEX_HOME=str(PROFILE), SELLBIRD_HOME=str(ROOT), HOME=str(WORK))
    os.chdir(WORK)


def write_profile():
    from sellbird import codex,mcp_install
    # Sellbird's own Codex runtime starts separately with a tool-less temporary profile.
    # This profile is for the interactive operator alone. Give it only the local stdio server.
    entry=mcp_install.server_entry()
    if entry["env"]!={"SELLBIRD_HOME":str(ROOT)} or Path(entry["command"])!=VENV:
        raise RuntimeError("Unexpected shared Sellbird MCP configuration")
    config=(
        '# TTK operator. The MCP server is bound to the original shared test database.\n'
        'cli_auth_credentials_store = "file"\n'
        'forced_login_method = "chatgpt"\n'
        'sandbox_mode = "read-only"\n'
        'approval_policy = "on-request"\n'
        'web_search = "disabled"\n'
        'project_doc_max_bytes = 0\n'
        '[features]\n'+''.join(f'{name} = false\n' for name in codex.DISABLED_FEATURES)+'\n'
        +mcp_install.render_codex_block(entry)+'\n'
    )
    target=PROFILE/"config.toml"
    if target.is_symlink():
        raise ValueError("Expected a regular operator configuration.")
    if not target.exists():
        with target.open("x", encoding="utf-8") as file:
            file.write(config)
    elif target.read_text("utf-8")!=config:
        raise ValueError("Existing operator config differs. It was not overwritten.")


def bridge(py):
    module=runpy.run_path(str(Path(__file__).with_name("sellbird_codex_bridge.py")))
    return module["bridge"](py)


def network(proxy):
    return {"HTTPS_PROXY":proxy,"HTTP_PROXY":proxy,"NO_PROXY":"127.0.0.1,localhost,::1"}


def logged_in():
    return subprocess.run([CODEX,"login","status"],cwd=WORK,timeout=12,
                          stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode==0


def valid_browser_login(url):
    from urllib.parse import urlsplit, parse_qs

    if not isinstance(url,str) or len(url)>12288 or any(ord(c)<=32 for c in url):
        return False
    try:
        parts=urlsplit(url)
        redirect=parse_qs(parts.query).get("redirect_uri",[])
        return (parts.scheme=="https" and parts.netloc in ("auth.openai.com","chatgpt.com")
                and len(redirect)==1 and redirect[0] in
                {f"http://{host}:{port}/auth/callback"
                 for host in ("127.0.0.1","localhost") for port in (1455,1456,1457)})
    except ValueError:
        return False


async def login_firefox(proxy):
    """Use the official local app-server OAuth flow. No codes or links in the logs."""
    import asyncio
    import json
    browser=Path("/mnt/c/Program Files/Mozilla Firefox/firefox.exe")
    if not browser.is_file():
        raise RuntimeError("Firefox is missing")
    proc=await asyncio.create_subprocess_exec(
        CODEX,"app-server","--listen","stdio://",cwd=WORK,
        env={**os.environ,**network(proxy)},
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,limit=1<<20)

    async def send(method,params,number=None):
        msg={"method":method,"params":params}
        if number is not None:
            msg["id"]=number
        proc.stdin.write(json.dumps(msg).encode()+b"\n")
        await proc.stdin.drain()

    async def receive(number):
        while line:=await proc.stdout.readline():
            reply=json.loads(line)
            if number is not None and reply.get("id")==number:
                if "error" in reply:
                    raise RuntimeError("Codex refused this operation")
                return reply["result"]
            if number is None and reply.get("method")=="account/login/completed":
                return reply["params"]
        raise RuntimeError("Codex closed")

    try:
        await send("initialize",{"clientInfo":{"name":"ttk_sellbird","version":"1.0"}},1)
        await asyncio.wait_for(receive(1),15)
        await send("initialized",{})
        await send("account/login/start",{"type":"chatgpt"},2)
        result=await asyncio.wait_for(receive(2),30)
        if not valid_browser_login(result.get("authUrl")):
            raise RuntimeError("Unexpected authorization endpoint")
        subprocess.Popen([str(browser),"-private-window",result["authUrl"]],cwd="/tmp",
                         stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,start_new_session=True)
        print("В приватном окне Firefox выберите второй аккаунт и подтвердите вход. Это окно оставьте открытым.",flush=True)
        done=await asyncio.wait_for(receive(None),600)
        return 0 if done.get("success") and done.get("loginId")==result.get("loginId") else 1
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(),3)
        except asyncio.TimeoutError:
            proc.terminate()
            await proc.wait()


def login(py, browser=False):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("Вход доступен только в локальном интерактивном окне.")
    if logged_in():
        result=verify_account(py)
        if result==0:
            print("Вход в Sellbird уже выполнен. Действующая учётная запись сохранена.")
            return 0
        if result!=3:
            print("Не удалось проверить подключение. Проверьте Happ. Учётная запись сохранена.")
            return 1
        print("Сеанс Sellbird истёк. Подтвердите повторный вход в тот же аккаунт.")
    print("Вход только для Sellbird. Используйте отдельную учётную запись ChatGPT.",flush=True)
    with bridge(py) as proxy:
        if browser:
            import asyncio
            try:
                code=asyncio.run(login_firefox(proxy))
            except (OSError,ValueError,RuntimeError,KeyError,TimeoutError):
                print("Не удалось завершить вход через Firefox. Проверьте подключение и повторите.")
                return 1
        else:
            print("Откройте адрес в приватном окне браузера. Никому не передавайте код.",flush=True)
            code=subprocess.call([CODEX,"login","--device-auth"],cwd=WORK,
                                 env={**os.environ,**network(proxy)})
    if code or not logged_in():
        print("Вход не подтверждён.")
        return 1
    print("Вход для Sellbird выполнен. Это окно можно закрыть.")
    return 0


def is_panel_ready():
    from sellbird import dashboard_instance
    import http.client
    import json
    try:
        info=dashboard_instance.read(ROOT/"data")
        if not info or info.host!="127.0.0.1" or info.port!=5555:
            return False
        with contextlib.closing(http.client.HTTPConnection(info.host,info.port,timeout=2)) as conn:
            conn.request("GET","/api/instance")
            res=conn.getresponse()
            return res.status==200 and json.loads(res.read(4096)).get("instance")==info.instance
    except (OSError,ValueError,TypeError,http.client.HTTPException):
        return False


def install_provider(bridge_address):
    """Pass proxy settings only to isolated Codex children. Local MCP calls stay local."""
    from sellbird import codex
    original=codex.build_child_env
    def child_env(private_root,codex_home,base_env=None):
        out=original(private_root,codex_home,base_env)
        out.update(network(bridge_address))
        return out
    codex.build_child_env=child_env


def serve_shared(py):
    """Serve the existing, local-only test app. Never run the sending loop."""
    import fcntl
    import socket
    import uvicorn
    from sellbird import dashboard as dash, dashboard_instance
    if dash.DB_PATH.parent.resolve()!=(ROOT/"data").resolve():
        raise RuntimeError("Unexpected shared database")
    with (RUNTIME/"panel.lock").open("a") as lease:
        try:
            fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        if is_panel_ready():
            return 0
        with bridge(py) as proxy, socket.socket() as sock:
            install_provider(proxy)
            sock.bind(("127.0.0.1",5555))
            dash.token_store.get()
            dashboard_instance.write(ROOT/"data",host="127.0.0.1",port=5555,instance=dash.INSTANCE_ID)
            try:
                uvicorn.Server(uvicorn.Config(dash.app,access_log=False,log_level="warning",
                    proxy_headers=False,server_header=False)).run(sockets=[sock])
            finally:
                dashboard_instance.remove(ROOT/"data",instance=dash.INSTANCE_ID)
    return 0


def ensure_shared(py):
    import time
    if is_panel_ready():
        return
    child=subprocess.Popen([sys.executable,"-I","-B",str(Path(__file__).absolute()),"panel",py],
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
    for _ in range(60):
        if is_panel_ready():
            return
        if child.poll() not in (0,None):
            break
        time.sleep(.25)
    raise RuntimeError("Не удалось открыть общую панель Sellbird.")


def isolated(command, env):
    """Hide all personal workspaces and Windows drives only in the operator process tree."""
    return subprocess.call(["/usr/bin/unshare","--user","--map-root-user","--mount","--propagation","private",
                            "--pid","--fork","--mount-proc","--",sys.executable,"-I","-B","-c",ISOLATE,
                            os.readlink("/proc/self/ns/mnt"),*command],env=env,cwd=WORK)


ISOLATE = r"""
import os,subprocess,sys
from pathlib import Path
if os.readlink("/proc/self/ns/mnt")==sys.argv[1] or os.getpid()!=1:
    raise SystemExit("Private mount namespace required")
for directory in ("/home/sellbird/kpi-workspaces", "/home/sellbird/.codex", "/mnt"):
    if not Path(directory).exists():
        continue
    if Path(directory).is_symlink():
        raise SystemExit("Unexpected link")
    subprocess.run(["/usr/bin/mount","-t","tmpfs","-o","size=64k,ro,nosuid,nodev,noexec",
                    "tmpfs",directory],check=True)
    if os.listdir(directory):
        raise SystemExit("Isolation check failed")
os.execv("/usr/bin/setpriv",["setpriv","--no-new-privs","--bounding-set=-all",
                             "--inh-caps=-all","--ambient-caps=-all","--",*sys.argv[2:]])
"""


def operator_session(py):
    write_profile()
    if not logged_in():
        print("Сначала выполните вход через Sellbird-Codex-Login.cmd.")
        return 1
    ensure_shared(py)
    with bridge(py) as proxy:
        return isolated([CODEX,"--no-alt-screen","--sandbox","read-only","--ask-for-approval","on-request",
                         "--cd",str(WORK)],{**os.environ,**network(proxy)})


def verify_account(py):
    import asyncio
    from sellbird.codex import CodexClient, CodexError
    with bridge(py) as proxy:
        install_provider(proxy)
        try:
            asyncio.run(CodexClient().preflight(timeout=45))
            print("Sellbird verified the Codex account and model with no tools or prompt.")
            return 0
        except CodexError as exc:
            print("Codex validation failed:",exc.kind)
            return 3 if exc.kind=="auth" else 1


def windows(action):
    if action not in ("login","browser","setup","status","session","panel","check"):
        return 2
    env={**os.environ,"WSL_UTF8":"1"}
    return subprocess.call(["wsl.exe","-d","Sellbird-Ubuntu","-u","sellbird","--cd","/tmp","--",
        "env","-i","HOME=/home/sellbird","PATH=/usr/local/bin:/usr/bin:/bin","LANG=C.UTF-8",
        "TERM=xterm-256color","/home/sellbird/app/.venv/bin/python","-I","-B",linux_path(__file__),
        action,linux_path(sys.executable)],env=env)


def main():
    if os.name=="nt":
        return windows(sys.argv[1] if len(sys.argv)==2 else "help")
    if len(sys.argv)!=3:
        return 2
    action, py=sys.argv[1:]
    local_profile()
    if action=="setup":
        write_profile()
        print("Prepared operator profile; default login untouched.")
        return 0
    if action=="panel":
        return serve_shared(py)
    if action=="session":
        return operator_session(py)
    if action=="check":
        return verify_account(py)
    if action=="status":
        print("Dedicated Sellbird login:", "ready" if logged_in() else "not connected")
        return 0
    if action in ("login","browser"):
        write_profile()
        return login(py,action=="browser")
    return 2


if __name__=="__main__":
    raise SystemExit(main())
