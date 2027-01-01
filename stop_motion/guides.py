"""Composition guides drawn over the view: grid, aspect ratio mask, safe
areas and centre cross. They are a viewing aid and never end up in the
captured frames."""

import bpy
import gpu
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, PointerProperty)
from bpy.types import Panel, PropertyGroup
from gpu_extras.batch import batch_for_shader

from . import liveview

ASPECTS = {'2.39': 2.39, '1.85': 1.85, '16:9': 16 / 9, '4:3': 4 / 3, '1:1': 1.0, '9:16': 9 / 16}


def redraw(self, context):
    liveview.tag_redraw()


class SMGuides(PropertyGroup):
    show_grid: BoolProperty(name="Grid", description="Show a grid over the view", update=redraw)
    grid_columns: IntProperty(name="Columns", default=3, min=1, max=32, update=redraw)
    grid_rows: IntProperty(name="Rows", default=3, min=1, max=32, update=redraw)
    show_center: BoolProperty(name="Centre Cross", description="Mark the centre of the picture",
                              update=redraw)
    show_safe: BoolProperty(name="Safe Areas", description="Show the action safe and title safe areas",
                            update=redraw)
    safe_action: FloatProperty(name="Action Safe", default=0.93, min=0.5, max=1.0,
                               subtype='FACTOR', update=redraw)
    safe_title: FloatProperty(name="Title Safe", default=0.9, min=0.5, max=1.0,
                              subtype='FACTOR', update=redraw)
    show_mask: BoolProperty(name="Aspect Mask", description="Darken what falls outside the "
                            "aspect ratio the film is framed for", update=redraw)
    mask_aspect: EnumProperty(
        name="Aspect", update=redraw, default='2.39',
        items=(('2.39', "2.39:1 Scope", ""), ('1.85', "1.85:1 Flat", ""), ('16:9', "16:9", ""),
               ('4:3', "4:3", ""), ('1:1', "1:1 Square", ""), ('9:16', "9:16 Vertical", ""),
               ('CUSTOM', "Custom", "")))
    mask_custom: FloatProperty(name="Ratio", description="Width divided by height",
                               default=2.0, min=0.1, max=10.0, update=redraw)
    mask_opacity: FloatProperty(name="Opacity", default=0.7, min=0.0, max=1.0,
                                subtype='FACTOR', update=redraw)
    color: FloatVectorProperty(name="Colour", subtype='COLOR', size=4, min=0.0, max=1.0,
                               default=(1.0, 1.0, 1.0, 0.6), update=redraw)


def mask_rect(rect, image_aspect, mask_aspect):
    """The part of `rect` (x0, y0, x1, y1) that has the mask aspect ratio."""
    x0, y0, x1, y1 = rect
    width, height = x1 - x0, y1 - y0
    if mask_aspect >= image_aspect:  # bars above and below
        visible = height * image_aspect / mask_aspect
        margin = (height - visible) / 2
        return x0, y0 + margin, x1, y1 - margin
    visible = width * mask_aspect / image_aspect
    margin = (width - visible) / 2
    return x0 + margin, y0, x1 - margin, y1


def inset(rect, factor):
    x0, y0, x1, y1 = rect
    dx, dy = (x1 - x0) * (1 - factor) / 2, (y1 - y0) * (1 - factor) / 2
    return x0 + dx, y0 + dy, x1 - dx, y1 - dy


def fill(rects, color):
    """Fill pixel rectangles with one colour."""
    positions = []
    for x0, y0, x1, y1 in rects:
        positions += [(x0, y0), (x1, y0), (x1, y1), (x0, y0), (x1, y1), (x0, y1)]
    if not positions:
        return
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    batch = batch_for_shader(shader, 'TRIS', {"pos": positions})
    gpu.state.blend_set('ALPHA')
    shader.bind()
    shader.uniform_float("color", color)
    batch.draw(shader)
    gpu.state.blend_set('NONE')


def vline(x, y0, y1, width=1):
    x = int(x)
    return (x, y0, x + width, y1)


def hline(y, x0, x1, width=1):
    y = int(y)
    return (x0, y, x1, y + width)


def outline(rect):
    x0, y0, x1, y1 = rect
    return [vline(x0, y0, y1), vline(x1 - 1, y0, y1), hline(y0, x0, x1), hline(y1 - 1, x0, x1)]


def draw_guides(context, rect):
    guides = context.scene.sm_guides
    space = context.space_data
    x0, y0, x1, y1 = rect
    width, height = x1 - x0, y1 - y0
    if width <= 0 or height <= 0:
        return
    frame = rect
    if guides.show_mask:
        image_width, image_height = space.image.size
        aspect = ASPECTS.get(guides.mask_aspect, guides.mask_custom)
        frame = mask_rect(rect, image_width / max(1, image_height), aspect)
        fx0, fy0, fx1, fy1 = frame
        # the editor blends in linear light; the opacity is meant as seen on screen
        fill([(x0, y0, x1, fy0), (x0, fy1, x1, y1), (x0, fy0, fx0, fy1), (fx1, fy0, x1, fy1)],
             (0.0, 0.0, 0.0, 1.0 - (1.0 - guides.mask_opacity) ** 2.2))
    fx0, fy0, fx1, fy1 = frame
    lines = []
    if guides.show_grid:
        for column in range(1, guides.grid_columns):
            lines.append(vline(fx0 + (fx1 - fx0) * column / guides.grid_columns, fy0, fy1))
        for row in range(1, guides.grid_rows):
            lines.append(hline(fy0 + (fy1 - fy0) * row / guides.grid_rows, fx0, fx1))
    if guides.show_safe:
        lines += outline(inset(frame, guides.safe_action))
        lines += outline(inset(frame, guides.safe_title))
    if guides.show_center:
        cx, cy = (fx0 + fx1) / 2, (fy0 + fy1) / 2
        arm = min(fx1 - fx0, fy1 - fy0) * 0.04
        lines += [vline(cx, cy - arm, cy + arm), hline(cy, cx - arm, cx + arm)]
    fill(lines, tuple(guides.color))


class SM_PT_guides(Panel):
    bl_label = "Guides"
    bl_category = "Stop Motion"
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        guides = context.scene.sm_guides

        col = layout.column()
        col.prop(guides, "show_mask")
        sub = col.column()
        sub.active = guides.show_mask
        sub.prop(guides, "mask_aspect")
        if guides.mask_aspect == 'CUSTOM':
            sub.prop(guides, "mask_custom")
        sub.prop(guides, "mask_opacity", slider=True)

        col = layout.column()
        col.prop(guides, "show_grid")
        sub = col.column(align=True)
        sub.active = guides.show_grid
        sub.prop(guides, "grid_columns")
        sub.prop(guides, "grid_rows")

        col = layout.column()
        col.prop(guides, "show_safe")
        sub = col.column(align=True)
        sub.active = guides.show_safe
        sub.prop(guides, "safe_action", slider=True)
        sub.prop(guides, "safe_title", slider=True)

        col = layout.column()
        col.prop(guides, "show_center")
        col.prop(guides, "color")


classes = (SMGuides, SM_PT_guides)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.sm_guides = PointerProperty(type=SMGuides)
    liveview.rt.overlays.insert(0, draw_guides)  # below the status text


def unregister():
    liveview.rt.overlays.remove(draw_guides)
    del bpy.types.Scene.sm_guides
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
