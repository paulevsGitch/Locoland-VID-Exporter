# SPDX-License-Identifier: MIT
bl_info = {
    "name": "Locoland VID Exporter",
    "author": "Romalu86",
    "version": (1, 4, 0),
    "blender": (5, 3, 0),
    "location": "View3D > Sidebar > Locoland VID",
    "description": "Export indexed and transparent sprites to the Locoland VID resource format.",
    "category": "Import-Export",
}

_registered_prop_cls = None
_classes = []


def register():
    import bpy
    from .properties import register_props
    from .operators import make_classes as make_operator_classes
    from .ui import make_classes as make_ui_classes

    global _registered_prop_cls, _classes
    _registered_prop_cls = register_props()
    from .properties import (
        register_fps_sync, register_rig_sync, register_shadow_preview_frame_handler,
    )
    register_fps_sync()
    register_rig_sync()
    register_shadow_preview_frame_handler()
    _classes = make_operator_classes() + make_ui_classes()
    for cls in _classes:
        bpy.utils.register_class(cls)


def unregister():
    import bpy
    from .properties import unregister_props
    global _registered_prop_cls, _classes
    for cls in reversed(_classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    _classes = []
    from .properties import (
        unregister_fps_sync, unregister_rig_sync, unregister_shadow_preview_frame_handler,
    )
    unregister_fps_sync()
    unregister_rig_sync()
    unregister_shadow_preview_frame_handler()
    if _registered_prop_cls is not None:
        unregister_props(_registered_prop_cls)
        _registered_prop_cls = None


if __name__ == "__main__":
    register()
