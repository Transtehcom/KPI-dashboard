"""Run one personal workspace using the shared WSL Sellbird installation."""
import asyncio
import contextlib
import runpy
import base64
import fcntl
import json
import os
import re
import socket
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


def configure_brain(root):
    """Select the company's provider in both seeded and existing personal homes."""
    import tempfile
    import yaml
    path = root / "sellbird.yaml"
    text = path.read_text(encoding="utf-8")
    config = yaml.safe_load(text) or {}
    brain = config.get("brain") or {}
    if brain.get("provider") == "codex":
        return
    if "brain" not in config:
        text = text.rstrip() + "\n\nbrain:\n  provider: codex\n"
    else:
        # Model names and reasoning levels from a different provider cannot be reused.
        config["brain"] = {"provider": "codex"}
        text = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False) as tmp:
        tmp.write(text)
    os.replace(tmp.name, path)


def claim_workspace(lease):
    # The outgoing server may have closed its listener while still finishing
    # a request. Remain inside the dashboard's 16-second startup window.
    deadline = time.monotonic() + 10
    while True:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(.15)


def main():
    key, mode = sys.argv[1:]
    if not re.fullmatch(r"[a-f0-9]{32}", key) or mode not in ("demo", "live", "pilot"):
        raise ValueError("Invalid workspace")
    os.umask(0o077)
    root = Path("/home/sellbird/kpi-workspaces") / mode / key
    root.mkdir(parents=True, exist_ok=True)
    lease = (root / ".worker.lock").open("a")
    if not claim_workspace(lease):
        return
    os.chdir(root)
    os.environ.update(HOME=str(root), SELLBIRD_HOME=str(root), XDG_CONFIG_HOME=str(root / ".config"))
    operator = None
    with contextlib.ExitStack() as stack:
        if mode == "live":
            operator = runpy.run_path(str(Path(__file__).with_name("sellbird_operator.py")))
            # The worker must not inherit the Windows user's or the old WSL user's login.
            os.environ["CODEX_HOME"] = str(operator["PROFILE"])
            py = os.environ.get("TTK_WINDOWS_PYTHON", "")
            if py and Path(py).is_file():
                address = stack.enter_context(operator["bridge"](py))
                operator["install_provider"](address)
            else:
                # A misconfigured launcher must still serve manual drafts.
                operator = None
        serve_personal(root, mode, operator)


def serve_personal(root, mode, operator):
    from sellbird import home
    home.seed_home(root, home.bundled_defaults())
    configure_brain(root)
    from sellbird import dashboard as dash, dashboard_instance
    from sellbird.workspace_home import Home
    from sellbird.config import load_config, EnvConfig
    from sellbird.models.prospect import Prospect
    from sellbird.agents.sender import Sender
    from fastapi import APIRouter, HTTPException, Request
    import uvicorn

    router = APIRouter()
    letters = runpy.run_path(str(Path(__file__).with_name("sellbird_workspace_letters.py")))
    letters["add_routes"](router, dash, root)
    if operator is not None:
        writer = runpy.run_path(str(Path(__file__).with_name("sellbird_writer.py")))
        writer["add_routes"](router, operator)
    dispatch_lock = asyncio.Lock()

    @router.get("/api/agent/report")
    async def personal_report(limit: int = 12):
        report = await dash.agent_report(limit)
        manual = await dash.query_db("""
            SELECT count(*) AS n FROM outbox
            WHERE kind = 'manual' AND created_at >= datetime('now', '-1 day')
        """)
        if manual:
            report["day"]["manual_drafts"] = manual[0]["n"]
        return report

    @router.post("/api/personal/draft")
    async def draft(request: Request):
        data = await request.json()
        address = str(data.get("to", "")).strip()
        subject = str(data.get("subject", "")).strip()
        body = str(data.get("body", "")).strip()
        if (len(address) > 254 or not re.fullmatch(r"[\w.+%-]+@[\w.-]+\.[a-zA-Z]{2,}", address, re.ASCII)
                or not subject or len(subject) > 250 or "\n" in subject or "\r" in subject
                or not body or len(body) > 30000):
            raise HTTPException(400, "Проверьте получателя, тему и текст письма")
        state = dash._state()
        await state.init_db()
        prospect = await state.add_prospect(Prospect(email=address, source="manual"))
        item = await state.add_outbox_item(prospect_id=prospect, to_email=address, subject=subject, body=body,
                                          send_at=datetime.now(timezone.utc).isoformat(), kind="manual",
                                          campaign_id="manual-" + uuid.uuid4().hex, provider="smtp")
        return {"success": bool(item), "id": item}

    async def deliver(request, item_id=None):
        encoded = request.headers.get("X-KPI-Transport", "")
        if not encoded:
            raise HTTPException(409, "Подключите личный ящик для отправки")
        account = json.loads(base64.b64decode(encoded, validate=True))
        state = dash._state()
        await state.init_db()
        config = load_config(str(root / "sellbird.yaml"))
        config.persona.email = account["address"]
        config.persona.name = account["name"]
        config.channels.email.provider = "smtp"
        config.channels.email.require_approval = True
        async with dispatch_lock:
            if await state.get_setting("sending_paused"):
                raise HTTPException(409, "Отправка приостановлена")
            if item_id is not None:
                count = await state.approve_outbox(item_id or None)
                if item_id and not count:
                    return {"success": False, "message": "Черновик уже обработан"}
            env = EnvConfig(smtp_host="smtp.mail.ru", smtp_port=465,
                            smtp_username=account["address"], smtp_password=account.get("password", ""))
            capture = None
            if account.get("preview"):
                if mode != "demo":
                    raise HTTPException(409, "Неверный режим отправки")
                if "/home/sellbird/kpi-workspaces/preview-packages" not in sys.path:
                    sys.path.append("/home/sellbird/kpi-workspaces/preview-packages")
                from aiosmtpd.smtp import SMTP
                from email import policy
                from email.parser import BytesParser
                from email.utils import parseaddr
                password = uuid.uuid4().hex
                address = account["address"]
                class Capture:
                    async def handle_DATA(self, server, session, envelope):
                        content = envelope.original_content
                        message = BytesParser(policy=policy.default).parsebytes(content)
                        if envelope.mail_from != address or parseaddr(str(message["From"]))[1] != address:
                            return "553 Wrong workspace sender"
                        folder = root / "data" / "smtp-capture"
                        folder.mkdir(exist_ok=True)
                        (folder / (uuid.uuid4().hex + ".eml")).write_bytes(content)
                        return "250 Stored locally"
                def authenticated(mechanism, login, supplied):
                    return login == address.encode() and supplied == password.encode()
                capture = await asyncio.get_running_loop().create_server(
                    lambda: SMTP(Capture(), auth_required=True, auth_require_tls=False, auth_callback=authenticated),
                    "127.0.0.1", 0)
                env.smtp_host, env.smtp_port = "127.0.0.1", capture.sockets[0].getsockname()[1]
                env.smtp_password = password
            try:
                sender = Sender(None, state, config, env)
                await sender._drain_due()
            finally:
                if capture:
                    capture.close()
                    await capture.wait_closed()
            if item_id == "":
                return {"success": True, "approved": count, "held": await state.count_held_for_review()}
            return {"success": True}

    @router.post("/api/outbox/{item_id}/approve")
    async def approve(item_id: str, request: Request):
        return await deliver(request, item_id)

    @router.post("/api/outbox/approve-all")
    async def approve_all(request: Request):
        return await deliver(request, "")

    @router.post("/api/personal/dispatch")
    async def dispatch(request: Request):
        return await deliver(request)

    app = dash.build_app(routers=[router])
    if mode=="pilot":
        from fastapi.responses import JSONResponse

        @app.middleware("http")
        async def drafts_only(request, call_next):
            path=request.url.path
            if request.method not in ("GET","HEAD") and not (request.method=="POST" and (
                    path in ("/api/pane/code","/api/pane/redeem","/api/personal/draft","/api/personal/letterbook")
                    or re.fullmatch(r"/api/outbox/[A-Za-z0-9_-]+/edit",path))):
                return JSONResponse({"error":"На стенде доступны только черновики."},status_code=403)
            return await call_next(request)
    app.state.home = Home.for_root(root, mode="hosted")
    # Keep one bound socket through publication and startup. Another workspace
    # cannot take this port between selecting it and serving the first request.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        dash.token_store.get()
        dashboard_instance.write(root / "data", host="127.0.0.1", port=port, instance=dash.INSTANCE_ID)
        try:
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, proxy_headers=False))
            server.run(sockets=[sock])
        finally:
            dashboard_instance.remove(root / "data", instance=dash.INSTANCE_ID)


if __name__ == "__main__":
    main()
