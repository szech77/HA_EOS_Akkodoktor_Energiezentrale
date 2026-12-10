"""The controller recommends an SG-Ready state in shadow operation and switches nothing for it."""
from datetime import timedelta

import pytest

from helpers.common import NOW
import helpers.controller as requirements


@pytest.fixture
def control():
    fixture = requirements.ControllerCase()
    fixture.setUp()
    states = fixture.states

    def with_heat_pump(**values):
        rows = states(**values)
        when = values.get('when', NOW)
        rows.update({'sensor.room': requirements.state(21.4, '°C', when),
                     'sensor.outdoor': requirements.state(3, '°C', when),
                     'sensor.dhw': requirements.state(50, '°C', when),
                     'input_boolean.stove': {'state': fixture.stove, 'attributes': {}, 'last_updated': NOW.isoformat()}})
        return rows

    fixture.stove = 'off'
    fixture.states = with_heat_pump
    fixture.config.options.update(room_temperature_entity='sensor.room', outdoor_temperature_entity='sensor.outdoor',
                                  sg_dhw_temperature_entity='sensor.dhw', sg_block_request_entity='input_boolean.stove')
    try:
        yield fixture
    finally:
        fixture.doCleanups()


def tick(control, minutes=0):
    now = NOW + timedelta(minutes=minutes)
    control.ha.states.return_value = control.states(soc=.4, when=now)
    control.app.tick(now, minutes * 60)
    return control.app.snapshot(now)


def test_switched_off_there_is_no_recommendation(control):
    control.stove = 'on'
    assert tick(control)['sg_ready'] is None


def test_the_stove_request_is_recommended_as_block_without_switching(control):
    control.config.options.update(sg_mode='shadow')
    control.stove = 'on'
    view = tick(control)['sg_ready']
    assert (view['mode'], view['state'], view['reason']) == ('shadow', 1, 'external_request')
    assert not any('stove' in str(call) for call in control.ha.set.call_args_list)
    control.stove = 'off'
    # Without an EOS heat plan the heat pump runs normally.
    assert tick(control, 1)['sg_ready']['reason'] == 'no_plan'


def test_the_configured_inputs_reach_the_diagnostics_even_when_switched_off(control):
    control.stove = 'on'
    rows = {row['key']: row for row in tick(control)['heat_inputs']}
    assert set(rows) == {'sg_block_request', 'sg_dhw_temperature'}
    assert rows['sg_block_request']['state'] is True and rows['sg_dhw_temperature']['value'] == 50
