"""Camera controls (exposure, focus, white balance, ...) of V4L2 cameras,
set through v4l2-ctl. The values are stored in the scene and put back on
the camera when it is connected again."""

import re
import shutil
import subprocess

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, IntProperty,
                       StringProperty)
from bpy.types import Operator, Panel, PropertyGroup

from . import liveview

CONTROL_LINE = re.compile(r"^\s*(\w+)\s+0x[0-9a-f]+\s+\((\w+)\)\s*:\s*(.*)$")
MENU_LINE = re.compile(r"^\s+(\d+): (.*)$")


class Runtime:
    applying = False
    enum_cache = {}


rt = Runtime


def parse_controls(text):
    """Parse the output of `v4l2-ctl --list-ctrls-menus` into a list of dicts
    with name, kind, min, max, step, default, value, inactive and menu."""
    controls = []
    for line in text.splitlines():
        match = CONTROL_LINE.match(line)
        if match:
            name, kind, rest = match.groups()
            if kind not in {"int", "bool", "menu", "intmenu"}:
                continue
            flags = ""
            if "flags=" in rest:
                rest, flags = rest.split("flags=", 1)
            fields = dict(re.findall(r"(\w+)=(-?\d+)", rest))
            controls.append({
                "name": name,
                "kind": "menu" if kind == "intmenu" else kind,
                "min": int(fields.get("min", 0)),
                "max": int(fields.get("max", 1)),
                "step": int(fields.get("step", 1)),
                "default": int(fields.get("default", 0)),
                "value": int(fields.get("value", 0)),
                "inactive": "inactive" in flags,
                "menu": [],
            })
            continue
        match = MENU_LINE.match(line)
        if match and controls and controls[-1]["kind"] == "menu":
            label = match.group(2).split(" (")[0].strip()
            controls[-1]["menu"].append((int(match.group(1)), label))
    return controls


def run_v4l2(device, *arguments):
    """Returns (output, error message or None)."""
    if not shutil.which("v4l2-ctl"):
        return "", "v4l2-ctl was not found, please install v4l-utils"
    try:
        result = subprocess.run(["v4l2-ctl", "-d", device] + list(arguments),
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        return "", str(error)
    if result.returncode != 0:
        return result.stdout, result.stderr.strip() or "v4l2-ctl failed"
    return result.stdout, None


def read_device(device):
    output, error = run_v4l2(device, "--list-ctrls-menus")
    return ([] if error else parse_controls(output)), error


def control_value(control):
    if control.kind == "bool":
        return int(control.on)
    if control.kind == "menu":
        return int(control.choice) if control.choice else control.value
    return control.value


def apply_control(self, context):
    """Property update: send the new value to the camera."""
    if rt.applying:
        return
    scene = self.id_data
    settings = scene.sm_camera
    if self.kind == "int":
        clamped = max(self.minimum, min(self.maximum, self.value))
        if clamped != self.value:
            self.value = clamped  # comes back here with the clamped value
            return
    else:
        rt.applying = True
        try:
            self.value = control_value(self)
        finally:
            rt.applying = False
    _output, error = run_v4l2(settings.device, "--set-ctrl", "%s=%d" % (self.name, self.value))
    scene.sm_controls_error = error or ""
    # one control can switch others on or off (auto exposure, auto focus)
    refresh_flags(scene)


def menu_items(self, context):
    items = []
    for line in self.menu.split("\n"):
        if line:
            number, label = line.split("\t", 1)
            items.append((number, label, ""))
    if not items:
        items = [("0", "-", "")]
    rt.enum_cache[self.name] = items
    return items


class SMControl(PropertyGroup):
    # `name` is the V4L2 control name
    kind: StringProperty()
    minimum: IntProperty()
    maximum: IntProperty()
    default: IntProperty()
    inactive: BoolProperty()
    menu: StringProperty()
    value: IntProperty(name="Value", update=apply_control)
    on: BoolProperty(name="On", update=apply_control)
    choice: EnumProperty(name="Choice", items=menu_items, update=apply_control)


def fill(control, data):
    control.kind = data["kind"]
    control.minimum = data["min"]
    control.maximum = data["max"]
    control.default = data["default"]
    control.inactive = data["inactive"]
    control.menu = "\n".join("%d\t%s" % item for item in data["menu"])
    control.value = data["value"]
    if data["kind"] == "bool":
        control.on = bool(data["value"])
    elif data["kind"] == "menu" and any(number == data["value"] for number, _l in data["menu"]):
        control.choice = str(data["value"])


def refresh_flags(scene):
    settings = scene.sm_camera
    found, _error = read_device(settings.device)
    flags = {data["name"]: data["inactive"] for data in found}
    for control in scene.sm_controls:
        control.inactive = flags.get(control.name, control.inactive)


def sync_controls(scene, found, restore):
    """Update the controls stored in the scene from what the camera reports.
    With `restore` the values stored in the scene win and are returned as a
    list of (name, value) that must be sent to the camera."""
    settings = scene.sm_camera
    stored = {control.name: control_value(control) for control in scene.sm_controls}
    to_apply = []
    rt.applying = True
    try:
        scene.sm_controls.clear()
        for data in found:
            wanted = stored.get(data["name"])
            if restore and wanted is not None and wanted != data["value"] \
                    and data["min"] <= wanted <= data["max"]:
                to_apply.append((data["name"], wanted))
                data = dict(data, value=wanted)
            control = scene.sm_controls.add()
            control.name = data["name"]
            fill(control, data)
    finally:
        rt.applying = False
    return to_apply


def load_controls(scene, restore=False):
    """Read the controls of the camera. Returns an error message or None."""
    settings = scene.sm_camera
    if settings.source != 'V4L2' or settings.device == 'NONE':
        scene.sm_controls.clear()
        return None
    found, error = read_device(settings.device)
    if error:
        scene.sm_controls_error = error
        return error
    to_apply = sync_controls(scene, found, restore)
    # automatic modes first, the values they govern after
    for name, value in sorted(to_apply, key=lambda item: "auto" not in item[0]):
        run_v4l2(settings.device, "--set-ctrl", "%s=%d" % (name, value))
    if to_apply:
        refresh_flags(scene)
    scene.sm_controls_error = ""
    return None


class SM_OT_controls_refresh(Operator):
    """Read the current settings from the camera"""
    bl_idname = "stopmotion.controls_refresh"
    bl_label = "Read Camera Settings"

    def execute(self, context):
        error = load_controls(context.scene)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


class SM_OT_controls_reset(Operator):
    """Set every camera setting back to its default"""
    bl_idname = "stopmotion.controls_reset"
    bl_label = "Reset Camera Settings"

    def execute(self, context):
        scene = context.scene
        settings = scene.sm_camera
        ordered = sorted(scene.sm_controls, key=lambda control: "auto" not in control.name)
        for control in ordered:
            run_v4l2(settings.device, "--set-ctrl", "%s=%d" % (control.name, control.default))
        load_controls(scene)
        return {'FINISHED'}


def pretty(name):
    return name.replace("_", " ").capitalize()


class SM_PT_controls(Panel):
    bl_label = "Camera Settings"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_parent_id = "SM_PT_camera"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return context.scene.sm_camera.source == 'V4L2'

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        scene = context.scene
        row = layout.row(align=True)
        row.operator("stopmotion.controls_refresh", text="Read", icon='FILE_REFRESH')
        row.operator("stopmotion.controls_reset", text="Defaults", icon='LOOP_BACK')
        if scene.sm_controls_error:
            layout.label(text=scene.sm_controls_error, icon='ERROR')
        col = layout.column()
        for control in scene.sm_controls:
            row = col.row()
            row.enabled = not control.inactive
            if control.kind == "bool":
                row.prop(control, "on", text=pretty(control.name))
            elif control.kind == "menu":
                row.prop(control, "choice", text=pretty(control.name))
            else:
                row.prop(control, "value", text="%s (%d to %d)" % (
                    pretty(control.name), control.minimum, control.maximum))


def on_connect(context):
    load_controls(context.scene, restore=True)


classes = (SMControl, SM_OT_controls_refresh, SM_OT_controls_reset, SM_PT_controls)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sm_controls = CollectionProperty(type=SMControl)
    bpy.types.Scene.sm_controls_error = StringProperty()
    liveview.rt.connect_hooks.append(on_connect)


def unregister():
    liveview.rt.connect_hooks.remove(on_connect)
    del bpy.types.Scene.sm_controls_error
    del bpy.types.Scene.sm_controls
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
