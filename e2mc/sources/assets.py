import math
import random
from typing import List

import numpy as np
from PIL import Image, ImageDraw


def generate_image(width: int, height: int, seed: int) -> Image.Image:
    """Deterministic programmatic image (no external asset required)."""
    rng = random.Random(seed)
    g = np.tile(np.linspace(0.0, 1.0, width, dtype=np.float32), (height, 1))
    top = np.array([10 + int(rng.random() * 8), 12 + int(rng.random() * 8), 24 + int(rng.random() * 10)], dtype=np.float32)
    bottom = np.array([18 + int(rng.random() * 16), 14 + int(rng.random() * 14), 30 + int(rng.random() * 16)], dtype=np.float32)
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    for c in range(3):
        arr[:, :, c] = (top[c] + (bottom[c] - top[c]) * g).astype(np.uint8)
    img = Image.fromarray(arr, "RGB")
    draw = ImageDraw.Draw(img)
    for _ in range(3):
        cx = int(width * rng.random())
        cy = int(height * rng.random())
        r = int(min(width, height) * (0.08 + rng.random() * 0.2))
        col = (int(120 + rng.random() * 100), int(80 + rng.random() * 80), int(60 + rng.random() * 80))
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)
    return img


def generate_audio(duration_seconds: float, sample_rate: int = 44100) -> bytes:
    """Deterministic generated mono WAV payload (16-bit PCM) as bytes."""
    n = max(1, int(round(duration_seconds * sample_rate)))
    frames: List[int] = []
    fade = 0.5
    for i in range(n):
        t = i / float(sample_rate)
        v = (
            0.22 * math.sin(2 * math.pi * 196 * t)
            + 0.10 * math.sin(2 * math.pi * 294 * t + 0.7)
            + 0.05 * math.sin(2 * math.pi * 392 * t)
        )
        f = min(1.0, t / fade, (n - i) / float(fade * sample_rate)) if n > 0 else 1.0
        frames.append(int(max(-1.0, min(1.0, v * f)) * 32767))
    import array

    return array.array("h", frames).tobytes()

