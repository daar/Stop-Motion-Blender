"""Getting the film out: render the take to a movie, or write it out as a
cleanly numbered image sequence."""

import os
import shutil

import bpy
from bpy.props import BoolProperty, EnumProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup

from . import take as take_module


class SMExport(PropertyGroup):
    movie_path: StringProperty(
        name="Movie", description="Movie file to render the take to",
        subtype='FILE_PATH', default="//stop_motion/take_01.mp4")
    quality: EnumProperty(
        name="Quality", description="Quality of the movie",
        items=(('MEDIUM', "Medium", ""), ('HIGH', "High", ""),
               ('PERC_LOSSLESS', "Perceptually Lossless", ""), ('LOSSLESS', "Lossless", "")),
        default='HIGH')
    through_compositor: BoolProperty(
        name="Through Compositor", description="Render the movie through the compositor of the "
        "scene (keying, stabilising, your own nodes) and not straight from the Video Sequencer. "
        "Sound strips are not included then")
    sequence_source: EnumProperty(
        name="Pictures", description="Which pictures the image sequence is made of",
        items=(('FRAMES', "Live View Frames", "The frames as shown in the view"),
               ('HIRES', "High-Res", "The high resolution pictures of the second camera")))
    sequence_directory: StringProperty(
        name="Directory", description="Directory the image sequence is written to",
        subtype='DIR_PATH', default="//stop_motion/take_01_sequence/")
    sequence_prefix: StringProperty(name="Prefix", description="Start of the file names",
                                    default="frame_")
    sequence_start: IntProperty(name="Start Number", default=1, min=0)


def setup_movie_render(scene, path):
    """Point the render settings of the scene at an H.264 MP4 of the take."""
    render = scene.render
    settings = render.image_settings
    if hasattr(settings, "media_type"):  # Blender 5
        settings.media_type = 'VIDEO'
    settings.file_format = 'FFMPEG'
    render.ffmpeg.format = 'MPEG4'
    render.ffmpeg.codec = 'H264'
    render.ffmpeg.constant_rate_factor = scene.sm_export.quality
    if scene.sequence_editor and any(s.type == 'SOUND' for s in scene.sequence_editor.strips_all):
        render.ffmpeg.audio_codec = 'AAC'
    composite = scene.sm_export.through_compositor and scene.compositing_node_group is not None
    render.use_sequencer = not composite
    if composite:
        render.use_compositing = True
    render.use_file_extension = False
    render.filepath = path
    scene.frame_start = 1
    scene.frame_end = max(1, take_module.total_length(scene.sm_take))


class SM_OT_render_movie(Operator):
    """Render the take to an MP4 movie at the frame rate of the scene, with the sound strips of the Video Sequencer"""
    bl_idname = "stopmotion.render_movie"
    bl_label = "Render Movie"

    @classmethod
    def poll(cls, context):
        return len(context.scene.sm_take.frames) > 0

    def render(self, context, invoke):
        scene = context.scene
        path = take_module.resolve_path(scene.sm_export.movie_path)
        if not os.path.splitext(path)[1]:
            path += ".mp4"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        except OSError as error:
            self.report({'ERROR'}, "Cannot write there: %s" % error)
            return {'CANCELLED'}
        take_module.sync_sequencer(scene)
        setup_movie_render(scene, path)
        if invoke:
            return bpy.ops.render.render('INVOKE_DEFAULT', animation=True, use_viewport=False)
        bpy.ops.render.render(animation=True)
        self.report({'INFO'}, "Rendered %s" % path)
        return {'FINISHED'}

    def invoke(self, context, event):
        return self.render(context, True)

    def execute(self, context):
        return self.render(context, False)


class SM_OT_export_sequence(Operator):
    """Copy the frames of the take to a directory as a numbered image sequence, in take order and with held frames repeated, ready for an editor or compositor"""
    bl_idname = "stopmotion.export_sequence"
    bl_label = "Export Image Sequence"

    @classmethod
    def poll(cls, context):
        return len(context.scene.sm_take.frames) > 0

    def execute(self, context):
        scene = context.scene
        export = scene.sm_export
        take = scene.sm_take
        target = take_module.resolve_path(export.sequence_directory)
        source = take_module.take_dir(scene)
        if os.path.realpath(target) == os.path.realpath(source):
            self.report({'ERROR'}, "Pick another directory than the take directory")
            return {'CANCELLED'}
        hires = export.sequence_source == 'HIRES'
        if hires:
            source = os.path.join(source, take_module.HIRES_DIR)
            missing = sum(1 for frame in take.frames if not frame.hires
                          or not os.path.exists(os.path.join(source, frame.hires)))
            if missing:
                self.report({'ERROR'}, "%d of %d frames have no high-res picture"
                            % (missing, len(take.frames)))
                return {'CANCELLED'}
        files = [frame.hires if hires else frame.name for frame in take.frames]
        extensions = {os.path.splitext(name)[1].lower() for name in files}
        if len(extensions) > 1:
            self.report({'ERROR'}, "The take mixes %s files; an image sequence needs one format"
                        % " and ".join(sorted(extensions)))
            return {'CANCELLED'}
        try:
            os.makedirs(target, exist_ok=True)
            number = export.sequence_start
            for frame, name in zip(take.frames, files):
                extension = os.path.splitext(name)[1].lower()
                for _hold in range(frame.hold):
                    shutil.copyfile(os.path.join(source, name), os.path.join(
                        target, "%s%04d%s" % (export.sequence_prefix, number, extension)))
                    number += 1
        except OSError as error:
            self.report({'ERROR'}, "Export failed: %s" % error)
            return {'CANCELLED'}
        self.report({'INFO'}, "Exported %d images" % (number - export.sequence_start))
        return {'FINISHED'}


class SM_PT_export(Panel):
    bl_label = "Export"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        export = context.scene.sm_export
        col = layout.column()
        col.prop(export, "movie_path")
        col.prop(export, "quality")
        col.prop(export, "through_compositor")
        col.operator("stopmotion.render_movie", icon='RENDER_ANIMATION')
        col = layout.column()
        col.prop(export, "sequence_source")
        col.prop(export, "sequence_directory")
        col.prop(export, "sequence_prefix")
        col.prop(export, "sequence_start")
        col.operator("stopmotion.export_sequence", icon='RENDERLAYERS')


classes = (SMExport, SM_OT_render_movie, SM_OT_export_sequence, SM_PT_export)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sm_export = PointerProperty(type=SMExport)


def unregister():
    del bpy.types.Scene.sm_export
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
