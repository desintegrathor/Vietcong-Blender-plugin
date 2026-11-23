# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
STO Animation Events Parser

Parses Vietcong STO animation event files.

STO Format Structure (game.dll c_ED_ANM_stg::LoadEvents 0x10085ff0; taken from
the ported, not byte-matched, reconstruction - unproven, see report):
- Header (8 bytes):
  - Version: uint32 (must be 1)
  - Entry count: uint32

- Event entries (40 bytes each):
  - +0x00 Name: 16 bytes (null-terminated ASCII string)
  - +0x10 Bone: uint32 (remapped by game.dll 0x10085fc0, bone i -> i + 1)
  - +0x14 Time: float (event time in seconds)
  - +0x18 Particle id (PTC_Create_Static)
  - +0x1C Character event id (COM_ColMat_GetCharEvent)
  - +0x20 uint32 (not read by the event pass)
  - +0x24 Sound id (SNDS_PlaySound)

Common event names (Czech):
- PravaNoha/LevaNoha: Right/left foot (footstep sounds)
- Susteni: Rustling/shuffling sound
- dopad/doskok: Impact/landing
- odraz: Push-off
- noha: Foot
- ruka/RUKA: Hand
- KOLENO: Knee
"""

import struct
from dataclasses import dataclass, field
from typing import List, Tuple, Optional
from ..utils.binary_utils import BinaryReader


@dataclass
class STOEvent:
    """Animation event (40-byte record)."""
    name: str
    time: float  # Event time in seconds
    bone: int = 0
    particle: int = 0
    char_event: int = 0
    word20: int = 0
    sound: int = 0
    # The 16 name bytes as stored (bytes after the terminator are kept so an
    # unchanged event is written back byte for byte)
    name_raw: bytes = b''

    @property
    def data(self) -> Tuple[int, int, int, int]:
        """Legacy view of the four words after the time."""
        return (self.particle, self.char_event, self.word20, self.sound)


@dataclass
class STOAnimation:
    """Parsed STO animation events."""
    filename: str = ''
    version: int = 0
    events: List[STOEvent] = field(default_factory=list)


class STOParser:
    """Parser for STO animation event files."""

    def __init__(self, filepath: str):
        self.filepath = filepath
        self._reader: Optional[BinaryReader] = None

    def parse(self) -> STOAnimation:
        """Parse STO file and return animation events."""
        self._reader = BinaryReader(self.filepath)

        try:
            anim = STOAnimation(filename=self.filepath)

            # Read header
            anim.version = self._reader.read_uint32()
            entry_count = self._reader.read_uint32()

            # Read events
            for _ in range(entry_count):
                raw = self._reader.read(40)
                if len(raw) < 40:
                    break
                name_raw = raw[:16]
                name = name_raw.split(b'\x00')[0].decode('ascii', errors='replace')
                bone, = struct.unpack_from('<I', raw, 0x10)
                time, = struct.unpack_from('<f', raw, 0x14)
                particle, char_event, word20, sound = struct.unpack_from('<4I', raw, 0x18)

                anim.events.append(STOEvent(
                    name=name, time=time, bone=bone, particle=particle,
                    char_event=char_event, word20=word20, sound=sound,
                    name_raw=name_raw,
                ))

            return anim

        finally:
            self._reader.close()


def read_sto_file(filepath: str) -> STOAnimation:
    """Read and parse an STO animation event file.

    Args:
        filepath: Path to STO file

    Returns:
        Parsed STOAnimation object
    """
    parser = STOParser(filepath)
    return parser.parse()
