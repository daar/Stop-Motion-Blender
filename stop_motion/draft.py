"""Drafting a shot in 3D: the 3D scene of the file, seen through its camera,
is rendered for every frame and shown as a ghost over the live view, with
the path of everything that moves and a mark for every frame. The animator
moves the puppet to the ghost and the mark of the frame being shot."""

import json
import os

import bpy
import gpu
import numpy as np
from bpy.props import BoolProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty
from bpy.types import Operator, Panel, PropertyGroup
from bpy_extras.object_utils import world_to_camera_view
from bpy_extras.view3d_utils import location_3d_to_region_2d
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector

from . import liveview
from . import take as take_module
from . import view as view_module

DRAFT_DIR = "draft"
STEPS_FILE = "steps.json"
TEXTURES = 16
MAX_PATHS = 48
MOVED = 0.004  # part of the picture a point has to travel to count as moving


class Runtime:
    steps = None  # dict(directory, start, paths: [dict(name, points: [(u, v) or None])])
    textures = {}  # file path -> (array id, GPUTexture), colours premultiplied
    viewport_handle = None


rt = Runtime


def changed(_self, _context):
    liveview.tag_redraw()


class SMDraft(PropertyGroup):
    show: BoolProperty(
        name="Show Draft", description="Show the rendered 3D draft of the frame over the picture",
        default=True, update=changed)
    opacity: FloatProperty(
        name="Opacity", description="Opacity of the draft over the picture",
        default=0.5, min=0.0, max=1.0, subtype='FACTOR', update=changed)
    show_steps: BoolProperty(
        name="Show Steps", description="Show the path of everything that moves in the draft, "
        "with a mark for every frame and a ring where it has to be in the shown frame",
        default=True, update=changed)
    steps_before: IntProperty(
        name="Before", description="Number of frames of the path shown before the shown frame",
        default=12, min=0, soft_max=100, update=changed)
    steps_after: IntProperty(
        name="After", description="Number of frames of the path shown after the shown frame",
        default=12, min=0, soft_max=100, update=changed)
    color: FloatVectorProperty(
        name="Color", subtype='COLOR', size=3, min=0.0, max=1.0, default=(1.0, 0.75, 0.1),
        update=changed)
    viewport_opacity: FloatProperty(
        name="Picture in 3D Viewport", description="Show the live view, or the captured frame, "
        "behind the 3D scene when looking through the camera, to build the draft to the set",
        default=0.5, min=0.0, max=1.0, subtype='FACTOR', update=changed)
    frame_start: IntProperty(
        name="Start", description="First frame of the draft", default=1, min=1)
    frame_end: IntProperty(
        name="End", description="Last frame of the draft", default=50, min=1)
    scale: IntProperty(
        name="Resolution", description="Size of the draft pictures compared to the take",
        default=50, min=10, max=100, subtype='PERCENTAGE')


def draft_dir(scene):
    return os.path.join(take_module.take_dir(scene), DRAFT_DIR)


def draft_path(scene, frame):
    return os.path.join(draft_dir(scene), "%04d.png" % frame)


def timeline_frame(scene, index):
    """Timeline frame of captured frame `index`; for the live view the
    frame that is shot next."""
    take = scene.sm_take
    if index >= len(take.frames):
        return take_module.total_length(take) + 1
    return take_module.index_to_timeline(take, index)


# ------------------------------------------------------------------------
#    rendering the draft
# ------------------------------------------------------------------------

def tracked_points(scene, depsgraph):
    """Everything that could move in the draft: (name, world position)."""
    camera = scene.camera
    for obj in scene.objects:
        if obj == camera or obj.type in {'CAMERA', 'LIGHT', 'SPEAKER', 'LIGHT_PROBE'}:
            continue
        if obj.hide_render:
            continue
        evaluated = obj.evaluated_get(depsgraph)
        yield obj.name, evaluated.matrix_world.translation.copy()
        if obj.type == 'ARMATURE' and evaluated.pose is not None:
            for bone in evaluated.pose.bones:
                yield "%s: %s" % (obj.name, bone.name), evaluated.matrix_world @ bone.tail


def render_draft(scene, progress=None):
    """Render the 3D scene for every frame of the draft and note where
    everything is in the picture. Returns an error message or None."""
    draft = scene.sm_draft
    if scene.camera is None:
        return "The scene has no camera to look through"
    start, end = draft.frame_start, max(draft.frame_start, draft.frame_end)
    directory = draft_dir(scene)
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as error:
        return "Could not make %s: %s" % (directory, error.strerror)
    for name in os.listdir(directory):
        if name.endswith(".png") or name == STEPS_FILE:
            os.remove(os.path.join(directory, name))

    render = scene.render
    settings = render.image_settings
    has_media = hasattr(settings, "media_type")
    saved = {
        "engine": render.engine, "film_transparent": render.film_transparent,
        "resolution_percentage": render.resolution_percentage, "filepath": render.filepath,
        "use_sequencer": render.use_sequencer, "use_compositing": render.use_compositing,
        "use_file_extension": render.use_file_extension,
    }
    saved_image = {"media_type": settings.media_type} if has_media else {}
    frame_before = scene.frame_current
    cursor_before = scene.sm_take.cursor
    tracks = {}
    error = None
    try:
        render.engine = 'BLENDER_WORKBENCH'
        render.film_transparent = True
        render.resolution_percentage = draft.scale
        render.use_sequencer = False
        render.use_compositing = False
        render.use_file_extension = False
        if has_media:
            settings.media_type = 'IMAGE'
        saved_image.update(file_format=settings.file_format, color_mode=settings.color_mode)
        settings.file_format = 'PNG'
        settings.color_mode = 'RGBA'
        for number, frame in enumerate(range(start, end + 1)):
            scene.frame_set(frame)
            depsgraph = bpy.context.evaluated_depsgraph_get()
            camera = scene.camera.evaluated_get(depsgraph)
            for name, position in tracked_points(scene, depsgraph):
                u, v, depth = world_to_camera_view(scene, camera, position)
                points = tracks.setdefault(name, [None] * (end - start + 1))
                if depth > 0.0:
                    points[number] = (round(u, 5), round(v, 5))
            render.filepath = draft_path(scene, frame)
            bpy.ops.render.render(write_still=True)
            if progress is not None:
                progress(number + 1, end - start + 1)
    except RuntimeError as exception:
        error = "Could not render the draft: %s" % str(exception).strip()
    finally:
        for key, value in saved.items():
            setattr(render, key, value)
        for key in ("file_format", "color_mode", "media_type"):  # the media type last
            if key in saved_image:
                try:
                    setattr(settings, key, saved_image[key])
                except TypeError:
                    pass
        scene.frame_set(frame_before)
        scene.sm_take.cursor = cursor_before
    if error:
        return error

    # keep what moves, the ones that travel furthest first
    def travel(points):
        seen = [p for p in points if p is not None]
        if len(seen) < 2:
            return 0.0
        return max(max(p[i] for p in seen) - min(p[i] for p in seen) for i in (0, 1))

    moving = sorted(((travel(points), name) for name, points in tracks.items()), reverse=True)
    paths = [{"name": name, "points": tracks[name]}
             for distance, name in moving[:MAX_PATHS] if distance >= MOVED]
    with open(os.path.join(directory, STEPS_FILE), "w") as handle:
        json.dump({"start": start, "paths": paths}, handle)
    rt.steps = None
    for path in list(take_module.rt.arrays):  # pictures of an earlier draft
        if os.path.dirname(path) == directory:
            del take_module.rt.arrays[path]
    rt.textures.clear()
    liveview.tag_redraw()
    return None


def load_steps(scene):
    directory = draft_dir(scene)
    if rt.steps is None or rt.steps["directory"] != directory:
        steps = {"directory": directory, "start": 1, "paths": []}
        try:
            with open(os.path.join(directory, STEPS_FILE)) as handle:
                stored = json.load(handle)
            steps["start"] = int(stored["start"])
            steps["paths"] = [{"name": str(path["name"]),
                               "points": [tuple(p) if p else None for p in path["points"]]}
                              for path in stored["paths"]]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        rt.steps = steps
    return rt.steps


def has_draft(scene):
    return os.path.isdir(draft_dir(scene)) and (
        bool(load_steps(scene)["paths"]) or any(
            name.endswith(".png") for name in os.listdir(draft_dir(scene))))


# ------------------------------------------------------------------------
#    drawing
# ------------------------------------------------------------------------

def draw_layer(scene, rect, index):
    """Picture layer: the draft of the shown frame."""
    draft = scene.sm_draft
    if not draft.show or draft.opacity <= 0.0:
        return
    path = draft_path(scene, timeline_frame(scene, index))
    if not os.path.exists(path):
        return
    array = take_module.path_array(path)
    if array is None:
        return
    cached = rt.textures.get(path)
    if cached is None or cached[0] != id(array):
        # premultiplied, or the transparent surroundings darken the edges
        picture = array.astype(np.float32)
        picture[..., :3] *= picture[..., 3:4] / 255.0
        cached = (id(array), liveview.make_texture(picture))
        if len(rt.textures) >= TEXTURES:
            rt.textures.clear()
        rt.textures[path] = cached
    liveview.draw_texture(cached[1], rect, draft.opacity, premultiplied=True)


def step_marks(scene, index):
    """What the steps overlay shows for frame `index`: per path its name,
    the (frame, u, v) of the shown stretch and the (u, v) of the frame itself."""
    draft = scene.sm_draft
    steps = load_steps(scene)
    frame = timeline_frame(scene, index)
    marks = []
    for path in steps["paths"]:
        points = path["points"]
        stretch = []
        for number in range(frame - draft.steps_before, frame + draft.steps_after + 1):
            at = number - steps["start"]
            if 0 <= at < len(points) and points[at] is not None:
                stretch.append((number, points[at][0], points[at][1]))
        here = next(((u, v) for number, u, v in stretch if number == frame), None)
        if stretch:
            marks.append({"name": path["name"], "stretch": stretch, "here": here})
    return marks


def draw_steps(context, rect):
    """Overlay: the paths of the draft with a mark for every frame."""
    scene = context.scene
    draft = scene.sm_draft
    if not draft.show_steps or scene.sm_view.show_clipping:
        return
    take = scene.sm_take
    frame = timeline_frame(scene, take.cursor)
    marks = step_marks(scene, take.cursor)
    if not marks:
        return
    x0, y0, x1, y1 = rect
    to_region = lambda u, v: (x0 + (x1 - x0) * u, y0 + (y1 - y0) * v)
    color = tuple(draft.color)
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    lines = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')

    def square(x, y, half, rgba):
        shader.uniform_float("color", rgba)
        batch_for_shader(shader, 'TRI_FAN', {"pos": (
            (x - half, y - half), (x + half, y - half), (x + half, y + half),
            (x - half, y + half))}).draw(shader)

    for mark in marks:
        points = [to_region(u, v) for _number, u, v in mark["stretch"]]
        if len(points) > 1:
            lines.bind()
            lines.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
            lines.uniform_float("lineWidth", 1.5)
            lines.uniform_float("color", (*color, 0.55))
            batch_for_shader(lines, 'LINE_STRIP', {"pos": points}).draw(lines)
        shader.bind()
        for (number, _u, _v), (x, y) in zip(mark["stretch"], points):
            if number < frame:  # done: small and dim
                square(x, y, 2.0, (*color, 0.45))
            elif number > frame:  # to come
                square(x, y, 2.5, (*color, 0.9))
        if mark["here"] is not None:  # where it has to be now: a ring
            x, y = to_region(*mark["here"])
            square(x, y, 7.0, (*color, 1.0))
            square(x, y, 4.5, (0.0, 0.0, 0.0, 1.0))
            square(x, y, 2.0, (*color, 1.0))
    gpu.state.blend_set('NONE')


def camera_rect(context):
    """Region pixel rectangle of the camera frame in a 3D viewport that
    looks through the camera, or None."""
    scene = context.scene
    view = context.region_data
    camera = scene.camera
    if view is None or camera is None or view.view_perspective != 'CAMERA':
        return None
    corners = [location_3d_to_region_2d(context.region, view, camera.matrix_world @ corner)
               for corner in camera.data.view_frame(scene=scene)]
    if any(corner is None for corner in corners):
        return None
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return min(xs), min(ys), max(xs), max(ys)


def backdrop_matrix(scene, camera):
    """Matrix that puts the unit square on a plane that fills the camera
    frame, far behind everything in the scene."""
    data = camera.data
    top_right, _bottom_right, bottom_left, top_left = data.view_frame(scene=scene)
    distance = data.clip_end * 0.9
    if data.type == 'ORTHO':
        corners = [Vector((c.x, c.y, -distance)) for c in (bottom_left, top_left, top_right)]
    else:
        corners = [c * (distance / -c.z) for c in (bottom_left, top_left, top_right)]
    origin, up, right = corners[0], corners[1] - corners[0], corners[2] - corners[1]
    plane = Matrix(((right.x, up.x, 0.0, origin.x),
                    (right.y, up.y, 0.0, origin.y),
                    (right.z, up.z, 1.0, origin.z),
                    (0.0, 0.0, 0.0, 1.0)))
    return camera.matrix_world @ plane


def draw_viewport():
    """3D Viewport: the picture the camera sees, behind the 3D scene."""
    context = bpy.context
    scene = context.scene
    draft = getattr(scene, "sm_draft", None)
    view = context.region_data
    camera = scene.camera
    if draft is None or draft.viewport_opacity <= 0.0:
        return
    if view is None or camera is None or view.view_perspective != 'CAMERA':
        return
    take = scene.sm_take
    if take_module.is_live(take):
        texture = liveview.live_texture()
    else:
        texture = view_module.frame_texture(scene, take.cursor)
    if texture is None:
        return
    depth_test = gpu.state.depth_test_get()
    depth_mask = gpu.state.depth_mask_get()
    gpu.state.depth_test_set('LESS_EQUAL')  # the 3D scene stays in front
    gpu.state.depth_mask_set(False)
    try:
        with gpu.matrix.push_pop():
            gpu.matrix.multiply_matrix(backdrop_matrix(scene, camera))
            liveview.draw_texture(texture, liveview.UNIT_RECT, min(draft.viewport_opacity, 0.999),
                                  to_linear=True)
    finally:
        gpu.state.depth_test_set(depth_test)
        gpu.state.depth_mask_set(depth_mask)


# ------------------------------------------------------------------------
#    operators and panel
# ------------------------------------------------------------------------

class SM_OT_draft_render(Operator):
    """Render the 3D scene through the camera for every frame of the draft. The pictures are shown over the live view, with the path of everything that moves, as a guide for animating"""
    bl_idname = "stopmotion.draft_render"
    bl_label = "Update Draft"

    def execute(self, context):
        manager = context.window_manager
        manager.progress_begin(0, 100)
        try:
            error = render_draft(context.scene,
                                 lambda done, total: manager.progress_update(100 * done // total))
        finally:
            manager.progress_end()
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        paths = len(load_steps(context.scene)["paths"])
        draft = context.scene.sm_draft
        self.report({'INFO'}, "Draft of %d frames, %d moving parts" % (
            max(draft.frame_start, draft.frame_end) - draft.frame_start + 1, paths))
        return {'FINISHED'}


class SM_OT_draft_range(Operator):
    """Set the range of the draft to the frames that have keyframes in the scene"""
    bl_idname = "stopmotion.draft_range"
    bl_label = "Range From Animation"

    def execute(self, context):
        scene = context.scene
        frames = []
        for obj in scene.objects:
            for owner in (obj, obj.data):
                data = getattr(owner, "animation_data", None)
                if data is not None and data.action is not None:
                    frames.extend(data.action.frame_range)
        if not frames:
            self.report({'ERROR'}, "Nothing in the scene is animated")
            return {'CANCELLED'}
        scene.sm_draft.frame_start = max(1, int(min(frames)))
        scene.sm_draft.frame_end = max(1, int(round(max(frames))))
        return {'FINISHED'}


class SM_OT_draft_clear(Operator):
    """Remove the rendered draft"""
    bl_idname = "stopmotion.draft_clear"
    bl_label = "Remove Draft"

    def execute(self, context):
        directory = draft_dir(context.scene)
        if os.path.isdir(directory):
            for name in os.listdir(directory):
                if name.endswith(".png") or name == STEPS_FILE:
                    os.remove(os.path.join(directory, name))
        rt.steps = None
        rt.textures.clear()
        liveview.tag_redraw()
        return {'FINISHED'}


def draw_panel(layout, context):
    scene = context.scene
    draft = scene.sm_draft
    layout.use_property_split = True
    layout.use_property_decorate = False
    col = layout.column(align=True)
    col.prop(draft, "frame_start")
    col.prop(draft, "frame_end")
    layout.operator("stopmotion.draft_range", icon='ACTION')
    layout.prop(draft, "scale")
    row = layout.row(align=True)
    row.scale_y = 1.3
    row.operator("stopmotion.draft_render", icon='RENDER_ANIMATION')
    row.operator("stopmotion.draft_clear", text="", icon='TRASH')
    if scene.camera is None:
        layout.label(text="The scene needs a camera", icon='ERROR')
    col = layout.column()
    col.prop(draft, "show")
    sub = col.column()
    sub.active = draft.show
    sub.prop(draft, "opacity")
    col = layout.column()
    col.prop(draft, "show_steps")
    sub = col.column(align=True)
    sub.active = draft.show_steps
    sub.prop(draft, "steps_before")
    sub.prop(draft, "steps_after")
    sub.prop(draft, "color")


class SM_PT_draft(Panel):
    bl_label = "3D Draft"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        draw_panel(self.layout, context)


class SM_PT_draft_3d(Panel):
    """The same panel in the 3D Viewport, where the draft is made."""
    bl_label = "3D Draft"
    bl_category = "Stop Motion"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        draft = context.scene.sm_draft
        layout.prop(draft, "viewport_opacity")
        if context.region_data is not None and context.region_data.view_perspective != 'CAMERA':
            layout.label(text="Look through the camera (keypad 0)", icon='INFO')
        draw_panel(layout, context)


classes = (
    SMDraft,
    SM_OT_draft_render,
    SM_OT_draft_range,
    SM_OT_draft_clear,
    SM_PT_draft,
    SM_PT_draft_3d,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sm_draft = PointerProperty(type=SMDraft)
    view_module.rt.layers.append(draw_layer)
    liveview.rt.overlays.insert(0, draw_steps)
    liveview.rt.redraw_viewports = lambda: bpy.context.scene.sm_draft.viewport_opacity > 0.0
    rt.viewport_handle = bpy.types.SpaceView3D.draw_handler_add(
        draw_viewport, (), 'WINDOW', 'POST_VIEW')


def unregister():
    liveview.rt.overlays.remove(draw_steps)
    liveview.rt.redraw_viewports = None
    if rt.viewport_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(rt.viewport_handle, 'WINDOW')
        rt.viewport_handle = None
    view_module.rt.layers.remove(draw_layer)
    rt.steps = None
    rt.textures.clear()
    del bpy.types.Scene.sm_draft
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
