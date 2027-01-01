"""What the view shows: live view with onion skin, stepping through the
captured frames, playback, toggling, plus the keypad shortcuts."""

import os
import time
from collections import OrderedDict

import blf
import bpy
import gpu
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, PointerProperty, StringProperty)
from bpy.types import Operator, Panel, PropertyGroup
from gpu_extras.batch import batch_for_shader

from . import liveview, take as take_module

TEXTURE_CACHE = 48


class Runtime:
    textures = OrderedDict()  # file path -> (array id, GPUTexture)
    blend_shader = None
    playing = None  # dict(start, end, began) in timeline frames while playing
    auto_toggle = False
    auto_toggle_time = 0.0
    keymaps = []
    reference_files = None  # image paths of the reference, None: not listed yet
    layers = []  # functions(scene, rect, frame index) drawing extra layers over the picture


rt = Runtime


class SMView(PropertyGroup):
    onion_opacity: FloatProperty(
        name="Onion Skin", description="How strongly the previous frames show through the live view",
        default=0.5, min=0.0, max=1.0, subtype='FACTOR',
        update=lambda self, context: liveview.tag_redraw())
    onion_frames: IntProperty(
        name="Onion Frames", description="Number of previous frames shown through the live view",
        default=1, min=1, max=5, update=lambda self, context: liveview.tag_redraw())
    onion_on_frames: BoolProperty(
        name="On Captured Frames", description="Also show the previous frames through a "
        "captured frame while stepping through the take, not only through the live view",
        update=lambda self, context: liveview.tag_redraw())
    blend_mode: EnumProperty(
        name="Mode", description="How the live view is combined with the previous frame",
        items=(('MIX', "Onion Skin", "Previous frames are blended over the live view"),
               ('DIFFERENCE', "Difference", "Show what changed since the previous frame, "
                "to line a shot up again after a bump"),
               ('LIGHTEN', "Lights Prominent", "Keep the lighter parts, for light subjects on a dark set"),
               ('DARKEN', "Darks Prominent", "Keep the darker parts, for dark subjects on a light set")),
        update=lambda self, context: liveview.tag_redraw())
    show_clipping: BoolProperty(
        name="Clipping", description="Mark blown-out highlights red and crushed shadows blue, "
        "to judge the exposure. The onion skin is off meanwhile",
        update=lambda self, context: liveview.tag_redraw())
    show_reference: BoolProperty(
        name="Reference", description="Show a reference picture over the view, to line up "
        "with an earlier shot, a drawing or a rotoscope source",
        update=lambda self, context: liveview.tag_redraw())
    reference_path: StringProperty(
        name="Reference", description="An image, or a directory with an image sequence; of a "
        "sequence the image matching the shown frame is used",
        subtype='FILE_PATH', update=lambda self, context: reference_changed())
    reference_opacity: FloatProperty(
        name="Opacity", default=0.5, min=0.0, max=1.0, subtype='FACTOR',
        update=lambda self, context: liveview.tag_redraw())
    reference_scale: FloatProperty(
        name="Scale", default=1.0, min=0.05, soft_max=4.0,
        update=lambda self, context: liveview.tag_redraw())
    reference_offset: FloatVectorProperty(
        name="Offset", description="Shift, as a fraction of the picture", size=2,
        default=(0.0, 0.0), soft_min=-1.0, soft_max=1.0,
        update=lambda self, context: liveview.tag_redraw())
    play_sound: BoolProperty(
        name="Sound", description="Play the sound strips of the Video Sequencer along with the "
        "frames, for checking lip sync and timing", default=True)
    short_play: IntProperty(
        name="Short Play", description="Number of frames played back by short play",
        default=12, min=1, max=1000)
    loop: BoolProperty(name="Loop", description="Repeat the playback until it is stopped")
    end_on_live: BoolProperty(
        name="End on Live", description="Include the live view as the last frame of the playback",
        default=True)
    auto_toggle_rate: FloatProperty(
        name="Toggle Rate", description="Switches per second of auto toggle",
        default=3.0, min=0.5, max=12.0)
    show_hud: BoolProperty(name="Status Text", description="Show the frame number in the view",
                           default=True, update=lambda self, context: liveview.tag_redraw())


# ------------------------------------------------------------------------
#    drawing
# ------------------------------------------------------------------------

def frame_texture(scene, index):
    frames = scene.sm_take.frames
    if not 0 <= index < len(frames):
        return None
    return path_texture(take_module.frame_path(scene, frames[index]))


def reference_changed():
    rt.reference_files = None
    liveview.tag_redraw()


def reference_files(scene):
    """The image files of the reference: one image, or a sorted sequence."""
    if rt.reference_files is None:
        path = take_module.resolve_path(scene.sm_view.reference_path)
        files = []
        if os.path.isdir(path):
            files = [os.path.join(path, name)
                     for name in sorted(os.listdir(path), key=take_module.natural_key)
                     if os.path.splitext(name)[1].lower() in take_module.IMPORT_EXTENSIONS]
        elif os.path.isfile(path):
            files = [path]
        rt.reference_files = files
    return rt.reference_files


def path_texture(path):
    array = take_module.path_array(path)
    if array is None:
        return None
    cached = rt.textures.get(path)
    if cached is None or cached[0] != id(array):
        cached = (id(array), liveview.make_texture(array))
        rt.textures[path] = cached
        while len(rt.textures) > TEXTURE_CACHE:
            rt.textures.popitem(last=False)
    rt.textures.move_to_end(path)
    return cached[1]


def draw_reference(scene, rect, index):
    view = scene.sm_view
    files = reference_files(scene)
    if not files or view.reference_opacity <= 0.0:
        return
    texture = path_texture(files[min(index, len(files) - 1)])
    if texture is None:
        return
    x0, y0, x1, y1 = rect
    width, height = x1 - x0, y1 - y0
    # keep the proportions of the reference, fitted to the height of the picture
    image = bpy.data.images.get(liveview.IMAGE_NAME)
    picture_aspect = image.size[0] / max(1, image.size[1]) if image else 1.0
    reference_aspect = texture.width / max(1, texture.height)
    half_h = height * view.reference_scale / 2
    half_w = half_h * reference_aspect / picture_aspect * (width / height)
    cx = (x0 + x1) / 2 + view.reference_offset[0] * width
    cy = (y0 + y1) / 2 + view.reference_offset[1] * height
    liveview.draw_texture(texture, (cx - half_w, cy - half_h, cx + half_w, cy + half_h),
                          min(view.reference_opacity, 0.999))


def get_blend_shader():
    if rt.blend_shader is None:
        info = gpu.types.GPUShaderCreateInfo()
        info.push_constant('MAT4', "ModelViewProjectionMatrix")
        info.push_constant('FLOAT', "opacity")
        info.push_constant('INT', "mode")
        info.sampler(0, 'FLOAT_2D', "imageA")
        info.sampler(1, 'FLOAT_2D', "imageB")
        info.vertex_in(0, 'VEC2', "pos")
        info.vertex_in(1, 'VEC2', "uv")
        interface = gpu.types.GPUStageInterfaceInfo("sm_blend_interface")
        interface.smooth('VEC2', "uvInterp")
        info.vertex_out(interface)
        info.fragment_out(0, 'VEC4', "fragColor")
        info.vertex_source(
            "void main() {"
            "  uvInterp = uv;"
            "  gl_Position = ModelViewProjectionMatrix * vec4(pos, 0.0, 1.0);"
            "}")
        info.fragment_source(
            "void main() {"
            "  vec3 a = texture(imageA, uvInterp).rgb;"
            "  vec3 b = texture(imageB, uvInterp).rgb;"
            "  vec3 c;"
            "  if (mode == 1) { c = abs(a - b); }"
            "  else if (mode == 2) { c = mix(a, max(a, b), opacity); }"
            "  else { c = mix(a, min(a, b), opacity); }"
            "  fragColor = vec4(c, 1.0);"
            "}")
        rt.blend_shader = gpu.shader.create_from_info(info)
    return rt.blend_shader


def draw_blend(texture_a, texture_b, rect, mode, opacity):
    x0, y0, x1, y1 = rect
    shader = get_blend_shader()
    batch = batch_for_shader(shader, 'TRI_FAN', {
        "pos": ((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
        "uv": ((0, 1), (1, 1), (1, 0), (0, 0)),
    })
    gpu.state.blend_set('NONE')
    shader.bind()
    shader.uniform_float("ModelViewProjectionMatrix",
                         gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix())
    shader.uniform_float("opacity", opacity)
    shader.uniform_int("mode", {'DIFFERENCE': 1, 'LIGHTEN': 2, 'DARKEN': 3}[mode])
    shader.uniform_sampler("imageA", texture_a)
    shader.uniform_sampler("imageB", texture_b)
    batch.draw(shader)


def compose(context, rect):
    """Draw the picture of the view. Returns False when there was nothing to draw."""
    scene = context.scene
    take = scene.sm_take
    view = scene.sm_view
    count = len(take.frames)

    # the picture itself: the live view or a captured frame
    if take_module.is_live(take):
        base, base_index = liveview.live_texture(), count
        onion = rt.playing is None
    else:
        base, base_index = frame_texture(scene, take.cursor), take.cursor
        onion = view.onion_on_frames and rt.playing is None and not rt.auto_toggle
    if base is None:
        return False

    if view.show_clipping:
        onion = False

    # and the frames before it shown through it
    if not onion or base_index == 0:
        liveview.draw_texture(base, rect)
    elif view.blend_mode == 'MIX':
        liveview.draw_texture(base, rect)
        if view.onion_opacity > 0.0:
            for back in range(min(view.onion_frames, base_index), 0, -1):
                texture = frame_texture(scene, base_index - back)
                if texture is not None:
                    liveview.draw_texture(texture, rect, view.onion_opacity / back)
    else:
        previous = frame_texture(scene, base_index - 1)
        if previous is None:
            liveview.draw_texture(base, rect)
        else:
            draw_blend(base, previous, rect, view.blend_mode, view.onion_opacity)
    if not view.show_clipping:
        for layer in rt.layers:
            layer(scene, rect, base_index)
    if view.show_reference and not view.show_clipping:
        draw_reference(scene, rect, base_index)
    return True


def draw_hud(context, rect):
    scene = context.scene
    take = scene.sm_take
    if not scene.sm_view.show_hud:
        return
    count = len(take.frames)
    if take_module.is_live(take):
        if liveview.is_connected():
            text, color = "LIVE  (%d captured)" % count, (1.0, 0.25, 0.2, 1.0)
        else:
            text, color = "No camera connected", (0.8, 0.8, 0.8, 1.0)
    else:
        text, color = "%d / %d" % (take.cursor + 1, count), (1.0, 1.0, 1.0, 1.0)
        note = take.frames[take.cursor].note
        if note:
            text += "   " + note
    if rt.playing is not None:
        text += "   PLAY"
    elif rt.auto_toggle:
        text += "   AUTO TOGGLE"
    scale = context.preferences.system.ui_scale
    font = 0
    blf.size(font, 16 * scale)
    width, height = blf.dimensions(font, text)
    pad = 6 * scale
    x, y = 14 * scale, 14 * scale
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'TRI_FAN', {"pos": (
        (x - pad, y - pad), (x + width + pad, y - pad),
        (x + width + pad, y + height + pad), (x - pad, y + height + pad))})
    gpu.state.blend_set('ALPHA')
    shader.bind()
    shader.uniform_float("color", (0.0, 0.0, 0.0, 0.6))
    batch.draw(shader)
    gpu.state.blend_set('NONE')
    blf.color(font, *color)
    blf.position(font, x, y, 0)
    blf.draw(font, text)


# ------------------------------------------------------------------------
#    playback
# ------------------------------------------------------------------------

def has_sound(scene):
    editor = scene.sequence_editor
    return editor is not None and any(
        strip.type == 'SOUND' and not strip.mute for strip in editor.strips_all)


def start_sound_playback(context, first, start, end):
    """Play through Blender's own timeline playback, which plays the sound
    strips in sync. The frames follow because the take follows the timeline.
    Returns False when that is not possible (no window)."""
    window = context.window
    if window is None:
        return False
    scene = context.scene
    saved = (scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end,
             scene.sync_mode)
    try:
        with context.temp_override(window=window):
            if window.screen.is_animation_playing:
                bpy.ops.screen.animation_cancel(restore_frame=False)
            scene.use_preview_range = True
            scene.frame_preview_start = start
            scene.frame_preview_end = end
            scene.sync_mode = 'AUDIO_SYNC'
            scene.sm_take.cursor = first
            scene.frame_current = start
            bpy.ops.screen.animation_play()
    except RuntimeError:
        (scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end,
         scene.sync_mode) = saved
        return False
    rt.playing = {"sound": True, "start": start, "end": end, "window": window, "scene": scene,
                  "saved": saved, "last": start, "end_time": None}
    return True


def end_sound_playback(play):
    scene = play["scene"]
    try:
        window = play["window"]
        if window.screen.is_animation_playing:
            with bpy.context.temp_override(window=window):
                bpy.ops.screen.animation_cancel(restore_frame=False)
    except (RuntimeError, ReferenceError):
        pass
    try:
        (scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end,
         scene.sync_mode) = play["saved"]
    except ReferenceError:
        pass


def stop_playback(scene=None, to_live=False):
    was_active = rt.playing is not None or rt.auto_toggle
    play = rt.playing
    rt.playing = None
    rt.auto_toggle = False
    if play is not None and play.get("sound"):
        end_sound_playback(play)
    if bpy.app.timers.is_registered(view_tick):
        bpy.app.timers.unregister(view_tick)
    if scene is not None and to_live:
        scene.sm_take.cursor = len(scene.sm_take.frames)
    liveview.tag_redraw()
    return was_active


def start_timer():
    if not bpy.app.timers.is_registered(view_tick):
        bpy.app.timers.register(view_tick, first_interval=0.0)


def view_tick():
    scene = bpy.context.scene
    take = scene.sm_take
    view = scene.sm_view
    count = len(take.frames)
    now = time.perf_counter()

    if rt.playing is not None and rt.playing.get("sound"):
        # Blender plays; this only watches for the end
        play = rt.playing
        fps = scene.render.fps / scene.render.fps_base
        frame = scene.frame_current
        finished = not play["window"].screen.is_animation_playing  # stopped by hand
        if not view.loop:
            if frame < play["last"]:  # wrapped around
                finished = True
            elif frame >= play["end"]:
                if play["end_time"] is None:
                    play["end_time"] = now
                elif now - play["end_time"] >= 0.8 / fps:
                    finished = True
        play["last"] = frame
        if finished:
            stop_playback(scene, to_live=liveview.is_connected())
            return None
        return 1.0 / 120.0

    if rt.playing is not None:
        play = rt.playing
        fps = scene.render.fps / scene.render.fps_base
        length = play["end"] - play["start"] + 1
        elapsed = int((now - play["began"]) * fps)
        if elapsed >= length:
            if not view.loop:
                stop_playback(scene, to_live=liveview.is_connected())
                return None
            elapsed %= length
        index = take_module.timeline_to_index(take, play["start"] + elapsed)
        if index != take.cursor:
            take.cursor = index
        return 1.0 / (fps * 4.0)

    if rt.auto_toggle:
        if count == 0:
            stop_playback(scene)
            return None
        if now - rt.auto_toggle_time >= 1.0 / view.auto_toggle_rate:
            rt.auto_toggle_time = now
            take.cursor = count - 1 if take_module.is_live(take) else count
        return 1.0 / 60.0

    return None


# ------------------------------------------------------------------------
#    operators
# ------------------------------------------------------------------------

class ViewOperator:
    @classmethod
    def poll(cls, context):
        return liveview.view_poll(context)


class SM_OT_step(ViewOperator, Operator):
    """Step through the captured frames; one step past the last frame is the live view"""
    bl_idname = "stopmotion.step"
    bl_label = "Step Frame"

    direction: IntProperty(default=1)

    def execute(self, context):
        scene = context.scene
        take = scene.sm_take
        stop_playback()
        take.cursor = max(0, min(len(take.frames), take.cursor + self.direction))
        return {'FINISHED'}


class SM_OT_goto(ViewOperator, Operator):
    """Jump to the live view or to the first frame"""
    bl_idname = "stopmotion.goto"
    bl_label = "Go To"

    target: EnumProperty(items=(('LIVE', "Live", ""), ('FIRST', "First", "")))

    def execute(self, context):
        take = context.scene.sm_take
        stop_playback()
        take.cursor = len(take.frames) if self.target == 'LIVE' else 0
        return {'FINISHED'}


class SM_OT_play(ViewOperator, Operator):
    """Play back the captured frames; press again to stop"""
    bl_idname = "stopmotion.play"
    bl_label = "Play"

    mode: EnumProperty(items=(('SHORT', "Short Play", "Play the last frames"),
                              ('ALL', "Play All", "Play the whole take")))

    def execute(self, context):
        scene = context.scene
        take = scene.sm_take
        view = scene.sm_view
        if stop_playback(scene, to_live=liveview.is_connected()):
            return {'FINISHED'}
        count = len(take.frames)
        if count == 0:
            return {'CANCELLED'}
        first = max(0, count - view.short_play) if self.mode == 'SHORT' else 0
        end = take_module.total_length(take)
        if view.end_on_live and liveview.is_connected():
            end += 1
        start = take_module.index_to_timeline(take, first)
        # have the frames in memory before the clock starts
        manager = context.window_manager
        manager.progress_begin(0, 100)
        try:
            take_module.preload(scene, first, count - 1,
                                lambda done, total: manager.progress_update(100 * done // total))
        finally:
            manager.progress_end()
        if not (view.play_sound and has_sound(scene)
                and start_sound_playback(context, first, start, end)):
            rt.playing = {"start": start, "end": end, "began": time.perf_counter()}
            take.cursor = first
        start_timer()
        return {'FINISHED'}


class SM_OT_add_sound(Operator):
    """Add a sound file (dialogue, music) to the Video Sequencer, starting at the first frame. It plays along with the frames and ends up in the rendered movie"""
    bl_idname = "stopmotion.add_sound"
    bl_label = "Add Sound"

    filepath: StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE'})
    filter_sound: BoolProperty(default=True, options={'HIDDEN'})
    filter_folder: BoolProperty(default=True, options={'HIDDEN'})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        scene = context.scene
        path = bpy.path.abspath(self.filepath)
        if not os.path.isfile(path):
            self.report({'ERROR'}, "Pick a sound file")
            return {'CANCELLED'}
        editor = scene.sequence_editor_create()
        used = {strip.channel for strip in editor.strips}
        channel = scene.sm_take.channel + 1
        while channel in used:
            channel += 1
        try:
            strip = editor.strips.new_sound(name=os.path.basename(path), filepath=path,
                                            channel=channel, frame_start=1)
        except RuntimeError as error:
            self.report({'ERROR'}, "Could not read the sound: %s" % error)
            return {'CANCELLED'}
        strip.show_waveform = True
        return {'FINISHED'}


class SM_OT_toggle(ViewOperator, Operator):
    """Switch between the live view and the last captured frame for as long as the key is held"""
    bl_idname = "stopmotion.toggle"
    bl_label = "Toggle Live / Frame"

    def flip(self, take):
        count = len(take.frames)
        take.cursor = count - 1 if take_module.is_live(take) else count

    def invoke(self, context, event):
        take = context.scene.sm_take
        if not take.frames:
            return {'CANCELLED'}
        stop_playback()
        self.previous = take.cursor
        self.flip(take)
        if event.type in {'LEFTMOUSE', 'RET', 'NONE'}:  # pressed as a button
            return {'FINISHED'}
        self.key = event.type
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == self.key and event.value == 'RELEASE':
            take = context.scene.sm_take
            take.cursor = min(self.previous, len(take.frames))
            return {'FINISHED'}
        return {'RUNNING_MODAL'}

    def execute(self, context):
        take = context.scene.sm_take
        if not take.frames:
            return {'CANCELLED'}
        stop_playback()
        self.flip(take)
        return {'FINISHED'}


class SM_OT_auto_toggle(ViewOperator, Operator):
    """Keep switching between the live view and the last captured frame"""
    bl_idname = "stopmotion.auto_toggle"
    bl_label = "Auto Toggle"

    def execute(self, context):
        scene = context.scene
        was_toggling = rt.auto_toggle
        stop_playback(scene, to_live=True)
        if not was_toggling and scene.sm_take.frames:
            rt.auto_toggle = True
            rt.auto_toggle_time = time.perf_counter()
            start_timer()
        return {'FINISHED'}


class SM_OT_onion_adjust(ViewOperator, Operator):
    """Change the onion skin opacity"""
    bl_idname = "stopmotion.onion_adjust"
    bl_label = "Adjust Onion Skin"

    delta: FloatProperty(default=0.1)

    def execute(self, context):
        view = context.scene.sm_view
        view.onion_opacity = max(0.0, min(1.0, view.onion_opacity + self.delta))
        return {'FINISHED'}


# ------------------------------------------------------------------------
#    panel and keymap
# ------------------------------------------------------------------------

class SM_PT_animation(Panel):
    bl_label = "Animation"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'

    def draw(self, context):
        layout = self.layout
        view = context.scene.sm_view
        playing = rt.playing is not None

        row = layout.row(align=True)
        row.scale_x = 2.0
        row.scale_y = 1.3
        row.alignment = 'CENTER'
        row.operator("stopmotion.goto", text="", icon='REW').target = 'FIRST'
        row.operator("stopmotion.step", text="", icon='PREV_KEYFRAME').direction = -1
        row.operator("stopmotion.play", text="", icon='PAUSE' if playing else 'PLAY',
                     depress=playing).mode = 'SHORT'
        row.operator("stopmotion.step", text="", icon='NEXT_KEYFRAME').direction = 1
        row.operator("stopmotion.goto", text="", icon='REC').target = 'LIVE'

        row = layout.row(align=True)
        row.operator("stopmotion.play", text="Play All", icon='PLAY').mode = 'ALL'
        row.operator("stopmotion.toggle", text="Toggle", icon='ARROW_LEFTRIGHT')
        row.operator("stopmotion.auto_toggle", text="Auto", icon='FILE_REFRESH',
                     depress=rt.auto_toggle)

        layout.use_property_split = True
        layout.use_property_decorate = False
        col = layout.column()
        col.prop(view, "blend_mode")
        col.prop(view, "onion_opacity", slider=True)
        sub = col.column()
        sub.active = view.blend_mode == 'MIX'
        sub.prop(view, "onion_frames")
        col.prop(view, "onion_on_frames")
        col.prop(view, "show_clipping")
        col = layout.column()
        col.prop(view, "show_reference")
        sub = col.column()
        sub.active = view.show_reference
        sub.prop(view, "reference_path", text="File")
        sub.prop(view, "reference_opacity", slider=True)
        sub.prop(view, "reference_scale")
        sub.prop(view, "reference_offset")
        col = layout.column(heading="Playback")
        row = col.row(align=True)
        row.prop(view, "play_sound")
        row.operator("stopmotion.add_sound", text="", icon='FILE_SOUND')
        col.prop(view, "short_play")
        col.prop(view, "loop")
        col.prop(view, "end_on_live")
        col.prop(view, "auto_toggle_rate")
        col.prop(view, "show_hud")


KEYS = (
    # key, operator, properties
    ('NUMPAD_ENTER', "stopmotion.capture", {}),
    ('NUMPAD_1', "stopmotion.step", {"direction": -1}),
    ('NUMPAD_2', "stopmotion.step", {"direction": 1}),
    ('NUMPAD_3', "stopmotion.goto", {"target": 'LIVE'}),
    ('NUMPAD_4', "stopmotion.toggle", {}),
    ('NUMPAD_5', "stopmotion.auto_toggle", {}),
    ('NUMPAD_0', "stopmotion.play", {"mode": 'SHORT'}),
    ('NUMPAD_7', "stopmotion.play", {"mode": 'ALL'}),
    ('NUMPAD_PLUS', "stopmotion.onion_adjust", {"delta": 0.1}),
    ('NUMPAD_MINUS', "stopmotion.onion_adjust", {"delta": -0.1}),
)


def register_keymap():
    keyconfig = bpy.context.window_manager.keyconfigs.addon
    if keyconfig is None:  # background mode
        return
    keymap = keyconfig.keymaps.new(name="Image", space_type='IMAGE_EDITOR')
    for key, operator, properties in KEYS:
        item = keymap.keymap_items.new(operator, key, 'PRESS')
        for name, value in properties.items():
            setattr(item.properties, name, value)
        rt.keymaps.append((keymap, item))


def unregister_keymap():
    for keymap, item in rt.keymaps:
        keymap.keymap_items.remove(item)
    rt.keymaps.clear()


classes = (
    SMView,
    SM_OT_step,
    SM_OT_goto,
    SM_OT_play,
    SM_OT_add_sound,
    SM_OT_toggle,
    SM_OT_auto_toggle,
    SM_OT_onion_adjust,
    SM_PT_animation,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sm_view = PointerProperty(type=SMView)
    liveview.rt.compose = compose
    liveview.rt.show_clipping = lambda context: context.scene.sm_view.show_clipping
    take_module.rt.prefetch_paused = lambda: rt.playing is not None or rt.auto_toggle
    liveview.rt.overlays.append(draw_hud)
    register_keymap()


def unregister():
    unregister_keymap()
    stop_playback()
    liveview.rt.compose = None
    liveview.rt.show_clipping = None
    take_module.rt.prefetch_paused = None
    rt.reference_files = None
    liveview.rt.overlays.remove(draw_hud)
    rt.textures.clear()
    rt.blend_shader = None
    del bpy.types.Scene.sm_view
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
