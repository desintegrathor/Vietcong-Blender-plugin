# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
Collision (sound/physics) material codes stored in BES materials.

The game takes a face's collision material from the BES material: a Standard
material (chunk 0x1001) carries a 4-byte name field (the first four
characters of the 3ds Max material name, e.g. ``DK--``, ``K---``, ``Z---``),
a PteroMat (0x1002) a 2-character code, a PteroLayer (0x1004) a 4-byte surface.
The same 4 bytes end up in every COL.OCT face record (+0x34), and
COM_COLMAT_GetFromName resolves them by their first one or two letters
(``ini\\materials\\D.txt`` / ``DK.txt``). A field of zeros or spaces resolves
to the default material, which plays no surface sounds.

This module has no bpy dependency so it can be tested outside Blender.
"""

from __future__ import annotations

_SEPARATORS = b"-_\x00"
NO_CODE = "- "


def _is_upper(byte: int) -> bool:
    return 0x41 <= byte <= 0x5A


def code_from_field(field: bytes) -> str:
    """2-character UI code ('DK', 'K-') for a stored name field, or ''.

    Ordinary material names (``svah``, ``PODL``, ``Mate``) are not codes:
    after one or two capital letters the remaining characters must be
    separators (``-``, ``_`` or NUL), except that ``X-...`` is always a
    one-letter code.
    """
    # Bytes after the first NUL are left-over memory, not part of the name.
    data = bytes(field[:4]).split(b"\x00")[0].ljust(4, b"\x00")
    if not _is_upper(data[0]):
        return ""
    if data[1] in _SEPARATORS:
        return chr(data[0]) + "-"
    if _is_upper(data[1]) and all(b in _SEPARATORS for b in data[2:4]):
        return chr(data[0]) + chr(data[1])
    return ""


def is_code_set(code: str) -> bool:
    return bool(code) and code.strip(" -") != ""


def field_for_code(code: str, original: bytes = b"\x00\x00\x00\x00") -> bytes:
    """4-byte Standard/PteroLayer field for a UI code.

    The original field is kept byte for byte when no code is set or when the
    code already describes it (so ``DK__`` or ``J-A`` survive a roundtrip).
    A new code is written the way the stock files store it: ``DK--``, ``K---``.
    """
    original = bytes(original[:4]).ljust(4, b"\x00")
    if not is_code_set(code):
        return original
    code = code[:2]
    if code_from_field(original) == normalize_code(code):
        return original
    return normalize_code(code).ljust(4, "-").encode("latin-1")


def normalize_code(code: str) -> str:
    """'K' / 'K ' / 'K-' -> 'K-'; 'DK' -> 'DK'."""
    code = (code or "")[:2]
    if not code:
        return ""
    first = code[0].upper()
    second = code[1].upper() if len(code) > 1 else "-"
    if second in " -_":
        second = "-"
    return first + second


def pteromat_bytes(code: str) -> bytes:
    """4 bytes for the PteroMat collision field: 2 characters + 2 zeros.

    Missing characters are NUL, never spaces.
    """
    if not code:
        return b"\x00" * 4
    return code[:2].encode("latin-1").ljust(2, b"\x00") + b"\x00\x00"
