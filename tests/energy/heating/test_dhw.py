"""Hot water charging: its heat goes to the cylinder, so the heating zone gets none."""
from datetime import timedelta

import pytest

from custom_components.eos_energiezentrale.energy.heating.dhw import (
    DHW_MAX_AGE_S, dhw_active, dhw_fractions, dhw_value, validate_dhw_options,
)
from helpers.common import NOW

OPTIONS = {'heat_dhw_entity': 'sensor.valve', 'heat_dhw_state': 'warmwasser'}


def states(state, age_s=0):
    return {'sensor.valve': {'state': state, 'last_reported': (NOW - timedelta(seconds=age_s)).isoformat()}}


@pytest.mark.parametrize(('state', 'expected'), [
    ('warmwasser', True), ('Warmwasser', True), ('Heizen', False), ('standby', False),
    ('unavailable', None), ('unknown', None), ('', None), (None, None),
])
def test_the_configured_state_means_hot_water_and_an_unknown_state_is_no_evidence(state, expected):
    assert dhw_value(state, 'warmwasser') is expected
    assert dhw_active(states(state), OPTIONS, NOW) is expected


def test_a_state_reported_only_on_change_holds_for_hours_but_not_forever():
    assert dhw_active(states('warmwasser', 2 * 3600), OPTIONS, NOW) is True
    assert dhw_active(states('warmwasser', DHW_MAX_AGE_S + 1), OPTIONS, NOW) is None
    assert dhw_active(states('warmwasser', -60), OPTIONS, NOW) is None


def test_without_an_entity_hot_water_is_unknown():
    assert dhw_active(states('warmwasser'), {}, NOW) is None
    assert dhw_active({}, OPTIONS, NOW) is None


def test_a_binary_sensor_uses_on_by_default():
    rows = {'binary_sensor.dhw': {'state': 'on', 'last_updated': NOW.isoformat()}}
    assert dhw_active(rows, {'heat_dhw_entity': 'binary_sensor.dhw'}, NOW) is True


def test_fractions_cover_the_charging_share_of_each_slot():
    # Charging from 2.5 to 12 minutes, then heating; an unknown state does not count.
    changes = [(0, False), (150, True), (720, False), (900, None), (960, True)]
    assert dhw_fractions(changes, 0, 1200, 300) == {0: 0.5, 300: 1.0, 600: 0.4, 900: 0.8}


def test_a_charging_state_holds_at_most_the_maximum_age_and_never_past_the_end():
    fractions = dhw_fractions([(0, True)], 0, DHW_MAX_AGE_S + 3600, 3600)
    assert sum(fractions.values()) * 3600 == DHW_MAX_AGE_S
    assert dhw_fractions([(0, True)], 0, 450, 300) == {0: 1.0, 300: 0.5}
    # A change before the period counts from its start.
    assert dhw_fractions([(-500, True), (100, False)], 0, 300, 300) == {0: 100 / 300}


@pytest.mark.parametrize('options', [
    {'heat_dhw_entity': 'switch.valve'}, {'heat_dhw_entity': 'sensor.valve x'}, {'heat_dhw_entity': 5},
    {'heat_dhw_state': 'unavailable'}, {'heat_dhw_state': ''}, {'heat_dhw_state': ' on'}, {'heat_dhw_state': 'a\nb'},
])
def test_invalid_hot_water_options_are_rejected(options):
    with pytest.raises(ValueError):
        validate_dhw_options(options)


def test_valid_hot_water_options_pass():
    validate_dhw_options({})
    validate_dhw_options(OPTIONS)
    validate_dhw_options({'heat_dhw_entity': 'binary_sensor.dhw', 'heat_dhw_state': 'on'})
