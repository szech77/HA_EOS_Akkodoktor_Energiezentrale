"""Recorder history sent to EOS: minute samples, holding, and only minutes EOS lacks."""
from datetime import datetime, timedelta, timezone

import pytest

from custom_components.eos_energiezentrale.energy.eos.heat_history import HOLD_S, minutes, missing, send, stored
from custom_components.eos_energiezentrale.energy.eos.measurements import HEAT_POWER_KEY, HEAT_THERMAL_KEY, OUTDOOR_KEY, ROOM_KEY
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError

START = datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)
T0 = START.timestamp()


def iso(seconds):
    return datetime.fromtimestamp(T0 + seconds, timezone.utc).isoformat().replace('+00:00', 'Z')


def test_a_reading_holds_until_the_next_change_and_an_invalid_state_ends_it():
    changes = [(T0 - 30, 21.04), (T0 + 150, 21.5), (T0 + 290, None), (T0 + 400, 99.0), (T0 + 470, 22.0)]
    values = minutes(changes, T0, T0 + 600, 'room')
    assert values == {T0: 21.04, T0 + 60: 21.04, T0 + 120: 21.04, T0 + 180: 21.5, T0 + 240: 21.5,
                      T0 + 480: 22.0, T0 + 540: 22.0}


def test_a_hold_ends_after_three_hours_without_a_change():
    values = minutes([(T0, 20.0)], T0, T0 + HOLD_S + 300, 'room')
    assert max(values) == T0 + HOLD_S and min(values) == T0


def test_power_is_rounded_to_a_tenth_and_negative_power_is_no_measurement():
    assert minutes([(T0, 812.345), (T0 + 60, -5.0)], T0, T0 + 120, 'power') == {T0: 812.3}


def test_minutes_with_a_stored_eos_sample_nearby_are_left_alone():
    values = {T0 + 60 * k: 20.0 for k in range(6)}
    times = stored({'data': {iso(70): 20.1, iso(200): None}})
    # 0/60/120 are within 90 s of 70; 180/240 within 90 s of the invalid sample at 200.
    assert missing(values, times) == {T0 + 300: 20.0}


def test_an_unexpected_series_answer_is_rejected():
    for answer in ([], {'data': ['x']}, {'data': {'not a time': 1}}):
        with pytest.raises(ValueError, match='Invalid EOS measurement series'):
            stored(answer)


class EOS:
    def __init__(self, keys=(ROOM_KEY, OUTDOOR_KEY, HEAT_POWER_KEY), present=None):
        self.keys = list(keys)
        self.present = present or {}
        self.calls = []

    def __call__(self, url, method='GET', payload=None):
        self.calls.append((method, url, payload))
        if url.endswith('/v1/measurement/keys'):
            return self.keys
        if '/v1/measurement/series?' in url:
            key = next(name for name in self.keys if f'key={name}' in url)
            return {'data': self.present.get(key, {})} if method == 'GET' else {'data': {}}
        raise AssertionError(url)


def test_only_missing_minutes_are_sent_per_key_without_values_in_the_result():
    end = START + timedelta(minutes=10)
    eos = EOS(present={ROOM_KEY: {iso(k * 60): 21.0 for k in range(5, 10)}})
    history = {'room': [(T0, 21.0)], 'outdoor': [(T0, 3.0)], 'power': [(T0, 0.0)]}
    result = send(eos, 'http://eos', history, START, end)
    # Minute 4 lies within 90 s of the stored sample at minute 5.
    assert result == {'sent': {'room': 4, 'outdoor': 10, 'power': 10},
                      'start': START.isoformat(), 'end': end.isoformat()}
    writes = {url.split('key=')[1]: payload for method, url, payload in eos.calls if method == 'PUT'}
    assert set(writes) == {ROOM_KEY, OUTDOOR_KEY, HEAT_POWER_KEY}
    assert writes[ROOM_KEY] == {'data': {datetime.fromtimestamp(T0 + k * 60, timezone.utc).isoformat(): 21.0
                                         for k in range(4)}, 'dtype': 'float64', 'tz': 'UTC'}


def test_nothing_is_written_when_eos_has_everything_or_lacks_the_keys():
    end = START + timedelta(minutes=3)
    full = {key: {iso(k * 60): 1.0 for k in range(3)} for key in (ROOM_KEY, OUTDOOR_KEY)}
    eos = EOS(keys=(ROOM_KEY, OUTDOOR_KEY), present=full)
    result = send(eos, 'http://eos', {'room': [(T0, 21.0)], 'outdoor': [(T0, 3.0)], 'power': [(T0, 5.0)]},
                  START, end)
    # Without the power key in EOS (no power sensor in the setup) power is not sent.
    assert result['sent'] == {'room': 0, 'outdoor': 0}
    assert not [call for call in eos.calls if call[0] == 'PUT']
    with pytest.raises(BackendError) as error:
        send(EOS(keys=(HEAT_POWER_KEY,)), 'http://eos', {'room': []}, START, end)
    assert error.value.reason == 'heat_keys_missing'


def test_minutes_of_hot_water_charging_carry_no_zone_heat():
    end = START + timedelta(minutes=5)
    eos = EOS(keys=(ROOM_KEY, OUTDOOR_KEY, HEAT_POWER_KEY, HEAT_THERMAL_KEY))
    history = {'room': [(T0, 21.0)], 'outdoor': [(T0, 3.0)], 'power': [(T0, 2400.0)], 'thermal': [(T0, 7100.0)],
               # Charging during minutes 1 and 2; minute 3 is unknown and keeps the measured values.
               'dhw': [(T0, False), (T0 + 60, True), (T0 + 180, None)]}
    result = send(eos, 'http://eos', history, START, end)
    assert result['sent'] == {'room': 5, 'outdoor': 5, 'power': 5, 'thermal': 5}
    writes = {url.split('key=')[1]: payload['data'] for method, url, payload in eos.calls if method == 'PUT'}
    assert list(writes[HEAT_POWER_KEY].values()) == [2400.0, 0.0, 0.0, 2400.0, 2400.0]
    assert list(writes[HEAT_THERMAL_KEY].values()) == [7100.0, 0.0, 0.0, 7100.0, 7100.0]
    assert set(writes[ROOM_KEY].values()) == {21.0}


def test_measured_heat_is_sent_with_the_defrost_values():
    end = START + timedelta(minutes=3)
    eos = EOS(keys=(ROOM_KEY, OUTDOOR_KEY, HEAT_THERMAL_KEY))
    history = {'room': [(T0, 21.0)], 'outdoor': [(T0, 3.0)],
               'thermal': [(T0, 5200.04), (T0 + 60, -1450.0), (T0 + 120, -90000.0)]}
    result = send(eos, 'http://eos', history, START, end)
    assert result['sent'] == {'room': 3, 'outdoor': 3, 'thermal': 2}
    writes = {url.split('key=')[1]: payload for method, url, payload in eos.calls if method == 'PUT'}
    # A value beyond the plausible defrost range is a sensor fault and ends the hold.
    assert list(writes[HEAT_THERMAL_KEY]['data'].values()) == [5200.0, -1450.0]
