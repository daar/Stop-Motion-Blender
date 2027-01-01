"""2D sketching. Quick sketches (motion paths, marks, arcs) are drawn
straight over the live view and stored as Blender annotations, one sketch
per frame. Real drawings are made with a Grease Pencil object in front of
the 3D camera, with the take behind it, and can be rendered over the take.

Blender draws annotations in the Image Editor before add-ons get to draw,
so they would sit hidden under the live picture. That is why the sketches
are drawn again here, on top, and why sketching has its own tool: a stroke
made with Blender's annotate tool only shows once it is finished."""

import bpy
import gpu
from bpy.props import EnumProperty
from gpu_extras.batch import batch_for_shader
from bpy.types import Operator, Panel

from . import liveview

SKETCH_NAME = "Stop Motion Sketch"
DRAWING_NAME = "Stop Motion Drawing"
INK_NAME = "Stop Motion Ink"
ERASE_RADIUS = 14  # pixels


class Runtime:
    tool = None  # the sketch tool in use, while sketching


rt = Runtime


def find_space(context):
    """The Image Editor showing the stop motion view."""
    space = context.space_data
    if space is not None and space.type == 'IMAGE_EDITOR':
        return space
    for area in context.screen.areas:
        if area.type == 'IMAGE_EDITOR':
            return area.spaces.active
    return None


def sketch_layer(space, create=True):
    """The annotation layer sketched on, made when needed."""
    annotation = space.annotation
    if annotation is None:
        if not create:
            return None
        annotation = bpy.data.annotations.get(SKETCH_NAME) or bpy.data.annotations.new(SKETCH_NAME)
        space.annotation = annotation
    layers = annotation.layers
    layer = layers[layers.active_index] if 0 <= layers.active_index < len(layers) else None
    if layer is None and create:
        layer = annotation.layers.new("Sketch", set_active=True)
        layer.color = (1.0, 0.35, 0.1)
        layer.thickness = 3
    space.show_annotation = True
    return layer


def frame_at(layer, number, create=False):
    """The sketch shown on timeline frame `number`: the one drawn on that
    frame or else the latest one before it."""
    best = None
    for frame in layer.frames:
        if frame.frame_number == number:
            return frame
        if frame.frame_number < number and (best is None or frame.frame_number > best.frame_number):
            best = frame
    if create:
        return layer.frames.new(number)
    return best


def neighbours(layer, number):
    before = [f for f in layer.frames if f.frame_number < number]
    after = [f for f in layer.frames if f.frame_number > number]
    shown = frame_at(layer, number)
    before = [f for f in before if f != shown]
    return (max(before, key=lambda f: f.frame_number) if before else None,
            min(after, key=lambda f: f.frame_number) if after else None)


def draw_strokes(context, frame, color, thickness):
    view2d = context.region.view2d
    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    shader.bind()
    shader.uniform_float("viewportSize", (context.region.width, context.region.height))
    shader.uniform_float("lineWidth", thickness)
    shader.uniform_float("color", color)
    for stroke in frame.strokes:
        if stroke.display_mode != '2DSPACE' or len(stroke.points) < 2:
            continue
        points = [(*view2d.view_to_region(p.co[0], p.co[1], clip=False), 0.0)
                  for p in stroke.points]
        batch_for_shader(shader, 'LINE_STRIP', {"pos": points}).draw(shader)


def draw_sketch(context, rect):
    """Overlay: the sketches of the shown frame, on top of the picture."""
    space = context.space_data
    annotation = space.annotation
    if annotation is None or not space.show_annotation:
        return
    number = context.scene.frame_current
    gpu.state.blend_set('ALPHA')
    for layer in annotation.layers:
        if layer.annotation_hide:
            continue
        opacity = layer.annotation_opacity
        if layer.use_annotation_onion_skinning:
            for neighbour in neighbours(layer, number):
                if neighbour is not None:
                    draw_strokes(context, neighbour, (*layer.color, opacity * 0.3), layer.thickness)
        frame = frame_at(layer, number)
        if frame is not None:
            draw_strokes(context, frame, (*layer.color, opacity), layer.thickness)
    gpu.state.blend_set('NONE')


class SM_OT_sketch(Operator):
    """Sketch over the view: motion paths, arcs, marks for the next pose. Drag to draw, Esc or right click when done. A sketch belongs to the frame it is drawn on and stays visible until a later frame has its own"""
    bl_idname = "stopmotion.sketch"
    bl_label = "Sketch"

    tool: EnumProperty(items=(('DRAW', "Draw", "Draw freehand"), ('LINE', "Line", "Draw straight lines"),
                              ('ERASE', "Erase", "Remove the strokes under the cursor")))

    @classmethod
    def poll(cls, context):
        return find_space(context) is not None

    def execute(self, context):  # without a mouse: only make sure there is a sketch layer
        sketch_layer(find_space(context))
        return {'FINISHED'}

    def invoke(self, context, event):
        if context.space_data is None or context.space_data.type != 'IMAGE_EDITOR':
            return self.execute(context)
        if rt.tool is not None:  # switch the tool of the running session
            rt.tool = self.tool
            context.area.tag_redraw()
            return {'FINISHED'}
        self.layer = sketch_layer(context.space_data)
        self.area = context.area
        self.region = next(r for r in context.area.regions if r.type == 'WINDOW')
        self.stroke = None
        self.pressed = False
        self.last = None
        rt.tool = self.tool
        context.workspace.status_text_set(
            "Sketching: drag to draw, Esc or right click when done")
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def finish(self, context):
        self.end_stroke()
        rt.tool = None
        context.workspace.status_text_set(None)
        self.area.tag_redraw()
        return {'FINISHED'}

    def position(self, event):
        """Mouse position in region pixels, or None when outside the picture area."""
        x, y = event.mouse_x - self.region.x, event.mouse_y - self.region.y
        if 0 <= x < self.region.width and 0 <= y < self.region.height:
            return x, y
        return None

    def end_stroke(self):
        if self.stroke is not None and len(self.stroke.points) < 2:
            frame = frame_at(self.layer, bpy.context.scene.frame_current)
            if frame is not None:
                frame.strokes.remove(self.stroke)
        self.stroke = None
        self.pressed = False

    def add_point(self, x, y):
        view = self.region.view2d.region_to_view(x, y)
        self.stroke.points.add(1)
        self.stroke.points[-1].co = (view[0], view[1], 0.0)

    def erase(self, context, x, y):
        frame = frame_at(self.layer, context.scene.frame_current)
        if frame is None:
            return
        view2d = self.region.view2d
        for stroke in list(frame.strokes):
            for point in stroke.points:
                px, py = view2d.view_to_region(point.co[0], point.co[1], clip=False)
                if abs(px - x) <= ERASE_RADIUS and abs(py - y) <= ERASE_RADIUS:
                    frame.strokes.remove(stroke)
                    break

    def modal(self, context, event):
        if rt.tool is None:  # ended from outside (add-on disabled)
            return {'FINISHED'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self.finish(context)
        position = self.position(event)
        if event.type == 'LEFTMOUSE':
            if event.value == 'PRESS':
                if position is None:  # a click elsewhere: a panel button for instance
                    return {'PASS_THROUGH'}
                self.pressed = True
                if rt.tool == 'ERASE':
                    self.erase(context, *position)
                else:
                    frame = frame_at(self.layer, context.scene.frame_current)
                    if frame is None or frame.frame_number != context.scene.frame_current:
                        frame = self.layer.frames.new(context.scene.frame_current)
                    self.stroke = frame.strokes.new()
                    self.stroke.display_mode = '2DSPACE'
                    self.add_point(*position)
                    self.last = position
                self.area.tag_redraw()
                return {'RUNNING_MODAL'}
            if event.value == 'RELEASE' and self.pressed:
                self.end_stroke()
                self.area.tag_redraw()
                return {'RUNNING_MODAL'}
            return {'PASS_THROUGH'}
        if event.type == 'MOUSEMOVE' and self.pressed and position is not None:
            if rt.tool == 'ERASE':
                self.erase(context, *position)
            elif self.stroke is not None:
                if rt.tool == 'LINE':
                    if len(self.stroke.points) < 2:
                        self.add_point(*position)
                    view = self.region.view2d.region_to_view(*position)
                    self.stroke.points[1].co = (view[0], view[1], 0.0)
                elif abs(position[0] - self.last[0]) + abs(position[1] - self.last[1]) >= 2:
                    self.add_point(*position)
                    self.last = position
            self.area.tag_redraw()
            return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}  # keypad shortcuts, zooming and panning keep working


class SM_OT_sketch_clear(Operator):
    """Remove the sketch"""
    bl_idname = "stopmotion.sketch_clear"
    bl_label = "Clear Sketch"

    scope: EnumProperty(items=(('FRAME', "This Frame", "Remove the sketch shown now"),
                               ('ALL', "All Frames", "Remove the sketches of every frame")))

    @classmethod
    def poll(cls, context):
        space = find_space(context)
        return space is not None and sketch_layer(space, create=False) is not None

    def execute(self, context):
        layer = sketch_layer(find_space(context), create=False)
        if self.scope == 'ALL':
            for frame in list(layer.frames):
                layer.frames.remove(frame)
        else:
            frame = frame_at(layer, context.scene.frame_current)
            if frame is not None:
                layer.frames.remove(frame)
        liveview.tag_redraw()
        return {'FINISHED'}


class SM_OT_grease_pencil(Operator):
    """Set up drawing with Grease Pencil: the take goes behind the 3D camera and a Grease Pencil object is placed in front of it. Draw in a 3D viewport looking through the camera; the drawings animate on the timeline of the take and can be rendered over it"""
    bl_idname = "stopmotion.grease_pencil"
    bl_label = "Draw With Grease Pencil"

    @classmethod
    def poll(cls, context):
        return len(context.scene.sm_take.frames) > 0

    def execute(self, context):
        scene = context.scene
        if bpy.ops.stopmotion.camera_background() != {'FINISHED'}:
            return {'CANCELLED'}
        camera = scene.camera
        drawing = bpy.data.objects.get(DRAWING_NAME)
        if drawing is None or drawing.type != 'GREASEPENCIL':
            data = bpy.data.grease_pencils.new(DRAWING_NAME)
            data.layers.new("Lines")
            ink = bpy.data.materials.get(INK_NAME)
            if ink is None:
                ink = bpy.data.materials.new(INK_NAME)
                bpy.data.materials.create_gpencil_data(ink)
                ink.grease_pencil.color = (0.02, 0.02, 0.02, 1.0)
            data.materials.append(ink)
            drawing = bpy.data.objects.new(DRAWING_NAME, data)
            scene.collection.objects.link(drawing)
        # a sheet of paper held in front of the lens
        drawing.parent = camera
        drawing.location = (0.0, 0.0, -5.0)
        drawing.rotation_euler = (0.0, 0.0, 0.0)
        settings = scene.tool_settings
        settings.gpencil_stroke_placement_view3d = 'ORIGIN'
        settings.gpencil_sculpt.lock_axis = 'VIEW'
        # every frame of the take gets its own drawing: drawing on a frame
        # without one makes a new, empty one (Blender refuses to draw otherwise)
        settings.use_keyframe_insert_auto = True
        for layer in drawing.data.layers:
            if len(layer.frames) == 0:
                layer.frames.new(scene.frame_current)
        for obj in context.view_layer.objects:
            obj.select_set(obj == drawing)
        context.view_layer.objects.active = drawing
        viewports = 0
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                area.spaces.active.region_3d.view_perspective = 'CAMERA'
                region = next((r for r in area.regions if r.type == 'WINDOW'), None)
                try:
                    with context.temp_override(area=area, region=region):
                        bpy.ops.object.mode_set(mode='PAINT_GREASE_PENCIL')
                except (RuntimeError, TypeError):
                    pass
                viewports += 1
        if viewports == 0:
            self.report({'INFO'}, "Open a 3D Viewport, look through the camera (keypad 0) "
                        "and switch to Draw mode")
        return {'FINISHED'}


class SM_PT_sketch(Panel):
    bl_label = "Sketch"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        space = context.space_data
        row = layout.row(align=True)
        row.operator("stopmotion.sketch", text="Draw", icon='GREASEPENCIL',
                     depress=rt.tool == 'DRAW').tool = 'DRAW'
        row.operator("stopmotion.sketch", text="Line", icon='IPO_LINEAR',
                     depress=rt.tool == 'LINE').tool = 'LINE'
        row.operator("stopmotion.sketch", text="Erase", icon='X',
                     depress=rt.tool == 'ERASE').tool = 'ERASE'
        if rt.tool is not None:
            layout.label(text="Esc or right click when done", icon='INFO')
        layer = sketch_layer(space, create=False) if space.annotation else None
        if layer is not None:
            layout.use_property_split = True
            layout.use_property_decorate = False
            col = layout.column()
            col.prop(space, "show_annotation", text="Show Sketch")
            col.prop(layer, "color", text="Colour")
            col.prop(layer, "thickness")
            col.prop(layer, "annotation_opacity", text="Opacity", slider=True)
            col.prop(layer, "use_annotation_onion_skinning", text="Show Neighbouring Sketches")
            if layer.use_annotation_onion_skinning:
                sub = col.column(align=True)
                sub.prop(layer, "annotation_onion_before_range", text="Before")
                sub.prop(layer, "annotation_onion_after_range", text="After")
            row = layout.row(align=True)
            row.operator("stopmotion.sketch_clear", text="Clear Frame").scope = 'FRAME'
            row.operator("stopmotion.sketch_clear", text="Clear All").scope = 'ALL'
        layout.separator()
        layout.operator("stopmotion.grease_pencil", icon='OUTLINER_OB_GREASEPENCIL')


classes = (SM_OT_sketch, SM_OT_sketch_clear, SM_OT_grease_pencil, SM_PT_sketch)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    liveview.rt.overlays.insert(0, draw_sketch)  # under the guides and the status text


def unregister():
    rt.tool = None
    liveview.rt.overlays.remove(draw_sketch)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
