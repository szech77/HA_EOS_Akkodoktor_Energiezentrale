"""History of the heat pump sensors from the Home Assistant recorder.

Five-minute statistics feed the building estimate; state changes of the last hours are sent to
EOS so the thermal planning need not wait for its own room history.

The recorder keeps five-minute statistics (mean) of sensors with a ``state_class``; Home
Assistant converts them to W and °C. Only the means of the configured entities are read, in
the recorder's executor; nothing is stored or logged. A missing recorder or missing statistics
of an entity name the option, never the entity or a value.
"""
from datetime import datetime, timedelta, timezone
from math import isfinite

from homeassistant.components.recorder.history import state_changes_during_period
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import UnitOfPower, UnitOfTemperature
from homeassistant.helpers.recorder import get_instance

from ..energy.eos.heat_history import HOURS
from ..energy.heating.dhw import dhw_fractions, dhw_value
from ..energy.eos.measurements import HEAT_THERMAL_LIMITS
from ..energy.sdk.failures import BackendError
from ..energy.sdk.states import reading

DAYS = 7
STEP_SECONDS = 300
OPTIONS = {'room': 'room_temperature_entity', 'outdoor': 'outdoor_temperature_entity', 'power': 'heat_entity',
           'thermal': 'heat_thermal_entity'}
# The heat meter is optional; the estimate then computes the heat from the electrical power.
REQUIRED = ('room', 'outdoor', 'power')
# Plausible means; anything else is a sensor fault and not a measurement. Heat is negative while defrosting.
LIMITS = {'room': (-20.0, 60.0), 'outdoor': (-60.0, 60.0), 'power': (0.0, 100000.0), 'thermal': HEAT_THERMAL_LIMITS}


def missing(*fields):
    raise BackendError('Heat pump history unavailable', reason='heat_history_missing', fields=fields)


def slots(rows, entities, start, end, charging=None):
    """Aligned slots ``(start ISO, room, outdoor, power[, heat])``; None where a mean is missing.

    The heat column is there when a heat meter is configured, even without statistics.
    ``charging`` maps a slot start to its share of hot water charging; power and heat count
    only for the rest, since that heat did not reach the zone."""
    series = {}
    charging = charging or {}
    for name, entity in entities.items():
        low, high = LIMITS[name]
        values = {}
        for row in rows.get(entity) or ():
            at, mean = row.get('start'), row.get('mean')
            if type(at) in (int, float) and type(mean) in (int, float) and isfinite(mean) and low <= mean <= high:
                share = 1.0 - charging.get(int(at), 0.0) if name in ('power', 'thermal') else 1.0
                values[int(at)] = float(mean) * share
        if not values and name in REQUIRED:
            missing(OPTIONS[name])
        series[name] = values
    first = int(start.timestamp()) // STEP_SECONDS * STEP_SECONDS
    grid = range(first, int(end.timestamp()), STEP_SECONDS)
    names = [name for name in OPTIONS if name in series]
    table = [(at, *(series[name].get(at) for name in names)) for at in grid]
    while table and all(value is None for value in table[0][1:]):
        table.pop(0)
    while table and all(value is None for value in table[-1][1:]):
        table.pop()
    return [(datetime.fromtimestamp(at, timezone.utc).isoformat(timespec='minutes'), *values)
            for at, *values in table]


async def five_minute_slots(hass, options, now):
    """The last ``DAYS`` of five-minute means of room, outdoor, heat pump power and, if metered, heat."""
    entities = {name: options.get(option) for name, option in OPTIONS.items()}
    if not all(entities[name] for name in REQUIRED):
        raise BackendError('Heat pump sensors missing', reason='heat_sensors_missing',
                           fields=tuple(OPTIONS[name] for name in REQUIRED if not entities[name]))
    entities = {name: entity for name, entity in entities.items() if entity}
    try:
        recorder = get_instance(hass)
    except KeyError:
        missing()
    end = now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 5)
    start = end - timedelta(days=DAYS)
    rows = await recorder.async_add_executor_job(
        statistics_during_period, hass, start, end, set(entities.values()), '5minute',
        {'power': UnitOfPower.WATT, 'temperature': UnitOfTemperature.CELSIUS}, {'mean'})
    charging = None
    if options.get('heat_dhw_entity'):
        found = await recorder.async_add_executor_job(dhw_changes, hass, options, start, end)
        charging = dhw_fractions(found, start.timestamp(), end.timestamp(), STEP_SECONDS)
    return slots(rows, entities, start, end, charging)


def dhw_changes(hass, options, start, end):
    """``[(timestamp, True/False/None)]`` of the hot water entity; runs in the recorder executor."""
    entity, active = options['heat_dhw_entity'], options.get('heat_dhw_state', 'on')
    states = state_changes_during_period(hass, start, end, entity, include_start_time_state=True).get(entity, [])
    return [(state.last_updated.timestamp(), dhw_value(state.state, active)) for state in states]


KINDS = {'room': 'temperature', 'outdoor': 'temperature', 'power': 'power', 'thermal': 'power'}


def changes(states, entities, now):
    """``{name: [(timestamp, value or None)]}`` in °C and W; unusable states become None."""
    result = {}
    for name, entity in entities.items():
        rows = []
        for state in states.get(name) or ():
            row = {entity: {'state': state.state, 'attributes': dict(state.attributes)}}
            rows.append((state.last_updated.timestamp(), reading(row, entity, now, KINDS[name])))
        result[name] = rows
    return result


async def recorded_changes(hass, options, now):
    """State changes of the last ``HOURS`` of room and outdoor temperature and, if set, heat pump power and heat."""
    entities = {name: options.get(option) for name, option in OPTIONS.items()}
    if not entities['room'] or not entities['outdoor']:
        raise BackendError('Heat pump sensors missing', reason='heat_sensors_missing',
                           fields=tuple(OPTIONS[name] for name in ('room', 'outdoor') if not entities[name]))
    entities = {name: entity for name, entity in entities.items() if entity}
    try:
        recorder = get_instance(hass)
    except KeyError:
        missing()
    start = now - timedelta(hours=HOURS)

    def read():
        result = {name: state_changes_during_period(hass, start, now, entity, include_start_time_state=True).get(entity, [])
                  for name, entity in entities.items()}
        return result, dhw_changes(hass, options, start, now) if options.get('heat_dhw_entity') else None
    recorded, charging = await recorder.async_add_executor_job(read)
    found = changes(recorded, entities, now)
    for name in ('room', 'outdoor'):
        if not any(value is not None for _, value in found[name]):
            missing(OPTIONS[name])
    if charging is not None:
        found['dhw'] = charging
    return found, start
