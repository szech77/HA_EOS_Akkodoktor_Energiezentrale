"""Building parameters of a heating zone, estimated from measured history.

EOS 0.4.0rc4 plans a heat pump only with ``thermal.zones.<zone>.model_parameters`` of the
type ``ThermalBuildingRC2Parameters``. EOS contains the fit (``thermal.thermallearning.
fit_room_model``) but does not run it, and it does not store learned parameters. This module
repeats that fit, so the wizard can propose the four values:

    dTr/dt = loss·(To − Tr) + exchange·(Tm − Tr) + gain·Q      (Tr room, Tm building mass)
    dTm/dt = exchange / ratio · (Tr − Tm)                       (time in hours, Q in kW of heat)

Like EOS: a preserved five-minute grid, 30-minute windows predicted from the measured room
temperature, bounded positive rates, a soft-L1 loss, the final third held out, and the EOS
admission bound of 0.75 K mean absolute error on the held-out windows.

EOS expects ``heat_gain_kelvin_per_kwh`` per kWh of heat. The measured electrical power is
converted with the COP map of the heat pump profile at the flow temperature of the heating
curve (EOS ``_map_value`` and ``evaluate_water_heating_curve``). Declared standby power is not
heat. Domestic hot water and defrost are not separated; they lower the estimate's accuracy.
With a heat meter covering most of the history, its measured heat is used instead (negative while
defrosting, like the heat EOS reads from the meter).

The measured standby input (electronics, circulation pump) is often above the datasheet value.
EOS counts no heat only at or below the configured standby power; above it, an input below the
smallest modulation is refused and the heat pump is not planned. The estimate therefore also
proposes the standby power from the measured idle input (``idle_w``) and uses the larger value.

Pure Python without numpy or scipy: the transition is an exact matrix exponential and the
optimizer a bounded Nelder-Mead search in log space. Nothing here talks to EOS or a device.
"""
from bisect import bisect_left
from math import ceil, exp, isfinite, log, log2, sqrt

from ..sdk.failures import BackendError
from .curves import line

STEP_SECONDS = 300
WINDOW = 6  # five-minute steps of a 30-minute prediction window
MIN_SLOTS = 288  # 24 hours
MIN_TRAINING = 20
MIN_VALIDATION = 8
MIN_HEAT_STD_W = 50.0
MAX_MAE_C = 0.75
NAMES = ('room_loss_per_hour', 'room_mass_exchange_per_hour', 'mass_capacity_ratio', 'heat_gain_kelvin_per_kwh')
LOWER = (0.002, 0.005, 0.2, 0.02)
UPPER = (1.0, 5.0, 40.0, 30.0)
START = (0.1, 0.3, 4.0, 1.0)
SOFT_SCALE = 0.2


def failed(reason, *fields):
    raise BackendError('Room model not estimated', reason=reason, fields=fields)


# Heat from electrical power ------------------------------------------------------------------

def _linear(samples, value):
    samples = sorted(samples)
    xs = [x for x, _ in samples]
    if value <= xs[0]:
        return samples[0][1]
    if value >= xs[-1]:
        return samples[-1][1]
    right = bisect_left(xs, value)
    if xs[right] == value:
        return samples[right][1]
    (x0, y0), (x1, y1) = samples[right - 1], samples[right]
    return y0 + (y1 - y0) * (value - x0) / (x1 - x0)


def cop(points, outdoor, flow):
    """COP of an EOS ``cop_points`` map, interpolated and clamped like EOS ``_map_value``."""
    slices = {}
    for point in points:
        slices.setdefault(point['delivery_temperature_c'], []).append((point['outdoor_temperature_c'], point['cop']))
    levels = sorted(slices)
    right = bisect_left(levels, flow)
    if right < len(levels) and levels[right] == flow:
        return _linear(slices[flow], outdoor)
    if right in (0, len(levels)):
        return _linear(slices[levels[0] if right == 0 else levels[-1]], outdoor)
    low, high = levels[right - 1], levels[right]
    v0, v1 = _linear(slices[low], outdoor), _linear(slices[high], outdoor)
    return v0 + (v1 - v0) * (flow - low) / (high - low)


def _points(profile):
    points = profile.get('cop_points') if isinstance(profile, dict) else None
    usable = []
    for point in points or ():
        values = [point.get(key) if isinstance(point, dict) else None
                  for key in ('outdoor_temperature_c', 'delivery_temperature_c', 'cop')]
        if not all(type(v) in (int, float) and isfinite(v) for v in values) or values[2] <= 0:
            failed('heat_model_profile', 'heat_model')
        usable.append(dict(zip(('outdoor_temperature_c', 'delivery_temperature_c', 'cop'), values)))
    if not usable:
        # Operating-point profiles and EOS presets cannot be converted here.
        failed('heat_model_profile', 'heat_model')
    return usable


def heat_w(profile, curve, standby_w, room_target_c, outdoor, electric):
    """Delivered heat per slot [W]; None where a value is missing or not plausible."""
    points = _points(profile)
    standby = standby_w or 0.0
    rows = []
    for temperature, power in zip(outdoor, electric):
        if temperature is None or power is None or power < 0:
            rows.append(None)
        elif power <= standby:
            rows.append(0.0)
        else:
            flow = line(curve, temperature, room_target_c)
            rows.append((power - standby) * cop(points, temperature, flow))
    return rows


# RC2 transition ------------------------------------------------------------------------------

def _product(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _expm(matrix):
    """Matrix exponential of a 4×4 matrix by scaling and squaring of the Taylor series."""
    norm = max(sum(abs(value) for value in row) for row in matrix)
    squarings = max(0, ceil(log2(norm)) + 1) if norm > 0 else 0
    scale = 2.0 ** squarings
    scaled = [[value / scale for value in row] for row in matrix]
    result = [[float(i == j) for j in range(4)] for i in range(4)]
    term = [row[:] for row in result]
    for order in range(1, 18):
        term = [[value / order for value in row] for row in _product(term, scaled)]
        result = [[result[i][j] + term[i][j] for j in range(4)] for i in range(4)]
    for _ in range(squarings):
        result = _product(result, result)
    return result


def transition(params, seconds=STEP_SECONDS):
    """Room/mass transition with heat in W and outdoor in °C as inputs (EOS ``rc2_transition``)."""
    loss, exchange, ratio, gain = params
    hours = seconds / 3600
    matrix = [[(-loss - exchange) * hours, exchange * hours, gain / 1000 * hours, loss * hours],
              [exchange / ratio * hours, -exchange / ratio * hours, 0.0, 0.0],
              [0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]]
    return _expm(matrix)


# Fit -----------------------------------------------------------------------------------------

def _residuals(params, room, outdoor, heat, origins):
    t = transition(params)
    decay = exp(-params[1] / params[2] / 12)
    mass = [0.0] * len(room)
    mass[0] = next(value for value in room if value is not None)
    for i in range(1, len(room)):
        previous = room[i - 1] if room[i - 1] is not None else mass[i - 1]
        mass[i] = decay * mass[i - 1] + (1 - decay) * previous
    a00, a01, a02, a03 = t[0]
    a10, a11, a12, a13 = t[1]
    rows = []
    for origin in origins:
        r, m = room[origin], mass[origin]
        for k in range(origin, origin + WINDOW):
            r, m = (a00 * r + a01 * m + a02 * heat[k] + a03 * outdoor[k],
                    a10 * r + a11 * m + a12 * heat[k] + a13 * outdoor[k])
        rows.append(r - room[origin + WINDOW])
    return rows


def _clip(theta):
    return [min(log(high), max(log(low), value)) for value, low, high in zip(theta, LOWER, UPPER)]


def _minimize(cost, start, iterations=500):
    """Bounded Nelder-Mead in log space; deterministic."""
    simplex = [_clip(start)]
    for axis in range(len(start)):
        point = list(simplex[0])
        point[axis] += 0.5 if point[axis] + 0.5 <= log(UPPER[axis]) else -0.5
        simplex.append(_clip(point))
    values = [cost(point) for point in simplex]
    size = len(start)
    for _ in range(iterations):
        order = sorted(range(size + 1), key=values.__getitem__)
        simplex, values = [simplex[i] for i in order], [values[i] for i in order]
        if values[-1] - values[0] <= 1e-10 * (1 + abs(values[0])) and max(
                abs(a - b) for point in simplex[1:] for a, b in zip(point, simplex[0])) < 1e-5:
            break
        centre = [sum(point[i] for point in simplex[:-1]) / size for i in range(size)]

        def towards(factor):
            point = _clip([c + factor * (w - c) for c, w in zip(centre, simplex[-1])])
            return point, cost(point)

        reflected, reflected_value = towards(-1.0)
        if reflected_value < values[0]:
            expanded, expanded_value = towards(-2.0)
            simplex[-1], values[-1] = (expanded, expanded_value) if expanded_value < reflected_value else (
                reflected, reflected_value)
        elif reflected_value < values[-2]:
            simplex[-1], values[-1] = reflected, reflected_value
        else:
            contracted, contracted_value = towards(0.5 if reflected_value >= values[-1] else -0.5)
            if contracted_value < min(values[-1], reflected_value):
                simplex[-1], values[-1] = contracted, contracted_value
            else:
                for i in range(1, size + 1):
                    simplex[i] = _clip([b + 0.5 * (p - b) for b, p in zip(simplex[0], simplex[i])])
                    values[i] = cost(simplex[i])
    best = min(range(size + 1), key=values.__getitem__)
    return simplex[best], values[best]


def _std(values):
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return sqrt(sum((value - mean) ** 2 for value in values) / len(values))


def fit(room, outdoor, heat, negative=False):
    """Fitted ``ThermalBuildingRC2Parameters`` with the held-out error.

    The three lists are aligned five-minute slots (None for a missing value). ``negative``
    accepts measured heat below zero (defrost draws heat from the heating circuit).
    """
    n = len(room)
    if n < MIN_SLOTS or not len(outdoor) == len(heat) == n:
        failed('heat_model_insufficient')

    def ok(value):
        return value is not None and isfinite(value)

    valid = [ok(r) and ok(o) and ok(h) and (negative or h >= 0) for r, o, h in zip(room, outdoor, heat)]
    split = n * 2 // 3
    origins = [i for i in range(0, n - WINDOW, WINDOW) if all(valid[i:i + WINDOW + 1])]
    train = [i for i in origins if i + WINDOW < split]
    test = [i for i in origins if i >= split]
    if len(train) < MIN_TRAINING or len(test) < MIN_VALIDATION or _std(
            [h for h, v in zip(heat[:split], valid) if v]) < MIN_HEAT_STD_W:
        failed('heat_model_insufficient')
    room_values = [value if ok(value) else None for value in room]
    if all(value is None for value in room_values):
        failed('heat_model_insufficient')
    outdoor_values = [value if ok(value) else 0.0 for value in outdoor]
    heat_values = [value if ok(value) else 0.0 for value in heat]

    def residuals(theta, selected):
        return _residuals([exp(value) for value in theta], room_values, outdoor_values, heat_values, selected)

    def cost(theta):
        return sum(2 * SOFT_SCALE ** 2 * (sqrt(1 + (r / SOFT_SCALE) ** 2) - 1) for r in residuals(theta, train))

    theta, _ = _minimize(cost, [log(value) for value in START])
    # One restart from the result leaves a collapsed simplex behind.
    theta, _ = _minimize(cost, theta)
    held_out = residuals(theta, test)
    mae = sum(abs(value) for value in held_out) / len(held_out)
    if not isfinite(mae) or mae > MAX_MAE_C:
        failed('heat_model_inaccurate')
    return {'model_parameters': {name: float(f'{exp(value):.6g}') for name, value in zip(NAMES, theta)},
            'mae_c': round(mae, 3), 'training_windows': len(train), 'validation_windows': len(test)}


# Share of slots with a measured heat needed to use the heat meter instead of the COP conversion.
METERED_SHARE = 0.9
IDLE_MIN_SLOTS = 12
IDLE_QUANTILE = 0.95


def idle_power(profile, electric):
    """Measured input with the compressor off [W], rounded up to 5 W; None if not identifiable.

    Five-minute means below half of the smallest modulated input of the profile count as idle.
    """
    points = _points(profile)
    lowest = [row['thermal_power_w'] / cop(points, row['outdoor_temperature_c'], row['delivery_temperature_c'])
              for row in profile.get('thermal_min_points') or () if isinstance(row, dict)
              and type(row.get('thermal_power_w')) in (int, float) and row['thermal_power_w'] > 0]
    if not lowest:
        return None
    idle = sorted(value for value in electric if value is not None and 0 <= value < min(lowest) / 2)
    if len(idle) < IDLE_MIN_SLOTS:
        return None
    return float(ceil(idle[min(len(idle) - 1, int(IDLE_QUANTILE * len(idle)))] / 5) * 5)


def estimate(slots, profile, curve, standby_w, room_target_c):
    """Fit from five-minute slots ``(start, room °C, outdoor °C, electric W[, heat W])`` in time order."""
    if not slots:
        failed('heat_model_insufficient')
    room = [row[1] for row in slots]
    outdoor = [row[2] for row in slots]
    electric = [row[3] for row in slots]
    _points(profile)
    idle = idle_power(profile, electric)
    standby = max(value for value in (standby_w, idle, 0.0) if value is not None)
    measured = [row[4] if len(row) > 4 else None for row in slots]
    metered = sum(value is not None for value in measured) >= METERED_SHARE * len(slots)
    heat = measured if metered else heat_w(profile, curve, standby, room_target_c, outdoor, electric)
    result = fit(room, outdoor, heat, negative=metered)
    result.update(start=slots[0][0], end=slots[-1][0], idle_w=idle, heat_basis='measured' if metered else 'computed')
    return result
