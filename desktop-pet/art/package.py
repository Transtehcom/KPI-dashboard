"""Package the Mac prototype and render a preview from the shipped runtime frames."""
import io
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
payload = BUILD / "goat.zip"
with ZipFile(BUILD / "TTK-Goat-macOS.zip", "w") as archive:
    for path in [*sorted((ROOT / "macos").iterdir()), ROOT / "README.md", payload]:
        entry = ZipInfo("TTK-Goat/" + path.name)
        entry.create_system = 3
        entry.external_attr = (0o100755 if path.suffix == ".command" else 0o100644) << 16
        content = path.read_bytes()
        if path.suffix != ".zip":
            content = content.replace(b"\r\n", b"\n")
        archive.writestr(entry, content, compress_type=ZIP_DEFLATED)

sequence = [("idle",700),("blink",120),("breathe",400),("k65",210),("k76",210),
            ("k83",210),("k79",210),("k32",260),("idle",450),("pet",960),
            ("breathe",450),("hide",1000),("idle",500)]
frames = []
with ZipFile(payload) as assets:
    for name, _ in sequence:
        image = Image.open(io.BytesIO(assets.read(name+".png"))).convert("RGBA")
        background = Image.new("RGB", image.size, "#f5f3ed")
        background.paste(image, mask=image.getchannel("A"))
        frames.append(background)
frames[0].save(BUILD/"TTK-Goat-preview.gif", save_all=True, append_images=frames[1:],
               duration=[t for _,t in sequence], loop=0, disposal=2)
