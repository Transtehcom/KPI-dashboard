"""Use the active Windows HTTPS proxy from the isolated Sellbird Codex child.

Only loopback CONNECT to the three fixed Codex endpoints on 443 is supported.
TLS starts and ends in the CLI. This bridge never terminates TLS or logs traffic.
"""
import contextlib
import os
from pathlib import Path, PureWindowsPath
import re
import socket
import socketserver
import subprocess
import sys
import threading

HOSTS = frozenset({"auth.openai.com","api.openai.com","chatgpt.com"})
FORBIDDEN = b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
UNAVAILABLE = b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"


def destination(request):
    matched = re.fullmatch(rb"CONNECT ([a-z0-9.-]+):443 HTTP/1\.[01]\r\n", request)
    if matched:
        host = matched[1].decode("ascii")
        if host in HOSTS:
            return host
    return None


def windows_endpoint():
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
        if not winreg.QueryValueEx(key,"ProxyEnable")[0]:
            raise OSError("Proxy disabled")
        raw = winreg.QueryValueEx(key,"ProxyServer")[0]
    rule = next((s[6:] for s in raw.split(";") if s.startswith("https=")),raw)
    match = re.fullmatch(r"(?:http://)?(?:127\.0\.0\.1|localhost):(\d{1,5})",rule)
    if not match or not 1<=int(match[1])<=65535:
        raise OSError("Expected a loopback proxy")
    return "127.0.0.1",int(match[1])


def from_windows(host):
    if host not in HOSTS:
        return 2
    try:
        upstream=socket.create_connection(windows_endpoint(),timeout=8)
        upstream.settimeout(180)
        target=host+":443"
        upstream.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode("ascii"))
        buf=b""
        while b"\r\n\r\n" not in buf:
            block=upstream.recv(2048)
            if not block or len(buf)>8192:
                raise OSError("Proxy failed")
            buf+=block
        if not re.match(rb"HTTP/1\.[01] 200 ",buf):
            raise OSError("Proxy refused")
    except OSError:
        os.write(sys.stdout.fileno(),UNAVAILABLE)
        return 1
    with upstream:
        def upload():
            try:
                while data:=os.read(sys.stdin.fileno(),65536):
                    upstream.sendall(data)
            except OSError:
                pass
            finally:
                with contextlib.suppress(OSError):
                    upstream.shutdown(socket.SHUT_WR)
        threading.Thread(target=upload,daemon=True).start()
        try:
            sys.stdout.buffer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n"+buf.split(b"\r\n\r\n",1)[1])
            sys.stdout.buffer.flush()
            while data:=upstream.recv(65536):
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
        except OSError:
            pass
    return 0


def windows_path(path):
    match=re.fullmatch(r"/mnt/([a-z])/(.+)",str(path))
    if not match:
        raise ValueError("The bridge must live in the dashboard checkout.")
    return str(PureWindowsPath(match[1].upper()+":/",match[2]))


class Tunnel(socketserver.StreamRequestHandler):
    rbufsize = 0

    def handle(self):
        if self.client_address[0]!="127.0.0.1":
            return
        self.request.settimeout(10)
        host=destination(self.rfile.readline(512))
        if not host:
            self.wfile.write(FORBIDDEN)
            return
        for _ in range(50):
            line=self.rfile.readline(2048)
            if line==b"\r\n":
                break
            if not line.endswith(b"\r\n"):
                return
        else:
            return
        with self.server.slots:
            self.request.settimeout(180)
            try:
                p=subprocess.Popen([self.server.python,"-I","-B",windows_path(Path(__file__).absolute()),
                                    "connect",host],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL,bufsize=0,cwd="/tmp")
            except (OSError,ValueError):
                self.wfile.write(UNAVAILABLE)
                return
            def upload():
                try:
                    while data:=self.request.recv(65536):
                        part=memoryview(data)
                        while part:
                            sent=p.stdin.write(part)
                            if not sent:
                                return
                            part=part[sent:]
                except (OSError,ValueError):
                    pass
                finally:
                    with contextlib.suppress(OSError):
                        p.stdin.close()
            try:
                threading.Thread(target=upload,daemon=True).start()
                while data:=p.stdout.read(65536):
                    self.request.sendall(data)
            except OSError:
                pass
            finally:
                with contextlib.suppress(OSError):
                    self.request.shutdown(socket.SHUT_RDWR)
                p.stdout.close()
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    p.terminate()
                    p.wait(timeout=5)


class Loopback(socketserver.ThreadingTCPServer):
    daemon_threads=True

    def handle_error(self,request,client_address):
        pass


@contextlib.contextmanager
def bridge(python):
    if not python or not Path(python).is_file():
        raise ValueError("Windows Python not found")
    with Loopback(("127.0.0.1",0), Tunnel) as relay:
        relay.python=str(python)
        relay.slots=threading.BoundedSemaphore(10)
        thread=threading.Thread(target=relay.serve_forever,args=(.15,),daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:"+str(relay.server_address[1])
        finally:
            relay.shutdown()
            thread.join(timeout=3)


if __name__=="__main__":
    if os.name!="nt" or len(sys.argv)!=3 or sys.argv[1]!="connect":
        raise SystemExit(2)
    raise SystemExit(from_windows(sys.argv[2]))
