"""Walk through every feature of the add-on on real footage, in a real
Blender window, and report what works.

    blender --enable-event-simulate --python tests/feature_tour.py -- \\
        FRAMES_DIR [--sound FILE] [--out DIR] [--camera]

FRAMES_DIR is an image sequence (for instance frames extracted from a stop
motion film). Each feature is exercised and checked, a screenshot is saved
for the visual ones, and a report is printed and written to DIR/report.txt.
With --camera the live view features are run on the first real camera."""

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import time
import traceback

import bpy
import gpu
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import stop_motion  # noqa: E402
from stop_motion import (controls, draft, hires, integrate, liveview, sketch, take, view)  # noqa: E402

parser = argparse.ArgumentParser()
parser.add_argument("frames")
parser.add_argument("--sound")
parser.add_argument("--out", default=os.path.join(ROOT, "sample", "external", "tour"))
parser.add_argument("--camera", action="store_true")
args = parser.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
OUT = os.path.abspath(args.out)


class G:
    window = area = region = None
    probe_points = []
    probe_result = []
    results = []


def override():
    return bpy.context.temp_override(window=G.window, area=G.area, region=G.region)


def probe_draw():
    context = bpy.context
    if context.area != G.area or not G.probe_points:
        return
    x0, y0, x1, y1 = liveview.view_rect(context)
    framebuffer = gpu.state.active_framebuffer_get()
    G.probe_result = []
    try:
        for u, v in G.probe_points:
            pixel = framebuffer.read_color(int(x0 + (x1 - x0) * u), int(y0 + (y1 - y0) * v),
                                           1, 1, 4, 0, 'UBYTE')
            G.probe_result.append(tuple(int(c) for c in pixel[0][0][:3]))
    except ValueError:
        G.probe_result = []


def look(*points):
    """Redraw and return the drawn colours at picture coordinates (u, v from bottom left)."""
    G.probe_points = list(points)
    for _attempt in range(3):
        G.area.tag_redraw()
        with override():
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=1)
        if G.probe_result:
            break
    return G.probe_result


def frame_pixel(scene, index, u, v):
    """Colour of captured frame `index` at picture coordinates (u, v)."""
    array = take.load_frame(take.frame_path(scene, scene.sm_take.frames[index]))
    height, width = array.shape[:2]
    return tuple(int(c) for c in array[min(height - 1, int((1 - v) * height)),
                                       min(width - 1, int(u * width)), :3])


def near(a, b, tolerance=14):
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


def shot(name):
    with bpy.context.temp_override(window=G.window):
        bpy.ops.screen.screenshot(filepath=os.path.join(OUT, name + ".png"))


def mouse(kind, value, u, v):
    with override():
        x0, y0, x1, y1 = liveview.view_rect(bpy.context)
    G.window.event_simulate(type=kind, value=value, x=G.region.x + int(x0 + (x1 - x0) * u),
                            y=G.region.y + int(y0 + (y1 - y0) * v))


def check(condition, detail=""):
    if not condition:
        raise AssertionError(detail or "check failed")


FEATURES = []


def feature(title):
    def decorator(function):
        FEATURES.append((title, function))
        return function
    return decorator


P = (0.5, 0.5)  # where pixels are compared: the middle of the picture


# ------------------------------------------------------------------------

@feature("Import Images (image sequence of another project)")
def f_import(scene):
    with override():
        check(bpy.ops.stopmotion.import_images(directory=args.frames) == {'FINISHED'})
        bpy.ops.image.view_all(fit_view=True)
    count = len(scene.sm_take.frames)
    check(count > 20, "only %d frames" % count)
    scene.render.fps = 25
    G.count = count
    return "%d images, %dx%d, %.1f s at 25 fps" % (
        count, scene.render.resolution_x, scene.render.resolution_y, count / 25)


@feature("Stepping through frames, first/live, timeline scrubbing")
def f_step(scene):
    tk = scene.sm_take
    tk.cursor = 40
    yield 0.3
    check(near(look(P)[0], frame_pixel(scene, 40, *P)), "frame 41 is not what is shown")
    with override():
        bpy.ops.stopmotion.step(direction=1)
        bpy.ops.stopmotion.step(direction=1)
    check(tk.cursor == 42 and scene.frame_current == 43)
    scene.frame_set(90)
    check(tk.cursor == 89, "scrubbing the timeline moves the view")
    yield 0.3
    check(near(look(P)[0], frame_pixel(scene, 89, *P)))
    with override():
        bpy.ops.stopmotion.goto(target='FIRST')
    check(tk.cursor == 0)
    return "shown pixels match the image files"


@feature("Onion skin on captured frames (1 and 3 frames)")
def f_onion(scene):
    tk, v = scene.sm_take, scene.sm_view
    point = (0.62, 0.62)
    tk.cursor = 100
    v.onion_on_frames = True
    v.onion_frames = 1
    v.onion_opacity = 0.5
    look(point)
    yield 0.4
    a, b = frame_pixel(scene, 100, *point), frame_pixel(scene, 99, *point)
    expected = tuple((x + y) / 2 for x, y in zip(a, b))
    got = look(point)[0]
    check(near(got, expected), "half blend expected %s, got %s" % (expected, got))
    v.onion_frames = 3
    look(point)
    yield 0.5
    shot("01_onion_skin")
    v.onion_opacity = 0.0
    check(near(look(point)[0], a), "opacity 0 shows the plain frame")
    v.onion_opacity = 0.5
    return "blend of frame 101 and 100 verified at a pixel"


@feature("Blend modes: difference, lights prominent, darks prominent")
def f_modes(scene):
    tk, v = scene.sm_take, scene.sm_view
    point = (0.62, 0.62)
    tk.cursor = 100
    v.onion_frames = 1
    a, b = frame_pixel(scene, 100, *point), frame_pixel(scene, 99, *point)
    v.blend_mode = 'DIFFERENCE'
    yield 0.3
    got = look(point)[0]
    check(near(got, tuple(abs(x - y) for x, y in zip(a, b))), "difference: %s" % (got,))
    shot("02_difference")
    v.onion_opacity = 1.0
    v.blend_mode = 'LIGHTEN'
    check(near(look(point)[0], tuple(max(x, y) for x, y in zip(a, b))), "lights prominent")
    v.blend_mode = 'DARKEN'
    check(near(look(point)[0], tuple(min(x, y) for x, y in zip(a, b))), "darks prominent")
    v.blend_mode = 'MIX'
    v.onion_opacity = 0.5
    v.onion_on_frames = False
    return "all three verified at a pixel"


@feature("Short play (silent), timing")
def f_play(scene):
    tk, v = scene.sm_take, scene.sm_view
    v.short_play = 25
    v.play_sound = False
    with override():
        bpy.ops.stopmotion.play(mode='SHORT')
    began = time.monotonic()
    seen = set()
    while view.rt.playing is not None and time.monotonic() - began < 5:
        seen.add(tk.cursor)
        yield 0.01
    elapsed = time.monotonic() - began
    v.play_sound = True
    check(0.9 <= elapsed <= 1.25, "25 frames at 25 fps took %.2f s" % elapsed)
    check(len(seen) >= 23, "only %d of 25 frames were shown" % len(seen))
    return "25 frames in %.2f s, %d shown" % (elapsed, len(seen))


@feature("Sound: add a sound file, playback with sound")
def f_sound(scene):
    if not args.sound:
        return "skipped: no --sound given"
    tk, v = scene.sm_take, scene.sm_view
    with override():
        check(bpy.ops.stopmotion.add_sound(filepath=args.sound) == {'FINISHED'})
    check(view.has_sound(scene))
    v.short_play = 50
    with override():
        bpy.ops.stopmotion.play(mode='SHORT')
    began = time.monotonic()
    check(view.rt.playing.get("sound") and G.window.screen.is_animation_playing)
    seen = set()
    while view.rt.playing is not None and time.monotonic() - began < 6:
        seen.add(tk.cursor)
        yield 0.01
    elapsed = time.monotonic() - began
    check(1.8 <= elapsed <= 2.5, "50 frames at 25 fps took %.2f s" % elapsed)
    check(len(seen) >= 46, "only %d of 50 frames were shown" % len(seen))
    return "50 frames in %.2f s through Blender's audio-synced playback" % elapsed


@feature("Toggle and auto toggle")
def f_toggle(scene):
    tk = scene.sm_take
    tk.cursor = len(tk.frames)
    with override():
        bpy.ops.stopmotion.toggle()
    check(tk.cursor == len(tk.frames) - 1)
    with override():
        bpy.ops.stopmotion.toggle()
        bpy.ops.stopmotion.auto_toggle()
    seen = set()
    for _sample in range(40):
        seen.add(tk.cursor)
        yield 0.03
    with override():
        bpy.ops.stopmotion.auto_toggle()
    check(len(seen) == 2, "auto toggle alternates between two positions: %s" % seen)
    return "ok"


@feature("Hold a frame, delete and restore, X-sheet notes")
def f_edit(scene):
    tk = scene.sm_take
    count = len(tk.frames)
    tk.frames[9].hold = 3
    check(scene.frame_end == count + 2 and take.find_strip(scene).duration == count + 2)
    tk.frames[9].hold = 1
    tk.frames[89].note = "jump"
    tk.sheet_index = 89
    check(tk.cursor == 89)
    name = tk.frames[89].name
    with override():
        bpy.ops.stopmotion.delete()
    check(len(tk.frames) == count - 1 and not os.path.exists(os.path.join(take.take_dir(scene), name)))
    with override():
        bpy.ops.stopmotion.restore()
    check(len(tk.frames) == count and tk.frames[89].name == name and tk.frames[89].note == "jump")
    return "ok"


@feature("Guides: aspect mask, grid, safe areas, centre cross")
def f_guides(scene):
    g = scene.sm_guides
    scene.sm_take.cursor = 89
    g.show_mask = g.show_grid = g.show_safe = g.show_center = True
    g.mask_aspect = '16:9'
    g.mask_opacity = 1.0
    yield 0.3
    plain = frame_pixel(scene, 89, 0.5, 0.75)
    check(near(look((0.5, 0.75))[0], plain), "a 16:9 mask leaves a 16:9 picture alone")
    g.mask_aspect = '1:1'
    check(look((0.05, 0.5))[0] == (0, 0, 0), "a square mask blacks out the sides")
    g.mask_aspect = '2.39'
    g.mask_opacity = 0.7
    yield 0.3
    shot("03_guides")
    g.show_mask = g.show_grid = g.show_safe = g.show_center = False
    return "ok"


@feature("Exposure clipping view")
def f_clipping(scene):
    v = scene.sm_view
    scene.sm_take.cursor = 89
    yield 0.2
    array = take.load_frame(take.frame_path(scene, scene.sm_take.frames[89]))
    height, width = array.shape[:2]
    # a black pixel well inside a black area: the one with the most black around it
    dark = (array[..., :3].max(axis=2) <= 1).astype(np.int32)
    total = np.pad(dark.cumsum(axis=0).cumsum(axis=1), ((1, 0), (1, 0)))
    size = 31
    around = (total[size:, size:] - total[:-size, size:] - total[size:, :-size]
              + total[:-size, :-size])
    check(around.max() == size * size, "the footage has no black area to test with")
    row, column = (int(i) + size // 2 for i in np.unravel_index(around.argmax(), around.shape))
    point = ((column + 0.5) / width, 1 - (row + 0.5) / height)
    v.show_clipping = True
    yield 0.3
    got = look(point)[0]
    shot("04_clipping")
    v.show_clipping = False
    check(got[2] > 200 and got[0] < 40, "crushed black should show blue, got %s" % (got,))
    return "black areas marked blue"


@feature("Reference layer (image over the view)")
def f_reference(scene):
    v = scene.sm_view
    point = (0.62, 0.62)
    scene.sm_take.cursor = 89
    v.reference_path = take.frame_path(scene, scene.sm_take.frames[0])
    v.reference_opacity = 0.5
    v.show_reference = True
    look(point)
    yield 0.4
    a, b = frame_pixel(scene, 89, *point), frame_pixel(scene, 0, *point)
    got = look(point)[0]
    shot("05_reference")
    v.show_reference = False
    check(near(got, tuple((x + y) / 2 for x, y in zip(a, b))), "reference blend: %s" % (got,))
    return "half blend with frame 1 verified at a pixel"


@feature("Sketching over the view with the mouse")
def f_sketch(scene):
    scene.sm_take.cursor = 89
    mouse('MOUSEMOVE', 'NOTHING', 0.3, 0.3)
    yield 0.1
    with override():
        check(bpy.ops.stopmotion.sketch('INVOKE_DEFAULT', tool='DRAW') == {'RUNNING_MODAL'})
    layer = sketch.sketch_layer(G.area.spaces.active, create=False)
    layer.thickness = 6
    mouse('LEFTMOUSE', 'PRESS', 0.3, 0.3)
    for step in range(1, 25):  # an arc
        t = step / 24
        mouse('MOUSEMOVE', 'NOTHING', 0.3 + 0.4 * t, 0.3 + 0.35 * math.sin(t * math.pi))
    mouse('LEFTMOUSE', 'RELEASE', 0.7, 0.3)
    yield 0.4
    frame = sketch.frame_at(layer, scene.frame_current)
    check(frame is not None and len(frame.strokes) == 1 and len(frame.strokes[0].points) > 15)
    shot("06_sketch")
    G.window.event_simulate(type='ESC', value='PRESS', x=G.region.x + 50, y=G.region.y + 50)
    yield 0.2
    check(sketch.rt.tool is None)
    scene.sm_take.cursor = 20
    yield 0.2
    check(sketch.frame_at(layer, scene.frame_current) is None, "no sketch on earlier frames")
    return "stroke of %d points stored on frame 90" % len(frame.strokes[0].points)


@feature("Movie Clip Editor: the take as clip, motion tracking")
def f_track(scene):
    clip, error = integrate.get_clip(scene)
    check(clip is not None, error)
    check(clip.frame_duration == len(scene.sm_take.frames), "clip has %d frames" % clip.frame_duration)
    with override():
        check(bpy.ops.stopmotion.track() == {'FINISHED'})
    check(G.area.type == 'CLIP_EDITOR' and G.area.spaces.active.clip == clip)
    yield 0.5
    # let Blender find features in the first frame and follow them
    scene.frame_set(1)
    region = next(r for r in G.area.regions if r.type == 'WINDOW')
    with bpy.context.temp_override(window=G.window, area=G.area, region=region):
        bpy.ops.clip.detect_features(threshold=0.3, min_distance=60, margin=48)
        found = len(clip.tracking.tracks)
        check(found >= 5, "only %d features were found in the first frame" % found)
        bpy.ops.clip.select_all(action='SELECT')
    for _frame in range(12):  # a frame at a time, the editor has to follow
        with bpy.context.temp_override(window=G.window, area=G.area, region=region):
            bpy.ops.clip.track_markers(backwards=False, sequence=False)
        yield 0.05
    followed = [track for track in clip.tracking.tracks
                if sum(1 for m in track.markers if not m.mute) >= 12]
    moved = [track for track in followed
             if (track.markers[0].co - track.markers[len(track.markers) - 1].co).length > 0.002]
    yield 0.3
    shot("07_tracking")
    G.area.type = 'IMAGE_EDITOR'
    G.region = next(r for r in G.area.regions if r.type == 'WINDOW')
    G.area.spaces.active.image = bpy.data.images[liveview.IMAGE_NAME]
    with override():
        bpy.ops.image.view_all(fit_view=True)
    check(len(followed) >= 8, "only %d of %d features were followed for 12 frames" % (
        len(followed), found))
    return "clip of %d frames; %d of %d detected features tracked over 12 frames, %d of them moving" % (
        clip.frame_duration, len(followed), found, len(moved))


@feature("Take as 3D camera background; Grease Pencil drawing set-up")
def f_three_d(scene):
    with override():
        check(bpy.ops.stopmotion.camera_background() == {'FINISHED'})
        check(bpy.ops.stopmotion.grease_pencil() == {'FINISHED'})
    background = scene.camera.data.background_images[0]
    check(background.clip == integrate.find_clip() and scene.camera.data.show_background_images)
    drawing = bpy.data.objects[sketch.DRAWING_NAME]
    check(drawing.type == 'GREASEPENCIL' and drawing.parent == scene.camera)
    return "ok"


def to_image_editor():
    G.area.type = 'IMAGE_EDITOR'
    G.region = next(r for r in G.area.regions if r.type == 'WINDOW')
    G.area.spaces.active.image = bpy.data.images[liveview.IMAGE_NAME]
    G.area.spaces.active.show_region_ui = False
    with override():
        bpy.ops.image.view_all(fit_view=True)


@feature("3D Viewport: the take through the camera, drawing with Grease Pencil")
def f_viewport(scene):
    scene.sm_take.cursor = 89
    G.area.type = 'VIEW_3D'
    try:
        yield 0.3
        region = next(r for r in G.area.regions if r.type == 'WINDOW')
        with bpy.context.temp_override(window=G.window, area=G.area, region=region):
            check(bpy.ops.stopmotion.grease_pencil() == {'FINISHED'})
        drawing = bpy.data.objects[sketch.DRAWING_NAME]
        check(G.area.spaces.active.region_3d.view_perspective == 'CAMERA')
        check(drawing.mode == 'PAINT_GREASE_PENCIL', "not in draw mode: %s" % drawing.mode)
        scene.sm_draft.viewport_opacity = 0.999
        yield 0.6
        region = next(r for r in G.area.regions if r.type == 'WINDOW')
        with bpy.context.temp_override(window=G.window, area=G.area, region=region):
            x0, y0, x1, y1 = draft.camera_rect(bpy.context)
        # the viewport shows frame 90 of the take inside the camera frame
        path = os.path.join(OUT, "10_viewport_drawing.png")
        with bpy.context.temp_override(window=G.window):
            bpy.ops.screen.screenshot(filepath=path)
        screen = take.load_frame(path)
        u, v = 0.8, 0.8  # sky
        px = int(region.x + x0 + (x1 - x0) * u)
        py = int(region.y + y0 + (y1 - y0) * v)
        got = tuple(int(c) for c in screen[screen.shape[0] - 1 - py, px, :3])
        check(near(got, frame_pixel(scene, 89, u, v), 16), "viewport shows %s, the frame has %s" % (
            got, frame_pixel(scene, 89, u, v)))
        # draw a loop around the puppet with the mouse
        to_window = lambda a, b: (int(region.x + x0 + (x1 - x0) * a), int(region.y + y0 + (y1 - y0) * b))
        points = [to_window(0.43 + 0.13 * math.cos(i / 24 * 2 * math.pi),
                            0.5 + 0.3 * math.sin(i / 24 * 2 * math.pi)) for i in range(25)]
        G.window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=points[0][0], y=points[0][1])
        yield 0.1
        G.window.event_simulate(type='LEFTMOUSE', value='PRESS', x=points[0][0], y=points[0][1])
        for x, y in points[1:]:
            G.window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=x, y=y)
            yield 0.02
        G.window.event_simulate(type='LEFTMOUSE', value='RELEASE', x=points[-1][0], y=points[-1][1])
        yield 0.5
        frames = {f.frame_number: f for f in drawing.data.layers[0].frames}
        check(90 in frames and len(frames[90].drawing.strokes) == 1,
              "no stroke on frame 90: %s" % sorted(frames))
        with bpy.context.temp_override(window=G.window):
            bpy.ops.screen.screenshot(filepath=path)
        with bpy.context.temp_override(window=G.window, area=G.area, region=region):
            bpy.ops.object.mode_set(mode='OBJECT')
        count = len(frames[90].drawing.strokes[0].points)
    finally:
        to_image_editor()
    return "frame 90 shown in the camera frame; a stroke of %d points drawn on frame 90" % count


@feature("3D draft: ghost of the 3D scene and steps per frame over the take")
def f_draft(scene):
    dr = scene.sm_draft
    # the draft: a ball that hops across the set in 40 frames
    for obj in scene.objects:
        if obj.type == 'MESH':
            obj.hide_render = True
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.6)
    ball = bpy.context.view_layer.objects.active
    ball.name = "Ball"
    for frame in range(1, 41, 3):
        t = (frame - 1) / 39
        ball.location = (-3.0 + 6.0 * t, 0.0, 0.3 + 1.6 * abs(math.sin(t * 3 * math.pi)))
        ball.keyframe_insert("location", frame=frame)
    with override():
        check(bpy.ops.stopmotion.draft_range() == {'FINISHED'})
    check((dr.frame_start, dr.frame_end) == (1, 40), "range %d-%d" % (dr.frame_start, dr.frame_end))
    began = time.monotonic()
    with override():
        check(bpy.ops.stopmotion.draft_render() == {'FINISHED'})
    took = time.monotonic() - began
    check(len([n for n in os.listdir(draft.draft_dir(scene)) if n.endswith(".png")]) == 40)
    steps = draft.load_steps(scene)
    check([p["name"] for p in steps["paths"]] == ["Ball"], "paths: %s" % [p["name"] for p in steps["paths"]])
    scene.sm_take.cursor = 19  # frame 20 of the film
    dr.show, dr.show_steps, dr.opacity = True, False, 1.0
    look(P)
    yield 0.5
    here = draft.step_marks(scene, 19)[0]["here"]
    ghost = take.load_frame(draft.draft_path(scene, 20))
    height, width = ghost.shape[:2]
    check(ghost[int((1 - here[1]) * height), int(here[0] * width), 3] == 255, "the ball is where its mark is")
    check(ghost[2, 2, 3] == 0, "the draft is transparent around the ball")
    on_ball, corner = look(here, (0.03, 0.5))
    check(not near(on_ball, frame_pixel(scene, 19, *here), 12), "the ball is drawn over the frame")
    check(near(corner, frame_pixel(scene, 19, 0.03, 0.5)), "the frame shows around it")
    dr.opacity, dr.show_steps = 0.6, True
    dr.color = (1.0, 0.1, 0.1)
    ring = look(here)[0]
    check(ring[0] > 200 and ring[1] < 90, "mark of frame 20: %s" % (ring,))
    yield 0.2
    shot("11_draft_over_frame_20")
    scene.sm_take.cursor = 32
    look(P)
    yield 0.5
    shot("12_draft_over_frame_33")
    check(draft.step_marks(scene, 32)[0]["here"] != here, "the mark moves with the frame")
    dr.show = dr.show_steps = False
    bpy.data.objects.remove(ball)
    return "40 frames rendered in %.1f s; ghost and step marks verified on frame 20" % took


@feature("Compositor: keying the sky out (rendered still)")
def f_keying(scene):
    point = (0.8, 0.8)  # sky, in the shot around frame 90
    sky = frame_pixel(scene, 89, *point)
    # the puppet: the spot that differs most from the sky
    spots = [(u / 20, v / 20) for u in range(4, 17) for v in range(5, 16)]
    distance = lambda c: sum(abs(x - y) for x, y in zip(c, sky)) if max(c) > 40 else 0
    puppet = max(spots, key=lambda spot: distance(frame_pixel(scene, 89, *spot)))
    check(distance(frame_pixel(scene, 89, *puppet)) > 120, "nothing but sky in frame 90")
    to_linear = lambda c: (c / 255 / 12.92) if c / 255 < 0.04045 else ((c / 255 + 0.055) / 1.055) ** 2.4
    scene.sm_integrate.key_color = tuple(to_linear(c) for c in sky)
    scene.sm_integrate.background_color = (1.0, 0.0, 1.0)
    with override():
        check(bpy.ops.stopmotion.compositor(setup='KEYING') == {'FINISHED'})
    scene.frame_set(90)
    scene.render.use_sequencer = False
    settings = scene.render.image_settings
    if hasattr(settings, "media_type"):
        settings.media_type = 'IMAGE'
    settings.file_format = 'PNG'
    scene.render.filepath = os.path.join(OUT, "08_keyed")
    scene.render.use_file_extension = True
    bpy.ops.render.render(write_still=True)
    keyed = take.load_frame(os.path.join(OUT, "08_keyed.png"))
    height, width = keyed.shape[:2]
    at = lambda u, v: tuple(int(c) for c in keyed[int((1 - v) * height), int(u * width), :3])
    check(near(at(*point), (255, 0, 255), 40), "sky %s should have become magenta, is %s" % (sky, at(*point)))
    check(near(at(*puppet), frame_pixel(scene, 89, *puppet), 45),
          "the puppet should be kept: %s vs %s" % (at(*puppet), frame_pixel(scene, 89, *puppet)))
    for setup in ('STABILIZE', 'OVERLAY', 'PLATE'):
        with override():
            check(bpy.ops.stopmotion.compositor(setup=setup) == {'FINISHED'})
    scene.sm_export.through_compositor = False
    return "sky replaced by the background colour, puppet kept"


@feature("Render Movie (with sound) and Export Image Sequence")
def f_export(scene):
    movie = os.path.join(OUT, "tour.mp4")
    scene.sm_export.movie_path = movie
    scene.sm_export.quality = 'HIGH'
    with override():
        check(bpy.ops.stopmotion.render_movie() == {'FINISHED'})
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-show_entries",
         "stream=codec_type,codec_name,nb_read_frames,r_frame_rate:format=duration", "-of", "json",
         movie], capture_output=True, text=True).stdout)
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    audio = [s for s in probe["streams"] if s["codec_type"] == "audio"]
    count = len(scene.sm_take.frames)
    check(int(video["nb_read_frames"]) == count and video["r_frame_rate"] == "25/1", str(video))
    check(abs(float(probe["format"]["duration"]) - count / 25) < 0.15, str(probe["format"]))
    if args.sound:
        check(len(audio) == 1, "the movie has no sound track")
    target = os.path.join(OUT, "sequence")
    shutil.rmtree(target, ignore_errors=True)
    scene.sm_export.sequence_directory = target
    with override():
        check(bpy.ops.stopmotion.export_sequence() == {'FINISHED'})
    names = sorted(os.listdir(target))
    check(len(names) == count and names[0] == "frame_0001.jpg", names[:2])
    return "%d frames, %s s, %s; sequence of %d files" % (
        count, probe["format"]["duration"][:5],
        "with %s sound" % audio[0]["codec_name"] if audio else "no sound", len(names))


@feature("High-res camera: capture command and watched directory")
def f_hires(scene):
    tk = scene.sm_take
    count = len(tk.frames)
    picture = os.path.join(args.frames, sorted(os.listdir(args.frames))[0])
    scene.sm_hires.mode = 'COMMAND'
    scene.sm_hires.command = "cp %s {file}.jpg" % picture  # stands in for gphoto2
    with override():
        check(bpy.ops.stopmotion.capture() == {'FINISHED'})
    check(len(tk.frames) == count + 1 and tk.frames[-1].hires.endswith(".jpg"))
    check(os.path.exists(os.path.join(hires.hires_dir(scene), tk.frames[-1].hires)))
    watched = os.path.join(OUT, "watched")
    shutil.rmtree(watched, ignore_errors=True)
    os.makedirs(watched)
    scene.sm_hires.mode = 'WATCH'
    scene.sm_hires.watch_directory = watched
    with override():
        check(bpy.ops.stopmotion.watch() == {'FINISHED'})
    shutil.copy(picture, os.path.join(watched, "IMG_0001.jpg"))
    began = time.monotonic()
    while len(tk.frames) < count + 2 and time.monotonic() - began < 8:
        yield 0.1  # the timer notices the file and waits for it to be complete
    waited = time.monotonic() - began
    added = len(tk.frames)
    with override():
        bpy.ops.stopmotion.watch()
    scene.sm_hires.mode = 'NONE'
    check(added == count + 2, "the dropped picture did not become a frame: %s" % hires.rt.message)
    check(waited < 2.5, "the dropped picture took %.1f s to become a frame" % waited)
    for _frame in range(2):  # leave the take as it was
        tk.cursor = len(tk.frames)
        with override():
            bpy.ops.stopmotion.delete()
    return "stand-in command and a dropped file each added a frame with its high-res file"


@feature("Live camera: connect, live view over the footage, capture, reshoot")
def f_camera(scene):
    if not args.camera:
        return "skipped: run with --camera"
    tk = scene.sm_take
    count = len(tk.frames)
    scene.sm_camera.source = 'V4L2'
    liveview.refresh_devices()
    check(scene.sm_camera.device != 'NONE', "no camera found")
    width, height = scene.render.resolution_x, scene.render.resolution_y
    wanted = "%dx%d" % (width, height)
    if wanted in [item[0] for item in liveview.mode_items(scene.sm_camera, bpy.context)]:
        scene.sm_camera.mode = wanted
    with override():
        check(bpy.ops.stopmotion.connect() == {'FINISHED'})
        bpy.ops.stopmotion.goto(target='LIVE')
        bpy.ops.image.view_all(fit_view=True)
    serial = liveview.rt.feed.latest()[0]
    yield 1.0
    rate = liveview.rt.feed.latest()[0] - serial
    check(rate >= 10, "the live view delivered only %d frames in a second" % rate)
    scene.sm_view.onion_opacity = 0.5
    yield 0.3
    shot("09_live_over_footage")
    check(len(scene.sm_controls) > 0, "camera settings were read")
    with override():
        check(bpy.ops.stopmotion.capture() == {'FINISHED'})
    check(len(tk.frames) == count + 1)
    tk.average = 8
    with override():
        bpy.ops.stopmotion.capture()
    tk.average = 1
    tk.cursor = count
    old = tk.frames[count].name
    with override():
        check(bpy.ops.stopmotion.reshoot() == {'FINISHED'})
    check(tk.frames[count].name != old)
    tk.timelapse_interval = 0.3
    tk.timelapse_count = 3
    with override():
        bpy.ops.stopmotion.timelapse()
    yield 1.5
    check(len(tk.frames) == count + 5 and take.rt.timelapse is None, "time-lapse of 3 frames")
    with override():
        bpy.ops.stopmotion.connect()
    check(not liveview.is_connected())
    return "%d fps live view; capture, averaged capture, reshoot, time-lapse and %d camera settings" % (
        rate, len(scene.sm_controls))


@feature("Rebuild the take from its directory")
def f_scan(scene):
    tk = scene.sm_take
    count = len(tk.frames)
    with override():
        check(bpy.ops.stopmotion.scan() == {'FINISHED'})
    check(len(tk.frames) == count, "%d frames found, %d expected" % (len(tk.frames), count))
    return "%d frames found again" % count


# ------------------------------------------------------------------------

class Runner:
    queue = []
    current = None
    title = ""


def record(title, status, detail):
    G.results.append((title, status, detail))
    print("  %-4s %s%s" % (status, title, "  (%s)" % detail if detail else ""))
    sys.stdout.flush()


def finish():
    liveview.disconnect()
    failed = sum(1 for _t, status, _d in G.results if status == "FAIL")
    lines = ["%-4s  %s%s" % (status, title, "\n        " + detail if detail else "")
             for title, status, detail in G.results]
    lines.append("")
    lines.append("%d features checked, %d failed" % (len(G.results), failed))
    with open(os.path.join(OUT, "report.txt"), "w") as handle:
        handle.write("\n".join(lines) + "\n")
    print("\n%d features checked, %d failed. Report and screenshots in %s" % (
        len(G.results), failed, OUT))
    sys.stdout.flush()
    bpy.ops.wm.quit_blender()


def advance():
    scene = bpy.context.scene
    try:
        while True:
            if Runner.current is None:
                if not Runner.queue:
                    finish()
                    return None
                Runner.title, function = Runner.queue.pop(0)
                result = function(scene)
                if result is None or isinstance(result, str):
                    skipped = isinstance(result, str) and result.startswith("skipped")
                    record(Runner.title, "SKIP" if skipped else "ok", result or "")
                    continue
                Runner.current = result
            try:
                return next(Runner.current)
            except StopIteration as stop:
                Runner.current = None
                record(Runner.title, "ok", stop.value or "")
    except Exception as error:
        Runner.current = None
        traceback.print_exc()
        record(Runner.title, "FAIL", str(error).strip().splitlines()[-1] if str(error).strip() else type(error).__name__)
        return 0.05


def begin():
    stop_motion.register()
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(OUT)
    G.window = bpy.context.window_manager.windows[0]
    area = max(G.window.screen.areas, key=lambda a: a.width * a.height)
    area.type = 'IMAGE_EDITOR'
    with bpy.context.temp_override(window=G.window, area=area):
        bpy.ops.screen.screen_full_area()
    G.area = G.window.screen.areas[0]
    G.area.spaces.active.show_region_ui = False
    G.region = next(r for r in G.area.regions if r.type == 'WINDOW')
    bpy.types.SpaceImageEditor.draw_handler_add(probe_draw, (), 'WINDOW', 'POST_PIXEL')
    bpy.context.scene.sm_take.directory = os.path.join(OUT, "take") + os.sep
    Runner.queue = list(FEATURES)
    print("Feature tour on %s" % args.frames)
    bpy.app.timers.register(advance, first_interval=0.5, persistent=True)
    return None


bpy.app.timers.register(begin, first_interval=1.5)
