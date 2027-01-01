"""Camera connection and the live view drawn in the Image Editor."""

import bpy
import gpu
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, IntProperty, PointerProperty
from bpy.types import Operator, Panel, PropertyGroup
from gpu_extras.batch import batch_for_shader

from . import feed as feed_module

IMAGE_NAME = "Stop Motion View"
TICK = 1.0 / 60.0


class Runtime:
    """State that lives only while Blender runs (nothing of this is saved)."""
    feed = None
    error = ""
    texture = None
    texture_serial = -1
    seen_serial = -1
    shader = None
    draw_handle = None
    devices = []
    modes = {}
    enum_cache = {}  # keeps python references to the dynamic enum strings


rt = Runtime


# ------------------------------------------------------------------------
#    camera settings
# ------------------------------------------------------------------------

def refresh_devices():
    rt.devices = feed_module.list_devices()
    rt.modes = {}


def device_items(self, context):
    items = [(dev, "%s (%s)" % (name, dev), "") for dev, name in rt.devices]
    if not items:
        items = [('NONE', "No camera found", "")]
    rt.enum_cache['devices'] = items
    return items


def mode_items(self, context):
    device = self.device
    if device not in rt.modes:
        rt.modes[device] = feed_module.list_modes(device) if device != 'NONE' else []
    items = [("%dx%d" % (w, h), "%d x %d" % (w, h), fmt) for w, h, fmt in rt.modes[device]]
    if not items:
        items = [("640x480", "640 x 480", "")]
    rt.enum_cache['modes'] = items
    return items


class SMCameraSettings(PropertyGroup):
    source: EnumProperty(
        name="Source",
        description="Where the live view comes from",
        items=(('V4L2', "Camera", "Webcam or capture card (Video4Linux)"),
               ('TEST', "Test pattern", "Generated test video, to try things out without a camera")),
        )
    device: EnumProperty(name="Device", description="Camera to capture from", items=device_items)
    mode: EnumProperty(name="Resolution", description="Resolution of the camera", items=mode_items)
    fps: IntProperty(name="Camera FPS", description="Frame rate of the live view",
                     default=30, min=1, max=120)
    flip_h: BoolProperty(name="Mirror", description="Mirror the camera image horizontally")
    flip_v: BoolProperty(name="Flip", description="Flip the camera image vertically (camera mounted upside down: enable both)")


# ------------------------------------------------------------------------
#    connection
# ------------------------------------------------------------------------

def view_image(width=None, height=None):
    """The image shown in the Image Editor. It only gives the editor the
    aspect ratio of the camera, the actual picture is drawn on top of it."""
    image = bpy.data.images.get(IMAGE_NAME)
    if image is None:
        image = bpy.data.images.new(IMAGE_NAME, width or 640, height or 480)
    elif width and tuple(image.size) != (width, height):
        image.scale(width, height)
    return image


def show_view(context):
    image = view_image()
    space = context.space_data
    if space is not None and space.type == 'IMAGE_EDITOR':
        space.image = image
        return
    for area in context.screen.areas:
        if area.type == 'IMAGE_EDITOR':
            area.spaces.active.image = image


def tag_redraw():
    wm = bpy.context.window_manager
    for window in wm.windows:
        for area in window.screen.areas:
            if area.type == 'IMAGE_EDITOR':
                area.tag_redraw()


def connect(context):
    """Start the live view. Returns an error message or None."""
    disconnect()
    settings = context.scene.sm_camera
    if settings.source == 'V4L2':
        if not rt.devices:
            refresh_devices()
        if settings.device == 'NONE':
            return "No camera found"
    width, height = (int(v) for v in settings.mode.split("x"))
    fmt = next((f for w, h, f in rt.modes.get(settings.device, []) if (w, h) == (width, height)), "")
    new_feed = feed_module.Feed(settings.source, settings.device, width, height, settings.fps, fmt,
                                flip_h=settings.flip_h, flip_v=settings.flip_v)
    if not new_feed.start():
        return new_feed.error
    if not new_feed.wait_frames(1, timeout=8.0):
        error = new_feed.error or "The camera did not deliver any image"
        new_feed.stop()
        return error
    rt.feed = new_feed
    rt.error = ""
    rt.texture_serial = -1
    view_image(width, height)
    show_view(context)
    if not bpy.app.timers.is_registered(tick):
        bpy.app.timers.register(tick, first_interval=TICK)
    return None


def disconnect():
    if rt.feed is not None:
        rt.feed.stop()
        rt.feed = None
    rt.texture = None
    rt.texture_serial = -1
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    tag_redraw()


def is_connected():
    return rt.feed is not None


def tick():
    """Main thread timer: redraws the view when the camera has a new frame."""
    current = rt.feed
    if current is None:
        return None
    if not current.running:
        rt.error = current.error or "The video feed stopped"
        disconnect()
        return None
    serial, _frame = current.latest()
    if serial != rt.seen_serial:
        rt.seen_serial = serial
        tag_redraw()
    return TICK


# ------------------------------------------------------------------------
#    drawing
# ------------------------------------------------------------------------

def make_texture(frame):
    """Upload a (height, width, 4) uint8 frame to the GPU."""
    height, width = frame.shape[:2]
    data = frame.astype(np.float32).reshape(-1)
    data *= 1.0 / 255.0
    return gpu.types.GPUTexture((width, height), format='RGBA8',
                                data=gpu.types.Buffer('FLOAT', data.size, data))


def get_shader():
    if rt.shader is None:
        info = gpu.types.GPUShaderCreateInfo()
        info.push_constant('MAT4', "ModelViewProjectionMatrix")
        info.push_constant('FLOAT', "alpha")
        info.sampler(0, 'FLOAT_2D', "image")
        info.vertex_in(0, 'VEC2', "pos")
        info.vertex_in(1, 'VEC2', "uv")
        interface = gpu.types.GPUStageInterfaceInfo("sm_interface")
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
            "  fragColor = vec4(texture(image, uvInterp).rgb, alpha);"
            "}")
        rt.shader = gpu.shader.create_from_info(info)
    return rt.shader


def view_rect(context):
    """Region pixel rectangle (x0, y0, x1, y1) covered by the image."""
    view2d = context.region.view2d
    x0, y0 = view2d.view_to_region(0.0, 0.0, clip=False)
    x1, y1 = view2d.view_to_region(1.0, 1.0, clip=False)
    return x0, y0, x1, y1


def draw_texture(texture, rect, alpha=1.0):
    x0, y0, x1, y1 = rect
    shader = get_shader()
    # frames are stored top row first, so the texture is flipped here
    batch = batch_for_shader(shader, 'TRI_FAN', {
        "pos": ((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
        "uv": ((0, 1), (1, 1), (1, 0), (0, 0)),
    })
    gpu.state.blend_set('ALPHA' if alpha < 1.0 else 'NONE')
    shader.bind()
    shader.uniform_float("ModelViewProjectionMatrix",
                         gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix())
    shader.uniform_float("alpha", alpha)
    shader.uniform_sampler("image", texture)
    batch.draw(shader)
    gpu.state.blend_set('NONE')


def live_texture():
    """Texture of the newest camera frame, or None when not connected."""
    if rt.feed is None:
        return None
    serial, frame = rt.feed.latest()
    if frame is not None and serial != rt.texture_serial:
        rt.texture = make_texture(frame)
        rt.texture_serial = serial
    return rt.texture


def draw():
    context = bpy.context
    space = context.space_data
    if space is None or space.image is None or space.image.name != IMAGE_NAME:
        return
    texture = live_texture()
    if texture is not None:
        draw_texture(texture, view_rect(context))


# ------------------------------------------------------------------------
#    operators and panel
# ------------------------------------------------------------------------

class SM_OT_connect(Operator):
    """Connect to the camera and show its live view"""
    bl_idname = "stopmotion.connect"
    bl_label = "Connect Camera"

    def execute(self, context):
        if is_connected():
            disconnect()
            return {'FINISHED'}
        error = connect(context)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


class SM_OT_refresh_devices(Operator):
    """Look for connected cameras"""
    bl_idname = "stopmotion.refresh_devices"
    bl_label = "Refresh Cameras"

    def execute(self, context):
        refresh_devices()
        return {'FINISHED'}


class SM_PT_camera(Panel):
    bl_label = "Camera"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        settings = context.scene.sm_camera
        connected = is_connected()

        col = layout.column()
        col.enabled = not connected
        col.prop(settings, "source")
        if settings.source == 'V4L2':
            row = col.row(align=True)
            row.prop(settings, "device")
            row.operator("stopmotion.refresh_devices", text="", icon='FILE_REFRESH')
            col.prop(settings, "mode")
        col.prop(settings, "fps")
        row = col.row(heading="Orientation")
        row.prop(settings, "flip_h", toggle=True)
        row.prop(settings, "flip_v", toggle=True)

        layout.operator("stopmotion.connect", icon='CAMERA_DATA', depress=connected,
                        text="Disconnect Camera" if connected else "Connect Camera")
        if rt.error:
            layout.label(text=rt.error, icon='ERROR')


@persistent
def on_load(_dummy):
    disconnect()
    refresh_devices()


classes = (
    SMCameraSettings,
    SM_OT_connect,
    SM_OT_refresh_devices,
    SM_PT_camera,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sm_camera = PointerProperty(type=SMCameraSettings)
    rt.draw_handle = bpy.types.SpaceImageEditor.draw_handler_add(draw, (), 'WINDOW', 'POST_PIXEL')
    bpy.app.handlers.load_post.append(on_load)
    refresh_devices()


def unregister():
    disconnect()
    bpy.app.handlers.load_post.remove(on_load)
    if rt.draw_handle is not None:
        bpy.types.SpaceImageEditor.draw_handler_remove(rt.draw_handle, 'WINDOW')
        rt.draw_handle = None
    rt.shader = None
    del bpy.types.Scene.sm_camera
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
