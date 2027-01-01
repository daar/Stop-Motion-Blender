bl_info = {
    "name": "Stop Motion",
    "description": "Stop motion animation tools: live view, onion skinning, frame capture and review",
    "author": "Darius Blaszyk",
    "version": (0, 1, 0),
    "blender": (5, 0, 0),
    "location": "Image Editor > Sidebar (N) > Stop Motion",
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
