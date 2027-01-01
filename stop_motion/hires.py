"""High resolution captures from a second camera, typically a DSLR or
mirrorless camera, next to the live view frames.

The live view frame stays the working picture of the take (onion skin,
playback, the Sequencer); the high-res file is kept with it in the `hires`
directory of the take and is what Export Image Sequence can write out.

Two ways to get the files:

- a capture command that is run for every frame, by default gphoto2, which
  releases the shutter and downloads the picture
- watching a directory: whenever the camera, or its tethering program,
  drops a new picture there, a frame is added to the take

Without a live view camera the picture of the DSLR itself, scaled down, is
used as working picture; that needs a format Blender can read (not RAW)."""

import os
import shlex
import shutil
import subprocess

import bpy
from bpy.props import EnumProperty, FloatProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup

from . import liveview, take as take_module

RAW_EXTENSIONS = (".cr2", ".cr3", ".nef", ".nrw", ".arw", ".raf", ".orf", ".rw2", ".dng", ".pef",
                  ".srw")
READABLE_EXTENSIONS = take_module.IMPORT_EXTENSIONS
PICTURE_EXTENSIONS = RAW_EXTENSIONS + READABLE_EXTENSIONS
INCOMING = ".incoming"
WORKING_WIDTH = 1920  # the working picture made from a DSLR file is at most this wide
DEFAULT_COMMAND = "gphoto2 --capture-image-and-download --force-overwrite --filename {file}.%C"
WATCH_INTERVAL = 0.5


class Runtime:
    watch = None  # dict(directory, seen, sizes, added) while watching
    message = ""


rt = Runtime


class SMHires(PropertyGroup):
    mode: EnumProperty(
        name="High-Res", description="Where the high resolution picture of a frame comes from",
        items=(('NONE', "Off", "Only the live view frames are kept"),
               ('COMMAND', "Capture Command", "Run a command for every captured frame, "
                "for instance gphoto2 with a DSLR on USB"),
               ('WATCH', "Watch Directory", "Add a frame whenever a new picture appears in a "
                "directory: press the shutter on the camera itself")))
    command: StringProperty(
        name="Command", description="Command that takes the picture. {file} is replaced by the "
        "file to write, without extension", default=DEFAULT_COMMAND)
    timeout: FloatProperty(name="Timeout", description="Seconds to wait for the command",
                           default=30.0, min=1.0, soft_max=120.0, unit='TIME')
    watch_directory: StringProperty(
        name="Directory", description="Directory the camera or its tethering program saves to",
        subtype='DIR_PATH')


# ------------------------------------------------------------------------
#    files
# ------------------------------------------------------------------------

def hires_dir(scene):
    return os.path.join(take_module.take_dir(scene), take_module.HIRES_DIR)


def best_file(paths):
    """Of the files of one shot (RAW + JPEG), the one kept as high-res."""
    raw = [p for p in paths if os.path.splitext(p)[1].lower() in RAW_EXTENSIONS]
    return sorted(raw or paths, key=lambda p: -os.path.getsize(p))[0]


def readable_file(paths):
    readable = [p for p in paths if os.path.splitext(p)[1].lower() in READABLE_EXTENSIONS]
    return readable[0] if readable else None


def working_picture(paths):
    """A working picture made from the files of a shot. Returns (array, error)."""
    path = readable_file(paths)
    if path is None:
        return None, ("Without a live view camera the picture must be in a format Blender "
                      "reads (JPEG, not only RAW)")
    try:
        array = take_module.load_frame(path)
    except RuntimeError:
        array = None
    if array is None:
        return None, "Could not read %s" % os.path.basename(path)
    step = -(-array.shape[1] // WORKING_WIDTH)  # ceiling division
    if step > 1:
        array = array[::step, ::step].copy()
    return array, None


def run_command(scene):
    """Run the capture command. Returns (list of files it wrote, error)."""
    settings = scene.sm_hires
    incoming = os.path.join(hires_dir(scene), INCOMING)
    shutil.rmtree(incoming, ignore_errors=True)
    os.makedirs(incoming)
    base = os.path.join(incoming, "shot")
    try:
        arguments = [part.replace("{file}", base) for part in shlex.split(settings.command)]
    except ValueError as error:
        return [], "The capture command is not valid: %s" % error
    if not arguments:
        return [], "No capture command is set"
    try:
        result = subprocess.run(arguments, capture_output=True, text=True,
                                timeout=settings.timeout, cwd=incoming)
    except FileNotFoundError:
        return [], "%s was not found, is it installed?" % arguments[0]
    except subprocess.TimeoutExpired:
        return [], "The capture command did not finish in time"
    except OSError as error:
        return [], "The capture command failed: %s" % error
    files = sorted(os.path.join(incoming, name) for name in os.listdir(incoming)
                   if os.path.splitext(name)[1].lower() in PICTURE_EXTENSIONS)
    if result.returncode != 0 or not files:
        lines = (result.stderr or result.stdout).strip().splitlines()
        detail = lines[-1] if lines else "it wrote no picture"
        return [], "The camera did not take a picture: %s" % detail
    return files, None


def acquire(scene):
    """Replaces the plain grab of take.py: (array, extra, error)."""
    settings = scene.sm_hires
    if settings.mode != 'COMMAND':
        array, error = take_module.grab(scene)
        return array, None, error
    array = None
    if liveview.is_connected():  # the pose as the live view sees it right now
        array, error = take_module.grab(scene)
        if error:
            return None, None, error
    files, error = run_command(scene)
    if error:
        return None, None, error
    if array is None:
        array, error = working_picture(files)
        if error:
            return None, None, error
    return array, {"path": best_file(files), "move": True}, None


def attach(scene, name, extra):
    """Put the high-res file next to frame file `name`; returns its file name."""
    directory = hires_dir(scene)
    os.makedirs(directory, exist_ok=True)
    extension = os.path.splitext(extra["path"])[1].lower()
    hires_name = os.path.splitext(name)[0] + extension
    target = os.path.join(directory, hires_name)
    if extra["move"]:
        os.replace(extra["path"], target)
    else:
        shutil.copy2(extra["path"], target)
    return hires_name


# ------------------------------------------------------------------------
#    watching a directory
# ------------------------------------------------------------------------

def list_pictures(directory):
    try:
        names = os.listdir(directory)
    except OSError:
        return {}
    sizes = {}
    for name in names:
        if os.path.splitext(name)[1].lower() in PICTURE_EXTENSIONS and not name.startswith("."):
            try:
                sizes[name] = os.path.getsize(os.path.join(directory, name))
            except OSError:
                pass
    return sizes


def poll_watch(scene):
    """Look for finished new pictures and add them to the take. A picture
    counts as finished when its size did not change between two looks.
    Returns the number of frames added."""
    state = rt.watch
    directory = state["directory"]
    sizes = list_pictures(directory)
    ready = [name for name, size in sizes.items()
             if name not in state["seen"] and size > 0 and state["sizes"].get(name) == size]
    state["sizes"] = sizes
    # RAW + JPEG of one shot belong to the same frame
    shots = {}
    for name in ready:
        shots.setdefault(os.path.splitext(name)[0].lower(), []).append(name)
    added = 0
    for stem in sorted(shots, key=take_module.natural_key):
        names = shots[stem]
        if len(names) == 1 and any(
                os.path.splitext(other)[0].lower() == stem and other not in state["seen"]
                and other not in names for other in sizes):
            continue  # its partner file is still being written
        paths = [os.path.join(directory, name) for name in names]
        state["seen"].update(names)
        if liveview.is_connected():
            array, error = take_module.grab(scene)
        else:
            array, error = working_picture(paths)
        if not error:
            error = take_module.add_frame(scene, array, {"path": best_file(paths), "move": False})
        if error:
            rt.message = error
            continue
        rt.message = ""
        added += 1
    state["added"] += added
    return added


def watch_tick():
    if rt.watch is None:
        return None
    if poll_watch(bpy.context.scene):
        liveview.tag_redraw()
    return WATCH_INTERVAL


def stop_watch():
    rt.watch = None
    if bpy.app.timers.is_registered(watch_tick):
        bpy.app.timers.unregister(watch_tick)


class SM_OT_watch(Operator):
    """Start or stop watching the directory. While watching, every new picture in it becomes a frame of the take; pictures that are there already are left alone"""
    bl_idname = "stopmotion.watch"
    bl_label = "Watch Directory"

    def execute(self, context):
        if rt.watch is not None:
            stop_watch()
            return {'FINISHED'}
        directory = take_module.resolve_path(context.scene.sm_hires.watch_directory)
        if not context.scene.sm_hires.watch_directory or not os.path.isdir(directory):
            self.report({'ERROR'}, "Pick the directory the camera saves to")
            return {'CANCELLED'}
        if os.path.realpath(directory) == os.path.realpath(take_module.take_dir(context.scene)):
            self.report({'ERROR'}, "Pick another directory than the take directory")
            return {'CANCELLED'}
        sizes = list_pictures(directory)
        rt.watch = {"directory": directory, "seen": set(sizes), "sizes": sizes, "added": 0}
        rt.message = ""
        bpy.app.timers.register(watch_tick, first_interval=WATCH_INTERVAL)
        return {'FINISHED'}


class SM_PT_hires(Panel):
    bl_label = "High-Res Camera"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_parent_id = "SM_PT_take"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        scene = context.scene
        settings = scene.sm_hires
        watching = rt.watch is not None
        col = layout.column()
        col.enabled = not watching
        col.prop(settings, "mode")
        if settings.mode == 'COMMAND':
            col.prop(settings, "command", text="")
            col.prop(settings, "timeout")
        elif settings.mode == 'WATCH':
            col.prop(settings, "watch_directory")
        if settings.mode == 'WATCH':
            layout.operator("stopmotion.watch", icon='HIDE_OFF', depress=watching,
                            text="Stop Watching" if watching else "Start Watching")
            if watching:
                layout.label(text="%d frames added" % rt.watch["added"])
        if rt.message:
            layout.label(text=rt.message, icon='ERROR')
        frames = scene.sm_take.frames
        with_hires = sum(1 for frame in frames if frame.hires)
        if with_hires:
            layout.label(text="%d of %d frames have a high-res picture" % (with_hires, len(frames)))


@bpy.app.handlers.persistent
def on_load(_dummy):
    stop_watch()


classes = (SMHires, SM_OT_watch, SM_PT_hires)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sm_hires = PointerProperty(type=SMHires)
    take_module.rt.acquire_hook = acquire
    take_module.rt.attach_hook = attach
    bpy.app.handlers.load_post.append(on_load)


def unregister():
    stop_watch()
    bpy.app.handlers.load_post.remove(on_load)
    take_module.rt.acquire_hook = None
    take_module.rt.attach_hook = None
    del bpy.types.Scene.sm_hires
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
