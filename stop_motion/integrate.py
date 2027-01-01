"""Hand the take to the other tools of Blender: as a Movie Clip for motion
tracking, stabilising and masking, as input of the compositor (keying) and
as background of the 3D camera.

Those tools want a gapless numbered image sequence, while the files of a
take are numbered in the order they were shot. So a `sequence` directory
with links (0001.png, 0002.png, ...) in take order is kept next to the
frames, held frames repeated, and updated whenever the take changes."""

import os

import bpy
from bpy.props import EnumProperty, FloatVectorProperty, PointerProperty
from bpy.types import Operator, Panel, PropertyGroup

from . import take as take_module

SEQUENCE_DIR = "sequence"
CLIP_NAME = "Stop Motion Take"
GROUP_NAME = "Stop Motion Composite"


class SMIntegrate(PropertyGroup):
    key_color: FloatVectorProperty(
        name="Key Colour", description="Colour of the screen that is keyed out",
        subtype='COLOR', size=3, min=0.0, max=1.0, default=(0.0, 1.0, 0.0))
    background_color: FloatVectorProperty(
        name="Background", description="Colour put behind the keyed picture, until something "
        "else is connected in the compositor",
        subtype='COLOR', size=3, min=0.0, max=1.0, default=(0.0, 0.0, 0.0))


# ------------------------------------------------------------------------
#    numbered sequence
# ------------------------------------------------------------------------

def sequence_dir(scene):
    return os.path.join(take_module.take_dir(scene), SEQUENCE_DIR)


def conform(scene):
    """Bring the numbered sequence in line with the take. Returns
    (path of the first image or None, number of images, error or None)."""
    take = scene.sm_take
    directory = sequence_dir(scene)
    extensions = {os.path.splitext(frame.name)[1].lower() for frame in take.frames}
    if len(extensions) > 1:
        return None, 0, ("The take mixes %s files; tracking and compositing need one format"
                         % " and ".join(sorted(extensions)))
    os.makedirs(directory, exist_ok=True)
    wanted = {}
    number = 1
    for frame in take.frames:
        extension = os.path.splitext(frame.name)[1].lower()
        for _hold in range(frame.hold):
            wanted["%04d%s" % (number, extension)] = os.path.join("..", frame.name)
            number += 1
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        if os.path.islink(path) and wanted.get(name) != os.readlink(path):
            os.remove(path)
    for name, target in wanted.items():
        path = os.path.join(directory, name)
        if not os.path.islink(path):
            os.symlink(target, path)
    first = os.path.join(directory, sorted(wanted)[0]) if wanted else None
    return first, len(wanted), None


def find_clip():
    return bpy.data.movieclips.get(CLIP_NAME)


def get_clip(scene):
    """The take as Movie Clip, created when needed. Returns (clip, error)."""
    first, count, error = conform(scene)
    if error:
        return None, error
    if first is None:
        return None, "The take has no frames yet"
    clip = find_clip()
    if clip is None:
        clip = bpy.data.movieclips.load(first)
        clip.name = CLIP_NAME
    elif bpy.path.abspath(clip.filepath) != first or clip.frame_duration != count:
        clip.filepath = first  # reloads the sequence, tracking data stays
    clip.frame_start = 1
    scene.active_clip = clip
    return clip, None


@bpy.app.handlers.persistent
def show_background_in_range(scene, _depsgraph=None):
    """A clip behind the camera is drawn in magenta on frames it does not
    have, like the frame that is shot next: hide it there."""
    clip = find_clip()
    if clip is None:
        return
    take = getattr(scene, "sm_take", None)
    if take is None:
        return
    inside = 1 <= scene.frame_current <= take_module.total_length(take)
    for camera in bpy.data.cameras:
        for background in camera.background_images:
            if background.source == 'MOVIE_CLIP' and background.clip == clip \
                    and background.show_background_image != inside:
                background.show_background_image = inside


def on_take_changed(scene):
    """Called whenever the take changed: keep the sequence and the clip current,
    once they are in use."""
    if os.path.isdir(sequence_dir(scene)):
        first, count, error = conform(scene)
        clip = find_clip()
        if clip is not None and first is not None and not error:
            if bpy.path.abspath(clip.filepath) != first or clip.frame_duration != count:
                clip.filepath = first
        show_background_in_range(scene)


# ------------------------------------------------------------------------
#    operators
# ------------------------------------------------------------------------

class TakeOperator:
    @classmethod
    def poll(cls, context):
        return len(context.scene.sm_take.frames) > 0

    def clip(self, context):
        clip, error = get_clip(context.scene)
        if error:
            self.report({'ERROR'}, error)
        return clip


class SM_OT_track(TakeOperator, Operator):
    """Open the take in the Movie Clip Editor, for motion tracking, stabilising and masks. Uses a Movie Clip Editor when one is open, otherwise this editor is switched"""
    bl_idname = "stopmotion.track"
    bl_label = "Open in Movie Clip Editor"

    def execute(self, context):
        clip = self.clip(context)
        if clip is None:
            return {'CANCELLED'}
        areas = [area for area in context.screen.areas if area.type == 'CLIP_EDITOR']
        if not areas and context.area is not None:
            context.area.type = 'CLIP_EDITOR'
            areas = [context.area]
            self.report({'INFO'}, "Switch the editor type back to Image Editor for the live view")
        for area in areas:
            area.spaces.active.clip = clip
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region is not None and context.window is not None:
                try:  # show the whole picture, in its proportions
                    with context.temp_override(window=context.window, area=area, region=region):
                        bpy.ops.clip.view_all(fit_view=True)
                except RuntimeError:
                    pass
        return {'FINISHED'}


class SM_OT_camera_background(TakeOperator, Operator):
    """Show the take behind the 3D camera, to match 3D objects and animation to the shot frames"""
    bl_idname = "stopmotion.camera_background"
    bl_label = "Use as Camera Background"

    def execute(self, context):
        scene = context.scene
        clip = self.clip(context)
        if clip is None:
            return {'CANCELLED'}
        if scene.camera is None:
            data = bpy.data.cameras.new("Stop Motion Camera")
            camera = bpy.data.objects.new("Stop Motion Camera", data)
            scene.collection.objects.link(camera)
            camera.location = (0.0, -8.0, 2.0)
            camera.rotation_euler = (1.45, 0.0, 0.0)
            scene.camera = camera
        data = scene.camera.data
        background = next((b for b in data.background_images
                           if b.source == 'MOVIE_CLIP' and b.clip == clip), None)
        if background is None:
            background = data.background_images.new()
            background.source = 'MOVIE_CLIP'
            background.clip = clip
        background.alpha = 1.0
        background.frame_method = 'FIT'
        data.show_background_images = True
        show_background_in_range(scene)
        return {'FINISHED'}


def build_compositor(scene, clip, setup):
    """(Re)build the compositor node group for the take."""
    settings = scene.sm_integrate
    group = bpy.data.node_groups.get(GROUP_NAME)
    if group is None:
        group = bpy.data.node_groups.new(GROUP_NAME, 'CompositorNodeTree')
        group.interface.new_socket(name="Image", in_out='OUTPUT', socket_type='NodeSocketColor')
    nodes, links = group.nodes, group.links
    nodes.clear()

    def add(kind, label, column):
        node = nodes.new(kind)
        node.label = label
        node.location = (column * 260.0, 0.0)
        return node

    source = add('CompositorNodeMovieClip', "Take", 0)
    source.clip = clip
    picture = source.outputs['Image']
    column = 1
    if setup == 'STABILIZE':
        stabilize = add('CompositorNodeStabilize', "Stabilize", column)
        stabilize.clip = clip
        links.new(picture, stabilize.inputs['Image'])
        picture = stabilize.outputs['Image']
        column += 1
    elif setup == 'KEYING':
        keying = add('CompositorNodeKeying', "Key", column)
        keying.inputs['Key Color'].default_value = (*settings.key_color, 1.0)
        links.new(picture, keying.inputs['Image'])
        background = add('CompositorNodeRGB', "Background", column)
        background.location.y = -420.0
        background.outputs[0].default_value = (*settings.background_color, 1.0)
        over = add('CompositorNodeAlphaOver', "Over Background", column + 1)
        links.new(background.outputs[0], over.inputs['Background'])
        links.new(keying.outputs['Image'], over.inputs['Foreground'])
        picture = over.outputs['Image']
        column += 2
    elif setup == 'OVERLAY':
        render = add('CompositorNodeRLayers', "3D and Drawings", column)
        render.location.y = -420.0
        render.scene = scene
        over = add('CompositorNodeAlphaOver', "Over Take", column + 1)
        links.new(picture, over.inputs['Background'])
        links.new(render.outputs['Image'], over.inputs['Foreground'])
        picture = over.outputs['Image']
        column += 2
        scene.render.film_transparent = True
    output = add('NodeGroupOutput', "", column)
    links.new(picture, output.inputs[0])
    viewer = add('CompositorNodeViewer', "", column)
    viewer.location.y = -200.0
    links.new(picture, viewer.inputs['Image'])

    scene.compositing_node_group = group
    scene.render.use_compositing = True
    return group


class SM_OT_compositor(TakeOperator, Operator):
    """Set the compositor of the scene up with the take as input. An existing 'Stop Motion Composite' node tree is rebuilt"""
    bl_idname = "stopmotion.compositor"
    bl_label = "Set Up Compositor"

    setup: EnumProperty(
        name="Setup",
        items=(('PLATE', "Plain", "The take as it is, ready to add nodes to"),
               ('KEYING', "Keying", "Key the screen colour out and put the picture over a background"),
               ('STABILIZE', "Stabilize", "Apply the 2D stabilisation set up in the Movie Clip Editor"),
               ('OVERLAY', "3D Over Take", "Render the 3D scene, Grease Pencil drawings included, "
                "over the take")))

    def execute(self, context):
        scene = context.scene
        clip = self.clip(context)
        if clip is None:
            return {'CANCELLED'}
        build_compositor(scene, clip, self.setup)
        scene.sm_export.through_compositor = True
        self.report({'INFO'}, "Compositor set up; Render Movie now renders through it")
        return {'FINISHED'}


class SM_PT_integrate(Panel):
    bl_label = "Blender Tools"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        settings = context.scene.sm_integrate
        col = layout.column()
        col.label(text="Tracking and Masks")
        col.operator("stopmotion.track", icon='TRACKER')
        col = layout.column()
        col.label(text="3D")
        col.operator("stopmotion.camera_background", icon='CAMERA_DATA')
        col = layout.column()
        col.label(text="Compositor")
        col.operator("stopmotion.compositor", text="Plain", icon='NODE_COMPOSITING').setup = 'PLATE'
        col.operator("stopmotion.compositor", text="Stabilize", icon='CON_TRACKTO').setup = 'STABILIZE'
        col.operator("stopmotion.compositor", text="3D and Drawings Over Take",
                     icon='OUTLINER_OB_GREASEPENCIL').setup = 'OVERLAY'
        col.prop(settings, "key_color")
        col.prop(settings, "background_color")
        col.operator("stopmotion.compositor", text="Keying", icon='IMAGE_ALPHA').setup = 'KEYING'


classes = (SMIntegrate, SM_OT_track, SM_OT_camera_background, SM_OT_compositor, SM_PT_integrate)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sm_integrate = PointerProperty(type=SMIntegrate)
    take_module.rt.change_hooks.append(on_take_changed)
    bpy.app.handlers.frame_change_post.append(show_background_in_range)


def unregister():
    take_module.rt.change_hooks.remove(on_take_changed)
    if show_background_in_range in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(show_background_in_range)
    del bpy.types.Scene.sm_integrate
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
