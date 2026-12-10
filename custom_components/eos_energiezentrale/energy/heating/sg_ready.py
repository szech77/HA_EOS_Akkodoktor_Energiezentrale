"""SG-Ready recommendation for a heat pump from the EOS heat plan (shadow operation).

EOS 0.4.0rc4 plans the heat of the heating zone per interval (``heatpump1_heat_w``) and the room
band; it knows neither SG-Ready nor hot water. This module turns the plan into one of the three
SG-Ready states the heat pump can follow:

- 2 normal: the heat pump follows its own heating curve;
- 4 raise: EOS plans clearly more heat than on average, the set points are raised (preheating);
- 1 block: EOS plans (almost) no heat although it plans some on average; the compressor stops.

The average heat of the next 24 hours of the plan stands for what the heating curve delivers
anyway. State 3 (switch-on recommendation) is not used.

Protection always wins over the plan: no block near the lower edge of the room band, with hot
water below its minimum or of unknown temperature, in severe cold, for longer than the allowed
duration, without a pause or too often per day; no raise near the upper edge of the band or below
the outdoor temperature at which the compressor alone no longer suffices. Missing or stale room or
outdoor temperatures and a missing or expired plan give state 2.

An external block request (for example a stove controller that used to drive the utility block
input) blocks regardless of the plan; only hot water below its minimum overrides it. It counts
neither against the block limits nor against the pause.

A state chosen from the plan holds for at least one 30-minute block before the plan may change it
again; protection and the external request act at once. Nothing here switches a device: in shadow
operation the recommendation is only shown and logged.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from math import isfinite

from ..sdk.measurements import TEMPERATURE_MAX_AGE_S
from ..sdk.states import ENTITY, reading
from ..sdk.values import instant, number
from .dhw import dhw_value

_LOGGER = logging.getLogger(__name__)

BLOCK, NORMAL, RAISE = 1, 2, 4
MODES = ('off', 'shadow')
HOLD_S = 1800
ROOM_MARGIN_K = 0.3
RAISE_FACTOR = 1.5
RAISE_MIN_EXTRA_W = 500.0
BLOCK_SHARE = 0.1
MIN_BASELINE_W = 200.0
BASELINE_H = 24
MIN_COVERAGE_H = 6
DAY = timedelta(hours=24)
REQUEST_DOMAINS = ('binary_sensor', 'sensor', 'input_boolean')
# Option, lower bound, upper bound; defaults are in const.DEFAULTS.
LIMITS = (('sg_dhw_min_c', 20.0, 70.0), ('sg_block_max_min', 30, 360), ('sg_block_pause_min', 30, 720),
          ('sg_blocks_per_day', 1, 12), ('sg_raise_min_outdoor_c', -30.0, 20.0), ('sg_block_min_outdoor_c', -30.0, 20.0))
DEFAULTS = {'sg_mode': 'off', 'sg_block_request_entity': '', 'sg_block_request_state': 'on',
            'sg_dhw_temperature_entity': '', 'sg_dhw_min_c': 45.0, 'sg_block_max_min': 120,
            'sg_block_pause_min': 60, 'sg_blocks_per_day': 3, 'sg_raise_min_outdoor_c': -5.0,
            'sg_block_min_outdoor_c': -10.0}
# Reasons that act at once; every other change waits for the hold time.
FORCED = frozenset(('external_request', 'dhw_low', 'dhw_unknown', 'room_unknown', 'outdoor_unknown', 'no_plan',
                    'room_low', 'room_high', 'too_cold_raise', 'too_cold_block', 'block_max_duration'))


@dataclass(frozen=True)
class Inputs:
    """Current values; None means unknown or stale."""
    now: datetime
    plan: tuple = ()
    room_c: float | None = None
    outdoor_c: float | None = None
    dhw_c: float | None = None
    request: bool | None = None


def option(options, key):
    value = options.get(key, DEFAULTS[key])
    return DEFAULTS[key] if value is None else value


def limit(options, key):
    """Numeric option as float (validated on save; the default for anything unusable)."""
    value = number(option(options, key))
    return float(DEFAULTS[key]) if value is None or isinstance(option(options, key), bool) else value


def block_request(states, options):
    """External block request: True/False, or None when not configured or unknown."""
    entity = option(options, 'sg_block_request_entity')
    if not entity:
        return None
    return dhw_value(states.get(entity, {}).get('state'), option(options, 'sg_block_request_state'))


def input_rows(states, options, now):
    """Configured heat pump inputs for the source diagnostics, with the value control uses.

    State entities show only their meaning (True/False), never their raw state text. The reason
    names why a value is not used, like the measurement sources.
    """
    from .dhw import DHW_MAX_AGE_S, dhw_active
    rows = []
    for key, entity, max_age in (('heat_dhw', options.get('heat_dhw_entity') or '', DHW_MAX_AGE_S),
                                 ('sg_block_request', option(options, 'sg_block_request_entity'), None),
                                 ('sg_dhw_temperature', option(options, 'sg_dhw_temperature_entity'), TEMPERATURE_MAX_AGE_S)):
        if not entity:
            continue
        row = states.get(entity, {})
        sample = row.get('last_reported') or row.get('last_updated')
        stamp = instant(sample)
        age = (now - stamp).total_seconds() if stamp is not None else None
        if key == 'sg_dhw_temperature':
            value, state = reading(states, entity, now, 'temperature', max_age), None
            known = number(row.get('state')) is not None
        else:
            value = None
            state = (dhw_active(states, options, now) if key == 'heat_dhw'
                     else block_request(states, options))
            known = dhw_value(row.get('state'), 'on') is not None
        available = value is not None or state is not None
        reason = (None if available else 'state_unavailable' if not known
                  else 'sample_missing' if age is None and max_age is not None
                  else 'future_sample' if age is not None and age < 0
                  else 'stale' if max_age is not None and age >= max_age else 'unit_invalid')
        rows.append({'key': key, 'source': entity, 'source_type': 'sensor', 'value': None if value is None else round(value, 1),
                     'state': state, 'unit': '°C' if key == 'sg_dhw_temperature' else '',
                     'available': available, 'reason': reason, 'sample': sample if isinstance(sample, str) else None,
                     'max_age_s': max_age})
    return rows


def plan_heat(rows, now):
    """``(planned heat now, mean planned heat of the next 24 h, room_min, room_max)`` in W and °C.

    The mean needs at least six hours of planned heat; otherwise it and the current heat are None.
    """
    current = room_min = room_max = None
    total = covered = 0.0
    window_end = now + timedelta(hours=BASELINE_H)
    for row in rows:
        start, end = instant(row.get('time')), instant(row.get('end'))
        if start is None or end is None or not start < end:
            continue
        inside = start <= now < end
        if inside and number(row.get('room_min')) is not None:
            room_min, room_max = number(row.get('room_min')), number(row.get('room_max'))
        heat = number(row.get('heat_planned'))
        if heat is None or not isfinite(heat) or heat < 0:
            continue
        if inside:
            current = heat
        seconds = (min(end, window_end) - max(start, now)).total_seconds()
        if seconds > 0:
            total += heat * seconds
            covered += seconds
    if current is None or covered < MIN_COVERAGE_H * 3600:
        return None, None, room_min, room_max
    return current, total / covered, room_min, room_max


class SgReady:
    """Recommended SG-Ready state with its reason; keeps the block history for the limits."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.state = self.reason = self.since = None
        self.block_start = self.block_end = None
        self.block_starts = []
        self.planned_w = self.baseline_w = None

    def decide(self, options, inputs):
        """``(state, reason)`` for the current inputs, before the hold time."""
        now = inputs.now
        dhw_min = limit(options, 'sg_dhw_min_c')
        if inputs.request is True:
            if inputs.dhw_c is not None and inputs.dhw_c < dhw_min:
                return NORMAL, 'dhw_low'
            return BLOCK, 'external_request'
        if inputs.outdoor_c is None:
            return NORMAL, 'outdoor_unknown'
        if inputs.room_c is None:
            return NORMAL, 'room_unknown'
        heat, baseline, room_min, room_max = plan_heat(inputs.plan, now)
        self.planned_w, self.baseline_w = heat, baseline
        if heat is None:
            return NORMAL, 'no_plan'
        if baseline < MIN_BASELINE_W:
            return NORMAL, 'no_heating_demand'
        if heat >= max(RAISE_FACTOR * baseline, baseline + RAISE_MIN_EXTRA_W):
            if inputs.outdoor_c < limit(options, 'sg_raise_min_outdoor_c'):
                return NORMAL, 'too_cold_raise'
            if room_max is None or inputs.room_c >= room_max - ROOM_MARGIN_K:
                return NORMAL, 'room_high'
            return RAISE, 'plan_raise'
        if heat > BLOCK_SHARE * baseline:
            return NORMAL, 'plan_normal'
        blocking = self.state == BLOCK and self.reason == 'plan_block'
        if inputs.outdoor_c < limit(options, 'sg_block_min_outdoor_c'):
            return NORMAL, 'too_cold_block'
        if room_min is None or inputs.room_c < room_min + ROOM_MARGIN_K:
            return NORMAL, 'room_low'
        if inputs.dhw_c is None:
            return NORMAL, 'dhw_unknown'
        if inputs.dhw_c < dhw_min:
            return NORMAL, 'dhw_low'
        if blocking:
            if now - self.block_start >= timedelta(minutes=limit(options, 'sg_block_max_min')):
                return NORMAL, 'block_max_duration'
            return BLOCK, 'plan_block'
        if self.block_end is not None and now - self.block_end < timedelta(minutes=limit(options, 'sg_block_pause_min')):
            return NORMAL, 'block_pause'
        if sum(1 for start in self.block_starts if now - start < DAY) >= limit(options, 'sg_blocks_per_day'):
            return NORMAL, 'block_daily_limit'
        return BLOCK, 'plan_block'

    def update(self, options, inputs):
        """Recommendation view, or None when switched off; logs each change of state or reason."""
        if option(options, 'sg_mode') != 'shadow':
            if self.state is not None:
                _LOGGER.info('Heat pump SG-Ready recommendation: state=off')
            self.reset()
            return None
        now = inputs.now
        self.planned_w = self.baseline_w = None
        state, reason = self.decide(options, inputs)
        held = (self.state is not None and state != self.state and reason not in FORCED
                and self.reason != 'external_request' and now - self.since < timedelta(seconds=HOLD_S))
        if held:
            state, reason = self.state, self.reason
        if self.state == BLOCK and self.reason == 'plan_block' and (state, reason) != (BLOCK, 'plan_block'):
            self.block_end = now
        if (state, reason) == (BLOCK, 'plan_block') and (self.state, self.reason) != (BLOCK, 'plan_block'):
            self.block_start = now
            self.block_starts = [start for start in self.block_starts if now - start < DAY] + [now]
        if state != self.state:
            self.since = now
        if (state, reason) != (self.state, self.reason):
            _LOGGER.info('Heat pump SG-Ready recommendation: state=%s reason=%s mode=shadow', state, reason)
        self.state, self.reason = state, reason
        return {'mode': 'shadow', 'state': state, 'reason': reason, 'held': held, 'since': self.since.isoformat(),
                'planned_w': None if self.planned_w is None else round(self.planned_w),
                'baseline_w': None if self.baseline_w is None else round(self.baseline_w)}


def validate_sg_options(options):
    if option(options, 'sg_mode') not in MODES:
        raise ValueError('Invalid SG-Ready mode')
    entity = option(options, 'sg_block_request_entity')
    if not isinstance(entity, str) or (entity and (
            not ENTITY.fullmatch(entity) or entity.split('.')[0] not in REQUEST_DOMAINS)):
        raise ValueError('Invalid block request entity')
    state = option(options, 'sg_block_request_state')
    if (not isinstance(state, str) or not 1 <= len(state) <= 80 or state != state.strip()
            or any(ord(char) < 32 for char in state) or state.casefold() in ('unknown', 'unavailable')):
        raise ValueError('Block request state must be an explicit state')
    entity = option(options, 'sg_dhw_temperature_entity')
    if not isinstance(entity, str) or (entity and (not ENTITY.fullmatch(entity) or not entity.startswith('sensor.'))):
        raise ValueError('Invalid hot water temperature entity')
    for key, low, high in LIMITS:
        value = options.get(key, DEFAULTS[key])
        if type(value) is bool or number(value) is None or not low <= number(value) <= high:
            raise ValueError(f'Invalid SG-Ready limit: {key}')
