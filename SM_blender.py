bl_info = {
    "name": "Stop Motion",
    "description": "A script that enables stop motion for Blender",
    "author": "Darius Blaszyk",
    "version": (0, 0, 2),
    "blender": (4, 2, 0),
    "location": "Image Editor > Sidebar (N) > Stop Motion",
    "warning": "", # used for warning icon and text in addons panel
    "doc_url": "https://github.com/daar/Stop-Motion-Blender/wiki",
    "tracker_url": "",
    "category": "Animation"
}

import bpy
import os
import subprocess
import tempfile
import threading

from bpy.props import (StringProperty,
                       PointerProperty,
                       )
from bpy.types import (Panel,
                       Operator,
                       PropertyGroup,
                       )

PREVIEW_FILE = os.path.join(tempfile.gettempdir(), 'SMResult.jpg')
PREVIEW_INTERVAL = 1.0

AutoRefresh = False

#only one ffmpeg process can have the camera open at a time
camera_lock = threading.Lock()
preview_thread = None

def capture_frame(device, fname):
    """Run ffmpeg from the commandline to grab a single frame.
    Returns an error message, or None when the frame was captured."""
    print("capture frame")
    cmd = ["ffmpeg", "-loglevel", "error", "-y",
           "-f", "video4linux2", "-i", device,
           "-ss", "0:0:1", "-frames", "1", fname]
    try:
        with camera_lock:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return "ffmpeg was not found, please install it"
    except subprocess.TimeoutExpired:
        return "ffmpeg timed out while capturing from " + device
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        return lines[-1] if lines else "ffmpeg failed capturing from " + device
    return None

def preview_image():
    """Return the preview image datablock (if the preview file exists)"""
    if not os.path.exists(PREVIEW_FILE):
        return None
    return bpy.data.images.load(PREVIEW_FILE, check_existing=True)

def redraw_image_editors():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'IMAGE_EDITOR':
                area.tag_redraw()

def refresh_preview():
    """Timer callback (runs in the main thread). The capture itself is done
    in a background thread so the interface does not freeze."""
    global preview_thread

    if not AutoRefresh:
        return None

    if preview_thread is None or not preview_thread.is_alive():
        #update the image in the Image Editor with the last captured frame
        image = preview_image()
        if image is not None:
            image.reload()
            redraw_image_editors()

        #capture a new frame
        device = bpy.context.scene.my_tool.SMB_device
        preview_thread = threading.Thread(target=capture_frame, args=(device, PREVIEW_FILE), daemon=True)
        preview_thread.start()

    return PREVIEW_INTERVAL

def stop_preview():
    global AutoRefresh
    AutoRefresh = False
    if bpy.app.timers.is_registered(refresh_preview):
        bpy.app.timers.unregister(refresh_preview)

class SMB_OT_connect_camera(Operator):
    """Connect to the camera and show an auto refreshing preview"""
    bl_idname = "object.sm_connect_camera"
    bl_label = "Connect camera"

    def execute(self, context):
        global AutoRefresh

        if AutoRefresh:
            print("disconnect camera")
            stop_preview()
            return {'FINISHED'}

        print("connect camera")

        #capture a first frame, so there is something to show
        error = capture_frame(context.scene.my_tool.SMB_device, PREVIEW_FILE)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}

        #show the preview in the Image Editor
        image = preview_image()
        image.reload()
        space = context.space_data
        if space is not None and space.type == 'IMAGE_EDITOR':
            space.image = image

        AutoRefresh = True
        bpy.app.timers.register(refresh_preview, first_interval=PREVIEW_INTERVAL)

        return {'FINISHED'}

class SMB_OT_capture_frame(Operator):
    """Capture a single frame from the active camera"""
    bl_idname = "object.sm_capture_frame"
    bl_label = "Capture frame"

    def execute(self, context):
        print("capture frame")
        scene = context.scene
        mytool = scene.my_tool
        print(mytool.SMB_output_directory)

        dir = bpy.path.abspath(mytool.SMB_output_directory)
        os.makedirs(dir, exist_ok=True)
        frame = scene.frame_current + 1
        fname = format(frame, '04d') + '.jpg'
        newfile_name = os.path.join(dir, fname)

        #capture a new frame
        error = capture_frame(mytool.SMB_device, newfile_name)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}

        #proceed to next frame
        scene.frame_current = frame

        #add the frame to the Video Sequence Editor
        sequence_editor = scene.sequence_editor_create()
        sequence_editor.strips.new_image(name=fname, filepath=newfile_name, channel=1, frame_start=frame)

        return {'FINISHED'}

# ------------------------------------------------------------------------
#    store properties in the active scene
# ------------------------------------------------------------------------

class MySettings(PropertyGroup):

    SMB_device: StringProperty(
        name="Device",
        description="Video device of the camera to capture from",
        maxlen=1024,
        default="/dev/video0"
        )

    SMB_output_directory: StringProperty(
        name="Output",
        description="Directory/name to save the grabbed frames to",
        maxlen=1024,
        subtype='DIR_PATH',
        default=tempfile.gettempdir() + os.sep
        )

# ------------------------------------------------------------------------
#    myTool in the image editor
# ------------------------------------------------------------------------

class SMB_PT_panel(Panel):
    bl_idname = "SMB_PT_panel"
    bl_label = "Stop Motion"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        mytool = scene.my_tool

        #video device of the camera
        layout.prop(mytool, "SMB_device", text="Device")

        #connect to the camera
        row = layout.row()
        col = row.column()
        col.operator("object.sm_connect_camera", icon="CAMERA_DATA",
                     text="Disconnect camera" if AutoRefresh else "Connect camera",
                     depress=AutoRefresh)

        #output folder for the screen captures
        layout.prop(mytool, "SMB_output_directory", text="Output dir")

        #capture a single frame from the camera
        row = layout.row()
        col = row.column()
        col.operator("object.sm_capture_frame", icon="RENDER_STILL")


# ------------------------------------------------------------------------
# register and unregister functions
# ------------------------------------------------------------------------

classes = (
    MySettings,
    SMB_OT_connect_camera,
    SMB_OT_capture_frame,
    SMB_PT_panel,
)

def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.my_tool = PointerProperty(type=MySettings)

def unregister():
    stop_preview()
    del bpy.types.Scene.my_tool
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

if __name__ == "__main__":
    register()
