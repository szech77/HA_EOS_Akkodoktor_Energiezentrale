"""Vehicle charging limits in EOS: only a confirmed write counts, a failure stays visible."""
from time import monotonic
from unittest.mock import Mock, patch

from custom_components.eos_energiezentrale.coordinator import EnergyCoordinator
from custom_components.eos_energiezentrale.energy.control.controller import Controller
from custom_components.eos_energiezentrale.energy.control.settings import Configuration
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from helpers.common import DEFAULTS
from helpers.homeassistant import HomeAssistantCase

CLOCK = 'custom_components.eos_energiezentrale.bridge.eos_sync.monotonic'
ACTIVE = (2300., 1380., (0., .6, 1.), True)


class VehicleLimits(HomeAssistantCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        config = Configuration(dict(DEFAULTS), Mock(), self.directory)
        config.eos = Mock()
        self.app = Controller(Mock(), config)
        self.app.vehicle_profile = ACTIVE
        self.coordinator = EnergyCoordinator(self.hass, self.entry, self.app)

    async def sync(self):
        self.coordinator.eos_sync.schedule_vehicles()
        await self.settle()

    async def test_a_failed_write_withdraws_the_confirmation_and_names_the_reason(self):
        self.app.vehicle_profile_confirmed = ACTIVE
        self.app.config.eos.set_vehicle_charging_limits.side_effect = BackendError(
            'Configured vehicle is missing in EOS', reason='resource_missing')
        await self.sync()
        self.assertIsNone(self.app.vehicle_profile_confirmed)
        self.assertEqual(self.app.errors['vehicle_limits'], 'BackendError')
        self.assertEqual(self.app.error_details['vehicle_limits']['reason'], 'resource_missing')
        # The failure is published with the next snapshot, without waiting for the poll.
        self.assertIn('vehicle_limits', self.coordinator.data['errors'])

    async def test_a_later_confirmed_write_clears_the_failure(self):
        self.app.config.eos.set_vehicle_charging_limits.side_effect = TimeoutError('EOS busy')
        await self.sync()
        self.assertIn('vehicle_limits', self.app.errors)
        self.app.config.eos.set_vehicle_charging_limits.side_effect = None
        # An unconfirmed profile is sent again after 30 s.
        with patch(CLOCK, return_value=monotonic() + 31):
            await self.sync()
        self.assertEqual(self.app.vehicle_profile_confirmed, ACTIVE)
        self.assertIsNotNone(self.app.vehicle_profile_at)
        self.assertNotIn('vehicle_limits', self.app.errors)

    async def test_an_unchanged_failing_profile_is_not_resent_at_once(self):
        self.app.config.eos.set_vehicle_charging_limits.side_effect = OSError('offline')
        await self.sync()
        await self.sync()
        self.assertEqual(self.app.config.eos.set_vehicle_charging_limits.call_count, 1)


def heat_plan(now):
    """A thermal plan and solution of EOS 0.4.0rc4 with synthetic values."""
    from datetime import timedelta
    begin = now.replace(minute=0, second=0, microsecond=0)
    plan = [{'zone_id': 'zone1', 'valid_until': (now + timedelta(minutes=20)).isoformat(), 'intervals': [
        {'start_datetime': (begin + timedelta(minutes=15 * k)).isoformat(),
         'end_datetime': (begin + timedelta(minutes=15 * (k + 1))).isoformat(),
         'min_temperature_c': 20.0, 'target_temperature_c': 21.5, 'max_temperature_c': 24.0} for k in range(8)]}]
    solution = {'start_datetime': begin.isoformat(), 'interval_seconds': 900,
                'controls': {'heatpump1_heat_w': [3000.0] * 8}, 'warnings': []}
    return plan, solution


class HeatPumpPlan(HomeAssistantCase):
    """In Home Assistant EOSSync polls EOS; the heat pump plan reaches the published snapshot."""

    async def asyncSetUp(self):
        from datetime import datetime, timezone
        await super().asyncSetUp()
        options = {**DEFAULTS, 'room_temperature_entity': 'sensor.room', 'outdoor_temperature_entity': 'sensor.outdoor'}
        config = Configuration(options, Mock(), self.directory)
        config.eos = Mock()
        config.eos.solution.return_value = {}
        config.eos.thermal.return_value = heat_plan(datetime.now(timezone.utc))
        self.app = Controller(Mock(), config)
        self.coordinator = EnergyCoordinator(self.hass, self.entry, self.app)

    def planned(self):
        return [row for row in self.app.forecast if row.get('room_target') == 21.5 and row.get('heat_planned') == 3000.0]

    async def test_the_plan_is_polled_and_survives_the_next_forecast(self):
        self.coordinator.eos_sync.schedule_polling()
        self.assertIn('thermal', self.coordinator.eos_sync.poll_tasks)
        await self.settle()
        await self.coordinator.eos_sync.poll('thermal')
        self.assertTrue(self.planned())
        await self.coordinator.eos_sync.poll('solution')
        self.assertTrue(self.planned())
        self.assertNotIn('thermal', self.app.errors)

    async def test_without_heat_sensors_nothing_is_polled_and_a_shown_plan_is_cleared(self):
        await self.coordinator.eos_sync.poll('thermal')
        self.app.config.options.pop('room_temperature_entity')
        self.app.config.eos.thermal.reset_mock()
        self.coordinator.eos_sync.schedule_polling()
        await self.settle()
        self.app.config.eos.thermal.assert_not_called()
        self.assertEqual(self.planned(), [])
        self.coordinator.eos_sync.schedule_polling()
        self.assertNotIn('thermal', {kind for kind, task in self.coordinator.eos_sync.poll_tasks.items() if not task.done()})
