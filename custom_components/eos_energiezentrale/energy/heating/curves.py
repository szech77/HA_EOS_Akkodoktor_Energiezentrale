"""Heating curves of the heat pump controller, expressed as the EOS water heating curve.

EOS (0.4.0rc4, ``WaterHeatingCurve``) uses a straight line: maximum flow at the design outdoor
temperature, minimum flow at the heating limit, shifted by ``gain × (room target − reference
room temperature)`` and clamped to minimum and maximum flow.

- Wolf BM-2 (Betriebsanleitung für die Fachkraft 3063305_201910, Kap. 24.3 und 31.2): a straight
  line from the base temperature (Sockeltemperatur) at the start of the curve to the flow
  temperature at the design outdoor temperature. The temperature adjustment −4…+4 moves the curve
  by (flow at design − base) / 10 per step; one step is the user's one-kelvin room correction.
- Viessmann (Vitotronic/ViCare): flow = room + level − slope·d·(1.4347 + 0.021·d + 247.9·10⁻⁶·d²)
  with d = outdoor − room. The curve is bent; EOS gets the line through its values at the design
  outdoor temperature and at the heating limit, together with the largest deviation.
- Manual: the six EOS values as entered.

All results are for display in the wizard and for ``heat_pump.heating_curve``; nothing here talks
to EOS or a device.
"""
from math import isfinite

from ..sdk.failures import BackendError

CURVE_TYPES = ('wolf', 'viessmann', 'manual')


def invalid(field):
    raise BackendError('Invalid heating curve', reason='out_of_range', fields=(field,))


def value(values, field, low, high):
    """A finite number within [low, high] from ``values[field]``."""
    number = values.get(field) if isinstance(values, dict) else None
    if type(number) not in (int, float) or not isfinite(number) or not low <= number <= high:
        invalid(field)
    return float(number)


def viessmann_flow(outdoor, room, slope, level):
    """Viessmann flow temperature at an outdoor temperature, before the controller's limits."""
    d = outdoor - room
    return room + level - slope * d * (1.4347 + 0.021 * d + 247.9e-6 * d * d)


def line(curve, outdoor, room=None):
    """Flow of an EOS heating curve at an outdoor temperature (EOS evaluate_water_heating_curve)."""
    low, high = curve['min_flow_temperature_c'], curve['max_flow_temperature_c']
    slope = (high - low) / (curve['heating_limit_outdoor_temperature_c'] - curve['design_outdoor_temperature_c'])
    room = curve['reference_room_temperature_c'] if room is None else room
    flow = (low + slope * (curve['heating_limit_outdoor_temperature_c'] - outdoor)
            + curve['room_target_correction_gain'] * (room - curve['reference_room_temperature_c']))
    return min(high, max(low, flow))


def eos_curve(design, limit, low, high, room, gain):
    if design >= limit:
        invalid('heat_norm_outdoor_c')
    if low > high:
        invalid('heat_flow_min_c')
    return {'design_outdoor_temperature_c': design, 'heating_limit_outdoor_temperature_c': limit,
            'min_flow_temperature_c': low, 'max_flow_temperature_c': high,
            'reference_room_temperature_c': room, 'room_target_correction_gain': gain}


def wolf(values):
    base = value(values, 'heat_base_flow_c', 10, 60)
    start = value(values, 'heat_start_c', -10, 30)
    design = value(values, 'heat_norm_outdoor_c', -30, 5)
    at_design = value(values, 'heat_flow_at_norm_c', 20, 80)
    adjustment = value(values, 'heat_adjustment', -4, 4)
    room = value(values, 'heat_room_c', 10, 30)
    if at_design < base:
        invalid('heat_flow_at_norm_c')
    step = (at_design - base) / 10
    shift = step * adjustment
    return eos_curve(design, start, base + shift, at_design + shift, room, step), None


def viessmann(values):
    slope = value(values, 'heat_slope', 0.2, 3.5)
    level = value(values, 'heat_level', -13, 40)
    room = value(values, 'heat_room_c', 10, 30)
    design = value(values, 'heat_norm_outdoor_c', -30, 5)
    limit = value(values, 'heat_limit_c', -10, 30)
    low = value(values, 'heat_flow_min_c', 10, 60)
    high = value(values, 'heat_flow_max_c', 20, 80)
    if low > high:
        invalid('heat_flow_min_c')
    if design >= limit:
        invalid('heat_norm_outdoor_c')

    def device(outdoor, target=room):
        return min(high, max(low, viessmann_flow(outdoor, target, slope, level)))

    # Change of flow per kelvin of room target, at 0 °C outdoor (central difference).
    gain = max(0.0, (viessmann_flow(0, room + .5, slope, level) - viessmann_flow(0, room - .5, slope, level)))
    curve = eos_curve(design, limit, device(limit), device(design), room, round(gain, 3))
    return curve, device


def manual(values):
    curve = eos_curve(value(values, 'heat_norm_outdoor_c', -30, 5), value(values, 'heat_limit_c', -10, 30),
                      value(values, 'heat_flow_min_c', 10, 60), value(values, 'heat_flow_max_c', 20, 80),
                      value(values, 'heat_room_c', 10, 30), value(values, 'heat_gain', 0, 10))
    return curve, None


def heating_curve(values):
    """EOS heating curve, sample points and the largest deviation from the controller's curve.

    ``values['heat_curve_type']`` selects the controller. Points run from 5 K below the design
    outdoor temperature to 5 K above the heating limit in steps of 1 K.
    """
    kind = values.get('heat_curve_type') if isinstance(values, dict) else None
    if kind not in CURVE_TYPES:
        raise BackendError('Invalid heating curve', reason='invalid_type', fields=('heat_curve_type',))
    curve, device = {'wolf': wolf, 'viessmann': viessmann, 'manual': manual}[kind](values)
    first = int(curve['design_outdoor_temperature_c'] // 1) - 5
    last = int(-(-curve['heating_limit_outdoor_temperature_c'] // 1)) + 5
    points, deviation = [], 0.0
    for outdoor in range(first, last + 1):
        eos = line(curve, outdoor)
        row = {'outdoor_c': outdoor, 'eos_c': round(eos, 2)}
        if device is not None:
            row['device_c'] = round(device(outdoor), 2)
            if curve['design_outdoor_temperature_c'] <= outdoor <= curve['heating_limit_outdoor_temperature_c']:
                deviation = max(deviation, abs(device(outdoor) - eos))
        points.append(row)
    return {'heating_curve': curve, 'points': points,
            'max_deviation_k': round(deviation, 2) if device is not None else None}
