"""Hot water charging of the heat pump: its heat goes to the cylinder, not to the heating zone.

With hot water priority the heat pump stops heating while it charges the cylinder, but its
electrical input and the heat meter keep counting. EOS plans the heating zone only; it would
take that heat for room heat. While the configured entity reports the hot water state, the
power serving the zone is therefore 0 W, live, in the history sent to EOS and in the building
estimate. An unknown, invalid or stale state means "not known to be hot water": the measured
values are used as before.

Many heat pump integrations report this state only on change, often through a cloud with a
delay of minutes; a valid state therefore holds like a temperature reading.
"""
from datetime import datetime
from math import isfinite

from ..sdk.measurements import TEMPERATURE_MAX_AGE_S
from ..sdk.states import ENTITY
from ..sdk.values import instant

# An unchanged state is current for hours (reported on change only).
DHW_MAX_AGE_S = TEMPERATURE_MAX_AGE_S
INVALID = ('', 'unknown', 'unavailable')


def dhw_value(state, dhw_state):
    """True for the hot water state, False for any other valid state, None when unknown."""
    if not isinstance(state, str) or state.strip().casefold() in INVALID:
        return None
    return state.strip().casefold() == dhw_state.casefold()


def dhw_active(states, options, now):
    """Hot water charging now: True, False, or None when not configured, unknown or stale."""
    entity = options.get('heat_dhw_entity', '')
    if not entity:
        return None
    row = states.get(entity, {})
    stamp = instant(row.get('last_reported') or row.get('last_updated'))
    if stamp is None or not isinstance(now, datetime) or not 0 <= (now - stamp).total_seconds() < DHW_MAX_AGE_S:
        return None
    return dhw_value(row.get('state'), options.get('heat_dhw_state', 'on'))


def dhw_fractions(changes, start, end, step):
    """``{slot start: share of the slot with hot water charging}`` for slots with a share > 0.

    ``changes`` are ``(timestamp, True/False/None)``; a state holds until the next change, at
    most ``DHW_MAX_AGE_S``. Slots start at multiples of ``step`` from ``start`` up to ``end``.
    """
    rows = sorted((at, value) for at, value in changes if isinstance(at, (int, float)) and isfinite(at))
    first = int(start) // step * step
    result = {}
    for index, (at, value) in enumerate(rows):
        if value is not True:
            continue
        until = min(rows[index + 1][0] if index + 1 < len(rows) else end, at + DHW_MAX_AGE_S, end)
        begin = max(at, first)
        while begin < until:
            slot = int(begin - first) // step * step + first
            stop = min(slot + step, until)
            result[slot] = min(1.0, result.get(slot, 0.0) + (stop - begin) / step)
            begin = stop
    return result


def validate_dhw_options(options):
    entity = options.get('heat_dhw_entity', '')
    if not isinstance(entity, str) or (entity and (
            not ENTITY.fullmatch(entity) or entity.split('.')[0] not in ('binary_sensor', 'sensor'))):
        raise ValueError('Invalid hot water entity')
    state = options.get('heat_dhw_state', 'on')
    if (not isinstance(state, str) or not 1 <= len(state) <= 80 or state != state.strip()
            or any(ord(char) < 32 for char in state) or state.casefold() in INVALID):
        raise ValueError('Hot water state must be an explicit state')
