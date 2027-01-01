"""Camera connection and the live view drawn in the Image Editor."""

import bpy
import gpu
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, IntProperty, PointerProperty
from bpy.types import Operator, Panel, PropertyGroup
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix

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
    offscreen = None
    picture_valid = False
    draw_handles = []
    devices = []
    modes = {}
    enum_cache = {}  # keeps python references to the dynamic enum strings
    compose = None  # function(context, rect) drawing the picture, set by view.py
    overlays = []  # functions(context, rect) drawn on top of the picture
    redraw_viewports = None  # function() -> bool: 3D viewports show the picture too
    show_clipping = None  # function(context) -> bool, set by view.py
    connect_hooks = []  # functions(context) called after a camera was connected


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
            if area.type == 'IMAGE_EDITOR' or (
                    area.type == 'VIEW_3D' and rt.redraw_viewports is not None
                    and rt.redraw_viewports()):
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
    attach_feed(context, new_feed)
    for hook in rt.connect_hooks:
        hook(context)
    return None


def attach_feed(context, new_feed):
    """Make `new_feed` (anything with the interface of feed.Feed) the live view."""
    rt.feed = new_feed
    rt.error = ""
    rt.texture = None
    rt.texture_serial = -1
    view_image(new_feed.width, new_feed.height)
    show_view(context)
    if not bpy.app.timers.is_registered(tick):
        bpy.app.timers.register(tick, first_interval=TICK)


def disconnect():
    if rt.feed is not None:
        rt.feed.stop()
        rt.feed = None
    rt.picture_valid = False
    rt.texture = None
    rt.texture_serial = -1
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    tag_redraw()


def is_connected():
    return rt.feed is not None


def view_poll(context):
    """Shortcuts are only active in an Image Editor showing the stop motion view."""
    space = context.space_data
    if space is None or space.type != 'IMAGE_EDITOR':
        return True
    return space.image is not None and space.image.name == IMAGE_NAME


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
        info.push_constant('INT', "toLinear")
        info.push_constant('INT', "clipping")
        info.push_constant('INT', "useAlpha")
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
            "  vec4 texel = texture(image, uvInterp);"
            "  vec3 c = texel.rgb;"
            "  if (clipping != 0) {"
            "    if (max(c.r, max(c.g, c.b)) >= 0.996) { c = vec3(1.0, 0.0, 0.0); }"
            "    else if (max(c.r, max(c.g, c.b)) <= 0.008) { c = vec3(0.0, 0.25, 1.0); }"
            "  }"
            "  if (toLinear != 0) {"
            "    c = mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c));"
            "  }"
            "  if (useAlpha == 2) { fragColor = vec4(c, texel.a) * alpha; }"  # premultiplied
            "  else { fragColor = vec4(c, useAlpha != 0 ? alpha * texel.a : alpha); }"
            "}")
        rt.shader = gpu.shader.create_from_info(info)
    return rt.shader


def view_rect(context):
    """Region pixel rectangle (x0, y0, x1, y1) covered by the image."""
    view2d = context.region.view2d
    x0, y0 = view2d.view_to_region(0.0, 0.0, clip=False)
    x1, y1 = view2d.view_to_region(1.0, 1.0, clip=False)
    return x0, y0, x1, y1


def draw_texture(texture, rect, alpha=1.0, flip=True, to_linear=False, clipping=False,
                 use_alpha=False, premultiplied=False):
    """Draw a texture in `rect`. Frames are stored top row first, so they are
    drawn flipped; `to_linear` converts sRGB values to the linear colours the
    Image Editor expects."""
    x0, y0, x1, y1 = rect
    shader = get_shader()
    uv = ((0, 1), (1, 1), (1, 0), (0, 0)) if flip else ((0, 0), (1, 0), (1, 1), (0, 1))
    batch = batch_for_shader(shader, 'TRI_FAN', {
        "pos": ((x0, y0), (x1, y0), (x1, y1), (x0, y1)),
        "uv": uv,
    })
    if premultiplied:
        gpu.state.blend_set('ALPHA_PREMULT')
    else:
        gpu.state.blend_set('ALPHA' if alpha < 1.0 or use_alpha else 'NONE')
    shader.bind()
    shader.uniform_float("ModelViewProjectionMatrix",
                         gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix())
    shader.uniform_float("alpha", alpha)
    shader.uniform_int("toLinear", 1 if to_linear else 0)
    shader.uniform_int("clipping", 1 if clipping else 0)
    shader.uniform_int("useAlpha", 2 if premultiplied else 1 if use_alpha else 0)
    shader.uniform_sampler("image", texture)
    batch.draw(shader)
    gpu.state.blend_set('NONE')


UNIT_RECT = (0.0, 0.0, 1.0, 1.0)
# maps the unit square to the whole render target
UNIT_PROJECTION = Matrix(((2, 0, 0, -1), (0, 2, 0, -1), (0, 0, 1, 0), (0, 0, 0, 1)))


def get_offscreen(width, height):
    if rt.offscreen is None or (rt.offscreen.width, rt.offscreen.height) != (width, height):
        rt.offscreen = gpu.types.GPUOffScreen(width, height, format='RGBA8')
        rt.picture_valid = False
    return rt.offscreen


def live_texture():
    """Texture of the newest camera frame, or None when not connected."""
    if rt.feed is None:
        return None
    serial, frame = rt.feed.latest()
    if frame is not None and serial != rt.texture_serial:
        rt.texture = make_texture(frame)
        rt.texture_serial = serial
    return rt.texture


def compose_live(context, rect):
    texture = live_texture()
    if texture is None:
        return False
    draw_texture(texture, rect)
    return True


def is_view(space):
    return space is not None and space.image is not None and space.image.name == IMAGE_NAME


def draw_picture():
    """Draws the picture. Runs in the view space of the editor (the image is
    the unit square) and before Blender draws annotations, so that sketches
    end up on top of the picture."""
    context = bpy.context
    space = context.space_data
    if not is_view(space):
        return
    # The picture is first composed in an off-screen buffer at camera
    # resolution, where all blending happens on the sRGB values of the
    # frames. The result is then drawn in the editor in one go.
    width, height = space.image.size
    offscreen = get_offscreen(max(1, width), max(1, height))
    compose = rt.compose or compose_live
    framebuffer = gpu.state.active_framebuffer_get()
    viewport = gpu.state.viewport_get()
    depth_test = gpu.state.depth_test_get()
    offscreen.bind()
    try:
        # the editor draws with a depth test, which the buffer has no use for
        gpu.state.depth_test_set('NONE')
        with gpu.matrix.push_pop(), gpu.matrix.push_pop_projection():
            gpu.matrix.load_identity()
            gpu.matrix.load_projection_matrix(UNIT_PROJECTION)
            drawn = compose(context, UNIT_RECT)
    finally:
        offscreen.unbind()
        framebuffer.bind()
        gpu.state.viewport_set(*viewport)
    # when nothing could be drawn (a frame that is still being decoded) the
    # previous picture stays, which avoids flicker
    rt.picture_valid = rt.picture_valid or drawn
    if rt.picture_valid:
        draw_texture(offscreen.texture_color, UNIT_RECT, flip=False, to_linear=True,
                     clipping=rt.show_clipping(context) if rt.show_clipping else False)
    gpu.state.depth_test_set(depth_test)


def draw_overlays():
    """Draws guides and status text, in pixels, on top of everything."""
    context = bpy.context
    if not is_view(context.space_data):
        return
    rect = view_rect(context)
    for overlay in rt.overlays:
        overlay(context, rect)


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
    rt.draw_handles = [
        bpy.types.SpaceImageEditor.draw_handler_add(draw_picture, (), 'WINDOW', 'POST_VIEW'),
        bpy.types.SpaceImageEditor.draw_handler_add(draw_overlays, (), 'WINDOW', 'POST_PIXEL'),
    ]
    bpy.app.handlers.load_post.append(on_load)
    refresh_devices()


def unregister():
    disconnect()
    bpy.app.handlers.load_post.remove(on_load)
    for handle in rt.draw_handles:
        bpy.types.SpaceImageEditor.draw_handler_remove(handle, 'WINDOW')
    rt.draw_handles = []
    rt.shader = None
    rt.offscreen = None
    del bpy.types.Scene.sm_camera
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
