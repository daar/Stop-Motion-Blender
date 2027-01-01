"""Make the screenshots of the README from the sample sequence:

    blender --enable-event-simulate --window-geometry 40 40 1280 720 \\
        --python tests/readme_screenshots.py

They are written to images/."""

import math
import os
import sys
import tempfile

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import stop_motion  # noqa: E402
from stop_motion import draft, liveview, sketch  # noqa: E402

OUT = os.path.join(ROOT, "images")


class G:
    window = area = region = None


def override():
    return bpy.context.temp_override(window=G.window, area=G.area, region=G.region)


def shot(name):
    with bpy.context.temp_override(window=G.window):
        bpy.ops.screen.screenshot(filepath=os.path.join(OUT, name + ".png"))
    print("wrote", name)


def window_region():
    G.region = next(r for r in G.area.regions if r.type == 'WINDOW')
    return G.region


def to_image_editor(sidebar=False):
    G.area.type = 'IMAGE_EDITOR'
    window_region()
    G.area.spaces.active.image = bpy.data.images[liveview.IMAGE_NAME]
    G.area.spaces.active.show_region_ui = sidebar


def fit():
    window_region()
    with override():
        bpy.ops.image.view_all(fit_view=True)


def mouse(kind, value, u, v):
    with override():
        x0, y0, x1, y1 = liveview.view_rect(bpy.context)
    G.window.event_simulate(type=kind, value=value, x=G.region.x + int(x0 + (x1 - x0) * u),
                            y=G.region.y + int(y0 + (y1 - y0) * v))


def steps():
    scene = bpy.context.scene
    view, guides, dr = scene.sm_view, scene.sm_guides, scene.sm_draft
    tk = scene.sm_take

    # the take: the sample sequence
    G.window = bpy.context.window_manager.windows[0]
    G.area = max(G.window.screen.areas, key=lambda a: a.width * a.height)
    G.area.type = 'IMAGE_EDITOR'
    window_region()
    tk.directory = tempfile.mkdtemp(prefix="sm_readme_") + os.sep
    with override():
        bpy.ops.stopmotion.import_images(directory=os.path.join(ROOT, "sample", "bounce"))
    scene.render.fps = 25
    dr.show = dr.show_steps = False
    dr.viewport_opacity = 0.0
    to_image_editor()
    yield 0.5
    fit()

    # onion skin
    view.onion_on_frames = True
    view.onion_frames = 3
    view.onion_opacity = 0.6
    tk.cursor = 13
    yield 0.8
    shot("onion-skin")

    # difference
    view.blend_mode = 'DIFFERENCE'
    view.onion_opacity = 1.0
    yield 0.5
    shot("difference")
    view.blend_mode = 'MIX'
    view.onion_opacity = 0.6
    view.onion_on_frames = False

    # guides
    guides.show_mask = guides.show_grid = guides.show_safe = guides.show_center = True
    guides.mask_aspect = '2.39'
    guides.mask_opacity = 0.75
    yield 0.5
    shot("guides")
    guides.show_mask = guides.show_grid = guides.show_safe = guides.show_center = False

    # sketch: the arc of the next bounce
    tk.cursor = 13
    mouse('MOUSEMOVE', 'NOTHING', 0.5, 0.3)
    yield 0.2
    with override():
        bpy.ops.stopmotion.sketch('INVOKE_DEFAULT', tool='DRAW')
    layer = sketch.sketch_layer(G.area.spaces.active, create=False)
    layer.thickness = 5
    mouse('LEFTMOUSE', 'PRESS', 0.5, 0.3)
    for step in range(1, 25):
        t = step / 24
        mouse('MOUSEMOVE', 'NOTHING', 0.5 + 0.35 * t, 0.3 + 0.45 * math.sin(t * math.pi))
        yield 0.01
    mouse('LEFTMOUSE', 'RELEASE', 0.85, 0.3)
    yield 0.4
    shot("sketch")
    G.window.event_simulate(type='ESC', value='PRESS', x=G.region.x + 50, y=G.region.y + 50)
    yield 0.3
    with override():
        bpy.ops.stopmotion.sketch_clear(scope='ALL')

    # 3D draft: a stand-in ball that bounces on, rendered as ghost with steps
    for obj in scene.objects:
        if obj.type == 'MESH':
            obj.hide_render = obj.hide_viewport = True
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.7)
    ball = bpy.context.view_layer.objects.active
    ball.name = "Stand-in"
    for frame in range(1, 26, 2):
        t = (frame - 1) / 24
        ball.location = (-3.2 + 6.4 * t, 0.0, 0.2 + 2.0 * abs(math.sin(t * 2 * math.pi)))
        ball.keyframe_insert("location", frame=frame)
    with override():
        bpy.ops.stopmotion.draft_range()
        bpy.ops.stopmotion.draft_render()
    dr.show = dr.show_steps = True
    dr.opacity = 0.7
    tk.cursor = 9
    yield 1.0
    shot("draft")

    # the same in the 3D Viewport, with a Grease Pencil drawing
    G.area.type = 'VIEW_3D'
    yield 0.4
    region = window_region()
    with bpy.context.temp_override(window=G.window, area=G.area, region=region):
        bpy.ops.stopmotion.grease_pencil()
    dr.viewport_opacity = 0.999
    G.area.spaces.active.show_region_ui = False
    yield 0.8
    region = window_region()
    with bpy.context.temp_override(window=G.window, area=G.area, region=region):
        x0, y0, x1, y1 = draft.camera_rect(bpy.context)
    at = lambda u, v: (int(region.x + x0 + (x1 - x0) * u), int(region.y + y0 + (y1 - y0) * v))
    points = [at(0.2 + 0.25 * i / 24, 0.75 - 0.25 * math.sin(i / 24 * math.pi)) for i in range(25)]
    G.window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=points[0][0], y=points[0][1])
    yield 0.1
    G.window.event_simulate(type='LEFTMOUSE', value='PRESS', x=points[0][0], y=points[0][1])
    for x, y in points[1:]:
        G.window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=x, y=y)
        yield 0.02
    G.window.event_simulate(type='LEFTMOUSE', value='RELEASE', x=points[-1][0], y=points[-1][1])
    G.window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=region.x + 40, y=region.y + 40)
    yield 0.6
    shot("viewport")
    with bpy.context.temp_override(window=G.window, area=G.area, region=region):
        bpy.ops.object.mode_set(mode='OBJECT')
    dr.show = dr.show_steps = False

    # motion tracking
    to_image_editor()
    yield 0.3
    tk.cursor = 0
    with override():
        bpy.ops.stopmotion.track()
    yield 0.6
    region = window_region()
    clip = G.area.spaces.active.clip
    scene.frame_set(1)
    yield 0.2
    # markers on the ball and on both ends of the stick
    for name, position in (("Ball", (0.112, 0.30)), ("Stick top", (0.696, 0.39)),
                           ("Stick end", (0.857, 0.233))):
        track = clip.tracking.tracks.new(name=name, frame=1)
        track.markers[0].co = position
        track.select = True
    for _frame in range(10):
        with bpy.context.temp_override(window=G.window, area=G.area, region=region):
            bpy.ops.clip.track_markers(backwards=False, sequence=False)
        yield 0.05
    yield 0.4
    shot("tracking")

    # the panels
    to_image_editor(sidebar=True)
    yield 0.4
    ui = next(r for r in G.area.regions if r.type == 'UI')
    x, y = ui.x + ui.width - 10, ui.y + ui.height - 245
    G.window.event_simulate(type='MOUSEMOVE', value='NOTHING', x=x, y=y)
    G.window.event_simulate(type='LEFTMOUSE', value='PRESS', x=x, y=y)
    G.window.event_simulate(type='LEFTMOUSE', value='RELEASE', x=x, y=y)
    view.onion_on_frames = True
    tk.cursor = 13
    yield 0.6
    fit()
    yield 0.6
    shot("stop-motion")
    bpy.ops.wm.quit_blender()


class Runner:
    current = None


def advance():
    try:
        return next(Runner.current)
    except StopIteration:
        return None
    except Exception:
        import traceback
        traceback.print_exc()
        bpy.ops.wm.quit_blender()
        return None


def begin():
    stop_motion.register()
    Runner.current = steps()
    bpy.app.timers.register(advance, first_interval=0.5, persistent=True)
    return None


bpy.app.timers.register(begin, first_interval=1.5)
