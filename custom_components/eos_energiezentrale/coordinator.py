"""Serialize all controller work outside Home Assistant's event loop."""
import asyncio
from copy import copy, deepcopy
from datetime import datetime, timedelta, timezone
from functools import partial
import logging
from pathlib import Path
import sqlite3
from time import monotonic

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .energy.adapters.history import influx_series
from .energy.accounting.ledger import Accounting
from .energy.accounting.history import reconstruct, merge_reconstruction
from .energy.accounting.estimates import MAX_GAP_SECONDS
from .energy.sdk.states import ENTITY
from .energy.eos.setup import EOSSetup, rejected
from .energy.eos.measurements import MeasurementSync
from .energy.control.controller import Controller
from .energy.sdk.values import instant
from .energy.control.charge_plans import next_departure
from .energy.sdk import DeviceNotReady
from .energy.sdk.failures import BackendError
from .energy.control.settings import changed_settings, settings_payload, save
from .energy.measurements.diagnostics import source_diagnostics
from .energy.sdk.issues import IssueLog, TransientGrace, failure_details
from .energy.views.status import view_state
from .energy.accounting.report_values import current_day_values, report_values
from .energy.views.charge import charge_plan
from .energy.views.pv import pv_effects, pv_hours, pv_now, weather_days
from .energy.views.power_profile import battery_origin, day_bounds, power_profile
from .energy.views.pv_report import pv_forecast
from .energy.views.overview_layout import (
    consumer_options, default_layout, live_values, load_layout, needs_period_reports, periods,
    previous_date, previous_periods, save_layout, tile_key, tile_values, validate_layout,
)
from .energy.views.presentation import measured_pv_energy, mode_timeline, node_problems, plan_events
from .bridge.weather_forecast import WeatherForecast

_LOGGER = logging.getLogger(__name__)


class EnergyCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, app):
        super().__init__(hass, _LOGGER, name="EOS Energiezentrale", config_entry=entry)
        self.entry, self.app = entry, app
        self.work_lock = asyncio.Lock()
        self.influx_lock = asyncio.Lock()
        self.closing = False
        self.influx_at = -1000
        self.influx_rows = []
        self.influx_error = False
        self.accounting = None
        self.accounting_cache = {}
        self.accounting_refresh_task = None
        self.accounting_revision = 0
        self.day_historical = None
        # Start page layout, read once in the executor; reports of its month and year tiles.
        self.overview_layout = None
        self.overview_reports = {}
        # Native tile sensors that are enabled in HA, and their month/year/comparison values.
        self.tile_entities = {}
        self.tile_period_values = {}
        self.tile_refresh_task = None
        self.tile_refresh_at = float('-inf')
        self.history_for_view = {'local':[], 'vehicles':{}}
        self.eos_poll_tasks = {}
        self.eos_poll_started = {"plan": float("-inf"), "solution": float("-inf"), "prices": float("-inf")}
        self.battery_sync_task = None
        self.battery_sync_revision = 0
        self.battery_sync_last = float("-inf")
        self.battery_sync_last_revision = -1
        self.goal_sync_tasks = {}
        self.goal_sync_last = {}
        self.vehicle_sync_tasks = {}
        self.vehicle_sync_last = {}
        self.weather_forecast = WeatherForecast(hass)
        self.issue_log = IssueLog(_LOGGER)
        self.accounting_grace = TransientGrace()
        self.control_status = None
        self.eos_run_status = None
        self.eos_setup = EOSSetup(app.config.eos)
        if isinstance(app, Controller):
            app.external_eos_polling = True
            app.external_battery_sync = True
            app.external_goal_sync = True
            app.external_vehicle_sync = True
            for _, child, _ in getattr(app, "controllers", ()):
                child.external_battery_sync = True
                child.external_goal_sync = True
                child.external_vehicle_sync = True

    def _tick(self):
        with self.app.lock:
            clock = monotonic()
            controller = isinstance(self.app, Controller)
            if controller and not self.closing:
                self.app.resume_after_connection(clock)
            paused = False
            try:
                self.app.tick(datetime.now(timezone.utc), clock)
                self.app.errors.pop("device_pending", None)
                if self.app.armed:
                    self.app.errors.pop("runtime", None)
                if controller and self.app.connection_restored():
                    self.app.errors.pop("control_resume", None)
            except DeviceNotReady as error:
                self.app.errors["device_pending"] = error.entity
            except Exception as error:
                if controller and not self.closing and self.app.retry_command(error, clock):
                    # A storage command that briefly lacked its confirmation is sent again
                    # in the next cycle; control stays on.
                    _LOGGER.debug("Storage command retried: %s", type(error).__name__)
                else:
                    self.app.errors.pop("device_pending", None)
                    # An unreachable device pauses control; it resumes on its own (Issue #33).
                    paused = controller and not self.closing and self.app.pause_for_connection(error, clock)
                    self.app.errors.pop("runtime" if paused else "control_resume", None)
                    self._sync_failure(self.app, "control_resume" if paused else "runtime", error)
                    entity = getattr(error, "entity", None)
                    self.app.last_failure = {
                        "type": type(error).__name__,
                        "step": getattr(self.app, "control_step", "unknown"),
                        "at": datetime.now(timezone.utc).isoformat(),
                        "entity": entity if isinstance(entity, str) and ENTITY.fullmatch(entity) else None}
                    self.app.armed = False
                    self.app.restore_pending = False
                    if not self.closing and not paused:
                        try:
                            self.app.remember_control(False)
                        except Exception:
                            pass  # Persistence failure is exposed by the controller.
                    if self.app.owned:
                        try:
                            self.app.release(self.app.ha.states(), datetime.now(timezone.utc))
                        except Exception:
                            self.app.errors["release"] = "Device release unconfirmed"
            now = datetime.now(timezone.utc)
            result = self.app.snapshot(now)
            try:
                ledger = self._accounting()
                ledger.observe(result["live"], result.get("vehicles", []), self._savings_context(result))
                consumers = ['house'] + (['heat'] if result.get('features', {}).get('heat') else []) + (['car'] if result.get('features', {}).get('car') else [])
                result["accounting"] = current_day_values(ledger.report({"period":"day"}, now), self.day_historical, consumers)
                local = self.app.history.read(now)
                self.history_for_view = {'local':local, 'vehicles':self.app.vehicle_histories(now)
                    if callable(getattr(type(self.app), 'vehicle_histories', None)) else {}}
                result['pv_today_kwh'] = measured_pv_energy(local, self.influx_rows, now, result['zone'])
                result['pv_price_ct'] = ledger.pv_price(now.isoformat())
                self.app.errors.pop("accounting", None)
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
                # Reporting failures must never stop an otherwise safe charge.
                self.app.errors["accounting"] = type(error).__name__
                result['accounting'] = None
                result['pv_today_kwh'] = None
                result['pv_price_ct'] = None
                if isinstance(self.app, Controller):
                    self.app.record_failure("accounting", error)
            # Read the start page layout here, in the executor; the presentation only uses it.
            self._layout()
            result["errors"] = self.app.visible_errors(now) if isinstance(self.app, Controller) else dict(self.app.errors)
            if isinstance(self.app, Controller):
                result['error_details'] = dict(self.app.error_details)
            return self._present(result)

    def _present(self, data):
        now = datetime.now(timezone.utc)
        retained = {key:self.data[key] for key in ('accounting', 'pv_today_kwh', 'pv_price_ct') if self.data and key in self.data}
        result = view_state({**retained, **data}, now)
        measured = result.get('pv_today_kwh')
        result['pv_forecast_totals'] = [{**row, 'total_kwh':row['kwh'] + measured if index == 0
            and row.get('kwh') is not None and measured is not None else row.get('kwh'),
            'includes_measured':index == 0 and row.get('kwh') is not None and measured is not None}
            for index, row in enumerate(result.get('pv_daily_forecast', []))]
        # The panel draws "now" at the snapshot time; split history and plan at the same instant.
        stamp = instant((result.get('live') or {}).get('time'))
        split = stamp if stamp is not None and stamp <= now else now
        result['mode_timeline'] = mode_timeline(result, self.history_for_view['local'], split)
        for vehicle in result.get('vehicles', []):
            vehicle['mode_timeline'] = mode_timeline(vehicle, self.history_for_view['vehicles'].get(vehicle['id'], []), split)
        result['source_diagnostics'] = source_diagnostics(result, now)
        # A persistently deviating measured site total hints at a missing source or a wrong meter.
        since = instant(result['source_diagnostics'].get('deviation_since'))
        self.issue_log.update('consumption', [{'id': 'consumption/house_total', 'code': 'house_total_deviation',
            'severity': 'info'}] if since and (now - since).total_seconds() >= 900 else [])
        self.issue_log.update('state', result['notices'])
        since = self.issue_log.active_since('state')
        result['notices'] = [{**notice, 'since':since.get(notice['id'])} for notice in result['notices']]
        result['resolved_notices'] = self.issue_log.recently_resolved('state', now)
        result['node_problems'] = node_problems(result['notices'], result.get('vehicles') or ())
        result['plan_events'] = plan_events(result, now)
        if result.get('features', {}).get('car'):
            result['charge_plan'] = charge_plan(result, now, result.get('pv_price_ct'))
        for vehicle in result.get('vehicles', []):
            vehicle['charge_plan'] = charge_plan({'armed':result.get('armed'), **vehicle}, now, result.get('pv_price_ct'))
        result['pv_now'] = pv_now(result, now)
        result['pv_effects'] = pv_effects(result, now)
        result['overview'] = self._overview_view(result, {'day': result.get('accounting')})
        result['tile_entities'] = self._tile_entity_values(result)
        self.issue_log.update('indicators', [{'id':'battery_minimum', 'code':'battery_minimum', 'severity':'info'}]
                              if result['battery_low'] else [])
        if result['control_status'] != self.control_status:
            _LOGGER.info('EOS control status: %s', result['control_status'])
            self.control_status = result['control_status']
        run_status = result.get('eos_run', {}).get('state', 'unknown')
        if run_status != self.eos_run_status:
            _LOGGER.info('EOS calculation status: %s', run_status)
            self.eos_run_status = run_status
        return result

    def async_set_updated_data(self, data):
        super().async_set_updated_data(self._present(data))

    async def _async_publish_snapshot(self):
        snapshot = await self.hass.async_add_executor_job(self.app.snapshot, datetime.now(timezone.utc))
        self.async_set_updated_data({**(self.data or {}), **snapshot})

    def report_failure(self, area, error, code):
        self.report_notice(area, code, failure_details(error))

    def report_notice(self, area, code, details=None):
        self.issue_log.update(area, [{'id':area, 'code':code, 'scope':area,
            'severity':'warning', 'details':details or {}}])

    def report_success(self, area):
        self.issue_log.update(area, [])

    async def _async_update_data(self):
        async with self.work_lock:
            if self.closing:
                return self.data
            self._schedule_eos_polling()
            try:
                result = await self.hass.async_add_executor_job(self._tick)
            except (OSError, ValueError) as error:
                raise UpdateFailed("Local controller unavailable") from error
            self._schedule_accounting_refresh()
            self._schedule_tile_refresh()
            self._schedule_battery_sync()
            self._schedule_goal_sync()
            self._schedule_vehicle_sync()
            return result

    def _vehicle_controllers(self):
        if not isinstance(self.app, Controller):
            return ()
        return tuple(child for _, child, _ in self.app.controllers) if hasattr(self.app, "controllers") else (self.app,)

    @staticmethod
    def _desired_goal(app, now):
        if app.vehicle_connected is False or getattr(app, 'soc_mode', None) == 'none':
            return None
        if app.vehicle_profile is not None and not app.vehicle_profile[-1]:
            return None
        departure = next_departure(app.config.daily, now, app.config.zone)
        return (app.goal_target(now), departure) if departure else None

    @staticmethod
    def _goal_reason(app, desired, retry):
        """Fixed reason why the vehicle goal is sent to EOS (no target or time values)."""
        if retry:
            return 'retry'
        if app.goal_at is None:
            return 'unconfirmed'
        if desired is None:
            if app.vehicle_connected is False:
                return 'cleared:vehicle_disconnected'
            if getattr(app, 'soc_mode', None) == 'none':
                return 'cleared:soc_unavailable'
            if app.vehicle_profile is not None and not app.vehicle_profile[-1]:
                return 'cleared:profile_inactive'
            return 'cleared:no_departure'
        if app.goal is None:
            return 'set'
        changed = [name for name, old, new in (('target', app.goal[0], desired[0]), ('departure', app.goal[1], desired[1]))
                   if old != new]
        return 'changed:' + ','.join(changed) if changed else 'unchanged'

    @staticmethod
    def _profile_changes(confirmed, desired):
        """Names of the vehicle charging limits that differ from the confirmed ones."""
        if confirmed is None:
            return ['unconfirmed']
        return [name for name, old, new in zip(('maximum', 'minimum', 'rates', 'active'), confirmed, desired) if old != new]

    @staticmethod
    def _sync_failure(app, area, error):
        app.errors[area] = type(error).__name__
        if isinstance(app, Controller):
            app.error_details[area] = failure_details(error)

    def _schedule_vehicle_sync(self):
        if self.closing:
            return
        for app in self._vehicle_controllers():
            desired = app.vehicle_profile
            if desired is None or app.config.options.get('wallbox_type')=='none':
                continue
            resource = app.config.options['vehicle_resource']
            task = self.vehicle_sync_tasks.get(resource)
            if task and not task.done():
                continue
            previous = self.vehicle_sync_last.get(resource)
            interval = 60 if desired == app.vehicle_profile_confirmed else 30
            if previous and previous[0] == desired and monotonic() - previous[1] < interval:
                continue
            self.vehicle_sync_last[resource] = (desired, monotonic())
            changes = self._profile_changes(app.vehicle_profile_confirmed, desired)
            # A changed profile makes EOS replan the vehicle; an unchanged refresh does not.
            _LOGGER.log(logging.INFO if changes else logging.DEBUG,
                        'Vehicle charging limits sent to EOS: changed=%s active=%s resource=%s',
                        ','.join(changes) or 'none', bool(desired[-1]), resource)
            self.vehicle_sync_tasks[resource] = self.hass.async_create_background_task(
                self._async_sync_vehicle(app, resource, desired), 'EOS vehicle limits sync')

    async def _async_sync_vehicle(self, app, resource, desired):
        error = None
        try:
            capacity = app.vehicle_capacity() if hasattr(app, 'vehicle_capacity') else None
            await self.hass.async_add_executor_job(partial(app.config.eos.set_vehicle_charging_limits, resource, *desired,
                                                           **({'capacity_wh': capacity} if capacity else {})))
        except Exception as caught:
            error = caught
        async with self.work_lock:
            if self.closing:
                return
            if desired == app.vehicle_profile:
                if error is None:
                    changed = app.vehicle_profile_confirmed != desired
                    app.vehicle_profile_confirmed = desired
                    if changed:
                        app.vehicle_profile_at = datetime.now(timezone.utc)
                    app.errors.pop('vehicle_limits', None)
                else:
                    app.vehicle_profile_confirmed = None
                    self._sync_failure(app, 'vehicle_limits', error)
            self.vehicle_sync_tasks.pop(resource, None)
            await self._async_publish_snapshot()
            if desired != app.vehicle_profile:
                self._schedule_vehicle_sync()

    def _schedule_goal_sync(self):
        if not isinstance(self.app, Controller) or 'vehicle' not in self.app.control_domains():
            return
        for app in self._vehicle_controllers():
            if (not app.goal_sync_ready or app.restore_pending
                    or app.config.options.get("wallbox_type") == "none"):
                continue
            resource = app.config.options["vehicle_resource"]
            task = self.goal_sync_tasks.get(resource)
            if task and not task.done():
                continue
            desired = self._desired_goal(app, datetime.now(timezone.utc))
            if desired == app.goal and app.goal_at is not None:
                continue
            previous = self.goal_sync_last.get(resource)
            if (previous and previous[:2] == (desired, app.goal_sync_revision)
                    and monotonic() - previous[2] < 30):
                continue
            revision = app.goal_sync_revision
            # Each sent goal makes EOS replan the vehicle; log why (fixed reasons only).
            _LOGGER.info('Vehicle goal sent to EOS: reason=%s resource=%s',
                         self._goal_reason(app, desired, bool(previous and previous[:2] == (desired, revision))),
                         resource)
            self.goal_sync_last[resource] = (desired, revision, monotonic())
            self.goal_sync_tasks[resource] = self.hass.async_create_background_task(
                self._async_sync_goal(app, resource, desired, revision), "EOS vehicle goal sync")

    async def _async_sync_goal(self, app, resource, desired, revision):
        target, deadline = desired or (0, None)
        error = None
        try:
            await self.hass.async_add_executor_job(app.config.eos.set_vehicle_goal, resource, target, deadline)
        except Exception as caught:
            error = caught
        async with self.work_lock:
            if self.closing:
                return
            current = self._desired_goal(app, datetime.now(timezone.utc))
            if revision == app.goal_sync_revision and desired == current:
                if error is None:
                    app.goal, app.goal_at = desired, datetime.now(timezone.utc)
                    app.errors.pop("goal", None)
                else:
                    app.goal_at = None
                    self._sync_failure(app, "goal", error)
            self.goal_sync_tasks.pop(resource, None)
            await self._async_publish_snapshot()
            if revision != app.goal_sync_revision or desired != current:
                self._schedule_goal_sync()

    def _schedule_battery_sync(self):
        app = self.app
        if (not isinstance(app, Controller) or not app.battery_sync_managed()
                or (self.battery_sync_task and not self.battery_sync_task.done())):
            return
        desired = app.battery_limits_request()
        interval = 60 if app.battery_limits_confirmed == desired else 30
        if (self.battery_sync_last_revision == self.battery_sync_revision
                and monotonic() - self.battery_sync_last < interval):
            return
        self.battery_sync_last = monotonic()
        self.battery_sync_last_revision = self.battery_sync_revision
        self.battery_sync_task = self.hass.async_create_background_task(
            self._async_sync_battery(desired, self.battery_sync_revision), "EOS battery limits sync")

    async def _async_sync_battery(self, desired, revision):
        error = None
        try:
            await self.hass.async_add_executor_job(
                self.app.config.eos.set_battery_limits,
                self.app.config.options["battery_resource"], *desired)
        except Exception as caught:
            error = caught
        async with self.work_lock:
            if self.closing:
                return
            current = self.app.battery_limits_request()
            if revision == self.battery_sync_revision and desired == current:
                if error is None:
                    self.app.battery_limits_confirmed = desired
                    self.app.battery_limits_confirmed_at = datetime.now(timezone.utc)
                    self.app.errors.pop("battery_limits", None)
                else:
                    self.app.battery_limits_confirmed = None
                    self.app.battery_limits_confirmed_at = None
                    self._sync_failure(self.app, "battery_limits", error)
                await self._async_publish_snapshot()
            self.battery_sync_task = None
            if revision != self.battery_sync_revision or desired != current:
                self._schedule_battery_sync()

    def _schedule_eos_polling(self):
        if not isinstance(self.app, Controller):
            return
        now = monotonic()
        for kind, interval in (("plan", 15), ("solution", 60), ('prices', 60)):
            if kind == 'prices' and not self.app.needs_eos_prices():
                continue
            task = self.eos_poll_tasks.get(kind)
            if (task and not task.done()) or now - self.eos_poll_started.get(kind, float('-inf')) < interval:
                continue
            self.eos_poll_started[kind] = now
            self.eos_poll_tasks[kind] = self.hass.async_create_background_task(
                self._async_poll_eos(kind), "EOS " + kind + " polling")

    async def _async_poll_eos(self, kind):
        if kind == 'plan':
            try:
                health = await self.hass.async_add_executor_job(self.app.config.eos.health)
            except Exception:
                health = None
            async with self.work_lock:
                if self.closing:
                    return
                await self.hass.async_add_executor_job(self.app.apply_eos_health, health, datetime.now(timezone.utc))
                if self.data is not None:
                    await self._async_publish_snapshot()
        started = datetime.now(timezone.utc)
        try:
            call = partial(self.app.config.eos.electricity_prices, started) if kind == 'prices' else getattr(self.app.config.eos, kind)
            result = await self.hass.async_add_executor_job(call)
            error = None
        except Exception as caught:
            result, error = None, caught
        async with self.work_lock:
            if self.closing:
                return
            boundary = getattr(self.app.config, 'eos_configured_at', None)
            if isinstance(boundary, type(started)) and started < boundary:
                return
            def apply():
                with self.app.lock:
                    now = started if error is not None else datetime.now(timezone.utc)
                    if kind == "plan":
                        self.app.apply_eos_plan(result, now, error)
                    elif kind == 'prices':
                        self.app.apply_eos_prices(result, now, error)
                    else:
                        self.app.apply_eos_forecast(result, now, error)
            await self.hass.async_add_executor_job(apply)
            await self._async_publish_snapshot()

    def _schedule_accounting_refresh(self):
        """Refresh accounting data without holding the device-control lock."""
        ledger = self.accounting
        if not isinstance(ledger, Accounting) or (self.accounting_refresh_task and not self.accounting_refresh_task.done()):
            return
        detached = copy(ledger)
        detached.settings = deepcopy(ledger.settings)
        settings = deepcopy(ledger.settings)
        self.accounting_refresh_task = self.hass.async_create_background_task(
            self._async_refresh_accounting(ledger, detached, settings, self.accounting_revision), "EOS accounting refresh")

    async def _async_refresh_accounting(self, ledger, detached, settings, revision):
        try:
            await self.hass.async_add_executor_job(
                detached.refresh_eos, self.app.config.eos,
                self.app.config.options["battery_resource"], datetime.now(timezone.utc))
        except Exception as error:
            self.report_failure('accounting_refresh', error, 'accounting')
            return
        async with self.work_lock:
            if (self.closing or self.accounting is not ledger or ledger.settings != settings
                    or self.accounting_revision != revision):
                return
            for key in ("last_eos_attempt", "eos_battery", "eos_error", "eos_failure_details",
                        "last_pv_attempt", "pv_tariff", "pv_error", "pv_failure_details"):
                setattr(ledger, key, getattr(detached, key))
            self.report_success('accounting_refresh')
            now = datetime.now(timezone.utc)
            for key in ('eos_error', 'pv_error'):
                details = getattr(ledger, key.replace('_error', '_failure_details'))
                if not getattr(ledger, key):
                    self.accounting_grace.clear(key)
                    self.report_success('accounting/' + key)
                elif self.accounting_grace.visible(key, details, now):
                    self.report_notice('accounting/' + key, key, details)

    def _setup_hardware(self):
        options = self.app.config.options
        rows = []
        capacity = self.app.battery_group_capacity()
        if options.get('battery_type') != 'none' or capacity is not None and capacity > 0:
            rows.append({'kind': 'batteries', 'resource': options['battery_resource'], 'name': 'battery',
                         'capacity_wh': capacity, 'charge_w': options['battery_charge_w'],
                         'discharge_w': options['battery_discharge_w'],
                         'min_soc': self.app.config.daily['battery_min_soc'],
                         'max_soc': self.app.config.daily['battery_max_soc']})
        for vehicle in self._vehicle_controllers():
            # The wallbox's own vehicle, not a vehicle that is currently assigned to it.
            values = {**vehicle.config.options, **getattr(vehicle, 'home_car', {})}
            if values.get('wallbox_type') != 'none' and values.get('vehicle_resource'):
                row = {'kind': 'electric_vehicles', 'resource': values['vehicle_resource'],
                       'name': values.get('vehicle_name', values['vehicle_resource']),
                       'capacity_wh': values['capacity_wh'],
                       'charge_w': values.get('max_current_a', 16) * values.get('max_phases', 3) * 230}
                driver = getattr(vehicle.config, 'wallbox', None)
                if getattr(getattr(driver, 'features', None), 'fixed_current', False) is True:
                    # Only off or the charger's own power: EOS must not plan partial power.
                    phases = 1 if values.get('max_phases', 3) == 1 else driver.phase_count
                    row.update(charge_w=driver.amps * phases * 230, charge_rates=[0., 1.])
                rows.append(row)
        return rows

    def _setup_reset(self):
        """Persist a plan barrier before a possibly successful external configuration write."""
        now = datetime.now(timezone.utc)
        save(self.app.config.directory / 'eos_setup.json', {'at': now.isoformat()})
        for app in {self.app, *self._vehicle_controllers()}:
            app.config.eos_configured_at = now
            app.plan = None
            app.resource_plans.clear()
            app.forecast = []
            app.eos_prices.clear()
            app.eos_measurements = MeasurementSync()
            app.battery_limits_confirmed = None
            app.vehicle_profile_confirmed = None
            app.goal_at = None
            app.goal_sync_revision += 1
        self.eos_poll_started = {'plan': float('-inf'), 'solution': float('-inf'), 'prices': float('-inf')}

    async def async_eos_setup(self, values):
        async with self.work_lock:
            if self.closing or not isinstance(self.app, Controller):
                rejected('setup_unsupported')
            operation = values.get('operation')
            allowed = {'load': {'operation'}, 'preview': {'operation', 'draft'},
                       'apply': {'operation', 'token', 'confirm'}}
            if not isinstance(operation, str) or operation not in allowed or values.keys() != allowed[operation]:
                rejected('unknown_fields')
            location = {'latitude': self.hass.config.latitude, 'longitude': self.hass.config.longitude,
                        'timezone': self.app.config.options['timezone']}

            def run():
                with self.app.lock:
                    hardware = self._setup_hardware()
                    if self.app.armed or self.app.owned:
                        rejected('setup_control_active')
                    if operation == 'load':
                        return self.eos_setup.load(hardware, location)
                    if operation == 'preview':
                        return self.eos_setup.preview(values['draft'], hardware)
                    if values['confirm'] is not True:
                        rejected('invalid_type')
                    return self.eos_setup.apply(values['token'], hardware, self._setup_reset)

            try:
                return await self.hass.async_add_executor_job(run)
            finally:
                if operation == 'apply':
                    await self._async_publish_snapshot()

    async def async_change(self, *, enabled=None, settings=None, control=None):
        area = 'api/control' if enabled is not None or control is not None else 'api/settings'
        async with self.work_lock:
            if self.closing:
                raise ValueError("Integration is stopping")
            def change(settings=settings):
                with self.app.lock:
                    now = datetime.now(timezone.utc)
                    if settings is not None:
                        settings = settings_payload(settings, self.app.config.zone)
                    previous_goals = [(vehicle, self._desired_goal(vehicle, now))
                                      for vehicle in self._vehicle_controllers()]
                    previous_limits = ((self.app.battery_sync_managed(), self.app.battery_limits_request())
                                       if isinstance(self.app, Controller) else None)
                    manage_limits = bool(settings and settings.keys() & {"battery_min_soc", "battery_max_soc"})
                    if enabled is not None:
                        self.app.set_armed(enabled)
                    if control is not None:
                        self.app.set_control(**control)
                    if settings is not None and "assigned_vehicle" in settings:
                        # Which vehicle is at a wallbox; changes no charging setting.
                        if settings.keys() - {"assigned_vehicle", "vehicle_id"}:
                            raise BackendError("Assign the vehicle separately", reason='unknown_fields')
                        self.app.assign_vehicle(settings.get("vehicle_id"), settings["assigned_vehicle"], now)
                        settings=None
                    if settings is not None and "vehicle_id" in settings:
                        identity=settings["vehicle_id"]
                        if not hasattr(self.app,"change_vehicle_settings"):
                            raise ValueError("No vehicle fleet configured")
                        self.app.change_vehicle_settings(identity,{key:value for key,value in settings.items() if key!="vehicle_id"})
                        settings=None
                    if settings is not None:
                        values = changed_settings(self.app.config.daily, settings,
                                                  self.app.config.options["regulation_interval_s"])
                        self.app.config.update(values, manage_battery_limits=manage_limits)
                        if hasattr(self.app,"persist_primary_settings"):
                            self.app.persist_primary_settings()
                    # The panel submits battery bounds with every vehicle edit.
                    # Preserve an existing confirmation (and any in-flight sync)
                    # when only the departure or target changed. The first explicit
                    # save still opts into managed limits, even for default bounds.
                    if manage_limits and (previous_limits is None or previous_limits !=
                            (self.app.battery_sync_managed(), self.app.battery_limits_request())):
                        self.battery_sync_revision += 1
                        self.app.battery_limits_confirmed = None
                        self.app.battery_limits_confirmed_at = None
                        self.app.sync_battery_limits(now, monotonic(), force=True)
                    if hasattr(self.app, 'share_general_settings'):
                        self.app.share_general_settings()
                    for vehicle, previous in previous_goals:
                        if previous != self._desired_goal(vehicle, now):
                            vehicle.goal_sync_revision += 1
                            vehicle.goal_at = None
                    return self.app.snapshot(datetime.now(timezone.utc))
            try:
                result = await self.hass.async_add_executor_job(change)
            except Exception as error:
                self.report_failure(area, error, 'invalid_settings' if isinstance(error, ValueError) else 'change_unconfirmed')
                # A failed release already disarms the core; expose its pending
                # state immediately instead of showing an obsolete enabled switch.
                result = await self.hass.async_add_executor_job(self.app.snapshot, datetime.now(timezone.utc))
                self.async_set_updated_data(result)
                raise
            self._schedule_battery_sync()
            self._schedule_goal_sync()
            self.report_success(area)
            self.async_set_updated_data(result)

    def _overview_path(self):
        return Path(self.app.config.directory) / 'overview.json'

    def _layout(self):
        """Stored start page layout (executor only); an unreadable file falls back to the default."""
        if self.overview_layout is None:
            layout, error = load_layout(self._overview_path())
            if error is None:
                self.report_success('overview_layout')
            else:
                self.report_failure('overview_layout', error, 'overview_layout_invalid')
            self.overview_layout = layout
        return self.overview_layout

    def _overview_view(self, data, reports, layout=None, previous=None):
        """Layout, choices and tile values; no I/O, so the event loop may call it too."""
        if layout is None:
            # Read in the executor by the poll or the editor; until then the default applies.
            layout = self.overview_layout if self.overview_layout is not None else default_layout()
        zone = self.app.config.zone
        now = datetime.now(zone)
        values = {**live_values(layout, data, now), **tile_values(layout, reports, previous, now)}
        if previous is None:
            # Comparisons need the previous period, which only the "overview" request loads.
            values = {key: value for key, value in values.items() if not key.startswith('cost_compare:')}
        return {'layout': layout, 'default': default_layout(),
                'consumers': consumer_options(data.get('features'), data.get('vehicles')), 'values': values}

    async def _overview_report(self, period, previous=False):
        """Report of the current (or previous) period for the start page, reused for five minutes."""
        today = datetime.now(self.app.config.zone).date()
        key = (period, previous, today.isoformat(), self.accounting_revision)
        cached = self.overview_reports.get(key)
        if cached is not None and monotonic() - cached[0] < 300:
            return cached[1]
        request = {'period': period, 'date': previous_date(period, today).isoformat()} if previous else {'period': period}
        try:
            report = await self.async_accounting(request)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as error:
            self.report_failure('overview', error, 'report_unavailable')
            return None
        self.report_success('overview')
        self.overview_reports = {item: value for item, value in self.overview_reports.items()
                                 if item[2:] == key[2:]}
        self.overview_reports[key] = (monotonic(), report)
        return report

    # Native tile sensors -------------------------------------------------------------------
    TILE_REFRESH_S = 900

    def register_tile_entity(self, item):
        """An enabled tile sensor; its month or year values are computed from now on."""
        key = tile_key(item)
        first = key not in self.tile_entities
        self.tile_entities[key] = item
        if first and needs_period_reports(item):
            # A newly enabled sensor gets its value soon instead of after the next interval.
            self.tile_refresh_at = float('-inf')

    def unregister_tile_entity(self, item):
        self.tile_entities.pop(tile_key(item), None)
        self.tile_period_values.pop(tile_key(item), None)

    def tile_value(self, key):
        return (self.tile_period_values.get(key) or ((self.data or {}).get('tile_entities') or {}).get(key))

    def _tile_entity_values(self, data):
        """Live and today's values of the enabled tile sensors; no I/O."""
        items = [item for item in self.tile_entities.values() if not needs_period_reports(item)]
        if not items:
            return {}
        now = datetime.now(self.app.config.zone)
        return {**live_values(items, data, now), **tile_values(items, {'day': data.get('accounting')}, None, now)}

    def _schedule_tile_refresh(self):
        items = [item for item in self.tile_entities.values() if needs_period_reports(item)]
        if (not items or self.closing or monotonic() - self.tile_refresh_at < self.TILE_REFRESH_S
                or (self.tile_refresh_task and not self.tile_refresh_task.done())):
            return
        self.tile_refresh_at = monotonic()
        self.tile_refresh_task = self.hass.async_create_background_task(
            self._async_refresh_tiles(items), "EOS tile sensor refresh")

    async def _async_refresh_tiles(self, items):
        """Month, year and comparison values of the enabled tile sensors, outside the control lock."""
        reports, previous = {}, {}
        for period in periods(items):
            reports[period] = ((self.data or {}).get('accounting') if period == 'day'
                               else await self._overview_report(period))
        for period in previous_periods(items):
            previous[period] = await self._overview_report(period, previous=True)
        if self.closing:
            return
        self.tile_period_values = tile_values(items, reports, previous, datetime.now(self.app.config.zone))
        self.async_update_listeners()

    async def async_overview(self, values):
        """Start page layout with the values of all its tiles.

        ``layout`` saves a layout first; ``preview`` only computes the values of an edited,
        unsaved layout for the editor and leaves the stored one unchanged.
        """
        if self.closing:
            raise ValueError('Integration is stopping')
        if values and values.keys() not in ({'layout'}, {'preview'}):
            raise BackendError('Unknown start page fields', reason='unknown_fields')
        save = 'layout' in values
        if 'preview' in values:
            layout = validate_layout(values['preview'])
        else:
            async with self.work_lock:
                def run():
                    if save:
                        checked = validate_layout(values['layout'])
                        save_layout(self._overview_path(), checked)
                        self.overview_layout = checked
                        self.report_success('overview_layout')
                    return self._layout()
                layout = await self.hass.async_add_executor_job(run)
        data = self.data or {}
        reports, previous = {}, {}
        for period in periods(layout):
            reports[period] = data.get('accounting') if period == 'day' else await self._overview_report(period)
        for period in previous_periods(layout):
            previous[period] = await self._overview_report(period, previous=True)
        result = self._overview_view(data, reports, layout, previous)
        if save and self.data:
            # The next snapshot shows the saved layout at once, before the next poll.
            self.data = {**self.data, 'overview': self._overview_view(self.data, {'day': self.data.get('accounting')})}
        return result

    def _savings_context(self, result):
        """Battery limits and the single vehicle's goal for the savings comparison."""
        options, daily = self.app.config.options, getattr(self.app.config, "daily", {}) or {}
        limits = result.get("charge_limits") if isinstance(result.get("charge_limits"), dict) else {}
        live = result.get("live") if isinstance(result.get("live"), dict) else {}
        return {"battery": {"min_soc": daily.get("battery_min_soc"), "max_soc": daily.get("battery_max_soc"),
                            "charge_w": options.get("battery_charge_w"), "discharge_w": options.get("battery_discharge_w")},
                "vehicle": {"connected": live.get("car_connected"), "soc": live.get("car_soc"),
                            "target_soc": result.get("charge_target_soc"), "goal_active": result.get("charge_goal_active"),
                            "capacity_wh": limits.get("capacity_wh"),
                            "efficiency": limits.get("efficiency"), "max_power_w": live.get("max_charge_power_w")}}

    def _accounting(self):
        if self.accounting is None:
            self.accounting = Accounting(self.app.config.directory, self.app.config.zone)
        if isinstance(self.app,Controller):
            self.accounting.capacity_override=self.app.battery_group_capacity()
        return self.accounting

    async def async_accounting(self, values):
        async with self.work_lock:
            if self.closing:
                raise ValueError("Integration is stopping")
            def read():
                ledger = self._accounting()
                if "settings" in values:
                    if values.keys() != {"settings"}:
                        raise ValueError("Unexpected settings fields")
                    ledger.configure(values["settings"])
                    self.accounting_revision += 1
                    self.day_historical = None
                    return {"ok":True}
                report = ledger.report(values, datetime.now(timezone.utc))
                if report.get('period') == 'day':
                    # The power profile of the day from the local minute history (about two days).
                    zone = self.app.config.options['timezone']
                    start, end = day_bounds(report['date'], zone)
                    margin = timedelta(seconds=MAX_GAP_SECONDS)
                    report['power_profile'] = power_profile(self.app.history.read_range(start-margin, end+margin), report['date'], zone,
                                                            origin=battery_origin(report))
                if report.get('period') in {'day', 'month', 'year'}:
                    # The PV report's forecast for the rest of the period, from the current EOS forecast.
                    report['pv_forecast'] = pv_forecast((self.data or {}).get('forecast'), report,
                                                        datetime.now(timezone.utc), self.app.config.options['timezone'])
                return report
            result = await self.hass.async_add_executor_job(read)
        if "settings" in values:
            self.accounting_cache.clear()
            return result
        # Network history is read outside the control lock. A slow database must
        # never delay a scheduled charge or fresh local safety measurements.
        key = (result["period"],result["date"],result["started"],repr(result["settings"]),repr(result["effective"]),repr(result.get("pv_tariff")))
        cached = self.accounting_cache.get(key)
        if cached is not None and monotonic()-cached[0] < 600:
            return self._accounting_result(merge_reconstruction(result,deepcopy(cached[1])))
        vehicles = [(identity,app.config) for identity,app,_ in getattr(self.app,"controllers",[])]
        try:
            historical = await self.hass.async_add_executor_job(
                reconstruct,self.app.config,deepcopy(result),datetime.now(timezone.utc),vehicles)
        except (OSError, ValueError, KeyError, TypeError) as error:
            result["historical_error"] = True
            self.report_failure('accounting_history', error, 'history_unavailable')
            return self._accounting_result(result)
        self.report_success('accounting_history')
        if len(self.accounting_cache) >= 32:
            self.accounting_cache.pop(next(iter(self.accounting_cache)))
        self.accounting_cache[key] = (monotonic(),historical)
        return self._accounting_result(merge_reconstruction(result,deepcopy(historical)))

    def _accounting_result(self, result):
        if (result['period'] == 'day' and result['date'] == datetime.now(self.app.config.zone).date().isoformat()
                and (self.accounting is None or result['settings'] == self.accounting.settings)):
            self.day_historical = deepcopy(result)
        options = self.app.config.options
        consumers = ['house'] + (['heat'] if options.get('heat_entity') else []) + (['car'] if options.get('wallbox_type') != 'none' else [])
        return report_values(result, consumers)

    async def async_weather_forecast(self, values):
        if values or self.closing:
            raise ValueError('Invalid weather forecast request')
        result = await self.weather_forecast.async_read(self.app.config.options)
        data, now = self.data or {}, datetime.now(timezone.utc)
        # Pure in-memory presentation of already loaded data; no I/O in the event loop.
        result['hours'] = pv_hours(data.get('forecast'), result['rows'], now, data.get('zone') or self.app.config.options['timezone'],
                                   (data.get('live') or {}).get('weather'))
        result['days'] = weather_days(result['rows'], data.get('pv_forecast_totals'), data.get('pv_today_kwh'), now,
                                      data.get('zone') or self.app.config.options['timezone'])
        if result['status'] != 'available':
            self.report_notice('weather_forecast', result['status'], result.get('error_details'))
        else:
            self.report_success('weather_forecast')
        return result

    async def async_history(self):
        # An unresponsive history database must not block control operations.
        # Separate serialization prevents duplicate concurrent Influx requests.
        async with self.influx_lock:
            if self.closing:
                raise ValueError("Integration is stopping")
            if monotonic() - self.influx_at >= 300:
                self.influx_at = monotonic()
                try:
                    rows = await self.hass.async_add_executor_job(influx_series, self.app.config)
                except Exception as error:
                    self.influx_error = True
                    self.report_failure('influx_history', error, 'history_unavailable')
                else:
                    self.influx_rows = rows
                    self.influx_error = False
                    self.report_success('influx_history')
            async with self.work_lock:
                if self.closing:
                    raise ValueError("Integration is stopping")
                def read():
                    now = datetime.now(timezone.utc)
                    result = {"local": self.app.history.read(now),
                              "influx": self.influx_rows, "influx_error": self.influx_error,
                              "status":'local_history' if not self.app.config.influx.url else
                                  'fetch_failed' if self.influx_error else 'history_available' if self.influx_rows else 'no_samples'}
                    if callable(getattr(type(self.app), "vehicle_histories", None)):
                        result["vehicles"] = self.app.vehicle_histories(now)
                    return result
                return await self.hass.async_add_executor_job(read)

    async def async_stop(self):
        # Mark shutdown before waiting for an in-flight tick, so a service
        # disappearing during HA shutdown does not clear the saved user intent.
        self.closing = True
        if self.tile_refresh_task and not self.tile_refresh_task.done():
            self.tile_refresh_task.cancel()
        if self.battery_sync_task and not self.battery_sync_task.done():
            self.battery_sync_task.cancel()
        for task in self.goal_sync_tasks.values():
            if not task.done():
                task.cancel()
        for task in self.vehicle_sync_tasks.values():
            if not task.done():
                task.cancel()
        for task in self.eos_poll_tasks.values():
            if not task.done():
                task.cancel()
        if self.accounting_refresh_task and not self.accounting_refresh_task.done():
            self.accounting_refresh_task.cancel()
        async with self.work_lock:
            await self.hass.async_add_executor_job(partial(self.app.set_armed, False, persist=False))
            # Listeners owned by plugins close only after the confirmed device release.
            close = getattr(self.app, 'close_resources', None)
            if close is not None:
                await self.hass.async_add_executor_job(close)
