"""EOS heat pump plan: room band and planned heat as forecast rows, and the fixed cause of a missing plan."""
from datetime import datetime, timedelta, timezone

import pytest

from custom_components.eos_energiezentrale.energy.eos.thermal import cause, merge, not_planned, plan_rows, strip

NOW = datetime(2026, 12, 9, 17, 40, tzinfo=timezone.utc)
START = datetime(2026, 12, 9, 17, 30, tzinfo=timezone.utc)


def iso(moment):
    return moment.isoformat().replace('+00:00', 'Z')


def interval(index, target):
    begin = START + timedelta(minutes=15 * index)
    return {'start_datetime': iso(begin), 'end_datetime': iso(begin + timedelta(minutes=15)),
            'min_temperature_c': 20.0, 'target_temperature_c': target, 'max_temperature_c': 24.0, 'heating_allowed': True}


def plan(valid_until=NOW + timedelta(minutes=20), intervals=None):
    return [{'zone_id': 'zone1', 'valid_until': iso(valid_until),
             'intervals': intervals if intervals is not None else [interval(k, 21.0 + k / 10) for k in range(4)]}]


def solution(heat=(0.0, 7067.1, 7060.0, 0.0), start=START, warnings=()):
    return {'start_datetime': start.isoformat(), 'interval_seconds': 900, 'controls': {'heatpump1_heat_w': list(heat)},
            'warnings': list(warnings)}


def test_room_band_and_planned_heat_become_rows_from_now_on():
    rows = plan_rows(plan(), solution(), NOW)
    assert [row['time'] for row in rows] == [NOW.isoformat()] + [
        (START + timedelta(minutes=15 * k)).isoformat() for k in range(1, 4)]
    assert rows[0] == {'time': NOW.isoformat(), 'end': (START + timedelta(minutes=15)).isoformat(),
                       'room_min': 20.0, 'room_target': 21.0, 'room_max': 24.0, 'heat_planned': 0.0}
    assert rows[1]['heat_planned'] == 7067.1 and rows[1]['room_target'] == 21.1


def test_an_expired_plan_or_an_old_solution_shows_nothing():
    assert plan_rows(plan(valid_until=NOW - timedelta(seconds=1)), None, NOW) == []
    old = solution(start=NOW - timedelta(hours=1, seconds=1))
    assert plan_rows([], old, NOW) == []
    # The room band alone is still shown without a solution.
    assert {row['room_target'] for row in plan_rows(plan(), None, NOW)} == {21.0, 21.1, 21.2, 21.3}


@pytest.mark.parametrize('answer', [None, {}, [{'zone_id': 'zone2'}], [{'zone_id': 'zone1'}], 'x'])
def test_unexpected_plan_answers_give_no_rows(answer):
    assert plan_rows(answer, {'controls': {'heatpump1_heat_w': 'x'}}, NOW) == []


def test_implausible_values_are_left_out():
    rows = plan_rows(plan(intervals=[{**interval(1, 99.0), 'min_temperature_c': float('nan')}]),
                     solution(heat=(None, -5.0, True, 2000.0)), NOW)
    assert rows[0] == {'time': (START + timedelta(minutes=15)).isoformat(),
                       'end': (START + timedelta(minutes=30)).isoformat(),
                       'room_min': None, 'room_target': None, 'room_max': 24.0}
    assert [row.get('heat_planned') for row in rows] == [None, 2000.0]


@pytest.mark.parametrize(('message', 'expected'), [
    ("Thermal zone 'zone1' needs calibrated building parameters in thermal.zones.<zone>.model_parameters", 'thermal_model'),
    ('The delivered heat of heatpump1 cannot be inferred from its electric power (outside range)', 'thermal_heat_inference'),
    ("The thermal state of zone 'zone1' cannot be estimated: Insufficient contiguous room history", 'thermal_room_history'),
    ('The weather forecast lacks the outdoor temperature (weather_temp_air)', 'thermal_forecast'),
    ('The measurement of the room temperature of zone1 is unusable: stale.', 'thermal_measurement'),
    ('Something new 21.4 W', 'thermal_other'),
    (None, 'thermal_other'),
])
def test_eos_messages_map_to_fixed_causes(message, expected):
    assert cause(message) == expected


def test_only_a_warning_for_this_heat_pump_is_a_missing_plan():
    assert not_planned(solution()) is None
    other = {'code': 'thermal_not_planned', 'message': 'history', 'devices': ['heatpump2']}
    assert not_planned(solution(warnings=[other, {'code': 'appliance_not_planned', 'devices': ['heatpump1']}])) is None
    failure = not_planned(solution(warnings=[{**other, 'devices': ['heatpump1'], 'message': 'Delivered 812 W cannot be inferred'}]))
    assert failure.reason == 'thermal_heat_inference' and '812' not in str(failure)
    assert not_planned(None) is None and not_planned({'warnings': 'x'}) is None


def test_thermal_values_join_the_forecast_row_of_their_interval_and_are_replaced_each_time():
    forecast = [{'time': NOW.isoformat(), 'end': (START + timedelta(minutes=15)).isoformat(), 'price': 30.0},
                {'time': (START + timedelta(minutes=15)).isoformat(), 'end': (START + timedelta(minutes=30)).isoformat(),
                 'price': 31.0}]
    thermal = plan_rows(plan(), solution(), NOW)
    merged = merge(forecast, thermal)
    assert [row.get('price') for row in merged] == [30.0, 31.0, None, None]
    assert merged[1]['heat_planned'] == 7067.1 and merged[3]['room_target'] == 21.3
    assert strip(merged) == forecast
