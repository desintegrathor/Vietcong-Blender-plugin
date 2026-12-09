# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2024 Vietcong Blender Tools Contributors

"""
Keyframes of an action, the same way in Blender 4.x and 5.x.

Blender 4.4 made actions layered: an action holds a slot for each ID it
animates, and the F-curves of a slot live in a channelbag of the action's
layer. Blender 5.0 removed the old `Action.fcurves`, which the STG importer
and exporter used ("'Action' object has no attribute 'fcurves'"). Older
Blender versions keep using `Action.fcurves`.
"""

from typing import Optional, Sequence

# Keyframe.interpolation as stored by foreach_set (enum value of 'LINEAR')
_LINEAR = 1


def is_layered(action) -> bool:
    """True for a Blender 4.4+ action (slots, layers, channelbags)."""
    return hasattr(action, 'slots')


def assign_action(obj, action):
    """Make `action` the action of `obj` and, in Blender 4.4+, give it the slot for `obj`."""
    anim_data = obj.animation_data or obj.animation_data_create()
    anim_data.action = action
    if is_layered(action) and anim_data.action_slot is None:
        slot = next(iter(anim_data.action_suitable_slots), None)
        if slot is None:
            slot = action.slots.new(id_type=obj.id_type, name=obj.name)
        anim_data.action_slot = slot
    return action


def _slot_for(obj, action):
    anim_data = obj.animation_data
    if anim_data is not None and anim_data.action == action and anim_data.action_slot is not None:
        return anim_data.action_slot
    from bpy_extras import anim_utils
    return anim_utils.action_get_first_suitable_slot(action, obj.id_type)


def action_fcurves(obj, action=None, create: bool = False):
    """The F-curves `action` (default: the object's own) holds for `obj`.

    Returns a collection with find() / new() (new() only with create=True in
    Blender 4.4+), or None when there are none.
    """
    if action is None:
        action = obj.animation_data.action if obj.animation_data else None
    if action is None:
        return None
    if not is_layered(action):
        return action.fcurves
    from bpy_extras import anim_utils
    slot = _slot_for(obj, action)
    if slot is None:
        if not create:
            return None
        assign_action(obj, action)
        slot = obj.animation_data.action_slot
    if create:
        return anim_utils.action_ensure_channelbag_for_slot(action, slot).fcurves
    channelbag = anim_utils.action_get_channelbag_for_slot(action, slot)
    return channelbag.fcurves if channelbag is not None else None


def set_linear_keys(fcurves, data_path: str, index: int, values: Sequence[float], first_frame: int = 0):
    """Key `values` on frames first_frame, first_frame + 1, ... with linear interpolation.

    An existing F-curve for the channel is emptied first (a later STG entry for
    the same bone replaces an earlier one). All keys are set at once, which is
    far faster than one keyframe_points.insert() per key.
    """
    fcurve = fcurves.find(data_path, index=index)
    if fcurve is None:
        fcurve = fcurves.new(data_path, index=index)
    points = fcurve.keyframe_points
    points.clear()
    points.add(len(values))
    co = []
    for frame, value in enumerate(values, first_frame):
        co.extend((float(frame), float(value)))
    points.foreach_set('co', co)
    points.foreach_set('interpolation', [_LINEAR] * len(values))
    fcurve.update()
    return fcurve
