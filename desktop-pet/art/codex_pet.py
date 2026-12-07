"""Export the company's shared 3D scene as a Codex desktop pet."""
import ctypes
import math
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
FRAMES = (6, 8, 8, 4, 5, 8, 6, 6, 6)


def export():
    scene = ctypes.CDLL(str(ROOT / "build" / "TTKScene.dll"))
    scene.pet_step.argtypes = [ctypes.c_float] * 3 + [ctypes.c_int] * 3
    scene.pet_pixels.restype = ctypes.c_void_p
    atlas = Image.new("RGBA", (1536, 1872))
    for row, count in enumerate(FRAMES):
        scene.pet_init()
        for col in range(count):
            phase = math.tau * col / count
            x, y = -1000, -1000
            key, shield, dragging = 0, False, False
            dx, dy = 0, 0
            if row in (1, 2):
                sign = 1 if row == 1 else -1
                x, y, dragging = 260 + sign * 118, 150, True
                key = 65 if col % 2 else 80
                dx, dy = round(sign * 3 * math.sin(phase)), -round(3 * abs(math.sin(phase)))
            elif row == 3:
                x, y = 340, 115
                key = 80 if col in (1, 2) else 0
            elif row == 4:
                dy = (0, 2, -11, -5, 0)[col]
            elif row == 5:
                shield = 1 <= col <= 5
            elif row == 6:
                x, y = 260 + 85 * math.sin(phase), 100
            elif row == 7:
                key = (65, 75, 69, 80, 68, 73)[col]
            elif row == 8:
                x, y = 260 + 55 * math.cos(phase), 222
            for step in range(3):
                scene.pet_step(.05, x, y, dragging, shield, key if step == 0 else 0)
            raw = ctypes.string_at(scene.pet_pixels(), 520 * 476 * 4)
            frame = Image.frombytes("RGBa", (520, 476), raw, "raw", "BGRa").convert("RGBA")
            frame.thumbnail((184, 176), Image.Resampling.LANCZOS)
            atlas.alpha_composite(frame, (col * 192 + (192-frame.width)//2 + dx,
                                          row * 208 + 192 - frame.height + dy))
    atlas.save(ROOT / "art/codex/spritesheet.webp", lossless=True, method=5)


if __name__ == "__main__":
    export()
