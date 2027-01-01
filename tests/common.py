"""Shared test helpers: registers the add-on from the repository, provides a
fake camera with fully known pictures and a minimal test runner."""

import os
import shutil
import sys
import tempfile
import threading
import traceback

import bpy
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import stop_motion  # noqa: E402
from stop_motion import controls, draft, export, guides, hires, integrate, sketch, liveview, take, view  # noqa: E402,F401

WIDTH, HEIGHT = 64, 48


def solid(color, width=WIDTH, height=HEIGHT):
    """A frame filled with one (r, g, b) colour."""
    frame = np.empty((height, width, 4), dtype=np.uint8)
    frame[..., :3] = color
    frame[..., 3] = 255
    return frame


def halves(top, bottom, width=WIDTH, height=HEIGHT):
    """A frame whose top half has one colour and bottom half another."""
    frame = solid(bottom, width, height)
    frame[:height // 2, :, :3] = top
    return frame


class FakeFeed:
    """Stands in for feed.Feed: the test decides exactly what the camera sees."""

    def __init__(self, width=WIDTH, height=HEIGHT):
        self.width = width
        self.height = height
        self.error = None
        self.running = True
        self._serial = 0
        self._frame = None
        self.queue = []  # frames handed out one by one by wait_frames

    def show(self, frame):
        self._frame = frame
        self._serial += 1

    def latest(self):
        return self._serial, self._frame

    def wait_frames(self, count=1, timeout=5.0):
        frames = []
        for _index in range(count):
            if self.queue:
                self.show(self.queue.pop(0))
            frames.append(self._frame)
        return frames

    def stop(self):
        self.running = False


def fresh_scene(reload=True):
    """Start every test from a clean scene with the add-on registered. Loading
    a new file is not safe from a timer in a window, so the window tests reset
    the scene by hand (reload=False)."""
    liveview.disconnect()
    view.stop_playback()
    hires.stop_watch()
    if reload:
        bpy.ops.wm.read_homefile(use_empty=False, use_factory_startup=True)
    scene = bpy.context.scene
    if not reload:
        take.rt.syncing = True
        try:
            for group in (scene.sm_take, scene.sm_view, scene.sm_camera, scene.sm_guides,
                          scene.sm_hires, scene.sm_export, scene.sm_integrate, scene.sm_draft):
                for prop in group.bl_rna.properties:
                    if prop.type == 'COLLECTION':
                        getattr(group, prop.identifier).clear()
                    elif prop.identifier not in {"rna_type", "name"} and not prop.is_readonly:
                        group.property_unset(prop.identifier)
        finally:
            take.rt.syncing = False
        take.sync_sequencer(scene)
        take.rt.arrays.clear()
        take.rt.pending.clear()
        view.rt.textures.clear()
        scene.render.fps = 24
        scene.frame_current = 1
    directory = tempfile.mkdtemp(prefix="sm_test_take_")
    scene.sm_take.directory = directory + os.sep
    return scene


def connect_fake(scene, frame=None):
    fake = FakeFeed()
    fake.show(frame if frame is not None else solid((10, 20, 30)))
    liveview.attach_feed(bpy.context, fake)
    return fake


def close(actual, expected, tolerance=2):
    return all(abs(int(a) - int(e)) <= tolerance for a, e in zip(actual, expected))


def check_color(actual, expected, what, tolerance=2):
    assert close(actual[:3], expected, tolerance), \
        "%s: expected %s, got %s" % (what, tuple(expected), tuple(actual[:3]))


TESTS = []


def test(function):
    TESTS.append(function)
    return function


class Results:
    passed = 0
    failed = []


def report(name, error=None):
    if error is None:
        Results.passed += 1
        print("  ok    %s" % name)
    else:
        Results.failed.append(name)
        print("  FAIL  %s\n%s" % (name, error))
    sys.stdout.flush()


def finish():
    print("\n%d passed, %d failed" % (Results.passed, len(Results.failed)))
    sys.stdout.flush()
    result_file = os.environ.get("SM_TEST_RESULT")
    if result_file:
        with open(result_file, "w") as handle:
            handle.write("FAIL" if Results.failed else "PASS")
    for directory in os.listdir(tempfile.gettempdir()):
        if directory.startswith("sm_test_take_"):
            shutil.rmtree(os.path.join(tempfile.gettempdir(), directory), ignore_errors=True)


def run_sync():
    """Run all registered tests one after the other (headless tests)."""
    stop_motion.register()
    for function in TESTS:
        try:
            function()
            report(function.__name__)
        except Exception:
            report(function.__name__, traceback.format_exc())
    finish()
