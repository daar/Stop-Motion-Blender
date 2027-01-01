"""Tests of the view in a real Blender window: a fake camera shows known
colours, the drawn pixels are read back and keys are pressed through event
simulation. Run through tests/run.py."""

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bpy
import gpu

from common import (TESTS, check_color, connect_fake, finish, fresh_scene, halves, report, solid,
                    test, draft, guides, integrate, liveview, sketch, take, view)
import stop_motion

RED, GREEN, BLUE = (220, 30, 20), (20, 200, 40), (10, 40, 230)
CENTER, UPPER, LOWER = (0.5, 0.5), (0.5, 0.8), (0.5, 0.2)


class Gui:
    window = None
    area = None
    region = None
    probe_points = [CENTER]
    probe_result = []
    probe_handle = None


def probe_draw():
    """Draw handler that runs after the add-on's: reads pixels of the view back."""
    context = bpy.context
    if context.area != Gui.area:
        return
    x0, y0, x1, y1 = liveview.view_rect(context)
    framebuffer = gpu.state.active_framebuffer_get()
    Gui.probe_result = []
    for u, v in Gui.probe_points:
        x, y = int(x0 + (x1 - x0) * u), int(y0 + (y1 - y0) * v)
        try:
            pixel = framebuffer.read_color(x, y, 1, 1, 4, 0, 'UBYTE')
        except ValueError:  # first draw of a new editor: nothing to read yet
            Gui.probe_result = []
            return
        Gui.probe_result.append(tuple(pixel[0][0]))


def override():
    return bpy.context.temp_override(window=Gui.window, area=Gui.area, region=Gui.region)


def setup_window():
    Gui.window = bpy.context.window_manager.windows[0]
    Gui.area = max(Gui.window.screen.areas, key=lambda a: a.width * a.height)
    Gui.area.type = 'IMAGE_EDITOR'
    Gui.area.spaces.active.show_region_ui = False
    Gui.region = next(r for r in Gui.area.regions if r.type == 'WINDOW')


def start(frame=None):
    scene = fresh_scene(reload=False)
    scene.sm_view.show_hud = False
    with override():
        fake = connect_fake(scene, frame)
        bpy.ops.image.view_all(fit_view=True)
    return scene, fake


def look(points=(CENTER,)):
    """Redraw the window now and return the colours at `points` of the picture."""
    Gui.probe_points = list(points)
    Gui.probe_result = []
    for _attempt in range(3):
        Gui.area.tag_redraw()
        with override():
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=1)
        if Gui.probe_result:
            break
    assert Gui.probe_result, "the view was not drawn"
    return Gui.probe_result


def capture(fake, color):
    fake.show(solid(color))
    with override():
        assert bpy.ops.stopmotion.capture() == {'FINISHED'}


def press(key, value='PRESS'):
    x = Gui.region.x + Gui.region.width // 2
    y = Gui.region.y + Gui.region.height // 2
    Gui.window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=x, y=y)
    Gui.window.event_simulate(type=key, value=value, x=x, y=y)


def mix(a, b, factor):
    return tuple(round(x + (y - x) * factor) for x, y in zip(a, b))


# ------------------------------------------------------------------------
#    tests; a test that yields waits that many seconds for Blender's event loop
# ------------------------------------------------------------------------

@test
def live_view_shows_camera_colours():
    scene, fake = start(solid(RED))
    check_color(look()[0], RED, "live view")
    fake.show(solid(GREEN))
    check_color(look()[0], GREEN, "live view after the camera changed")


@test
def live_view_is_the_right_way_up():
    scene, fake = start(halves(RED, BLUE))
    upper, lower = look((UPPER, LOWER))
    check_color(upper, RED, "upper half")
    check_color(lower, BLUE, "lower half")


@test
def nothing_drawn_in_other_images():
    scene, fake = start(solid(RED))
    other = bpy.data.images.new("other", 64, 48)
    Gui.area.spaces.active.image = other
    assert not close_to(look()[0], RED), "the live view must only show in its own image"
    with override():
        assert not bpy.ops.stopmotion.step.poll(), "shortcuts are off in other images"


def close_to(actual, expected):
    return all(abs(int(a) - int(e)) <= 2 for a, e in zip(actual[:3], expected))


@test
def onion_skin_blends_previous_frame():
    scene, fake = start()
    capture(fake, BLUE)
    fake.show(solid(RED))
    v = scene.sm_view
    for opacity in (0.0, 0.25, 0.5, 1.0):
        v.onion_opacity = opacity
        check_color(look()[0], mix(RED, BLUE, opacity), "onion skin at %.2f" % opacity)


@test
def onion_skin_with_two_frames():
    scene, fake = start()
    capture(fake, BLUE)
    capture(fake, GREEN)
    fake.show(solid(RED))
    v = scene.sm_view
    v.onion_opacity = 0.5
    v.onion_frames = 1
    check_color(look()[0], mix(RED, GREEN, 0.5), "one onion frame shows the last frame only")
    v.onion_frames = 2
    # the older frame is drawn first at half the opacity, then the last frame
    expected = mix(mix(RED, BLUE, 0.25), GREEN, 0.5)
    check_color(look()[0], expected, "two onion frames")


@test
def onion_skin_off_during_playback_and_without_frames():
    scene, fake = start(solid(RED))
    scene.sm_view.onion_opacity = 0.5
    check_color(look()[0], RED, "no frames: plain live view")


@test
def difference_mode():
    scene, fake = start()
    capture(fake, (100, 150, 200))
    scene.sm_view.blend_mode = 'DIFFERENCE'
    fake.show(solid((100, 150, 200)))
    check_color(look()[0], (0, 0, 0), "identical pictures are black")
    fake.show(solid((130, 100, 200)))
    check_color(look()[0], (30, 50, 0), "difference")


@test
def lights_and_darks_prominent():
    scene, fake = start()
    capture(fake, (200, 50, 100))
    fake.show(solid((100, 150, 100)))
    v = scene.sm_view
    v.onion_opacity = 1.0
    v.blend_mode = 'LIGHTEN'
    check_color(look()[0], (200, 150, 100), "lights prominent")
    v.blend_mode = 'DARKEN'
    check_color(look()[0], (100, 50, 100), "darks prominent")
    v.onion_opacity = 0.5
    check_color(look()[0], (100, 100, 100), "darks prominent at half strength")


@test
def stepping_shows_captured_frames():
    scene, fake = start()
    for color in (RED, GREEN, BLUE):
        capture(fake, color)
    fake.show(solid((255, 255, 255)))
    scene.sm_view.onion_opacity = 0.0
    tk = scene.sm_take
    seen = []
    with override():
        for _step in range(5):  # two more than there are frames
            bpy.ops.stopmotion.step(direction=-1)
            seen.append((tk.cursor, look()[0][:3]))
    assert [cursor for cursor, _c in seen] == [2, 1, 0, 0, 0]
    for (cursor, color), expected in zip(seen, (BLUE, GREEN, RED, RED, RED)):
        check_color(color, expected, "frame %d" % cursor)
    with override():
        for _step in range(5):
            bpy.ops.stopmotion.step(direction=1)
    assert take.is_live(tk)
    check_color(look()[0], (255, 255, 255), "back in live view")
    with override():
        bpy.ops.stopmotion.goto(target='FIRST')
    check_color(look()[0], RED, "first frame")
    with override():
        bpy.ops.stopmotion.goto(target='LIVE')
    assert take.is_live(tk)


@test
def captured_frame_is_the_right_way_up():
    scene, fake = start()
    fake.show(halves(RED, BLUE))
    with override():
        bpy.ops.stopmotion.capture()
    fake.show(solid(GREEN))
    scene.sm_take.cursor = 0
    upper, lower = look((UPPER, LOWER))
    check_color(upper, RED, "upper half of the captured frame")
    check_color(lower, BLUE, "lower half of the captured frame")


@test
def frames_reload_from_disk():
    scene, fake = start()
    capture(fake, RED)
    capture(fake, GREEN)
    fake.show(solid(BLUE))
    take.rt.arrays.clear()
    view.rt.textures.clear()
    scene.sm_take.cursor = 0
    look()  # queues the load
    yield 0.3
    check_color(look()[0], RED, "frame decoded from its file")


@test
def reshoot_updates_the_view():
    scene, fake = start()
    capture(fake, RED)
    scene.sm_take.cursor = 0
    check_color(look()[0], RED, "before reshoot")
    fake.show(solid(GREEN))
    with override():
        bpy.ops.stopmotion.reshoot()
    check_color(look()[0], GREEN, "after reshoot")


@test
def playback_runs_through_the_take_in_time():
    scene, fake = start()
    colors = (RED, GREEN, BLUE, (200, 200, 0))
    for color in colors:
        capture(fake, color)
    fake.show(solid((255, 255, 255)))
    scene.render.fps = 10
    tk = scene.sm_take
    tk.frames[1].hold = 2
    with override():
        bpy.ops.stopmotion.play(mode='ALL')
    assert view.rt.playing is not None and tk.cursor == 0
    began = view.rt.playing["began"]
    shown = []
    for tenth in range(6):  # timeline: R G G B Y live
        view.rt.playing["began"] = began - (tenth + 0.5) / 10.0
        view.view_tick()
        shown.append(tk.cursor)
    assert shown == [0, 1, 1, 2, 3, 4], shown
    check_color(look()[0], (255, 255, 255), "playback ends on the live view")
    view.rt.playing["began"] = began - 6.5 / 10.0
    view.view_tick()
    assert view.rt.playing is None and take.is_live(tk), "playback stops after the last frame"


@test
def playback_loops_and_short_play():
    scene, fake = start()
    for index in range(6):
        capture(fake, (index * 40, 0, 0))
    scene.render.fps = 10
    v = scene.sm_view
    v.loop = True
    v.short_play = 2
    v.end_on_live = False
    tk = scene.sm_take
    with override():
        bpy.ops.stopmotion.play(mode='SHORT')
    assert tk.cursor == 4, "short play starts two frames from the end"
    began = view.rt.playing["began"]
    shown = []
    for tenth in range(5):
        view.rt.playing["began"] = began - (tenth + 0.5) / 10.0
        view.view_tick()
        shown.append(tk.cursor)
    assert shown == [4, 5, 4, 5, 4], shown
    with override():
        bpy.ops.stopmotion.play(mode='SHORT')  # pressing play again stops
    assert view.rt.playing is None and take.is_live(tk)


@test
def playback_really_plays():
    scene, fake = start()
    for color in (RED, GREEN, BLUE):
        capture(fake, color)
    scene.render.fps = 20
    with override():
        bpy.ops.stopmotion.play(mode='ALL')
    yield 0.6
    assert view.rt.playing is None, "three frames at 20 fps are over after 0.6 s"
    assert take.is_live(scene.sm_take)


@test
def auto_toggle_alternates():
    scene, fake = start()
    capture(fake, RED)
    fake.show(solid(GREEN))
    scene.sm_view.onion_opacity = 0.0
    scene.sm_view.auto_toggle_rate = 10.0
    tk = scene.sm_take
    with override():
        bpy.ops.stopmotion.auto_toggle()
    cursors = set()
    for _sample in range(8):
        yield 0.06
        cursors.add(tk.cursor)
    assert cursors == {0, 1}, cursors
    with override():
        bpy.ops.stopmotion.auto_toggle()
    assert not view.rt.auto_toggle and take.is_live(tk)


@test
def keypad_shortcuts():
    scene, fake = start(solid(RED))
    tk = scene.sm_take
    v = scene.sm_view
    press('NUMPAD_ENTER')
    yield 0.2
    assert len(tk.frames) == 1, "keypad enter captures"
    fake.show(solid(GREEN))
    press('NUMPAD_ENTER')
    yield 0.2
    assert len(tk.frames) == 2 and take.is_live(tk)
    press('NUMPAD_1')
    yield 0.2
    assert tk.cursor == 1, "keypad 1 steps back"
    press('NUMPAD_1')
    yield 0.2
    assert tk.cursor == 0
    press('NUMPAD_2')
    yield 0.2
    assert tk.cursor == 1, "keypad 2 steps forward"
    press('NUMPAD_3')
    yield 0.2
    assert take.is_live(tk), "keypad 3 goes to live"
    v.onion_opacity = 0.5
    press('NUMPAD_PLUS')
    yield 0.2
    assert abs(v.onion_opacity - 0.6) < 1e-4
    press('NUMPAD_MINUS')
    press('NUMPAD_MINUS')
    yield 0.2
    assert abs(v.onion_opacity - 0.4) < 1e-4
    press('NUMPAD_0')
    yield 0.05
    assert view.rt.playing is not None, "keypad 0 plays"
    press('NUMPAD_0')
    yield 0.2
    assert view.rt.playing is None


@test
def toggle_key_shows_last_frame_while_held():
    scene, fake = start()
    capture(fake, RED)
    fake.show(solid(GREEN))
    scene.sm_view.onion_opacity = 0.0
    tk = scene.sm_take
    press('NUMPAD_4')
    yield 0.2
    assert tk.cursor == 0, "held: last captured frame"
    check_color(look()[0], RED, "while the key is held")
    press('NUMPAD_4', 'RELEASE')
    yield 0.2
    assert take.is_live(tk), "released: back to live"
    check_color(look()[0], GREEN, "after releasing the key")


@test
def status_text_is_drawn():
    scene, fake = start(solid((0, 0, 0)))
    scene.sm_view.show_hud = True
    look()  # must not raise
    scene.sm_take.cursor = 0
    look()


@test
def disconnect_clears_the_view():
    scene, fake = start(solid(RED))
    check_color(look()[0], RED, "connected")
    with override():
        bpy.ops.stopmotion.connect()  # toggles: disconnects
    assert not liveview.is_connected() and not fake.running
    assert not close_to(look()[0], RED), "no picture after disconnecting"


@test
def screenshot_shows_the_same_colours():
    """End to end: what lands on the screen, not only what the draw code wrote."""
    import tempfile
    scene, fake = start()
    capture(fake, BLUE)
    fake.show(solid(RED))
    scene.sm_view.onion_opacity = 0.5
    look()
    yield 0.3
    path = os.path.join(tempfile.mkdtemp(prefix="sm_test_take_"), "screen.png")
    with bpy.context.temp_override(window=Gui.window):
        bpy.ops.screen.screenshot(filepath=path)
    array = take.load_frame(path)  # top row first
    with override():
        x0, y0, x1, y1 = liveview.view_rect(bpy.context)
    x = Gui.region.x + int((x0 + x1) / 2)
    y = Gui.region.y + int((y0 + y1) / 2)
    # Blender's display encoding is not exactly the sRGB curve (dark tones
    # come out a few levels off, for every image it shows), hence the margin
    check_color(array[array.shape[0] - 1 - y, x], mix(RED, BLUE, 0.5), "screenshot", tolerance=6)


def import_colors(scene, colors):
    import tempfile
    source = tempfile.mkdtemp(prefix="sm_test_take_")
    for index, color in enumerate(colors):
        take.save_frame(solid(color), os.path.join(source, "old_%03d.png" % index), 'PNG', 95)
    with override():
        assert bpy.ops.stopmotion.import_images(directory=source) == {'FINISHED'}


@test
def imported_images_show_without_a_camera():
    scene = fresh_scene(reload=False)
    scene.sm_view.show_hud = False
    Gui.area.spaces.active.image = None
    import_colors(scene, (RED, GREEN, BLUE))
    with override():
        bpy.ops.image.view_all(fit_view=True)
    assert Gui.area.spaces.active.image.name == liveview.IMAGE_NAME, "the view is opened"
    check_color(look()[0], BLUE, "last imported frame")
    yield 0.2  # the other frames are decoded on demand
    with override():
        bpy.ops.stopmotion.step(direction=-1)
    look()
    yield 0.2
    check_color(look()[0], GREEN, "stepping through imported frames")


@test
def onion_skin_on_imported_frames():
    scene = fresh_scene(reload=False)
    scene.sm_view.show_hud = False
    import_colors(scene, (RED, GREEN, BLUE))
    v = scene.sm_view
    v.onion_opacity = 0.5
    check_color(look()[0], BLUE, "off by default: the plain frame")
    v.onion_on_frames = True
    look()
    yield 0.2
    check_color(look()[0], mix(BLUE, GREEN, 0.5), "previous frame through the shown frame")
    v.onion_frames = 2
    look()
    yield 0.2
    check_color(look()[0], mix(mix(BLUE, RED, 0.25), GREEN, 0.5), "two frames back")
    scene.sm_take.cursor = 1
    check_color(look()[0], mix(GREEN, RED, 0.5), "one step back: only one frame before it")
    scene.sm_take.cursor = 0
    check_color(look()[0], RED, "first frame has nothing before it")
    v.blend_mode = 'DIFFERENCE'
    scene.sm_take.cursor = 2
    expected = tuple(abs(a - b) for a, b in zip(BLUE, GREEN))
    check_color(look()[0], expected, "difference between two imported frames")


@test
def live_view_over_imported_frames():
    scene, fake = start()
    import_colors(scene, (GREEN, BLUE))
    assert take.is_live(scene.sm_take)
    fake.show(solid(RED))
    scene.sm_view.onion_opacity = 0.5
    check_color(look()[0], mix(RED, BLUE, 0.5), "imported frame through the live view")
    capture(fake, RED)
    assert len(scene.sm_take.frames) == 3


@test
def timelapse_captures_at_the_interval():
    import time
    scene, fake = start(solid(RED))
    tk = scene.sm_take
    tk.timelapse_interval = 0.1
    tk.timelapse_count = 4
    began = time.monotonic()
    with override():
        assert bpy.ops.stopmotion.timelapse() == {'FINISHED'}
    yield 0.16
    assert 1 <= len(tk.frames) <= 3, "first frame right away, then one per interval"
    while take.rt.timelapse is not None and time.monotonic() - began < 3.0:
        yield 0.02
    elapsed = time.monotonic() - began
    assert len(tk.frames) == 4 and take.rt.timelapse is None, "stops after the frame count"
    assert 0.28 <= elapsed <= 0.6, "4 frames at 0.1 s take 0.3 s, took %.2f" % elapsed
    yield 0.3
    assert len(tk.frames) == 4, "and stays stopped"


@test
def timelapse_stops_on_request_and_on_camera_loss():
    scene, fake = start(solid(RED))
    tk = scene.sm_take
    tk.timelapse_interval = 0.05
    with override():
        bpy.ops.stopmotion.timelapse()
    yield 0.2
    with override():
        bpy.ops.stopmotion.timelapse()  # pressing again stops
    count = len(tk.frames)
    assert count >= 2 and take.rt.timelapse is None
    yield 0.2
    assert len(tk.frames) == count
    with override():
        bpy.ops.stopmotion.timelapse()
    yield 0.1
    liveview.disconnect()
    yield 0.2
    assert take.rt.timelapse is None and "Connect the camera" in take.rt.timelapse_error


@test
def clipping_view_marks_bad_exposure():
    scene, fake = start(halves((255, 255, 255), (0, 0, 0)))
    v = scene.sm_view
    upper, lower = look((UPPER, LOWER))
    check_color(upper, (255, 255, 255), "clipping off: white stays white")
    v.show_clipping = True
    upper, lower = look((UPPER, LOWER))
    check_color(upper, (255, 0, 0), "blown-out highlights are red")
    check_color(lower, (0, 64, 255), "crushed shadows are blue", tolerance=3)
    fake.show(halves((255, 120, 40), (120, 120, 120)))
    upper, lower = look((UPPER, LOWER))
    check_color(upper, (255, 0, 0), "one blown-out channel counts")
    check_color(lower, (120, 120, 120), "well exposed parts are left alone")
    capture(fake, (250, 250, 250))
    fake.show(solid((100, 100, 100)))
    v.onion_opacity = 0.5
    check_color(look()[0], (100, 100, 100), "the onion skin is off while judging exposure")


def reference_image(color, name="reference.png", directory=None):
    import tempfile
    directory = directory or tempfile.mkdtemp(prefix="sm_test_take_")
    path = os.path.join(directory, name)
    take.save_frame(solid(color), path, 'PNG', 95)
    return path


@test
def reference_image_over_the_view():
    scene, fake = start(solid(RED))
    v = scene.sm_view
    v.reference_path = reference_image(BLUE)
    check_color(look()[0], RED, "reference off by default")
    v.show_reference = True
    look()
    yield 0.2  # decoded on demand
    check_color(look()[0], mix(RED, BLUE, 0.5), "reference at half opacity")
    v.reference_opacity = 0.25
    check_color(look()[0], mix(RED, BLUE, 0.25), "reference at a quarter")
    v.reference_opacity = 1.0
    v.reference_scale = 0.5
    center, corner = look((CENTER, (0.1, 0.1)))
    check_color(center, BLUE, "scaled down: still covers the centre", tolerance=3)
    check_color(corner, RED, "scaled down: the corner is free")
    v.reference_offset = (0.5, 0.0)
    center, right = look(((0.2, 0.5), (0.9, 0.5)))
    check_color(center, RED, "moved right: the left is free")
    check_color(right, BLUE, "moved right", tolerance=3)
    v.reference_path = "/does/not/exist.png"
    check_color(look()[0], RED, "a missing reference shows nothing")


@test
def reference_sequence_follows_the_frames():
    import tempfile
    scene, fake = start()
    for color in ((0, 0, 0), (0, 0, 0), (0, 0, 0)):
        capture(fake, color)
    directory = tempfile.mkdtemp(prefix="sm_test_take_")
    for index, color in enumerate((RED, GREEN)):
        reference_image(color, "roto_%02d.png" % (index + 1), directory)
    v = scene.sm_view
    v.reference_path = directory
    v.reference_opacity = 1.0
    v.show_reference = True
    v.onion_opacity = 0.0
    fake.show(solid((0, 0, 0)))
    expected = (RED, GREEN, GREEN, GREEN)  # the last image stays when the sequence is shorter
    for cursor in range(4):
        scene.sm_take.cursor = cursor
        look()
        yield 0.15
        check_color(look()[0], expected[cursor], "reference for frame %d" % (cursor + 1), tolerance=3)
    with override():
        bpy.ops.stopmotion.capture()
    saved = take.load_frame(take.frame_path(scene, scene.sm_take.frames[3]))
    assert (saved[..., :3] == 0).all(), "the reference is never captured"


def screen_pixel(u, v):
    """Colour on the screen at (u, v) of the picture, from a screenshot."""
    import tempfile
    path = os.path.join(tempfile.mkdtemp(prefix="sm_test_take_"), "screen.png")
    with bpy.context.temp_override(window=Gui.window):
        bpy.ops.screen.screenshot(filepath=path)
    array = take.load_frame(path)
    with override():
        x0, y0, x1, y1 = liveview.view_rect(bpy.context)
    x = Gui.region.x + int(x0 + (x1 - x0) * u)
    y = Gui.region.y + int(y0 + (y1 - y0) * v)
    return tuple(int(c) for c in array[array.shape[0] - 1 - y, x, :3])


@test
def sketch_is_drawn_over_the_live_view():
    scene, fake = start(solid((0, 0, 0)))
    space = Gui.area.spaces.active
    with override():
        assert bpy.ops.stopmotion.sketch(tool='DRAW') == {'FINISHED'}
    layer = sketch.sketch_layer(space, create=False)
    assert layer is not None and space.annotation.name == sketch.SKETCH_NAME
    layer.color = (1.0, 1.0, 1.0)
    layer.thickness = 10
    scene.frame_set(1)
    stroke = layer.frames.new(1).strokes.new()
    stroke.display_mode = '2DSPACE'
    stroke.points.add(2)
    stroke.points[0].co = (0.1, 0.5, 0.0)
    stroke.points[1].co = (0.9, 0.5, 0.0)
    look()
    yield 0.4
    on_line, off_line = screen_pixel(0.5, 0.5), screen_pixel(0.5, 0.8)
    assert min(on_line) > 150, "the sketch shows over the live view: %s" % (on_line,)
    assert max(off_line) < 40, "and only where it was drawn: %s" % (off_line,)
    with override():
        bpy.ops.stopmotion.capture()
    saved = take.load_frame(take.frame_path(scene, scene.sm_take.frames[0]))
    assert (saved[..., :3] == 0).all(), "sketches are never captured"
    with override():
        assert bpy.ops.stopmotion.sketch_clear(scope='ALL') == {'FINISHED'}
    assert len(layer.frames) == 0
    look()
    yield 0.4
    assert max(screen_pixel(0.5, 0.5)) < 40, "cleared"


def mouse(kind, value, u, v):
    with override():
        x0, y0, x1, y1 = liveview.view_rect(bpy.context)
    x = Gui.region.x + int(x0 + (x1 - x0) * u)
    y = Gui.region.y + int(y0 + (y1 - y0) * v)
    Gui.window.event_simulate(type=kind, value=value, x=x, y=y)


@test
def sketching_with_the_mouse():
    scene, fake = start(solid((0, 0, 0)))
    space = Gui.area.spaces.active
    mouse('MOUSEMOVE', 'NOTHING', 0.2, 0.5)
    yield 0.1
    with override():
        assert bpy.ops.stopmotion.sketch('INVOKE_DEFAULT', tool='DRAW') == {'RUNNING_MODAL'}
    layer = sketch.sketch_layer(space, create=False)
    layer.color = (1.0, 1.0, 1.0)
    layer.thickness = 10
    assert sketch.rt.tool == 'DRAW'
    mouse('LEFTMOUSE', 'PRESS', 0.2, 0.5)
    for step in range(1, 13):
        mouse('MOUSEMOVE', 'NOTHING', 0.2 + 0.05 * step, 0.5)
    yield 0.3  # halfway, button still down: the stroke shows while it is drawn
    assert min(screen_pixel(0.5, 0.5)) > 150, "the stroke is visible while drawing"
    mouse('LEFTMOUSE', 'RELEASE', 0.8, 0.5)
    yield 0.2
    frame = sketch.frame_at(layer, scene.frame_current)
    assert len(frame.strokes) == 1 and len(frame.strokes[0].points) >= 10
    xs = [point.co[0] for point in frame.strokes[0].points]
    assert abs(xs[0] - 0.2) < 0.02 and abs(xs[-1] - 0.8) < 0.02, "stored in picture coordinates"
    assert max(screen_pixel(0.5, 0.8)) < 40, "nothing where nothing was drawn"

    # a second stroke, then rub the first one out
    mouse('LEFTMOUSE', 'PRESS', 0.2, 0.2)
    mouse('MOUSEMOVE', 'NOTHING', 0.5, 0.2)
    mouse('MOUSEMOVE', 'NOTHING', 0.8, 0.2)
    mouse('LEFTMOUSE', 'RELEASE', 0.8, 0.2)
    yield 0.2
    assert len(frame.strokes) == 2
    with override():
        bpy.ops.stopmotion.sketch('INVOKE_DEFAULT', tool='ERASE')  # switches the running tool
    assert sketch.rt.tool == 'ERASE'
    mouse('LEFTMOUSE', 'PRESS', 0.5, 0.5)
    mouse('LEFTMOUSE', 'RELEASE', 0.5, 0.5)
    yield 0.2
    assert len(frame.strokes) == 1, "the stroke under the cursor is erased"
    assert max(screen_pixel(0.5, 0.5)) < 40 and min(screen_pixel(0.5, 0.2)) > 150

    # the keypad still works while sketching, and Esc ends it
    press('NUMPAD_ENTER')
    yield 0.2
    assert len(scene.sm_take.frames) == 1
    press('ESC')
    yield 0.2
    assert sketch.rt.tool is None


@test
def sketches_belong_to_their_frame():
    scene, fake = start(solid((0, 0, 0)))
    for _frame in range(3):
        capture(fake, (0, 0, 0))
    space = Gui.area.spaces.active
    with override():
        bpy.ops.stopmotion.sketch(tool='DRAW')
    layer = sketch.sketch_layer(space, create=False)
    layer.color = (1.0, 1.0, 1.0)
    layer.thickness = 10

    def line(frame_number, v):
        stroke = layer.frames.new(frame_number).strokes.new()
        stroke.display_mode = '2DSPACE'
        stroke.points.add(2)
        stroke.points[0].co = (0.1, v, 0.0)
        stroke.points[1].co = (0.9, v, 0.0)

    line(2, 0.3)  # drawn on the second frame
    line(3, 0.7)  # and another on the third
    seen = {}
    for cursor in range(4):
        scene.sm_take.cursor = cursor
        look()
        yield 0.3
        seen[cursor] = (min(screen_pixel(0.5, 0.3)) > 150, min(screen_pixel(0.5, 0.7)) > 150)
    assert seen[0] == (False, False), "nothing before the first sketch"
    assert seen[1] == (True, False) and seen[2] == (False, True), seen
    assert seen[3] == (False, True), "the last sketch stays for the live view"
    with override():
        bpy.ops.stopmotion.sketch_clear(scope='FRAME')  # on live: removes the shown (third) sketch
    numbers = [f.frame_number for f in layer.frames]
    assert 3 not in numbers and 2 in numbers, numbers


def sound_file(seconds=1.0):
    import subprocess
    import tempfile
    path = os.path.join(tempfile.mkdtemp(prefix="sm_test_take_"), "beep.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=%s" % seconds, path], check=True)
    return path


@test
def playback_with_sound():
    import shutil
    import time
    if not shutil.which("ffmpeg"):
        return
    scene, fake = start()
    for color in (RED, GREEN, BLUE, RED, GREEN):
        capture(fake, color)
    fake.show(solid((255, 255, 255)))
    scene.render.fps = 10
    tk = scene.sm_take
    with override():
        assert bpy.ops.stopmotion.add_sound(filepath=sound_file()) == {'FINISHED'}
    sounds = [s for s in scene.sequence_editor.strips if s.type == 'SOUND']
    assert len(sounds) == 1 and sounds[0].channel != tk.channel
    assert int(sounds[0].frame_final_start) == 1 if hasattr(sounds[0], "frame_final_start") else True
    assert view.has_sound(scene)
    before = (scene.use_preview_range, scene.sync_mode)

    began = time.monotonic()
    with override():
        bpy.ops.stopmotion.play(mode='ALL')
    assert view.rt.playing is not None and view.rt.playing.get("sound"), "Blender plays, with sound"
    assert Gui.window.screen.is_animation_playing and scene.sync_mode == 'AUDIO_SYNC'
    assert (scene.frame_preview_start, scene.frame_preview_end) == (1, 6)
    seen = []
    while view.rt.playing is not None and time.monotonic() - began < 4.0:
        seen.append(tk.cursor)
        yield 0.02
    elapsed = time.monotonic() - began
    order = [c for i, c in enumerate(seen) if i == 0 or seen[i - 1] != c]
    assert order == [0, 1, 2, 3, 4, 5], "every frame in turn, ending on live: %s" % order
    assert 0.45 <= elapsed <= 1.2, "6 frames at 10 fps take 0.6 s, took %.2f" % elapsed
    assert not Gui.window.screen.is_animation_playing and take.is_live(tk)
    assert (scene.use_preview_range, scene.sync_mode) == before, "timeline settings are put back"

    # stopping half way
    with override():
        bpy.ops.stopmotion.play(mode='ALL')
    yield 0.25
    with override():
        bpy.ops.stopmotion.play(mode='ALL')
    assert view.rt.playing is None and not Gui.window.screen.is_animation_playing
    assert (scene.use_preview_range, scene.sync_mode) == before

    # sound off: the silent playback of the view is used
    scene.sm_view.play_sound = False
    with override():
        bpy.ops.stopmotion.play(mode='ALL')
    assert view.rt.playing is not None and not view.rt.playing.get("sound")
    assert not Gui.window.screen.is_animation_playing
    with override():
        bpy.ops.stopmotion.play(mode='ALL')


WHITE = (255, 255, 255)


@test
def aspect_mask_darkens_outside_the_frame():
    scene, fake = start(solid(WHITE))  # the fake camera is 4:3
    g = scene.sm_guides
    g.show_mask = True
    g.mask_opacity = 1.0
    g.mask_aspect = '2.39'  # wider than the camera: bars above and below
    top, center, bottom, left = look(((0.5, 0.95), CENTER, (0.5, 0.05), (0.03, 0.5)))
    check_color(top, (0, 0, 0), "above the frame")
    check_color(bottom, (0, 0, 0), "below the frame")
    check_color(center, WHITE, "inside the frame")
    check_color(left, WHITE, "inside the frame, at the side")
    g.mask_aspect = '1:1'  # narrower: bars left and right
    top, center, left, right = look(((0.5, 0.95), CENTER, (0.03, 0.5), (0.97, 0.5)))
    check_color(left, (0, 0, 0), "left of the frame")
    check_color(right, (0, 0, 0), "right of the frame")
    check_color(top, WHITE, "inside the frame, at the top")
    g.mask_opacity = 0.5
    check_color(look(((0.03, 0.5),))[0], (128, 128, 128), "half opacity", tolerance=4)
    g.show_mask = False
    check_color(look(((0.03, 0.5),))[0], WHITE, "mask off")


@test
def mask_geometry():
    def same(actual, expected):
        return all(abs(a - e) < 1e-6 for a, e in zip(actual, expected))
    assert same(guides.mask_rect((0, 0, 400, 300), 4 / 3, 2.0), (0, 50, 400, 250))
    assert same(guides.mask_rect((0, 0, 400, 300), 4 / 3, 1.0), (50, 0, 350, 300))
    assert same(guides.mask_rect((0, 0, 400, 300), 4 / 3, 4 / 3), (0, 0, 400, 300))
    assert same(guides.inset((0, 0, 100, 200), 0.9), (5, 10, 95, 190))


@test
def grid_and_centre_cross_are_drawn():
    scene, fake = start(solid((0, 0, 0)))
    g = scene.sm_guides
    g.color = (1.0, 1.0, 1.0, 1.0)
    third, between = (1 / 3, 0.4), (0.45, 0.4)
    assert not close_to(look((third,))[0], WHITE), "no guides by default"
    g.show_grid = True
    on_line, off_line = look((third, between))
    check_color(on_line, WHITE, "grid line at one third")
    check_color(off_line, (0, 0, 0), "between the grid lines")
    g.grid_columns = 2
    check_color(look((third,))[0], (0, 0, 0), "two columns: no line at one third")
    check_color(look(((0.5, 0.4),))[0], WHITE, "two columns: line in the middle")
    g.show_grid = False
    g.show_center = True
    check_color(look((CENTER,))[0], WHITE, "centre cross")
    g.show_center = False
    g.show_safe = True
    g.safe_action = 0.8
    g.safe_title = 0.6
    check_color(look(((0.1, 0.5),))[0], WHITE, "action safe outline")
    check_color(look(((0.2, 0.5),))[0], WHITE, "title safe outline")


@test
def guides_are_not_captured():
    scene, fake = start(solid(WHITE))
    g = scene.sm_guides
    g.show_mask = g.show_grid = g.show_center = True
    g.mask_opacity = 1.0
    with override():
        bpy.ops.stopmotion.capture()
    saved = take.load_frame(take.frame_path(scene, scene.sm_take.frames[0]))
    assert (saved[..., :3] == 255).all(), "the saved frame is the clean camera picture"


@test
def picture_stays_while_a_frame_is_decoded():
    scene, fake = start()
    capture(fake, RED)
    capture(fake, GREEN)
    scene.sm_take.cursor = 1
    check_color(look()[0], GREEN, "second frame")
    take.rt.arrays.clear()
    view.rt.textures.clear()
    scene.sm_take.cursor = 0
    check_color(look()[0], GREEN, "previous picture stays until the frame is decoded")
    yield 0.3
    check_color(look()[0], RED, "decoded")


# ------------------------------------------------------------------------
#    runner: driven by a timer so that Blender's event loop keeps running
# ------------------------------------------------------------------------

def back_to_image_editor():
    """After a test that turned the area into another editor."""
    Gui.area.type = 'IMAGE_EDITOR'
    Gui.region = next(r for r in Gui.area.regions if r.type == 'WINDOW')
    Gui.area.spaces.active.show_region_ui = False


def only_objects(scene, keep=()):
    """Hide everything else from the render; returns how to undo it."""
    hidden = [obj for obj in scene.objects if obj not in keep and not obj.hide_render]
    for obj in hidden:
        obj.hide_render = True

    def undo():
        for obj in hidden:
            obj.hide_render = False
    return undo


@test
def draft_of_a_3d_scene_guides_the_animation():
    import numpy as np
    scene, fake = start(solid((100, 100, 100)))
    # the 3D draft: a box that crosses the picture in 7 frames, seen from above
    camera_before = scene.camera
    data = bpy.data.cameras.new("Draft Test Camera")
    data.type = 'ORTHO'
    data.ortho_scale = 8.0
    camera = bpy.data.objects.new("Draft Test Camera", data)
    camera.location = (0.0, 0.0, 10.0)
    mesh = bpy.data.meshes.new("Draft Test Box")
    half = 0.5
    mesh.from_pydata([(-half, -half, 0), (half, -half, 0), (half, half, 0), (-half, half, 0)],
                     [], [(0, 1, 2, 3)])
    box = bpy.data.objects.new("Puppet", mesh)
    still = bpy.data.objects.new("Set", mesh.copy())
    still.location = (0.0, 1.5, 0.0)
    for obj in (camera, box, still):
        scene.collection.objects.link(obj)
    scene.camera = camera
    undo = only_objects(scene, keep=(camera, box, still))
    try:
        for frame, x in ((1, -3.0), (7, 3.0)):
            box.location = (x, 0.0, 0.0)
            box.keyframe_insert("location", frame=frame)
        for curve in box.animation_data.action.fcurves if hasattr(
                box.animation_data.action, "fcurves") else ():
            for key in curve.keyframe_points:
                key.interpolation = 'LINEAR'
        if not hasattr(box.animation_data.action, "fcurves"):
            for layer in box.animation_data.action.layers:
                for strip in layer.strips:
                    for bag in strip.channelbags:
                        for curve in bag.fcurves:
                            for key in curve.keyframe_points:
                                key.interpolation = 'LINEAR'
        dr = scene.sm_draft
        dr.scale = 100
        with override():
            assert bpy.ops.stopmotion.draft_range() == {'FINISHED'}
        assert (dr.frame_start, dr.frame_end) == (1, 7), "range taken from the keyframes"
        before = (scene.render.engine, scene.render.film_transparent,
                  scene.render.resolution_percentage, scene.render.filepath)
        with override():
            assert bpy.ops.stopmotion.draft_render() == {'FINISHED'}
        assert (scene.render.engine, scene.render.film_transparent,
                scene.render.resolution_percentage, scene.render.filepath) == before
        assert sorted(os.listdir(draft.draft_dir(scene))) == [
            "%04d.png" % n for n in range(1, 8)] + ["steps.json"]

        # only what moves gets a path; one position per frame
        steps = draft.load_steps(scene)
        assert [path["name"] for path in steps["paths"]] == ["Puppet"], steps["paths"]
        points = steps["paths"][0]["points"]
        assert len(points) == 7
        for number, (u, v) in enumerate(points):
            assert abs(u - (0.125 + 0.125 * number)) < 0.002 and abs(v - 0.5) < 0.002, (number, u, v)

        # live view, nothing shot yet: the draft of frame 1 lies over the camera picture
        dr.show_steps = False
        dr.opacity = 1.0
        look()
        yield 0.3
        at = lambda frame: (0.125 + 0.125 * (frame - 1), 0.5)
        box_now, box_later, empty, set_piece = look((at(1), at(4), (0.9, 0.85), (0.5, 0.5 + 1.5 / 4.5)))
        check_color(empty, (100, 100, 100), "the draft is transparent where nothing is")
        assert max(box_now) > 150, "the box of frame 1 is drawn: %s" % (box_now,)
        check_color(box_later, (100, 100, 100), "and not where it is in frame 4")
        assert max(set_piece) > 150, "things that do not move are part of the draft too"
        dr.opacity = 0.5
        half_box = look((at(1),))[0]
        check_color(half_box, mix((100, 100, 100), box_now, 0.5), "draft at half opacity", tolerance=4)

        # every captured frame moves the draft on to the frame that is shot next
        for _shot in range(3):
            capture(fake, (100, 100, 100))
        fake.show(solid((100, 100, 100)))
        dr.opacity = 1.0
        look()
        yield 0.3
        old_place, new_place = look((at(1), at(4)))
        check_color(old_place, (100, 100, 100), "after 3 frames the box of frame 1 is gone")
        assert max(new_place) > 150, "the box of frame 4 is shown: %s" % (new_place,)
        # and stepping back shows the draft the frame was shot to
        scene.sm_take.cursor = 1
        look()
        yield 0.3
        assert max(look((at(2),))[0]) > 150, "draft of frame 2 over captured frame 2"
        scene.sm_take.cursor = 3

        # the steps: where the puppet has to be in this frame, and the frames around it
        marks = draft.step_marks(scene, 3)
        assert len(marks) == 1 and marks[0]["name"] == "Puppet"
        assert marks[0]["here"] == points[3]
        assert [number for number, _u, _v in marks[0]["stretch"]] == [1, 2, 3, 4, 5, 6, 7]
        dr.steps_before, dr.steps_after = 1, 2
        assert [n for n, _u, _v in draft.step_marks(scene, 3)[0]["stretch"]] == [3, 4, 5, 6]
        dr.show = False
        plain = look((at(4), at(5), (0.9, 0.85)))
        dr.show_steps = True
        dr.color = (1.0, 0.0, 0.0)
        ring, ahead, empty = look((at(4), at(5), (0.9, 0.85)))
        check_color(plain[0], (100, 100, 100), "no marks when switched off")
        assert ring[0] > 200 and ring[1] < 60, "mark of this frame: %s" % (ring,)
        assert ahead[0] > 170 and ahead[1] < 90, "mark of the next frame: %s" % (ahead,)
        check_color(empty, (100, 100, 100), "nothing elsewhere")
        scene.sm_view.show_clipping = True
        assert look((at(4),))[0][1] > 60, "no marks while judging exposure"
        scene.sm_view.show_clipping = False

        # without a draft nothing is drawn, and a scene without camera is refused
        with override():
            bpy.ops.stopmotion.draft_clear()
        assert os.listdir(draft.draft_dir(scene)) == [] and not draft.load_steps(scene)["paths"]
        dr.show = True
        check_color(look((at(4),))[0], (100, 100, 100), "draft removed")
        scene.camera = None
        try:
            with override():
                bpy.ops.stopmotion.draft_render()
        except RuntimeError as error:
            assert "no camera" in str(error)
        else:
            raise AssertionError("a draft needs a camera")
    finally:
        undo()
        scene.camera = camera_before
        for obj in (box, still, camera):
            bpy.data.objects.remove(obj)


def tracking_picture(offset, width=320, height=180):
    """Grey picture with a high contrast mark, `offset` pixels to the right."""
    import numpy as np
    picture = np.full((height, width, 4), 255, np.uint8)
    picture[..., :3] = 110
    mark = np.array([[0, 1, 1, 0, 1, 0],
                     [1, 1, 0, 0, 1, 1],
                     [1, 0, 0, 1, 0, 1],
                     [0, 0, 1, 1, 1, 0],
                     [1, 1, 1, 0, 0, 0],
                     [0, 1, 0, 0, 1, 1]], np.uint8).repeat(5, axis=0).repeat(5, axis=1)
    top, left = 75, 60 + offset
    picture[top:top + 30, left:left + 30, :3] = (mark * 235 + 10)[..., None]
    return picture


@test
def motion_tracking_follows_the_take():
    scene, fake = start()
    for number in range(8):  # the mark moves 6 pixels a frame
        fake.show(tracking_picture(6 * number))
        with override():
            assert bpy.ops.stopmotion.capture() == {'FINISHED'}
    with override():
        assert bpy.ops.stopmotion.track() == {'FINISHED'}
    try:
        assert Gui.area.type == 'CLIP_EDITOR', "the editor became a Movie Clip Editor"
        clip = integrate.find_clip()
        assert Gui.area.spaces.active.clip == clip and clip.frame_duration == 8
        assert tuple(clip.size) == (320, 180)
        region = next(r for r in Gui.area.regions if r.type == 'WINDOW')
        scene.frame_set(1)
        yield 0.2
        track = clip.tracking.tracks.new(name="Mark", frame=1)
        track.markers[0].co = (75 / 320, 1 - 90 / 180)  # middle of the mark
        for other in clip.tracking.tracks:
            other.select = other == track
        clip.tracking.tracks.active = track
        for _frame in range(7):
            with bpy.context.temp_override(window=Gui.window, area=Gui.area, region=region):
                assert bpy.ops.clip.track_markers(backwards=False, sequence=False) == {'FINISHED'}
            yield 0.05
        markers = {m.frame: m for m in track.markers if not m.mute}
        assert sorted(markers) == list(range(1, 9)), "tracked on every frame: %s" % sorted(markers)
        for frame, marker in markers.items():
            x = marker.co[0] * 320
            assert abs(x - (75 + 6 * (frame - 1))) < 1.0, "frame %d: mark found at x=%.1f" % (frame, x)
            assert abs(marker.co[1] * 180 - 90) < 1.0

        # a frame shot later becomes part of the clip, the track is kept
        back_to_image_editor()
        fake.show(tracking_picture(48))
        with override():
            bpy.ops.stopmotion.goto(target='LIVE')
            bpy.ops.stopmotion.capture()
        clip = integrate.find_clip()
        assert clip.frame_duration == 9 and len(clip.tracking.tracks["Mark"].markers) >= 8
    finally:
        back_to_image_editor()
        with override():
            bpy.ops.image.view_all(fit_view=True)


def screen_colors(points):
    """Colours on the screen at window pixel positions, from a screenshot."""
    import tempfile
    path = os.path.join(tempfile.mkdtemp(prefix="sm_test_take_"), "screen.png")
    with bpy.context.temp_override(window=Gui.window):
        bpy.ops.screen.screenshot(filepath=path)
    picture = take.load_frame(path)
    height = picture.shape[0]
    return [tuple(int(c) for c in picture[height - 1 - int(y), int(x), :3]) for x, y in points]


@test
def picture_in_the_3d_viewport():
    scene, fake = start(solid(RED))
    # a box in front of the lens, in the middle of the picture
    camera = scene.camera
    mesh = bpy.data.meshes.new("Viewport Test Box")
    mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
    box = bpy.data.objects.new("Viewport Test Box", mesh)
    scene.collection.objects.link(box)
    box.parent = camera
    box.location = (0.0, 0.0, -10.0)
    others = [obj for obj in scene.objects if obj not in (box, camera) and not obj.hide_viewport]
    for obj in others:
        obj.hide_viewport = True
    Gui.area.type = 'VIEW_3D'
    try:
        space = Gui.area.spaces.active
        space.region_3d.view_perspective = 'CAMERA'
        space.overlay.show_overlays = False
        scene.sm_draft.viewport_opacity = 0.999
        yield 0.5
        region = next(r for r in Gui.area.regions if r.type == 'WINDOW')
        with bpy.context.temp_override(window=Gui.window, area=Gui.area, region=region):
            x0, y0, x1, y1 = draft.camera_rect(bpy.context)
        aspect = scene.render.resolution_x / scene.render.resolution_y
        assert x1 - x0 > 100 and abs((x1 - x0) / (y1 - y0) - aspect) < 0.05, "the camera frame"
        at = lambda u, v: (region.x + x0 + (x1 - x0) * u, region.y + y0 + (y1 - y0) * v)
        corners = (at(0.03, 0.05), at(0.97, 0.95))
        middle = at(0.5, 0.5)
        outside = (region.x + x0 - 12, region.y + (y0 + y1) / 2)
        first, second, on_box, beside = screen_colors((*corners, middle, outside))
        check_color(first, RED, "the live view fills the camera frame", tolerance=8)
        check_color(second, RED, "up to the opposite corner", tolerance=8)
        assert not (on_box[0] > 180 and on_box[1] < 70), "the box stays in front: %s" % (on_box,)
        assert not (beside[0] > 180 and beside[1] < 70), "nothing outside the frame: %s" % (beside,)
        # the live view keeps running in the viewport
        fake.show(solid(GREEN))
        yield 0.4
        check_color(screen_colors(corners)[0], GREEN, "viewport follows the camera", tolerance=8)
        # on a captured frame, that frame is shown
        fake.show(solid(BLUE))
        with bpy.context.temp_override(window=Gui.window, area=Gui.area, region=region):
            assert bpy.ops.stopmotion.capture() == {'FINISHED'}, "capturing from the 3D Viewport"
        fake.show(solid(GREEN))
        scene.sm_take.cursor = 0
        yield 0.4
        check_color(screen_colors(corners)[0], BLUE, "captured frame in the viewport", tolerance=8)
        scene.sm_draft.viewport_opacity = 0.0
        yield 0.3
        assert screen_colors(corners)[0][2] < 120, "switched off"
        # not when looking around freely
        scene.sm_draft.viewport_opacity = 0.999
        space.region_3d.view_perspective = 'PERSP'
        yield 0.3
        assert screen_colors(corners)[0][2] < 120, "only through the camera"
        space.overlay.show_overlays = True
    finally:
        for obj in others:
            obj.hide_viewport = False
        bpy.data.objects.remove(box)
        back_to_image_editor()
        with override():
            bpy.ops.image.view_all(fit_view=True)


@test
def camera_background_is_hidden_where_the_take_has_no_frame():
    scene, fake = start()
    for _frame in range(2):
        capture(fake, BLUE)
    with override():
        assert bpy.ops.stopmotion.camera_background() == {'FINISHED'}
    background = scene.camera.data.background_images[0]
    assert scene.frame_current == 3 and not background.show_background_image, \
        "the frame that is shot next is not in the clip: Blender would draw magenta (frame %d, %s)" % (
            scene.frame_current, background.show_background_image)
    scene.frame_set(2)
    assert background.show_background_image
    scene.frame_set(3)
    assert not background.show_background_image
    capture(fake, RED)
    scene.frame_set(3)
    assert background.show_background_image, "now the take has a third frame"


@test
def grease_pencil_drawing_in_the_viewport():
    scene, fake = start()
    for _frame in range(3):
        capture(fake, (200, 200, 200))
    scene.sm_take.cursor = 1
    assert scene.frame_current == 2
    Gui.area.type = 'VIEW_3D'
    region = next(r for r in Gui.area.regions if r.type == 'WINDOW')
    try:
        with bpy.context.temp_override(window=Gui.window, area=Gui.area, region=region):
            assert bpy.ops.stopmotion.grease_pencil() == {'FINISHED'}
        drawing = bpy.data.objects[sketch.DRAWING_NAME]
        space = Gui.area.spaces.active
        assert space.region_3d.view_perspective == 'CAMERA', "looking through the camera"
        assert drawing.mode == 'PAINT_GREASE_PENCIL', "ready to draw: %s" % drawing.mode
        assert scene.camera.data.background_images[0].clip == integrate.find_clip()
        yield 0.5
        region = next(r for r in Gui.area.regions if r.type == 'WINDOW')  # laid out by now
        strokes_before = sum(len(f.drawing.strokes) for layer in drawing.data.layers
                             for f in layer.frames if f.drawing is not None)
        # draw a line with the mouse across the middle of the viewport
        cx, cy = region.x + region.width // 2, region.y + region.height // 2
        Gui.window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=cx - 60, y=cy)
        yield 0.1
        Gui.window.event_simulate(type='LEFTMOUSE', value='PRESS', x=cx - 60, y=cy)
        for step in range(1, 13):
            Gui.window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=cx - 60 + 10 * step,
                                      y=cy + 2 * step)
            yield 0.02
        Gui.window.event_simulate(type='LEFTMOUSE', value='RELEASE', x=cx + 60, y=cy + 24)
        yield 0.5
        layer = drawing.data.layers[0]
        frames = {f.frame_number: f for f in layer.frames}
        assert 2 in frames, "the drawing is keyed on the frame of the take that is shown: %s" % (
            sorted(frames),)
        strokes = frames[2].drawing.strokes
        assert len(strokes) == 1 and len(strokes[0].points) >= 2, "one stroke drawn with the mouse: %s, mode %s, region %s" % (
            [(n, len(f.drawing.strokes)) for n, f in frames.items()], drawing.mode,
            (region.x, region.y, region.width, region.height))
        total = sum(len(f.drawing.strokes) for f in layer.frames if f.drawing is not None)
        assert total == strokes_before + 1
        xs = [p.position[0] for p in strokes[0].points]
        assert xs[-1] - xs[0] > 0.1, "drawn left to right on the sheet in front of the lens"
        with bpy.context.temp_override(window=Gui.window, area=Gui.area, region=region):
            bpy.ops.object.mode_set(mode='OBJECT')
    finally:
        back_to_image_editor()
        with override():
            bpy.ops.image.view_all(fit_view=True)


class Runner:
    queue = []
    current = None
    name = ""


def advance():
    try:
        while True:
            if Runner.current is None:
                if not Runner.queue:
                    finish()
                    bpy.ops.wm.quit_blender()
                    return None
                function = Runner.queue.pop(0)
                Runner.name = function.__name__
                result = function()
                if result is None:
                    report(Runner.name)
                    continue
                Runner.current = result
            try:
                return next(Runner.current)
            except StopIteration:
                Runner.current = None
                report(Runner.name)
    except Exception:
        Runner.current = None
        report(Runner.name, traceback.format_exc())
        return 0.01


def begin():
    stop_motion.register()
    setup_window()
    Gui.probe_handle = bpy.types.SpaceImageEditor.draw_handler_add(
        probe_draw, (), 'WINDOW', 'POST_PIXEL')
    Runner.queue = list(TESTS)
    bpy.app.timers.register(advance, first_interval=0.1, persistent=True)
    return None


bpy.app.timers.register(begin, first_interval=1.0)
