"""Generate sample material to try the add-on without a camera: an image
sequence of a ball bouncing across a small set, with a swinging arm.

    blender -b --python tests/make_sample.py -- [directory] [number of images]

By default 25 images (one second at 25 fps) go to sample/bounce/. Import
them with Take > Import Images."""

import math
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

WIDTH, HEIGHT = 960, 540
FLOOR = 410


def sample_frame(index, count, width=WIDTH, height=HEIGHT):
    """Picture `index` of `count` as a (height, width, 4) uint8 array, top row first."""
    t = index / max(1, count - 1)
    sx, sy = width / WIDTH, height / HEIGHT
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    xx /= sx
    yy /= sy
    image = np.empty((height, width, 4), np.float32)
    # the set: a wall, lit from above, and a floor
    image[..., 0] = 62 + 46 * yy / HEIGHT
    image[..., 1] = 84 + 44 * yy / HEIGHT
    image[..., 2] = 118 + 34 * yy / HEIGHT
    floor = yy > FLOOR
    shade = 1.0 - 0.25 * (yy - FLOOR) / (HEIGHT - FLOOR)
    for channel, value in enumerate((128, 100, 74)):
        image[..., channel] = np.where(floor, value * shade, image[..., channel])
    # the ball: two bounces from left to right, squashed when it lands
    radius = 46.0
    bounce = abs(math.sin(t * math.pi * 2))
    squash = 1.0 - 0.3 * max(0.0, 1.0 - bounce * 5.0)
    cx = 110 + 740 * t
    cy = FLOOR - radius * squash - 270 * bounce
    distance = np.sqrt(((xx - cx) * squash) ** 2 + ((yy - cy) / squash) ** 2)
    shadow = np.exp(-((xx - cx) / (70 + 60 * bounce)) ** 2 - ((yy - FLOOR - 12) / 9) ** 2)
    image[..., :3] *= (1.0 - 0.45 * shadow * (1.0 - 0.6 * bounce))[..., None]
    light = np.clip(1.15 - np.sqrt((xx - cx + 16) ** 2 + (yy - cy + 18) ** 2) / 80, 0.45, 1.1)
    ball = np.clip(radius + 0.5 - distance, 0.0, 1.0)[..., None]  # soft edge
    color = np.stack([238 * light, 118 * light, 38 * light], axis=-1)
    image[..., :3] = image[..., :3] * (1.0 - ball) + color * ball
    # the arm: swings from left to right on a pivot on the floor
    angle = -1.1 + 2.2 * t
    px, py = 820.0, float(FLOOR)
    ex, ey = px + 170 * math.sin(angle), py - 170 * math.cos(angle)
    along = np.clip(((xx - px) * (ex - px) + (yy - py) * (ey - py)) / 170.0 ** 2, 0.0, 1.0)
    to_arm = np.sqrt((xx - px - along * (ex - px)) ** 2 + (yy - py - along * (ey - py)) ** 2)
    arm = np.clip(9.5 - to_arm, 0.0, 1.0)[..., None]
    image[..., :3] = image[..., :3] * (1.0 - arm) + np.array((232, 230, 212), np.float32) * arm
    image[..., 3] = 255
    return np.clip(image + 0.5, 0, 255).astype(np.uint8)


def make_sample(directory, count=25, width=WIDTH, height=HEIGHT):
    """Write the sequence as PNG files and return their names."""
    from stop_motion import take
    os.makedirs(directory, exist_ok=True)
    names = []
    for index in range(count):
        name = "bounce_%03d.png" % (index + 1)
        take.save_frame(sample_frame(index, count, width, height),
                        os.path.join(directory, name), 'PNG', 95)
        names.append(name)
    return names


if __name__ == "__main__":
    arguments = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    target = arguments[0] if arguments else os.path.join(ROOT, "sample", "bounce")
    number = int(arguments[1]) if len(arguments) > 1 else 25
    print("Wrote %d images to %s" % (len(make_sample(target, number)), target))
