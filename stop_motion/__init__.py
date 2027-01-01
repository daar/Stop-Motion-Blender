bl_info = {
    "name": "Stop Motion",
    "description": "Shoot stop motion animation: live view, onion skin, capture, review, 3D draft, sound, export",
    "author": "Darius Blaszyk",
    "version": (1, 0, 0),
    "blender": (5, 0, 0),
    "location": "Image Editor and 3D Viewport > Sidebar (N) > Stop Motion",
    "warning": "",
    "doc_url": "https://github.com/daar/Stop-Motion-Blender/wiki",
    "tracker_url": "https://github.com/daar/Stop-Motion-Blender/issues",
    "category": "Animation"
}

if "bpy" in locals():
    import importlib
    for module in modules:
        importlib.reload(module)
else:
    from . import feed, liveview, take, view, guides, controls, export, integrate, sketch, hires, draft
    modules = (feed, liveview, take, view, guides, controls, export, integrate, sketch, hires, draft)

import bpy


def register():
    for module in modules:
        if hasattr(module, "register"):
            module.register()


def unregister():
    for module in reversed(modules):
        if hasattr(module, "unregister"):
            module.unregister()
