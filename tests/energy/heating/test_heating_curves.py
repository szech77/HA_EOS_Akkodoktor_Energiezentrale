"""Heating curves from the settings of the heat pump controller, as EOS needs them."""
import pytest

from custom_components.eos_energiezentrale.energy.heating.curves import heating_curve, line, viessmann_flow
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError

# Wolf BM-2 factory setting (Betriebsanleitung für die Fachkraft 3063305_201910, Kap. 31.2).
WOLF = {'heat_curve_type': 'wolf', 'heat_base_flow_c': 20, 'heat_start_c': 18, 'heat_norm_outdoor_c': -16,
        'heat_flow_at_norm_c': 55, 'heat_adjustment': 0, 'heat_room_c': 20}
# Viessmann factory setting: slope 1.4, level 0.
VIESSMANN = {'heat_curve_type': 'viessmann', 'heat_slope': 1.4, 'heat_level': 0, 'heat_room_c': 20,
             'heat_norm_outdoor_c': -12, 'heat_limit_c': 16, 'heat_flow_min_c': 20, 'heat_flow_max_c': 70}
MANUAL = {'heat_curve_type': 'manual', 'heat_norm_outdoor_c': -12, 'heat_limit_c': 15, 'heat_flow_min_c': 25,
          'heat_flow_max_c': 45, 'heat_room_c': 21, 'heat_gain': 1.5}


def test_the_wolf_factory_curve_becomes_the_same_straight_line_in_eos():
    result = heating_curve(WOLF)
    assert result['heating_curve'] == {
        'design_outdoor_temperature_c': -16, 'heating_limit_outdoor_temperature_c': 18,
        'min_flow_temperature_c': 20, 'max_flow_temperature_c': 55,
        'reference_room_temperature_c': 20, 'room_target_correction_gain': 3.5}
    curve = result['heating_curve']
    assert line(curve, -16) == 55 and line(curve, 18) == 20
    assert line(curve, 25) == 20 and line(curve, -25) == 55
    # The manual's example reads 48.2 °C at −10 °C; its straight line gives 48.8 °C.
    assert line(curve, -10) == pytest.approx(48.82, abs=.01)
    assert line(curve, -10) - 48.2 < 1
    assert result['max_deviation_k'] is None
    assert 'device_c' not in result['points'][0]


def test_the_wolf_temperature_adjustment_moves_the_whole_curve():
    # Manual example: adjustment +2 adds (55 − 20) / 10 × 2 = 7 K.
    curve = heating_curve({**WOLF, 'heat_adjustment': 2})['heating_curve']
    assert (curve['min_flow_temperature_c'], curve['max_flow_temperature_c']) == (27, 62)
    assert line(curve, -10) == pytest.approx(48.82 + 7, abs=.01)
    lowered = heating_curve({**WOLF, 'heat_adjustment': -4})['heating_curve']
    assert line(lowered, -10) == pytest.approx(48.82 - 14, abs=.01)


def test_the_viessmann_curve_follows_the_controller_formula_at_both_ends():
    assert viessmann_flow(20, 20, 1.4, 0) == 20
    assert viessmann_flow(-10, 20, 1.4, 0) == pytest.approx(63.17, abs=.01)
    assert viessmann_flow(-10, 20, 1.4, 5) == pytest.approx(68.17, abs=.01)
    result = heating_curve(VIESSMANN)
    curve = result['heating_curve']
    assert curve['max_flow_temperature_c'] == pytest.approx(viessmann_flow(-12, 20, 1.4, 0))
    assert curve['min_flow_temperature_c'] == pytest.approx(viessmann_flow(16, 20, 1.4, 0))
    assert curve['room_target_correction_gain'] > 1
    points = {row['outdoor_c']: row for row in result['points']}
    assert points[-12]['device_c'] == pytest.approx(points[-12]['eos_c'], abs=.01)
    assert points[16]['device_c'] == pytest.approx(points[16]['eos_c'], abs=.01)
    # The bent curve lies above its chord in between; the deviation is reported.
    assert points[2]['device_c'] > points[2]['eos_c']
    assert 0 < result['max_deviation_k'] < 5
    assert min(points) == -17 and max(points) == 21


def test_the_viessmann_flow_limits_of_the_controller_apply():
    curve = heating_curve({**VIESSMANN, 'heat_flow_max_c': 50, 'heat_flow_min_c': 30})['heating_curve']
    assert (curve['min_flow_temperature_c'], curve['max_flow_temperature_c']) == (30, 50)


def test_manual_values_are_taken_as_entered():
    result = heating_curve(MANUAL)
    assert result['heating_curve'] == {
        'design_outdoor_temperature_c': -12, 'heating_limit_outdoor_temperature_c': 15,
        'min_flow_temperature_c': 25, 'max_flow_temperature_c': 45,
        'reference_room_temperature_c': 21, 'room_target_correction_gain': 1.5}
    assert line(result['heating_curve'], -12, room=22) == 45
    assert line(result['heating_curve'], 0, room=22) == pytest.approx(25 + 20 / 27 * 15 + 1.5)


@pytest.mark.parametrize('values,field', [
    ({**WOLF, 'heat_flow_at_norm_c': 15}, 'heat_flow_at_norm_c'),
    ({**WOLF, 'heat_base_flow_c': 30, 'heat_flow_at_norm_c': 25}, 'heat_flow_at_norm_c'),
    ({**WOLF, 'heat_adjustment': 5}, 'heat_adjustment'),
    ({**WOLF, 'heat_start_c': -20}, 'heat_start_c'),
    ({**WOLF, 'heat_start_c': 0, 'heat_norm_outdoor_c': 0}, 'heat_norm_outdoor_c'),
    ({**VIESSMANN, 'heat_slope': 4}, 'heat_slope'),
    ({**VIESSMANN, 'heat_level': float('nan')}, 'heat_level'),
    ({**VIESSMANN, 'heat_room_c': True}, 'heat_room_c'),
    ({**VIESSMANN, 'heat_flow_min_c': 60, 'heat_flow_max_c': 50}, 'heat_flow_min_c'),
    ({**VIESSMANN, 'heat_limit_c': -10, 'heat_norm_outdoor_c': -10}, 'heat_norm_outdoor_c'),
    ({**MANUAL, 'heat_gain': -1}, 'heat_gain'),
    ({**MANUAL, 'heat_flow_min_c': 50, 'heat_flow_max_c': 40}, 'heat_flow_min_c'),
    ({**MANUAL, 'heat_room_c': '21'}, 'heat_room_c'),
    ({**MANUAL, 'heat_curve_type': 'other'}, 'heat_curve_type'),
    ({}, 'heat_curve_type'),
])
def test_invalid_settings_name_the_field_and_return_no_curve(values, field):
    with pytest.raises(BackendError) as error:
        heating_curve(values)
    assert error.value.fields == [field]


def test_a_request_that_is_no_mapping_is_rejected():
    with pytest.raises(BackendError):
        heating_curve(['wolf'])
