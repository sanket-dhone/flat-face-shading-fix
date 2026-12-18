# Flat Face Shading Fix - one-click repair of blotchy flat faces on STEP / CAD imports.
# Author: Sanket Dhone
# SPDX-License-Identifier: GPL-3.0-or-later

if "bpy" in locals():
    import importlib
    importlib.reload(core)
    importlib.reload(props)
    importlib.reload(ops)
    importlib.reload(ui)
else:
    from . import core, props, ops, ui

import bpy  # noqa: E402,F401

_modules = (props, ops, ui)


def register():
    for m in _modules:
        m.register()


def unregister():
    for m in reversed(_modules):
        m.unregister()
