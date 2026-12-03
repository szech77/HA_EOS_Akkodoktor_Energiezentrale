"""A short gap in the wallbox power reading does not end a running plan-based charge."""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from custom_components.eos_energiezentrale.energy.contracts import WallboxReading
from custom_components.eos_energiezentrale.energy.controller import VEHICLE_POWER_GAP_S, WALLBOX_READ_HOLD_S
from custom_components.eos_energiezentrale.energy.settings import daily_settings
from custom_components.eos_energiezentrale.energy.status import view_state
from test_energy import NOW
import test_requirements as requirements

DEPARTURE = NOW + timedelta(hours=4)


def reading(**values):
    return WallboxReading(**{'watts': 0, 'status': 'connected', 'enabled': False, 'phases': 3, 'amps': 6,
                             'step': 1, 'maximum': 16, 'sample': NOW, 'max_phases': 3,
                             'nominal_voltage': 230, **values})


@pytest.fixture
def case():
    harness = requirements.ControllerRequirements()
    harness.setUp()
    harness.box.features = SimpleNamespace(phase_switching=False, optional_connection=True)
    harness.box.read.return_value = reading()
    try:
        yield harness
    finally:
        harness.doCleanups()


def tick(case, seconds, box):
    now = NOW + timedelta(seconds=seconds)
    case.ha.states.return_value = case.states(when=now)
    case.box.read.return_value = replace(box, sample=now)
    case.app.tick(now, seconds)
    return view_state(case.app.snapshot(now), now)


def plan_charging(case):
    """Plan-based grid charging runs with a confirmed goal and confirmed limits."""
    case.config.daily = daily_settings({'schedule': 'once', 'departure': DEPARTURE.isoformat(),
                                        'target_soc': 70}, 20)
    case.app.set_armed(True)
    for offset in (0, 134):
        case.eos.plan.return_value = case.plan(NOW + timedelta(seconds=offset))
        view = tick(case, offset, reading())
    assert view['vehicle_planning'] is None
    case.box.charge.assert_called()
    charging = reading(enabled=True, amps=case.box.charge.call_args.args[0], watts=4000, status='charging')
    tick(case, 140, charging)
    case.eos.set_vehicle_goal.reset_mock()
    case.box.charge.reset_mock()
    return charging


def test_one_missing_power_reading_keeps_the_eos_goal_and_the_plan(case):
    charging = plan_charging(case)
    view = tick(case, 145, replace(charging, watts=None))
    # No charge command without the reading, but goal, limits and plan stay valid.
    case.box.charge.assert_not_called()
    case.eos.set_vehicle_goal.assert_not_called()
    assert view['vehicle_planning'] is None
    assert view['vehicle_limits']['confirmed'] is True
    paused = replace(charging, enabled=False, watts=0, status='connected')
    # Charging resumes from the existing plan instead of waiting for EOS to replan.
    for seconds in (150, 160):
        view = tick(case, seconds, paused)
        assert view['vehicle_planning'] is None
    case.box.charge.assert_called()
    case.eos.set_vehicle_goal.assert_not_called()


def test_a_lasting_power_gap_still_marks_the_vehicle_not_ready(case):
    charging = plan_charging(case)
    missing = replace(charging, watts=None)
    # The first WALLBOX_READ_HOLD_S hold the last reading; the power gap starts afterwards.
    start = 140 + WALLBOX_READ_HOLD_S + 1
    for seconds in (145, start, start + 60, start + VEHICLE_POWER_GAP_S):
        tick(case, seconds, missing)
    case.eos.set_vehicle_goal.assert_not_called()
    view = tick(case, start + VEHICLE_POWER_GAP_S + 10, missing)
    case.eos.set_vehicle_goal.assert_called_once_with('ev1', 0, None)
    assert view['vehicle_limits']['confirmed'] is False or view['vehicle_limits']['profile'][-1] is False


@pytest.mark.parametrize('change', [{'status': 'disconnected'}, {'maximum': 10}])
def test_a_real_change_is_never_hidden_by_the_gap(case, change):
    charging = plan_charging(case)
    tick(case, 145, replace(charging, watts=None, **change))
    assert case.app.vehicle_profile[-1] is False or case.app.vehicle_profile[0] != 16 * 3 * 230
