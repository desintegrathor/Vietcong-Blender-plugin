# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STO Animation Events Writer

Writes Vietcong STO animation event files.
"""

import struct
from .sto_parser import STOAnimation, STOEvent


class STOWriter:
    """Writer for STO animation event files."""

    def __init__(self, anim: STOAnimation):
        """Initialize writer.

        Args:
            anim: Animation events data to write
        """
        self.anim = anim

    def write(self, filepath: str):
        """Write animation events to STO file.

        Args:
            filepath: Output file path
        """
        with open(filepath, 'wb') as f:
            self._write_to_file(f)

    def _write_to_file(self, f):
        """Write animation events to file object."""
        # Write header
        f.write(struct.pack('<I', self.anim.version))
        f.write(struct.pack('<I', len(self.anim.events)))

        # Write events (40-byte records, see sto_parser.py)
        for event in self.anim.events:
            name_bytes = event.name.encode('ascii', errors='replace')[:15]
            raw = event.name_raw
            if len(raw) == 16 and raw.split(b'\x00')[0] == name_bytes:
                f.write(raw)
            else:
                f.write(name_bytes.ljust(16, b'\x00'))
            f.write(struct.pack('<I', event.bone))
            f.write(struct.pack('<f', event.time))
            f.write(struct.pack('<4I', event.particle, event.char_event, event.word20, event.sound))


def write_sto_file(filepath: str, anim: STOAnimation):
    """Write an STO animation event file.

    Args:
        filepath: Output file path
        anim: Animation events data to write
    """
    writer = STOWriter(anim)
    writer.write(filepath)
