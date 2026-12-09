# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""Baked light for Vietcong levels (experimental): Cycles works the light out, the game shows it through
PteroMat's lightmap slot.

    from vietcong_bes.lightmap import bake_lightmaps, BakeSettings, read_sector_light
    sector = read_sector_light(r'...\\Levels\\mylevel\\mylevel.sco')       # the level's own sky and sun
    bake_lightmaps([house], r'...\\Levels\\mylevel\\tex', sector)

bake.py says how it works; geometry.py cleans a model up first (cracks, buried faces); dxt1.py writes the .dds.
Nothing runs unless the 'BES Lightmaps (Experimental)' panel's buttons (Properties > Render) are used.
"""
from .bake import BakeSettings, BakeResult, bake_lightmaps, UV_NAME
from .sector import NEW_SCENE, read_sector_light, engine_light
from . import geometry, dxt1, ui

register = ui.register
unregister = ui.unregister
