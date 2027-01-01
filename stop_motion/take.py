"""The take: the ordered list of captured frames, kept in the scene, stored
as image files in the take directory and mirrored to the Video Sequencer."""

import os
import re
import shutil
import tempfile
import time
from collections import OrderedDict

import bpy
import numpy as np
from bpy.app.handlers import persistent
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty,
                       IntProperty, PointerProperty, StringProperty)
from bpy.types import Operator, Panel, PropertyGroup, UIList

from . import liveview

STRIP_NAME = "Stop Motion Take"
DELETED_DIR = "deleted"
HIRES_DIR = "hires"
EXTENSIONS = {'PNG': ".png", 'JPEG': ".jpg"}
# image files that can be imported; the first three are copied as they are
IMPORT_EXTENSIONS = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".tga", ".exr", ".webp")
CACHE_BYTES = 1024 ** 3  # decoded frames kept in memory
LOAD_INTERVAL = 0.02


class Runtime:
    arrays = OrderedDict()  # file path -> (height, width, 4) uint8, top row first
    pending = set()
    syncing = False
    sheet_syncing = False
    change_hooks = []  # functions(scene) called after the take changed
    acquire_hook = None  # function(scene) -> (array, extra, error), set by hires.py
    attach_hook = None  # function(scene, frame name, extra) -> high-res file name
    prefetch_paused = None  # function() -> bool, set by view.py: true during playback
    timelapse = None  # dict(next, captured) while a time-lapse runs
    timelapse_error = ""


rt = Runtime


# ------------------------------------------------------------------------
#    files
# ------------------------------------------------------------------------

def resolve_path(path):
    """Absolute version of a path. '//' paths are relative to the .blend
    file; as long as that is not saved they go to the temp directory."""
    if path.startswith("//") and not bpy.data.is_saved:
        return os.path.join(tempfile.gettempdir(), path[2:])
    return bpy.path.abspath(path)


def take_dir(scene):
    return resolve_path(scene.sm_take.directory)


def frame_path(scene, frame):
    return os.path.join(take_dir(scene), frame.name)


def save_frame(array, path, file_format, quality):
    """Write a (height, width, 4) uint8 frame to an image file."""
    height, width = array.shape[:2]
    pixels = array[::-1].astype(np.float32).reshape(-1)
    pixels *= 1.0 / 255.0
    pixels[3::4] = 1.0
    image = bpy.data.images.new("sm_capture", width, height, alpha=False)
    try:
        image.pixels.foreach_set(pixels)
        image.filepath_raw = path
        image.file_format = file_format
        image.save(quality=quality)
    finally:
        bpy.data.images.remove(image)


def load_frame(path):
    """Read an image file into a (height, width, 4) uint8 array."""
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        if width == 0 or height == 0:
            return None
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
    finally:
        bpy.data.images.remove(image)
    pixels *= 255.0
    return np.clip(pixels, 0, 255).astype(np.uint8).reshape(height, width, 4)[::-1]


def cache_put(path, array):
    rt.arrays[path] = array
    rt.arrays.move_to_end(path)
    used = sum(a.nbytes for a in rt.arrays.values())
    while used > CACHE_BYTES and len(rt.arrays) > 1:
        _path, old = rt.arrays.popitem(last=False)
        used -= old.nbytes


def path_array(path):
    """Decoded image at `path`, or None when it still has to be loaded (it is
    then loaded shortly after, followed by a redraw)."""
    array = rt.arrays.get(path)
    if array is None:
        rt.pending.add(path)  # picked up by the load_pending timer
    return array


def frame_array(scene, index):
    frames = scene.sm_take.frames
    if not 0 <= index < len(frames):
        return None
    return path_array(frame_path(scene, frames[index]))


def load_pending():
    """Timer that decodes the frames the view asked for. Decoding creates
    image datablocks, which is not allowed while drawing, hence the timer."""
    if not rt.pending:
        # nothing asked for: decode a frame near the cursor ahead of time, so
        # stepping and playback do not have to wait for it
        paused = rt.prefetch_paused is not None and rt.prefetch_paused()
        path = None if paused else next_to_prefetch(bpy.context.scene)
        if path is None:
            return LOAD_INTERVAL
        rt.pending.add(path)
        prefetched = True
    else:
        prefetched = False
    while rt.pending:
        path = rt.pending.pop()
        if path in rt.arrays or not os.path.exists(path):
            continue
        try:
            array = load_frame(path)
        except RuntimeError:
            array = None
        if array is not None:
            cache_put(path, array)
    if not prefetched:
        liveview.tag_redraw()
    return LOAD_INTERVAL


PREFETCH_SCAN = 400


def preload(scene, first, last, progress=None):
    """Decode frames first..last now, as far as memory allows, so that
    playback does not have to wait for any of them. Returns the number of
    frames that were decoded."""
    take = scene.sm_take
    directory = take_dir(scene)
    paths = [os.path.join(directory, take.frames[index].name) for index in range(first, last + 1)]
    missing = [path for path in paths if path not in rt.arrays]
    for path in paths:  # the ones in memory stay there
        if path in rt.arrays:
            rt.arrays.move_to_end(path)
    done = 0
    for path in missing:
        size = next(reversed(rt.arrays.values())).nbytes if rt.arrays else 0
        if (len(paths) - len(missing) + done + 1) * size > CACHE_BYTES:
            break  # the range does not fit: the rest is decoded while playing
        try:
            array = load_frame(path) if os.path.exists(path) else None
        except RuntimeError:
            array = None
        if array is not None:
            cache_put(path, array)
        done += 1
        if progress is not None:
            progress(done, len(missing))
    return done


def next_to_prefetch(scene):
    """Path of the undecoded frame closest to the cursor, looking ahead
    first, or None when the frames around the cursor are all in memory or
    memory is used up."""
    take = getattr(scene, "sm_take", None)
    if take is None or not take.frames:
        return None
    count = len(take.frames)
    used = sum(array.nbytes for array in rt.arrays.values())
    size = next(reversed(rt.arrays.values())).nbytes if rt.arrays else 0
    if used + size > CACHE_BYTES:
        return None
    # only as far from the cursor as fits in memory, or the near frames get pushed out
    reach = min(PREFETCH_SCAN, count, (CACHE_BYTES // size) // 2 if size else PREFETCH_SCAN)
    directory = take_dir(scene)
    cursor = min(take.cursor, count - 1)
    for offset in range(reach):
        for index in (cursor + offset, cursor - offset - 1):
            if 0 <= index < count:
                path = os.path.join(directory, take.frames[index].name)
                if path not in rt.arrays:
                    return path if os.path.exists(path) else None
    return None


# ------------------------------------------------------------------------
#    timeline and sequencer
# ------------------------------------------------------------------------

def total_length(take):
    return sum(frame.hold for frame in take.frames)


def index_to_timeline(take, index):
    """First timeline frame on which captured frame `index` is shown."""
    return 1 + sum(frame.hold for frame in take.frames[:index])


def timeline_to_index(take, timeline_frame):
    position = 1
    for index, frame in enumerate(take.frames):
        position += frame.hold
        if timeline_frame < position:
            return index
    return len(take.frames)


def find_strip(scene):
    editor = scene.sequence_editor
    return editor.strips.get(STRIP_NAME) if editor else None


def sync_sequencer(scene, appended=False):
    """Mirror the take to one image strip in the Video Sequencer."""
    take = scene.sm_take
    rt.syncing = True
    try:
        editor = scene.sequence_editor_create()
        # Blender 5: the Sequencer shows the scene picked in the workspace
        workspace = bpy.context.workspace
        if workspace is not None and getattr(workspace, "sequencer_scene", scene) is None:
            workspace.sequencer_scene = scene
        strip = find_strip(scene)
        if strip is not None and not appended:
            editor.strips.remove(strip)
            strip = None
        if take.frames:
            if strip is None:
                names = [f.name for f in take.frames for _hold in range(f.hold)]
                strip = editor.strips.new_image(
                    name=STRIP_NAME, filepath=os.path.join(take_dir(scene), names[0]),
                    channel=take.channel, frame_start=1)
                for name in names[1:]:
                    strip.elements.append(name)
            else:
                last = take.frames[-1]
                for _hold in range(last.hold):
                    strip.elements.append(last.name)
            length = len(strip.elements)
            if not hasattr(strip, "duration"):  # before Blender 5.2
                strip.frame_final_duration = length
            elif strip.duration != length:
                strip.duration = length
        scene.frame_start = 1
        scene.frame_end = max(1, total_length(take))
    finally:
        rt.syncing = False
    for hook in rt.change_hooks:
        hook(scene)


def sync_cursor_to_timeline(scene):
    take = scene.sm_take
    rt.syncing = True
    try:
        scene.frame_current = index_to_timeline(take, min(take.cursor, len(take.frames)))
    finally:
        rt.syncing = False


def cursor_update(self, context):
    if not rt.syncing:
        sync_cursor_to_timeline(self.id_data)
    # the X-sheet highlights the shown frame
    index = min(self.cursor, len(self.frames) - 1)
    if self.sheet_index != index:
        rt.sheet_syncing = True
        try:
            self.sheet_index = index
        finally:
            rt.sheet_syncing = False
    liveview.tag_redraw()


def sheet_index_update(self, context):
    """Clicking a row of the X-sheet shows that frame."""
    if not rt.sheet_syncing and 0 <= self.sheet_index < len(self.frames):
        self.cursor = self.sheet_index


def hold_update(self, context):
    if not rt.syncing:
        sync_sequencer(self.id_data)
        sync_cursor_to_timeline(self.id_data)


@persistent
def on_frame_change(scene, _depsgraph=None):
    """Scrubbing the timeline moves through the captured frames."""
    if rt.syncing or not hasattr(scene, "sm_take"):
        return
    take = scene.sm_take
    if not take.frames:
        return
    index = timeline_to_index(take, scene.frame_current)
    if index != take.cursor:
        rt.syncing = True
        try:
            take.cursor = index
        finally:
            rt.syncing = False
        liveview.tag_redraw()


@persistent
def on_load(_dummy):
    stop_timelapse()
    rt.arrays.clear()
    rt.pending.clear()


# ------------------------------------------------------------------------
#    properties
# ------------------------------------------------------------------------

class SMFrame(PropertyGroup):
    # `name` holds the file name inside the take directory
    hold: IntProperty(name="Hold", description="Number of timeline frames this picture is shown",
                      default=1, min=1, max=1000, update=hold_update)


    note: StringProperty(name="Note", description="Note for this frame, shown in the X-sheet "
                         "and in the view (a pose to hit, a sound, a reminder)")
    hires: StringProperty(name="High-Res", description="File of the high resolution capture "
                          "of this frame, in the hires directory of the take")


class SMDeletedFrame(PropertyGroup):
    index: IntProperty()
    hold: IntProperty(default=1)
    note: StringProperty()
    hires: StringProperty()


class SMTake(PropertyGroup):
    directory: StringProperty(
        name="Take Directory", description="Directory the captured frames are saved in",
        subtype='DIR_PATH', default="//stop_motion/take_01/")
    file_format: EnumProperty(
        name="Format", description="File format of the captured frames",
        items=(('PNG', "PNG", "Lossless"), ('JPEG', "JPEG", "Smaller files")))
    quality: IntProperty(name="Quality", description="JPEG quality", default=95, min=1, max=100,
                         subtype='PERCENTAGE')
    average: IntProperty(
        name="Average", description="Number of video frames averaged into one captured frame, "
        "which reduces the noise of the camera", default=1, min=1, max=60)
    default_hold: IntProperty(
        name="Shoot On", description="Timeline frames each new picture is held "
        "(1 = shooting on ones, 2 = on twos)", default=1, min=1, max=24)
    channel: IntProperty(name="Channel", description="Video Sequencer channel of the take strip",
                         default=1, min=1, max=128)
    timelapse_interval: FloatProperty(
        name="Interval", description="Seconds between two time-lapse captures",
        default=5.0, min=0.05, soft_max=3600.0, unit='TIME')
    timelapse_count: IntProperty(
        name="Frames", description="Stop the time-lapse after this many frames (0: go on until stopped)",
        default=0, min=0)
    frames: CollectionProperty(type=SMFrame)
    deleted: CollectionProperty(type=SMDeletedFrame)
    counter: IntProperty()
    # position in the take: an index in `frames`, or len(frames) for the live view
    cursor: IntProperty(min=0, update=cursor_update)
    sheet_index: IntProperty(update=sheet_index_update)


def is_live(take):
    return take.cursor >= len(take.frames)


# ------------------------------------------------------------------------
#    editing
# ------------------------------------------------------------------------

def grab(scene):
    """Grab a frame from the live view. Returns (array, error)."""
    feed = liveview.rt.feed
    if feed is None:
        return None, "Connect the camera first"
    count = scene.sm_take.average
    if count <= 1:
        _serial, array = feed.latest()
        return array, None if array is not None else "No image from the camera"
    arrays = feed.wait_frames(count, timeout=5.0)
    if not arrays:
        return None, feed.error or "No image from the camera"
    mean = np.zeros(arrays[0].shape, dtype=np.float32)
    for array in arrays:
        mean += array
    mean /= len(arrays)
    return (mean + 0.5).astype(np.uint8), None


def new_name(scene, extension):
    """A file name in the take directory that is not in use yet."""
    take = scene.sm_take
    directory = take_dir(scene)
    os.makedirs(directory, exist_ok=True)
    while True:
        take.counter += 1
        name = "frame_%05d%s" % (take.counter, extension)
        if not os.path.exists(os.path.join(directory, name)):
            return name


def store(scene, array):
    """Save a grabbed frame in the take directory and return its file name."""
    take = scene.sm_take
    name = new_name(scene, EXTENSIONS[take.file_format])
    path = os.path.join(take_dir(scene), name)
    save_frame(array, path, take.file_format, take.quality)
    cache_put(path, array)
    return name


def natural_key(name):
    """Sort key that puts img2 before img10."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def trash(scene, name, hires=""):
    """Move a frame file, and its high-res capture, to the `deleted` directory."""
    directory = take_dir(scene)
    source = os.path.join(directory, name)
    if os.path.exists(source):
        os.makedirs(os.path.join(directory, DELETED_DIR), exist_ok=True)
        os.replace(source, os.path.join(directory, DELETED_DIR, name))
    rt.arrays.pop(source, None)
    if hires:
        source = os.path.join(directory, HIRES_DIR, hires)
        if os.path.exists(source):
            os.makedirs(os.path.join(directory, DELETED_DIR, HIRES_DIR), exist_ok=True)
            os.replace(source, os.path.join(directory, DELETED_DIR, HIRES_DIR, hires))


def acquire(scene):
    """Get the picture for a new frame. Returns (array, extra, error); `extra`
    describes a high-res capture that goes with it, or is None."""
    if rt.acquire_hook is not None:
        return rt.acquire_hook(scene)
    array, error = grab(scene)
    return array, None, error


def attach(scene, name, extra):
    """Store the high-res capture that belongs to frame file `name`."""
    if extra is None or rt.attach_hook is None:
        return ""
    return rt.attach_hook(scene, name, extra)


def match_render_settings(scene, array):
    height, width = array.shape[:2]
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    # Camera footage is finished picture: show and render it as it is. The
    # default view transform (AgX) is meant for 3D renders and would
    # desaturate it.
    try:
        scene.view_settings.view_transform = 'Standard'
        scene.view_settings.look = 'None'
    except TypeError:  # a custom colour configuration without these names
        pass


def add_frame(scene, array, extra=None):
    """Add a picture to the end of the take. Returns an error message or None."""
    take = scene.sm_take
    try:
        name = store(scene, array)
        hires = attach(scene, name, extra)
    except (OSError, RuntimeError) as exc:
        return "Could not save the frame: %s" % exc
    if not take.frames:
        match_render_settings(scene, array)
    rt.syncing = True
    try:
        frame = take.frames.add()
        frame.name = name
        frame.hold = take.default_hold
        frame.hires = hires
    finally:
        rt.syncing = False
    sync_sequencer(scene, appended=True)
    take.cursor = len(take.frames)  # back to the live view
    return None


def capture_frame(scene):
    """Capture a frame and add it to the end of the take. Returns an error
    message or None."""
    array, extra, error = acquire(scene)
    if error:
        return error
    return add_frame(scene, array, extra)


class SM_OT_capture(Operator):
    """Capture a frame from the camera and add it to the end of the take"""
    bl_idname = "stopmotion.capture"
    bl_label = "Capture Frame"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return liveview.view_poll(context)

    def execute(self, context):
        error = capture_frame(context.scene)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


# ------------------------------------------------------------------------
#    time-lapse
# ------------------------------------------------------------------------

def timelapse_tick():
    state = rt.timelapse
    scene = bpy.context.scene
    if state is None:
        return None
    take = scene.sm_take
    now = time.monotonic()
    if now < state["next"]:
        return max(0.005, min(0.25, state["next"] - now))
    error = capture_frame(scene)
    if error:
        state["error"] = error
        stop_timelapse()
        return None
    state["captured"] += 1
    if take.timelapse_count and state["captured"] >= take.timelapse_count:
        stop_timelapse()
        return None
    # keep to the schedule, whatever time the capture itself took
    state["next"] += take.timelapse_interval
    if state["next"] < now:
        state["next"] = now
    liveview.tag_redraw()
    return max(0.005, min(0.25, state["next"] - time.monotonic()))


def stop_timelapse():
    if rt.timelapse is not None:
        rt.timelapse_error = rt.timelapse.get("error", "")
    rt.timelapse = None
    if bpy.app.timers.is_registered(timelapse_tick):
        bpy.app.timers.unregister(timelapse_tick)
    liveview.tag_redraw()


class SM_OT_timelapse(Operator):
    """Capture a frame at a fixed interval; press again to stop"""
    bl_idname = "stopmotion.timelapse"
    bl_label = "Time-Lapse"

    def execute(self, context):
        if rt.timelapse is not None:
            stop_timelapse()
            return {'FINISHED'}
        if not liveview.is_connected():
            self.report({'ERROR'}, "Connect the camera first")
            return {'CANCELLED'}
        rt.timelapse_error = ""
        rt.timelapse = {"next": time.monotonic(), "captured": 0}
        bpy.app.timers.register(timelapse_tick, first_interval=0.0)
        return {'FINISHED'}


class SM_OT_reshoot(Operator):
    """Replace the shown frame with a new capture from the camera"""
    bl_idname = "stopmotion.reshoot"
    bl_label = "Reshoot Frame"

    @classmethod
    def poll(cls, context):
        return not is_live(context.scene.sm_take)

    def execute(self, context):
        scene = context.scene
        take = scene.sm_take
        array, extra, error = acquire(scene)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        frame = take.frames[take.cursor]
        old_name, old_hires = frame.name, frame.hires
        try:
            frame.name = store(scene, array)
            frame.hires = attach(scene, frame.name, extra)
        except (OSError, RuntimeError) as exc:
            self.report({'ERROR'}, "Could not save the frame: %s" % exc)
            return {'CANCELLED'}
        trash(scene, old_name, old_hires)
        sync_sequencer(scene)
        liveview.tag_redraw()
        return {'FINISHED'}


class SM_OT_delete(Operator):
    """Remove the shown frame from the take (the last frame when in live view). The file is moved to the 'deleted' directory of the take"""
    bl_idname = "stopmotion.delete"
    bl_label = "Delete Frame"

    @classmethod
    def poll(cls, context):
        return len(context.scene.sm_take.frames) > 0

    def execute(self, context):
        scene = context.scene
        take = scene.sm_take
        live = is_live(take)
        index = len(take.frames) - 1 if live else take.cursor
        frame = take.frames[index]
        deleted = take.deleted.add()
        deleted.name = frame.name
        deleted.index = index
        deleted.hold = frame.hold
        deleted.note = frame.note
        deleted.hires = frame.hires
        trash(scene, frame.name, frame.hires)
        take.frames.remove(index)
        sync_sequencer(scene)
        take.cursor = len(take.frames) if live else min(index, len(take.frames))
        return {'FINISHED'}


class SM_OT_restore(Operator):
    """Put the most recently deleted frame back in the take"""
    bl_idname = "stopmotion.restore"
    bl_label = "Restore Deleted Frame"

    @classmethod
    def poll(cls, context):
        return len(context.scene.sm_take.deleted) > 0

    def execute(self, context):
        scene = context.scene
        take = scene.sm_take
        deleted = take.deleted[-1]
        directory = take_dir(scene)
        source = os.path.join(directory, DELETED_DIR, deleted.name)
        if not os.path.exists(source):
            take.deleted.remove(len(take.deleted) - 1)
            self.report({'ERROR'}, "The deleted file no longer exists")
            return {'CANCELLED'}
        os.replace(source, os.path.join(directory, deleted.name))
        if deleted.hires:
            hires_source = os.path.join(directory, DELETED_DIR, HIRES_DIR, deleted.hires)
            if os.path.exists(hires_source):
                os.replace(hires_source, os.path.join(directory, HIRES_DIR, deleted.hires))
        index = min(deleted.index, len(take.frames))
        rt.syncing = True
        try:
            frame = take.frames.add()
            frame.name = deleted.name
            frame.hold = deleted.hold
            frame.note = deleted.note
            frame.hires = deleted.hires
            take.frames.move(len(take.frames) - 1, index)
        finally:
            rt.syncing = False
        take.deleted.remove(len(take.deleted) - 1)
        sync_sequencer(scene)
        take.cursor = index
        return {'FINISHED'}


class SM_OT_scan(Operator):
    """Rebuild the take from the image files in the take directory, in file name order"""
    bl_idname = "stopmotion.scan"
    bl_label = "Load Frames From Directory"

    def execute(self, context):
        scene = context.scene
        take = scene.sm_take
        directory = take_dir(scene)
        if not os.path.isdir(directory):
            self.report({'ERROR'}, "The take directory does not exist")
            return {'CANCELLED'}
        names = sorted(name for name in os.listdir(directory)
                       if os.path.splitext(name)[1].lower() in (".png", ".jpg", ".jpeg"))
        rt.syncing = True
        try:
            take.frames.clear()
            take.deleted.clear()
            for name in names:
                take.frames.add().name = name
        finally:
            rt.syncing = False
        sync_sequencer(scene)
        take.cursor = len(take.frames)
        if names and not liveview.is_connected():
            first = load_frame(frame_path(scene, take.frames[0]))
            if first is not None:
                liveview.view_image(first.shape[1], first.shape[0])
            take.cursor = len(take.frames) - 1
        liveview.show_view(context)
        self.report({'INFO'}, "Loaded %d frames" % len(names))
        return {'FINISHED'}


class SM_OT_import_images(Operator):
    """Add the images of another project to the take. Select the images, or select nothing to take every image in the directory. They are copied to the take directory in file name order"""
    bl_idname = "stopmotion.import_images"
    bl_label = "Import Images"

    directory: StringProperty(subtype='DIR_PATH', options={'HIDDEN', 'SKIP_SAVE'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement,
                              options={'HIDDEN', 'SKIP_SAVE'})
    filter_image: BoolProperty(default=True, options={'HIDDEN'})
    filter_folder: BoolProperty(default=True, options={'HIDDEN'})
    position: EnumProperty(
        name="Add", description="Where the images go in the take",
        items=(('END', "At the End", "After the last frame of the take"),
               ('CURSOR', "Before Shown Frame", "Before the frame that is shown")))

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        scene = context.scene
        take = scene.sm_take
        source = bpy.path.abspath(self.directory)
        if not os.path.isdir(source):
            self.report({'ERROR'}, "Pick a directory with images")
            return {'CANCELLED'}
        target = take_dir(scene)
        if os.path.realpath(source) == os.path.realpath(target):
            self.report({'ERROR'}, "These images are in the take directory already, "
                        "use Load Frames From Directory")
            return {'CANCELLED'}
        names = [entry.name for entry in self.files if entry.name]
        if not names:
            names = os.listdir(source)
        names = sorted((name for name in names
                        if os.path.splitext(name)[1].lower() in IMPORT_EXTENSIONS
                        and os.path.isfile(os.path.join(source, name))), key=natural_key)
        if not names:
            self.report({'ERROR'}, "No images found")
            return {'CANCELLED'}

        was_empty = len(take.frames) == 0
        index = len(take.frames) if self.position == 'END' else min(take.cursor, len(take.frames))
        first_index = index
        failed = 0
        for name in names:
            path = os.path.join(source, name)
            extension = os.path.splitext(name)[1].lower()
            try:
                if extension in (".png", ".jpg", ".jpeg"):
                    new = new_name(scene, ".jpg" if extension == ".jpeg" else extension)
                    shutil.copyfile(path, os.path.join(target, new))
                else:  # convert to the format of the take
                    array = load_frame(path)
                    if array is None:
                        raise RuntimeError("empty image")
                    new = store(scene, array)
            except (OSError, RuntimeError):
                failed += 1
                continue
            rt.syncing = True
            try:
                frame = take.frames.add()
                frame.name = new
                frame.hold = take.default_hold
                take.frames.move(len(take.frames) - 1, index)
            finally:
                rt.syncing = False
            index += 1
        imported = index - first_index
        if imported == 0:
            self.report({'ERROR'}, "None of the images could be read")
            return {'CANCELLED'}

        first = load_frame(frame_path(scene, take.frames[first_index]))
        if first is not None:
            cache_put(frame_path(scene, take.frames[first_index]), first)
            if was_empty:
                match_render_settings(scene, first)
            if not liveview.is_connected():
                # without a camera the view takes the size of the images
                liveview.view_image(first.shape[1], first.shape[0])
        # decode the frame that is shown next right away, the others on demand
        last_path = frame_path(scene, take.frames[index - 1])
        if last_path not in rt.arrays:
            last = load_frame(last_path)
            if last is not None:
                cache_put(last_path, last)
        liveview.show_view(context)
        sync_sequencer(scene)
        if self.position == 'END' and liveview.is_connected():
            take.cursor = len(take.frames)
        else:
            take.cursor = index - 1
        sync_cursor_to_timeline(scene)
        message = "Imported %d images" % imported
        if failed:
            message += ", %d could not be read" % failed
        self.report({'WARNING'} if failed else {'INFO'}, message)
        return {'FINISHED'}


# ------------------------------------------------------------------------
#    panel
# ------------------------------------------------------------------------

class SM_PT_take(Panel):
    bl_label = "Take"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        scene = context.scene
        take = scene.sm_take
        count = len(take.frames)

        col = layout.column()
        col.prop(take, "directory", text="Directory")
        row = col.row(align=True)
        row.prop(take, "file_format")
        if take.file_format == 'JPEG':
            col.prop(take, "quality")
        col.prop(scene.render, "fps", text="Frame Rate")
        col.prop(take, "default_hold")
        col.prop(take, "average")

        row = layout.row()
        row.scale_y = 2.0
        row.operator("stopmotion.capture", icon='RENDER_STILL')

        if is_live(take):
            layout.label(text="Live  |  %d frames captured" % count, icon='REC')
        else:
            layout.label(text="Frame %d of %d" % (take.cursor + 1, count), icon='IMAGE_DATA')
            layout.prop(take.frames[take.cursor], "hold")
        row = layout.row(align=True)
        row.operator("stopmotion.reshoot", text="Reshoot", icon='FILE_REFRESH')
        row.operator("stopmotion.delete", text="Delete", icon='TRASH')
        row.operator("stopmotion.restore", text="Restore", icon='LOOP_BACK')
        layout.operator("stopmotion.import_images", icon='IMPORT')
        layout.operator("stopmotion.scan", icon='FILE_FOLDER')


class SM_UL_sheet(UIList):
    """One row per captured frame: timeline frame, picture number, hold, note."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_property, index):
        row = layout.row(align=True)
        left = row.row(align=True)
        left.ui_units_x = 3.2
        left.label(text="%d" % index_to_timeline(data, index))
        hold = row.row(align=True)
        hold.ui_units_x = 3.0
        hold.prop(item, "hold", text="")
        row.prop(item, "note", text="", emboss=False, placeholder="Note")

    def filter_items(self, context, data, prop):
        # timeline order; the filter field searches the notes
        frames = getattr(data, prop)
        flags = [self.bitflag_filter_item] * len(frames)
        if self.filter_name:
            wanted = self.filter_name.lower()
            flags = [self.bitflag_filter_item if wanted in frame.note.lower() else 0
                     for frame in frames]
        return flags, []


class SM_PT_sheet(Panel):
    bl_label = "X-Sheet"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        take = scene.sm_take
        fps = scene.render.fps / scene.render.fps_base
        length = total_length(take)
        layout.label(text="%d pictures, %d frames, %.1f s" % (len(take.frames), length, length / fps))
        row = layout.row(align=True)
        row.label(text="Frame")
        row.label(text="Hold")
        row.label(text="Note")
        layout.template_list("SM_UL_sheet", "", take, "frames", take, "sheet_index", rows=8)


class SM_PT_timelapse(Panel):
    bl_label = "Time-Lapse"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_parent_id = "SM_PT_take"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        take = context.scene.sm_take
        running = rt.timelapse is not None
        col = layout.column()
        col.enabled = not running
        col.prop(take, "timelapse_interval")
        col.prop(take, "timelapse_count")
        layout.operator("stopmotion.timelapse", icon='TIME', depress=running,
                        text="Stop Time-Lapse" if running else "Start Time-Lapse")
        if running:
            layout.label(text="%d frames captured" % rt.timelapse["captured"])
        elif rt.timelapse_error:
            layout.label(text=rt.timelapse_error, icon='ERROR')


classes = (
    SMFrame,
    SMDeletedFrame,
    SMTake,
    SM_OT_capture,
    SM_OT_reshoot,
    SM_OT_delete,
    SM_OT_restore,
    SM_OT_scan,
    SM_OT_import_images,
    SM_OT_timelapse,
    SM_UL_sheet,
    SM_PT_take,
    SM_PT_timelapse,
    SM_PT_sheet,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sm_take = PointerProperty(type=SMTake)
    bpy.app.handlers.frame_change_post.append(on_frame_change)
    bpy.app.handlers.load_post.append(on_load)
    bpy.app.timers.register(load_pending, first_interval=LOAD_INTERVAL, persistent=True)


def unregister():
    stop_timelapse()
    bpy.app.handlers.load_post.remove(on_load)
    bpy.app.handlers.frame_change_post.remove(on_frame_change)
    if bpy.app.timers.is_registered(load_pending):
        bpy.app.timers.unregister(load_pending)
    rt.arrays.clear()
    rt.pending.clear()
    del bpy.types.Scene.sm_take
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
