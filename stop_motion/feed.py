"""Live video feed: a persistent ffmpeg process decodes the camera into raw
RGBA frames which a background thread keeps reading. No bpy in here."""

import re
import shutil
import subprocess
import threading

import numpy as np


def list_devices():
    """Return [(device, name)] of the V4L2 capture devices."""
    if not shutil.which("v4l2-ctl"):
        return []
    try:
        out = subprocess.run(["v4l2-ctl", "--list-devices"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    devices = []
    name = ""
    for line in out.splitlines():
        if line and not line[0].isspace():
            name = line.split("(")[0].strip().rstrip(":")
        elif line.strip().startswith("/dev/video"):
            device = line.strip()
            if list_modes(device):  # skips metadata nodes
                devices.append((device, name))
    return devices


def list_modes(device):
    """Return [(width, height, pixel_format)], largest first. MJPG is
    preferred over raw formats, as those are slow at high resolutions."""
    try:
        out = subprocess.run(["v4l2-ctl", "-d", device, "--list-formats-ext"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    modes = {}
    fmt = ""
    for line in out.splitlines():
        m = re.search(r"\[\d+\]: '(\w+)'", line)
        if m:
            fmt = m.group(1)
            continue
        m = re.search(r"Size: Discrete (\d+)x(\d+)", line)
        if m:
            size = (int(m.group(1)), int(m.group(2)))
            if size not in modes or fmt == "MJPG":
                modes[size] = fmt
    return [(w, h, f) for (w, h), f in sorted(modes.items(), key=lambda i: -i[0][0] * i[0][1])]


class Feed:
    """Continuously decoded video source. `latest()` gives the newest frame as
    a (height, width, 4) uint8 array, top row first."""

    def __init__(self, source, device, width, height, fps, pixel_format="",
                 flip_h=False, flip_v=False):
        self.source = source  # 'V4L2' or 'TEST'
        self.device = device
        self.width = width
        self.height = height
        self.fps = fps
        self.pixel_format = pixel_format
        self.flip_h = flip_h
        self.flip_v = flip_v
        self.error = None
        self._proc = None
        self._thread = None
        self._lock = threading.Lock()
        self._frame = None
        self._serial = 0
        self._new_frame = threading.Condition(self._lock)
        self._running = False

    def _command(self):
        cmd = ["ffmpeg", "-loglevel", "error", "-nostdin"]
        if self.source == 'TEST':
            cmd += ["-re", "-f", "lavfi", "-i",
                    "testsrc2=size=%dx%d:rate=%d" % (self.width, self.height, self.fps)]
        else:
            cmd += ["-fflags", "nobuffer", "-flags", "low_delay",
                    "-probesize", "32", "-analyzeduration", "0", "-f", "v4l2"]
            if self.pixel_format == "MJPG":
                cmd += ["-input_format", "mjpeg"]
            cmd += ["-video_size", "%dx%d" % (self.width, self.height),
                    "-framerate", str(self.fps), "-i", self.device]
        flips = [name for name, on in (("hflip", self.flip_h), ("vflip", self.flip_v)) if on]
        if flips:
            cmd += ["-vf", ",".join(flips)]
        cmd += ["-an", "-s", "%dx%d" % (self.width, self.height),
                "-f", "rawvideo", "-pix_fmt", "rgba", "-"]
        return cmd

    def start(self):
        try:
            self._proc = subprocess.Popen(self._command(), stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, bufsize=0)
        except FileNotFoundError:
            self.error = "ffmpeg was not found, please install it"
            return False
        self._running = True
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        return True

    def _read(self):
        size = self.width * self.height * 4
        stdout = self._proc.stdout
        while self._running:
            buf = bytearray(size)
            view = memoryview(buf)
            got = 0
            while got < size:
                n = stdout.readinto(view[got:])
                if not n:
                    break
                got += n
            if got < size:
                break
            frame = np.frombuffer(buf, dtype=np.uint8).reshape(self.height, self.width, 4)
            with self._new_frame:
                self._frame = frame
                self._serial += 1
                self._new_frame.notify_all()
        if self._running:
            err = self._proc.stderr.read().decode(errors="replace").strip().splitlines()
            self.error = err[-1] if err else "the video feed stopped"
        self._running = False
        with self._new_frame:
            self._new_frame.notify_all()

    @property
    def running(self):
        return self._running

    def latest(self):
        """Return (serial, frame); frame is None until the first one arrived."""
        with self._lock:
            return self._serial, self._frame

    def wait_frames(self, count=1, timeout=5.0):
        """Block until `count` new frames arrived and return them."""
        frames = []
        with self._new_frame:
            serial = self._serial
            while len(frames) < count and self._running:
                if not self._new_frame.wait_for(
                        lambda: self._serial != serial or not self._running, timeout):
                    break
                if self._serial != serial:
                    serial = self._serial
                    frames.append(self._frame)
        return frames

    def stop(self):
        self._running = False
        if self._proc is not None:
            self._proc.kill()
            self._proc.wait()
        if self._thread is not None:
            self._thread.join(timeout=2)
        self._proc = None
