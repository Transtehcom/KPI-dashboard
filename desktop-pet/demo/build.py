"""Build a self-contained browser demo. Optional argument: inline fragment path."""
import base64
import ctypes
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
SCENE = ROOT / "scene"


def data_url(mime, content):
    return "data:" + mime + ";base64," + base64.b64encode(content).decode("ascii")


def fallback_atlas():
    # These short transitions also play in viewers which disable WebAssembly.
    lib = ctypes.CDLL(str(BUILD / "TTKScene.dll"))
    lib.pet_pixels.restype = ctypes.c_void_p
    lib.pet_step.argtypes = [ctypes.c_float]*3 + [ctypes.c_int]*3
    frames = []

    def snap():
        raw = ctypes.string_at(lib.pet_pixels(), 520*476*4)
        frame = Image.frombytes("RGBa", (520,476), raw, "raw", "BGRa").convert("RGBA")
        frames.append(frame.resize((280,256), Image.Resampling.LANCZOS))

    lib.pet_init()
    snap()
    for _ in range(8):
        lib.pet_step(.055,-999,-999,0,1,0)
        snap()
    for key in (65,80):
        lib.pet_init()
        for i in range(5):
            lib.pet_step(.055,-999,-999,0,0,key if i==0 else 0)
            snap()
    lib.pet_init()
    for _ in range(70):
        lib.pet_step(.04,-999,-999,0,0,0)
    snap()
    for i in range(90):
        lib.pet_step(.03,260+abs(i%20-10)*3,145,0,0,0)
    snap()
    atlas = Image.new("RGBA",(4*280,6*256))
    for i, frame in enumerate(frames):
        atlas.paste(frame, ((i%4)*280,(i//4)*256))
    data = io.BytesIO()
    atlas.save(data, format="WEBP",quality=81,method=5)
    return data.getvalue()


def build():
    zig = shutil.which("zig") or str(BUILD / "compiler/ziglang/zig.exe")
    wasm = BUILD / "goat-web.wasm"
    subprocess.run([zig,"cc","-target","wasm32-wasi","-mexec-model=reactor","-O3",
                    "-Wl,--export=pet_init,--export=pet_step,--export=pet_pixels,--export=pet_active_key,--strip-all",
                    SCENE/"goat.c",SCENE/"draw.c","-o",wasm],check=True,
                   env={**os.environ,"ZIG_GLOBAL_CACHE_DIR":str(BUILD/"zig-cache")})
    fragment = Path(__file__).with_name("preview.html").read_text(encoding="utf-8")
    fragment = fragment.replace("__KEY_POSITIONS__", (BUILD/"key-positions.json").read_text(encoding="ascii"))
    fragment = fragment.replace("__KEYCLICK__",data_url("audio/wav",(ROOT/"art/key-tactile.wav").read_bytes()))
    fragment = fragment.replace("__CODEX_PET__",data_url("application/zip",(BUILD/"ttk-fire-goat.zip").read_bytes()))
    fragment = fragment.replace("__LOGO__",data_url("image/svg+xml",(ROOT/"art/ttk.svg").read_bytes()))
    fragment = fragment.replace("__WASM__",base64.b64encode(wasm.read_bytes()).decode("ascii"))
    fragment = fragment.replace("__ATLAS__",data_url("image/webp",fallback_atlas()))
    with zipfile.ZipFile(BUILD/"goat.zip") as assets:
        fragment = fragment.replace("__VOICE__",data_url("audio/wav",assets.read("voice.wav")))
    if len(sys.argv)>1:
        Path(sys.argv[1]).write_text(fragment,encoding="utf-8")
    head = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Огненный козлёнок · Транстехком</title>
<style>html{background:#e8e4dc}body{margin:0;min-height:100vh;display:grid;align-content:center;padding:clamp(8px,4vw,48px);box-sizing:border-box}</style>
</head><body>"""
    end = "<noscript>Для показа анимации откройте файл в браузере с включённым JavaScript.</noscript></body></html>"
    for name in ("TTK-Goat.html","TTK-Goat-Demo.html"):
        (BUILD/name).write_text(head+fragment+end,encoding="utf-8")


if __name__=="__main__":
    build()
