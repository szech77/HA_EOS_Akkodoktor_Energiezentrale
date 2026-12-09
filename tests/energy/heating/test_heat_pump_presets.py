"""Heat pump data copied from the manufacturer documents and the EOS profile built from it.

The tables below are transcribed independently from the documents named in ``presets.py``;
every model value must match them.
"""
import json

import pytest

from custom_components.eos_energiezentrale.energy.heating.presets import MODELS, catalogue, profile, usable
from custom_components.eos_energiezentrale.energy.heating.room_model import cop
from helpers.common import FIXTURES

# Lambda Technisches Datenblatt EU-L Serie 2026/4, S. 7 (EN14511) and S. 3 (Heizleistung variabel), S. 4.
LAMBDA_2026 = {
    'lambda_eu10l': ('3,6 6,02 5,6 5,21 9,7 3,68 7,8 2,82 6,5 4,76 4,7 3,68 9,4 2,42',
                     '2,1 13,7 1,7 10,9 1,3 9,2 1,1 8,5', 4.9),
    'lambda_eu13l': ('5,2 6,04 8,3 5,22 13,0 3,70 10,8 3,05 5,2 4,61 5,4 3,77 12,4 2,62',
                     '3,3 16,8 2,9 13,5 3,3 12,9 3,3 12,4', 5.3),
    'lambda_eu15l': ('6,0 5,89 10,1 5,11 14,9 3,83 15,0 3,19 6,3 4,47 6,1 3,47 14,8 2,71',
                     '5,1 20,4 4,5 15,7 3,9 15,3 3,7 15,1', 5.7),
    'lambda_eu20l': ('10,1 5,74 12,0 5,04 20,0 3,70 17,9 3,10 10,6 4,56 12,1 3,69 21,0 2,62',
                     '6,7 28,3 5,6 25,1 4,6 20,8 4,6 20,1', 10.0),
    'lambda_eu35l': ('12,1 6,01 18,0 5,21 32,0 3,53 28,5 2,87 20,5 4,67 15,1 3,86 32,0 2,59',
                     '8,5 40,0 7,0 37,7 6,1 34,1 6,2 33,4', 18.8),
    # Older sheet (PDF of 08.01.2024), the only one with the EU08L.
    'lambda_eu08l': ('4,1 5,77 8,2 5,19 8,4 3,79 6,7 3,02 4,6 4,46 4,4 3,55 8,1 2,55',
                     '2,2 10,9 2,0 10,3 2,1 8,4 2,1 8,1', 3.7),
}
# Row order of the Lambda tables.
LAMBDA_RATED = ((7, 35), (2, 35), (-7, 35), (-15, 35), (7, 45), (7, 55), (-7, 55))
LAMBDA_RANGES = ((7, 35), (2, 35), (-7, 35), (-7, 55))
# WOLF CHA Betriebsanleitung für die Fachkraft 3066072_201912, S. 99, 100 and 127.
WOLF = {
    'wolf_cha07': ({(2, 35): (5.15, 4.54), (7, 35): (4.50, 5.47), (10, 35): (2.97, 5.88), (-7, 35): (5.88, 2.73),
                    (-10, 55): (5.9, 1.86)},
                   {(2, 35): (1.9, 7.0), (7, 35): (2.2, 7.0), (-7, 35): (1.6, 6.8)}, 4.8),
    'wolf_cha10': ({(2, 35): (5.75, 4.65), (7, 35): (4.10, 5.72), (10, 35): (3.75, 6.05), (-7, 35): (7.95, 2.88),
                    (-10, 55): (7.4, 1.75)},
                   {(2, 35): (3.0, 10.0), (7, 35): (3.5, 10.0), (-7, 35): (2.2, 9.8)}, 5.75),
}


# Technische Parameter nach (EU) Nr. 813/2013, S. 127: COPd at Tj −10/−7/+2/+7/+12 °C, low and medium
# temperature application. Flow temperatures per EN 14825 average climate, variable outlet.
WOLF_COPD = {
    'wolf_cha07': ('2,55 2,95 5,08 6,27 6,85', '1,86 2,22 3,68 5,11 6,01'),
    'wolf_cha10': ('2,52 2,92 4,69 6,89 7,43', '1,75 2,09 3,45 5,07 6,60'),
}
EN14825_TJ = (-10, -7, 2, 7, 12)
EN14825_FLOWS = ((35.3, 34, 30, 27, 24), (55.3, 52, 42, 36, 30))


def numbers(text):
    return [float(item.replace(',', '.')) for item in text.split()]


@pytest.mark.parametrize('key', sorted(LAMBDA_2026))
def test_lambda_values_match_the_datasheet(key):
    rated, ranges, power = LAMBDA_2026[key]
    values = numbers(rated)
    expected = {point: (values[2 * i], values[2 * i + 1]) for i, point in enumerate(LAMBDA_RATED)}
    model = MODELS[key]
    assert {(o, f): (heat, cop) for o, f, heat, cop, _ in model.rated} == expected
    values = numbers(ranges)
    assert {(o, f): (low, high) for o, f, low, high in model.ranges} == {
        point: (values[2 * i], values[2 * i + 1]) for i, point in enumerate(LAMBDA_RANGES)}
    assert model.max_electric_kw == power
    assert model.outdoor_c == (-22, 40) and model.flow_c == (12, 70)


@pytest.mark.parametrize('key', sorted(WOLF))
def test_wolf_values_match_the_technician_manual(key):
    rated, ranges, power = WOLF[key]
    model = MODELS[key]
    assert {(o, f): (heat, cop) for o, f, heat, cop, _ in model.rated} == rated
    assert {(o, f): (low, high) for o, f, low, high in model.ranges} == ranges
    assert model.max_electric_kw == power
    assert model.standby_w == 13
    assert model.outdoor_c == (-22, 40) and model.flow_c == (20, 70)


def test_every_lambda_and_wolf_model_is_offered():
    assert set(MODELS) == set(LAMBDA_2026) | set(WOLF)


@pytest.mark.parametrize('key', sorted(MODELS))
def test_the_profile_has_the_eos_format_and_no_contradictions(key):
    result = profile(key)
    assert result['profile_id'] == key and result['heat_pump_type'] == 'air_to_water'
    assert result['provenance']['quality'] == 'manufacturer_documented'
    assert result['provenance']['source']
    # Operating points would make EOS ignore the COP map; single rated points cannot form one.
    assert 'operating_points' not in result
    for points in ('cop_points', 'thermal_max_points', 'thermal_min_points'):
        coordinates = [(p['delivery_temperature_c'], p['outdoor_temperature_c']) for p in result[points]]
        assert len(coordinates) == len(set(coordinates))
    maxima = {(p['delivery_temperature_c'], p['outdoor_temperature_c']): p['thermal_power_w']
              for p in result['thermal_max_points']}
    for point in result['thermal_min_points']:
        assert point['thermal_power_w'] <= maxima[(point['delivery_temperature_c'], point['outdoor_temperature_c'])]
    assert all(p['cop'] > 0 for p in result['cop_points'])
    json.dumps(result, allow_nan=False)


def test_a_single_point_flow_temperature_is_only_kept_at_the_coldest_outdoor_temperature():
    # Lambda A7W45 would otherwise hold COP 4.76 at 45 °C for every outdoor temperature.
    flows = {p['delivery_temperature_c'] for p in profile('lambda_eu10l')['cop_points']}
    assert flows == {35, 55}
    assert usable([(7, 45, 1), (-7, 35, 2), (7, 35, 3)]) == [(-7, 35, 2), (7, 35, 3)]


@pytest.mark.parametrize('key', sorted(WOLF_COPD))
def test_wolf_copd_matches_the_erp_table(key):
    expected = [(tj, flow, value) for text, flows in zip(WOLF_COPD[key], EN14825_FLOWS)
                for tj, flow, value in zip(EN14825_TJ, flows, numbers(text))]
    assert list(MODELS[key].copd) == expected


@pytest.mark.parametrize('key', sorted(WOLF_COPD))
def test_the_wolf_cop_map_reproduces_the_documented_copd(key):
    points = profile(key)['cop_points']
    for tj, flow, value in MODELS[key].copd:
        assert cop(points, tj, flow) == pytest.approx(value, rel=0.035)
    # Colder than −10 °C the Carnot efficiency is held, so the COP keeps falling.
    assert cop(points, -20, 35) < cop(points, -15, 35) < cop(points, -10, 35)
    # Warmer than +12 °C the COP is held instead of rising with the smaller lift.
    assert cop(points, 35, 35) == cop(points, 12, 35)
    assert profile(key)['cop_includes_defrost'] is True


@pytest.mark.parametrize('key', sorted(WOLF))
def test_the_wolf_capacity_curves_agree_with_the_documented_ranges(key):
    diagram = {(o, f): (low, high) for f, rows in MODELS[key].diagram.items() for o, low, high in rows if f == 35}
    for point, (low, high) in WOLF[key][1].items():
        if point in diagram:
            assert diagram[point][1] == pytest.approx(high, abs=0.15)
            # A higher minimum only shortens the modulation range EOS may plan with.
            assert diagram[point][0] >= low - 0.15


def _slices(points):
    slices = {}
    for point in points:
        slices.setdefault(point['delivery_temperature_c'], []).append(point['outdoor_temperature_c'])
    return slices


@pytest.mark.parametrize('key', sorted(WOLF))
def test_eos_can_use_the_wolf_maps_across_the_heating_range(key):
    # EOS only uses a map value when the flow lies between two levels whose outdoor ranges cover it.
    result = profile(key)
    for name in ('cop_points', 'thermal_max_points', 'thermal_min_points'):
        slices = _slices(result[name])
        levels = sorted(slices)
        for flow in range(25, 56):
            below = max(level for level in levels if level <= flow)
            above = min(level for level in levels if level >= flow)
            for level in (below, above):
                assert min(slices[level]) <= -20 and max(slices[level]) >= 35, (name, flow, level)


def test_capacity_is_sent_in_watts():
    points = profile('lambda_eu20l')['thermal_max_points']
    assert {'outdoor_temperature_c': -7, 'delivery_temperature_c': 55, 'thermal_power_w': 20100.0} in points


def test_the_catalogue_shows_input_power_and_source_for_each_rated_point():
    rows = {row['key']: row for row in catalogue()}
    cha = rows['wolf_cha07']
    assert cha['label'] == 'Wolf CHA-07/400V' and cha['max_electric_power_w'] == 4800
    point = next(p for p in cha['rated'] if (p['outdoor_c'], p['flow_c']) == (2, 35))
    assert point == {'outdoor_c': 2, 'flow_c': 35, 'heat_w': 5150, 'cop': 4.54, 'electric_w': 1134,
                     'basis': 'EN 14511'}
    assert rows['lambda_eu08l']['standby_power_w'] is None
    assert '2026/4' in rows['lambda_eu35l']['source']['version']


def test_unknown_models_have_no_profile():
    with pytest.raises(KeyError):
        profile('lambda_eu99l')


def test_profiles_match_the_eos_schema():
    """Field names and required fields of HeatPumpProfile in the EOS 0.4.0rc4 API."""
    schema = json.loads((FIXTURES / 'eos_heat_pump_profile_schema.json').read_text(encoding='utf-8'))
    for key in MODELS:
        result = profile(key)
        assert set(schema['HeatPumpProfile']['required']) <= set(result)
        assert set(result) <= set(schema['HeatPumpProfile']['properties'])
        assert set(result['provenance']) <= set(schema['HeatPumpProvenance']['properties'])
        assert result['provenance']['quality'] in schema['HeatPumpProvenance']['properties']['quality']['enum']
