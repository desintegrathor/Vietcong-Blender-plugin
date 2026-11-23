"""Load the bpy-free parts of vietcong_bes without Blender.

The package __init__ imports bpy, so a bare package module is registered
first and only the core/utils subpackages are imported from disk.
"""

import os
import sys
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_DIR = os.path.join(REPO, 'vietcong_bes')
ASSETS = os.path.join(REPO, 'tests')  # original game files, never committed

if 'vietcong_bes' not in sys.modules:
    pkg = types.ModuleType('vietcong_bes')
    pkg.__path__ = [PKG_DIR]
    sys.modules['vietcong_bes'] = pkg

import vietcong_bes.core  # noqa: E402,F401


def asset(*parts):
    """Return the path of a test asset or None when it is not present."""
    path = os.path.join(ASSETS, *parts)
    return path if os.path.exists(path) else None


BAHNAR = asset('CHARACTERS', 'CCP_T01(BAHNAR)', 'CCP_T01(BAHNAR).BES')
ANIMS = asset('CHARACTERS', 'ANIMS')
ARROYO = asset('ARROYO.BES')
