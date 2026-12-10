"""Recorder history of the heat pump sensors, sent to EOS where EOS has no sample yet.

EOS plans the heat pump only after ``minimum_state_history_hours`` (12 h) of room temperature
without a gap of more than 30 minutes, and holds a room sample for at most
``thermal.measurement_max_age_seconds`` (180 s). The live measurements start with the setup, so a
new setup waits half a day. Home Assistant records state changes only; a reading holds until the
next change like in Home Assistant, at most ``HOLD_S`` and never past an invalid state. Minutes
EOS already has a sample for are left alone, so live values are never overwritten.
"""
from datetime import datetime, timezone
from math import isfinite
from urllib.parse import urlencode

from ..sdk.failures import BackendError
from ..sdk.measurements import TEMPERATURE_MAX_AGE_S
from .measurements import HEAT_POWER_KEY, HEAT_THERMAL_KEY, HEAT_THERMAL_LIMITS, OUTDOOR_KEY, ROOM_KEY

HOURS = 24
STEP_S = 60
# Same hold as the live room and outdoor temperature and the hot water state (DHW_MAX_AGE_S).
HOLD_S = TEMPERATURE_MAX_AGE_S
# A stored EOS sample closer than this to a minute counts as that minute's value.
TOLERANCE_S = 90
KEYS = {'room': ROOM_KEY, 'outdoor': OUTDOOR_KEY, 'power': HEAT_POWER_KEY, 'thermal': HEAT_THERMAL_KEY}
# The same plausibility limits as the live samples (``heat_samples``).
LIMITS = {'room': (-20.0, 50.0), 'outdoor': (-60.0, 60.0), 'power': (0.0, float('inf')), 'thermal': HEAT_THERMAL_LIMITS,
          'dhw': (0.0, 1.0)}
DIGITS = {'room': 2, 'outdoor': 2, 'power': 1, 'thermal': 1, 'dhw': 0}


def minutes(changes, start, end, name):
    """``{minute: value}`` from time-ordered ``(timestamp, value or None)`` changes.

    A valid reading holds until the next change, at most ``HOLD_S``; an invalid one ends it.
    """
    low, high = LIMITS[name]
    rows = sorted((at, value) for at, value in changes if isinstance(at, (int, float)) and isfinite(at))
    result = {}
    index, current = 0, None
    at = -(-int(start) // STEP_S) * STEP_S
    while at < end:
        while index < len(rows) and rows[index][0] <= at:
            stamp, value = rows[index]
            valid = type(value) in (int, float) and isfinite(value) and low <= value <= high
            current = (stamp, round(float(value), DIGITS[name])) if valid else None
            index += 1
        if current is not None and at - current[0] <= HOLD_S:
            result[at] = current[1]
        at += STEP_S
    return result


def stored(response):
    """Timestamps of the samples EOS holds for a key; invalid stored values count as occupied."""
    data = response.get('data') if isinstance(response, dict) else None
    if not isinstance(data, dict):
        raise ValueError('Invalid EOS measurement series')
    result = []
    for key in data:
        try:
            moment = datetime.fromisoformat(key)
        except (TypeError, ValueError):
            raise ValueError('Invalid EOS measurement series') from None
        result.append((moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp())
    return sorted(result)


def missing(values, times):
    """Minutes without a stored sample within ``TOLERANCE_S``."""
    result, index = {}, 0
    for at in sorted(values):
        while index < len(times) and times[index] < at - TOLERANCE_S:
            index += 1
        if index == len(times) or times[index] > at + TOLERANCE_S:
            result[at] = values[at]
    return result


def _iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def send(request, url, history, start, end):
    """Send the minutes EOS lacks; returns the count per sensor and the period, never values.

    ``history`` maps room/outdoor/power/thermal to time-ordered ``(timestamp, value or None)`` changes
    and, with a hot water entity, ``dhw`` to ``(timestamp, True/False/None)``; power and heat of
    minutes with hot water charging are sent as 0 W. Needs the measurement keys the setup wizard
    configures in EOS.
    """
    keys = request(url + '/v1/measurement/keys')
    if not isinstance(keys, list) or not {ROOM_KEY, OUTDOOR_KEY} <= set(keys):
        raise BackendError('Heat pump measurement keys missing in EOS', reason='heat_keys_missing')
    start, end = start.timestamp(), end.timestamp()
    # Minutes of hot water charging carry no zone heat; the state is sampled like the readings.
    charging = minutes([(at, None if value is None else float(value is True)) for at, value in history.get('dhw') or ()],
                       start, end, 'dhw')
    sent = {}
    for name in KEYS:
        if name not in history or KEYS[name] not in keys:
            continue
        values = minutes(history[name], start, end, name)
        if name in ('power', 'thermal'):
            values = {at: 0.0 if charging.get(at) == 1 else value for at, value in values.items()}
        query = {'key': KEYS[name], 'start_datetime': _iso(start - TOLERANCE_S),
                 'end_datetime': _iso(end + TOLERANCE_S)}
        values = missing(values, stored(request(url + '/v1/measurement/series?' + urlencode(query))))
        if values:
            request(url + '/v1/measurement/series?' + urlencode({'key': KEYS[name]}), method='PUT',
                    payload={'data': {_iso(at): value for at, value in sorted(values.items())},
                             'dtype': 'float64', 'tz': 'UTC'})
        sent[name] = len(values)
    return {'sent': sent, 'start': _iso(start), 'end': _iso(end)}
