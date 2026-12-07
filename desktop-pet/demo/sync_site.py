"""Export an existing Sites build as a standalone HTML file and refresh the local build template."""
import argparse
import base64
from pathlib import Path
import re


def export_site(dist, pet, fragment_path=None):
    source = (dist / "index.html").read_text(encoding="utf-8")
    head, body = source.split("<body>", 1)
    fragment, end = body.split("<noscript>", 1)
    for pattern, filename, tag in [
        (r'<link rel="stylesheet" href="\./actions\.css(?:\?[^"]*)?">', "actions.css", "style"),
        (r'<script defer src="\./actions\.js(?:\?[^"]*)?"></script>', "actions.js", "script"),
    ]:
        head, count = re.subn(pattern, "", head)
        if count != 1:
            raise ValueError(f"Expected one reference to {filename}")
        content = (dist / filename).read_text(encoding="utf-8")
        fragment += f"\n<{tag}>\n{content}\n</{tag}>\n"
    package_url = 'data:application/zip;base64,' + base64.b64encode((dist / 'ttk-fire-goat.zip').read_bytes()).decode('ascii')
    fragment = fragment.replace('./ttk-fire-goat.zip', package_url)
    standalone = head + "<body>" + fragment + "<noscript>" + end
    template = fragment
    for pattern, marker in [
        (r"data:application/zip;base64,[A-Za-z0-9+/=]+", "__CODEX_PET__"),
        (r"data:image/svg\+xml;base64,[A-Za-z0-9+/=]+", "__LOGO__"),
        (r"(?<=voice = new Audio\(')data:audio/wav;base64,[A-Za-z0-9+/=]+", "__VOICE__"),
        (r"(?<=clickSample = new Audio\(')data:audio/wav;base64,[A-Za-z0-9+/=]+", "__KEYCLICK__"),
        (r'(?<=const keyPositions = )\{[0-9\[\]",:]+\}', "__KEY_POSITIONS__"),
        (r"data:image/webp;base64,[A-Za-z0-9+/=]+", "__ATLAS__"),
        (r"(?<=atob\(')[A-Za-z0-9+/=]+(?='\))", "__WASM__"),
    ]:
        template, count = re.subn(pattern, marker, template)
        if count != 1:
            raise ValueError(f"Expected one embedded asset for {marker}")
    (pet / "build").mkdir(exist_ok=True)
    for name in ("TTK-Goat.html", "TTK-Goat-Demo.html"):
        (pet / "build" / name).write_bytes(standalone.encode("utf-8"))
    (pet / "demo" / "preview.html").write_bytes(template.encode("utf-8"))
    if fragment_path:
        fragment_path.write_bytes(fragment.encode("utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("--fragment", type=Path)
    args = parser.parse_args()
    export_site(args.dist, Path(__file__).resolve().parents[1], args.fragment)
