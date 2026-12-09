"""Building parameters of the heating zone, estimated like EOS from five-minute history.

All series are synthetic: a house simulated with known parameters, no recorded measurements.
"""
import random

import pytest

from custom_components.eos_energiezentrale.energy.heating.presets import profile
from custom_components.eos_energiezentrale.energy.heating.room_model import (
    NAMES, cop, estimate, fit, heat_w, idle_power, transition)
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from helpers.heating import HOUSE, simulate

CURVE = {'design_outdoor_temperature_c': -16, 'heating_limit_outdoor_temperature_c': 18, 'min_flow_temperature_c': 20,
         'max_flow_temperature_c': 55, 'reference_room_temperature_c': 20, 'room_target_correction_gain': 1.0}
POINTS = [{'outdoor_temperature_c': o, 'delivery_temperature_c': f, 'cop': c}
          for o, f, c in ((-7, 35, 3.0), (7, 35, 5.0), (-7, 55, 2.0), (7, 55, 3.0))]


def rk4(house, room, mass, heat, outdoor, steps=2000):
    loss, exchange, ratio, gain = house
    dt = 300 / 3600 / steps

    def rate(r, m):
        return loss * (outdoor - r) + exchange * (m - r) + gain * heat / 1000, exchange / ratio * (r - m)
    for _ in range(steps):
        k1 = rate(room, mass)
        k2 = rate(room + dt / 2 * k1[0], mass + dt / 2 * k1[1])
        k3 = rate(room + dt / 2 * k2[0], mass + dt / 2 * k2[1])
        k4 = rate(room + dt * k3[0], mass + dt * k3[1])
        room += dt / 6 * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        mass += dt / 6 * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
    return room, mass


@pytest.mark.parametrize('house', [HOUSE, (1.0, 5.0, 0.2, 30.0), (0.002, 0.005, 40.0, 0.02)])
def test_the_five_minute_step_is_the_exact_solution_of_the_eos_room_model(house):
    t = transition(house)
    room, mass = 20.0, 18.0
    stepped = (t[0][0] * room + t[0][1] * mass + t[0][2] * 3000 + t[0][3] * -5,
               t[1][0] * room + t[1][1] * mass + t[1][2] * 3000 + t[1][3] * -5)
    assert stepped == pytest.approx(rk4(house, room, mass, 3000, -5), abs=1e-9)


def test_the_parameters_of_a_simulated_house_are_found_again():
    result = fit(*simulate())
    found = result['model_parameters']
    assert list(found) == list(NAMES)
    assert [found[name] for name in NAMES] == pytest.approx(HOUSE, rel=0.08)
    assert result['mae_c'] < 0.1 and result['training_windows'] >= 20 and result['validation_windows'] >= 8


def test_missing_slots_end_windows_instead_of_being_squeezed_together():
    room, outdoor, heat = simulate()
    for k in range(300, 324):  # two hours without a room temperature
        room[k] = None
    heat[700] = None
    result = fit(room, outdoor, heat)
    assert [result['model_parameters'][name] for name in NAMES] == pytest.approx(HOUSE, rel=0.08)
    assert result['training_windows'] < fit(*simulate())['training_windows']


@pytest.mark.parametrize('change', ['short', 'no_heating', 'gaps'])
def test_too_little_history_or_heating_is_not_estimated(change):
    room, outdoor, heat = simulate()
    if change == 'short':
        room, outdoor, heat = room[:287], outdoor[:287], heat[:287]
    elif change == 'no_heating':
        heat = [0.0] * len(heat)
    else:
        room = [value if k % 6 else None for k, value in enumerate(room)]
    with pytest.raises(BackendError) as error:
        fit(room, outdoor, heat)
    assert error.value.reason == 'heat_model_insufficient'


def test_a_room_that_does_not_follow_the_heat_is_rejected_like_in_eos():
    room, outdoor, heat = simulate()
    rng = random.Random(3)
    room = [20 + rng.uniform(-3, 3) for _ in room]
    with pytest.raises(BackendError) as error:
        fit(room, outdoor, heat)
    assert error.value.reason == 'heat_model_inaccurate'


def test_the_cop_map_is_interpolated_and_clamped_like_in_eos():
    assert cop(POINTS, 7, 35) == 5.0
    assert cop(POINTS, 0, 35) == pytest.approx(4.0)
    assert cop(POINTS, 0, 45) == pytest.approx((4.0 + 2.5) / 2)
    # Outside the map EOS holds the edge value.
    assert cop(POINTS, 20, 25) == 5.0 and cop(POINTS, -20, 60) == 2.0


def test_heat_is_electrical_power_above_standby_times_the_cop_at_the_curve_flow():
    custom = {'cop_points': POINTS}
    # At 1 °C outdoor the curve asks for 37.5 °C flow at the reference room temperature.
    rows = heat_w(custom, CURVE, 10, 20, [1, 1, 1, None, 1], [1010, 10, 5, 500, -1])
    flow_cop = cop(POINTS, 1, 37.5)
    assert rows == [pytest.approx(1000 * flow_cop), 0.0, 0.0, None, None]
    # A higher room target raises the flow and lowers the COP.
    assert heat_w(custom, CURVE, 10, 22, [1], [1010])[0] < rows[0]


@pytest.mark.parametrize('device', [None, {'cop_points': []}, {'operating_points': [{}]},
                                    {'cop_points': [{'outdoor_temperature_c': 7, 'delivery_temperature_c': 35}]}])
def test_a_profile_without_a_usable_cop_map_is_not_converted(device):
    with pytest.raises(BackendError) as error:
        heat_w(device, CURVE, None, 20, [1], [1000])
    assert error.value.reason == 'heat_model_profile' and error.value.fields == ['heat_model']


def test_the_estimate_converts_the_documented_model_and_names_the_period():
    room, outdoor, heat = simulate(days=3)
    device = profile('wolf_cha07')
    # Electrical power that gives the simulated heat with the model's COP at the curve flow.
    electric = [0.0 if h == 0 else h / cop(device['cop_points'], o, 37.5) + 13 for h, o in zip(heat, outdoor)]
    curve = {**CURVE, 'room_target_correction_gain': 0.0}
    slots = [(f'slot{k}', r, o, e) for k, (r, o, e) in enumerate(zip(room, outdoor, electric))]
    # The curve gives 37.5 °C only at 1 °C; elsewhere the flow differs, so the heat is slightly off.
    result = estimate(slots, device, {**curve, 'min_flow_temperature_c': 37.5, 'max_flow_temperature_c': 37.5}, 13, 20)
    assert [result['model_parameters'][name] for name in NAMES] == pytest.approx(HOUSE, rel=0.08)
    assert (result['start'], result['end']) == ('slot0', f'slot{len(slots) - 1}')
    with pytest.raises(BackendError) as error:
        estimate([], device, curve, 13, 20)
    assert error.value.reason == 'heat_model_insufficient'


def test_the_idle_input_is_measured_from_slots_without_compressor_operation():
    device = profile('wolf_cha07')
    # Idle around 38 W with a few higher idle means; heating slots are far above half the minimum input.
    electric = [36.0, 38.9, 37.2, 41.3] * 10 + [900.0, 1500.0, None] * 10
    assert idle_power(device, electric) == 45.0
    assert idle_power(device, [38.9] * 11 + [900.0] * 50) is None
    assert idle_power({**device, 'thermal_min_points': []}, [38.9] * 50) is None


def test_a_higher_measured_idle_input_is_used_for_the_conversion_and_reported():
    room, outdoor, heat = simulate(days=3)
    device = profile('wolf_cha07')
    flow = {**CURVE, 'room_target_correction_gain': 0.0, 'min_flow_temperature_c': 37.5, 'max_flow_temperature_c': 37.5}
    electric = [40.0 if h == 0 else h / cop(device['cop_points'], o, 37.5) + 40 for h, o in zip(heat, outdoor)]
    slots = [(f'slot{k}', r, o, e) for k, (r, o, e) in enumerate(zip(room, outdoor, electric))]
    result = estimate(slots, device, flow, 13, 20)
    assert result['idle_w'] == 40.0
    assert [result['model_parameters'][name] for name in NAMES] == pytest.approx(HOUSE, rel=0.08)


def defrosting_house(days=3, seed=2):
    """The synthetic house with a short defrost (heat drawn from the circuit) after every burst."""
    step = transition(HOUSE)
    rng = random.Random(seed)
    room, outdoor, heat = [], [], []
    r = m = 20.5
    from math import pi, sin
    for k in range(days * 288):
        o = 2 + 5 * sin(2 * pi * k / 288)
        phase = k % 27
        h = 4000.0 if phase < 9 and r < 21.5 else -1500.0 if phase == 9 else 0.0
        room.append(r + rng.gauss(0, 0.03))
        outdoor.append(o)
        heat.append(h)
        r, m = (step[0][0] * r + step[0][1] * m + step[0][2] * h + step[0][3] * o,
                step[1][0] * r + step[1][1] * m + step[1][2] * h + step[1][3] * o)
    return room, outdoor, heat


def test_a_heat_meter_replaces_the_cop_conversion_and_keeps_the_defrost_slots():
    room, outdoor, heat = defrosting_house()
    device = profile('wolf_cha07')
    # The electrical power would give a different heat; with the meter it is not converted.
    slots = [(f'slot{k}', r, o, 2000.0 if h else 13.0, h) for k, (r, o, h) in enumerate(zip(room, outdoor, heat))]
    result = estimate(slots, device, CURVE, 13, 20)
    assert result['heat_basis'] == 'measured'
    # The mass ratio is the least identifiable value of three days; the others are close.
    assert [result['model_parameters'][name] for name in NAMES] == pytest.approx(HOUSE, rel=0.15)
    # Without negative heat the windows around every defrost would be lost.
    assert result['training_windows'] + result['validation_windows'] > len(slots) // 6 * 0.8


def test_a_heat_meter_covering_too_little_of_the_history_is_not_used():
    room, outdoor, heat = simulate(days=3)
    device = profile('wolf_cha07')
    electric = [0.0 if h == 0 else h / cop(device['cop_points'], o, 37.5) + 13 for h, o in zip(heat, outdoor)]
    slots = [(f'slot{k}', r, o, e, h if k > len(room) // 5 else None)
             for k, (r, o, e, h) in enumerate(zip(room, outdoor, electric, heat))]
    curve = {**CURVE, 'room_target_correction_gain': 0.0, 'min_flow_temperature_c': 37.5, 'max_flow_temperature_c': 37.5}
    assert estimate(slots, device, curve, 13, 20)['heat_basis'] == 'computed'
