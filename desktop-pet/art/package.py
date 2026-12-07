"""Package the Mac host, the exact shared 3D sources, key map and sound."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT/"build"
scene = sorted((ROOT/"scene").glob("*.h")) + [ROOT/"scene"/n for n in ("draw.c","goat.c")]
with ZipFile(BUILD/"TTK-Goat-3D-macOS.zip","w") as archive:
    host = [ROOT/"macos"/name for name in ("Goat.m","Info.plist","Build and Run.command")]
    for path in [*host, *scene, ROOT/"README.md", BUILD/"goat.zip"]:
        name = "scene/"+path.name if path in scene else path.name
        entry = ZipInfo("TTK-Goat/"+name)
        entry.create_system = 3
        entry.external_attr = (0o100755 if path.suffix==".command" else 0o100644)<<16
        content=path.read_bytes()
        if path.suffix!=".zip":
            content=content.replace(b"\r\n",b"\n")
        archive.writestr(entry,content,compress_type=ZIP_DEFLATED)
