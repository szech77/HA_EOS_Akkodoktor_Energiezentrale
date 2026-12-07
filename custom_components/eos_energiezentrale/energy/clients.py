"""Bounded HTTP clients for Home Assistant, EOS and InfluxDB 1.x."""
import base64
from contextlib import contextmanager
import json
import logging
import re
from datetime import timedelta
from threading import Lock, RLock, Thread
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from weakref import WeakValueDictionary

from .domain import instant, number
from .eos.battery_profile import (
    accounting_values, confirmed, limits_patch, matches, profiled, updated_collection,
)
from .failures import BackendError
from .eos.efficiency_curves import CurveError, battery_curves, inverter_curves


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class RequestDeadline:
    """Bound a complete HTTP exchange, including DNS, slow headers and bodies.

    Socket timeouts only limit inactivity: a peer sending a byte shortly before
    each timeout could otherwise hold a poll and the control lock for hours.
    urllib offers no per-receive deadline (unlike the Modbus client), so the
    exchange runs in a daemon worker and the caller fails after the deadline.
    Abandoned exchanges are counted per peer: once ``open_limit`` are still
    open, further requests fail fast instead of accumulating workers. Inside
    ``priority()`` one additional exchange is allowed, so a stop request is
    still sent while an abandoned poll is open.
    """

    def __init__(self, name, open_limit=1):
        self.name = name
        self.open_limit = open_limit
        self._abandoned = []
        self._guard = Lock()
        self._priority = 0

    @property
    def open_exchanges(self):
        with self._guard:
            self._abandoned = [worker for worker in self._abandoned if worker.is_alive()]
            return len(self._abandoned)

    @contextmanager
    def priority(self):
        with self._guard:
            self._priority += 1
        try:
            yield
        finally:
            with self._guard:
                self._priority -= 1

    def run(self, function, seconds):
        with self._guard:
            self._abandoned = [worker for worker in self._abandoned if worker.is_alive()]
            if len(self._abandoned) >= self.open_limit + (1 if self._priority else 0):
                raise TimeoutError("Previous request is still open")
        outcome = {}

        def exchange():
            try:
                outcome["value"] = function()
            except BaseException as error:  # Re-raised in the calling thread.
                outcome["error"] = error

        worker = Thread(target=exchange, name=self.name, daemon=True)
        worker.start()
        worker.join(max(0, seconds))
        if worker.is_alive():
            with self._guard:
                self._abandoned.append(worker)
            raise TimeoutError("Request exceeded its total deadline")
        if "error" in outcome:
            raise outcome["error"]
        return outcome["value"]


OPENER = build_opener(NoRedirect())
MAX_RESPONSE = 8_000_000
BACKEND_DEADLINE_S = 30  # Minimum total EOS/InfluxDB/Fronius Solar API exchange time.
BACKEND_TIMEOUT_S = 5  # Socket inactivity for InfluxDB and the Fronius Solar API.
# EOS answers late while it optimizes, especially on a busy Home Assistant host.
EOS_TIMEOUT_S = 10
EOS_TIMEOUT_RANGE_S = (3, 60)


def eos_timeout(value):
    """Validated EOS socket inactivity timeout in seconds."""
    if isinstance(value, bool) or number(value) is None or not EOS_TIMEOUT_RANGE_S[0] <= value <= EOS_TIMEOUT_RANGE_S[1]:
        raise ValueError("Invalid EOS timeout")
    return float(value)
PV_IDLE_MAX_AGE_S = 12 * 3600
ENTITY = re.compile(r"[a-z_]+\.[a-z0-9_]+\Z")
_configuration_locks = WeakValueDictionary()
_configuration_locks_guard = Lock()
_backend_deadlines = {}
_backend_deadlines_guard = Lock()
_backend_timeouts = {}
_LOGGER = logging.getLogger(__name__)


def configuration_lock(url):
    """Share a lock between clients addressing the same EOS instance."""
    parsed = urlsplit(url)
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    key = (parsed.scheme.lower(), parsed.hostname.lower(), port)
    with _configuration_locks_guard:
        lock = _configuration_locks.get(key)
        if lock is None:
            lock = RLock()
            _configuration_locks[key] = lock
        return lock


def _peer(url):
    parsed = urlsplit(url)
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    return (parsed.scheme.lower(), (parsed.hostname or "").lower(), port)


def set_backend_timeout(url, seconds):
    """Socket inactivity timeout for every request to this peer (the configured EOS)."""
    with _backend_deadlines_guard:
        _backend_timeouts[_peer(url)] = seconds


def backend_timeout(url):
    with _backend_deadlines_guard:
        return _backend_timeouts.get(_peer(url), BACKEND_TIMEOUT_S)


def backend_deadline(url):
    """One deadline per backend peer: an abandoned exchange (possibly a
    configuration write) blocks further requests to that peer until it ends."""
    with _backend_deadlines_guard:
        return _backend_deadlines.setdefault(_peer(url), RequestDeadline("eos-backend-request"))


def base_url(value):
    if not isinstance(value, str) or any(c.isspace() for c in value):
        raise ValueError("Ungültige API-Adresse")
    url = urlsplit(value)
    if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
            or url.query or url.fragment or url.path not in {"", "/"}):
        raise ValueError("API-Adresse muss aus Schema, Host und optional Port bestehen")
    _ = url.port
    return value.rstrip("/")


def request(url, *, method="GET", payload=None, headers=None, timeout=None):
    headers = {"Accept": "application/json", **(headers or {})}
    data = None
    if payload is not None:
        data = json.dumps(payload, allow_nan=False).encode()
        headers["Content-Type"] = "application/json"
    operation = {'/v1/config':'eos_config', '/v1/config/devices/batteries':'eos_battery_config',
        '/v1/config/devices/electric_vehicles':'eos_vehicle_config', '/v1/energy-management/plan':'eos_plan',
        '/v1/energy-management/optimization/solution/GENETIC':'eos_solution', '/v1/health':'eos_health',
        '/v1/measurement/keys':'eos_measurement_keys', '/v1/measurement/value':'eos_measurement',
        '/v1/prediction/series':'eos_prediction_series',
        '/query':'influx_history'}.get(urlsplit(url).path, 'http')
    if timeout is None:
        timeout = backend_timeout(url)
    verb = method if method in {'GET','PUT','POST','PATCH','DELETE'} else 'HTTP'
    started = monotonic()
    _LOGGER.debug('Backend request started: operation=%s method=%s', operation, verb)
    try:
        def exchange():
            with OPENER.open(Request(url, data=data, headers=headers, method=method), timeout=timeout) as response:
                return response.read(MAX_RESPONSE + 1)
        # A longer inactivity timeout (EOS) extends the total time for connect and response.
        body = backend_deadline(url).run(exchange, BACKEND_DEADLINE_S + 2 * max(0, timeout - BACKEND_TIMEOUT_S))
        if len(body) > MAX_RESPONSE:
            raise ValueError("Antwort zu groß")
        result = json.loads(body)
    except Exception as error:
        _LOGGER.debug('Backend request failed: operation=%s exception=%s elapsed_ms=%d',
                      operation, type(error).__name__, (monotonic()-started)*1000)
        raise
    _LOGGER.debug('Backend request completed: operation=%s elapsed_ms=%d', operation, (monotonic()-started)*1000)
    return result


def measurement_max_age(kind, value, max_age, unit='W'):
    """Allow overnight PV noise up to 2 W, after normalizing the sensor unit."""
    if kind != 'solar' or max_age is None:
        return max_age
    numeric = number(value)
    scale = {'W': 1, 'kW': 1000}.get(unit) if isinstance(unit, str) else None
    near_zero = numeric is not None and scale is not None and 0 <= numeric * scale <= 2
    return PV_IDLE_MAX_AGE_S if near_zero else max_age


def reading(states, entity, now, kind, max_age=None):
    row = states.get(entity, {})
    value = number(row.get("state"))
    unit = row.get("attributes", {}).get("unit_of_measurement")
    if value is None:
        return None
    max_age = measurement_max_age(kind, value, max_age, unit)
    if max_age is not None:
        stamp = instant(row.get("last_reported") or row.get("last_updated"))
        if stamp is None or not 0 <= (now - stamp).total_seconds() < max_age:
            return None
    scales = {"power": {"W": 1, "kW": 1000}, "solar": {"W": 1, "kW": 1000},
              "price": {"EUR/kWh": 100, "€/kWh": 100, "ct/kWh": 1, "c/kWh": 1},
              "range": {"km": 1, "mi": 1.609344},
              "co2": {"gCO2eq/kWh": 1, "gCO2e/kWh": 1, "gCO2/kWh": 1, "g/kWh": 1,
                      "kgCO2eq/kWh": 1000, "kgCO2e/kWh": 1000, "kg/kWh": 1000}}
    if kind in scales:
        scale = scales[kind].get(unit)
        return value * scale if scale is not None else None
    return value


def report_time(states, entity):
    """Return the reported observation timestamp, never the snapshot time."""
    state = states.get(entity, {})
    return instant(state.get("last_reported") or state.get("last_updated"))


# EOS profile names as written by the setup wizard (eos_setup.NAME).
PROFILE_NAME = re.compile(r'[A-Za-z0-9_.-]{1,64}\Z')

class EOS:
    def __init__(self, url, timeout=None):
        """``timeout`` applies to every request to this EOS peer; validation passes none."""
        self.url = base_url(url)
        self._configuration_lock = configuration_lock(self.url)
        if timeout is not None:
            set_backend_timeout(self.url, eos_timeout(timeout))

    def plan(self):
        return request(self.url + "/v1/energy-management/plan")

    def solution(self):
        return request(self.url + "/v1/energy-management/optimization/solution/GENETIC")

    def health(self):
        return request(self.url + '/v1/health')

    def electricity_prices(self, now):
        """Raw prediction slots, with EOS fees applied; independent of optimization readiness."""
        from .eos.prices import price_intervals
        query = urlencode({'key': 'elecprice_marketprice_wh', 'processing': 'raw', 'dropna': 'false',
                           'start_datetime': (now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)).isoformat(),
                           'end_datetime': (now + timedelta(hours=3)).isoformat()})
        return price_intervals(request(self.url + '/v1/prediction/series?' + query), now)

    def feedin_accounting(self, now):
        configuration = request(self.url + "/v1/config")
        tariff = configuration.get("feedintariff", {})
        if tariff.get("provider") == "FeedInTariffFixed":
            fixed = tariff.get("feedintarifffixed", {}).get("feed_in_tariff_amt_kwh")
            value = number(fixed) if not isinstance(fixed, dict) else None
            windows = fixed.get("windows", []) if isinstance(fixed, dict) else []
            if len(windows) == 1 and isinstance(windows[0], dict):
                window = windows[0]
                if (window.get("start_time") in {"00:00", "00:00:00", "00:00:00.000000"}
                        and window.get("duration") in {"1 day", "24 hours", "PT24H", "P1D"}
                        and all(window.get(key) is None for key in
                                ("end_time", "day_of_week", "date", "month", "locale"))):
                    value = number(window.get("value"))
            if value is not None and -10 <= value <= 10:
                return {"constant_ct": value*100}
        # EOS prediction values use currency/Wh; preserve sign and interval bounds.
        query = urlencode({"key":"feed_in_tariff_wh", "start_datetime":(now-timedelta(hours=1)).isoformat(),
                           "end_datetime":(now+timedelta(hours=24)).isoformat()})
        response = request(self.url + "/v1/prediction/series?" + query)
        data = response.get("data") if isinstance(response, dict) else None
        if not isinstance(data, dict):
            raise ValueError("Feed-in tariff is not ready")
        points = sorted((instant(stamp),number(value)) for stamp,value in data.items()
                        if instant(stamp) is not None and number(value) is not None)
        rows = []
        for index,(stamp,value) in enumerate(points):
            end = min(stamp+timedelta(hours=1),points[index+1][0]) if index+1<len(points) else stamp+timedelta(minutes=15)
            price = value*100000
            if -1000 <= price <= 1000 and end>stamp:
                rows.append({"time":stamp.isoformat(),"end":end.isoformat(),"price_ct":price})
        if not any(instant(row["time"])<=now<instant(row["end"]) for row in rows):
            raise ValueError("No current feed-in tariff")
        return {"series":rows}

    def battery_accounting(self, resource):
        configuration = request(self.url + "/v1/config")
        battery = configuration.get("devices", {}).get("batteries", {}).get(resource)
        if not isinstance(battery, dict):
            raise ValueError("Stationary battery configuration missing")
        values = accounting_values(battery)
        values["curves"], values["curves_reason"] = self.efficiency_curves(configuration, resource, battery)
        return values

    def profile(self, kind, name):
        if not isinstance(name, str) or not PROFILE_NAME.fullmatch(name):
            raise CurveError("Invalid profile name")
        return request(self.url + "/v1/profile/" + kind + "/" + quote(name, safe=""))

    def efficiency_curves(self, configuration, resource, battery):
        """Battery and assigned inverter efficiency curves, or None and a fixed reason.

        Without curves the accounting keeps the constant effective efficiencies.
        """
        if not profiled(battery) or not isinstance(battery.get("battery_profile"), str):
            return None, "no_battery_profile"
        try:
            curves = {"battery": battery_curves(self.profile("battery", battery["battery_profile"])), "inverter": None}
        except HTTPError as error:
            return None, "profile_api_missing" if error.code == 404 else "battery_profile_unavailable"
        except CurveError:
            return None, "battery_profile_invalid"
        inverters = configuration.get("devices", {}).get("inverters") or {}
        inverter = next((row for row in inverters.values() if isinstance(row, dict) and row.get("battery_id") == resource), None)
        if inverter is None or not isinstance(inverter.get("inverter_profile"), str):
            return curves, "inverter_unassigned"
        try:
            profile = self.profile("inverter", inverter["inverter_profile"])
            nominal = inverter.get("effective_nominal_power_w")
            if nominal is None and isinstance(profile, dict):
                nominal = profile.get("nominal_power_w")
            curves["inverter"] = inverter_curves(profile, nominal)
        except HTTPError:
            return curves, "inverter_profile_unavailable"
        except CurveError:
            return curves, "inverter_profile_invalid"
        return curves, None

    def measurement_keys(self):
        """Keys the EOS measurement store accepts; None for an EOS without measurement API."""
        try:
            keys = request(self.url + '/v1/measurement/keys')
        except HTTPError as error:
            if error.code == 404:
                return None
            raise
        if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
            raise ValueError('Invalid EOS measurement keys')
        return frozenset(keys)

    def put_measurement(self, key, value, when):
        """Store one measured value at its time (EOS: PUT /v1/measurement/value)."""
        if not isinstance(key, str) or number(value) is None or when.utcoffset() is None:
            raise ValueError('Invalid EOS measurement')
        query = urlencode({'datetime': when.isoformat(), 'key': key, 'value': repr(float(value))})
        request(self.url + '/v1/measurement/value?' + query, method='PUT')

    def set_battery_limits(self, resource, minimum, maximum, capacity_wh=None, charge_w=None, discharge_w=None):
        if (type(minimum) is not int or type(maximum) is not int
                or not 0 <= minimum < maximum <= 100):
            raise ValueError("Invalid stationary battery SoC limits")
        if capacity_wh is not None and (not isinstance(capacity_wh,(int,float))
                                       or number(capacity_wh) is None or not 100<=capacity_wh<=1000000):
            raise ValueError('Invalid stationary battery capacity')
        for power in (charge_w,discharge_w):
            if power is not None and (not isinstance(power,(float,int)) or number(power) is None or not 0<=power<=1000000):
                raise ValueError('Invalid stationary battery power limit')
        with self._configuration_lock:
            self._set_battery_limits(resource, minimum, maximum, capacity_wh, charge_w, discharge_w)

    def _set_battery_limits(self, resource, minimum, maximum, capacity_wh=None, charge_w=None, discharge_w=None):
        configuration = request(self.url + "/v1/config")
        batteries = configuration.get("devices", {}).get("batteries")
        if (not isinstance(batteries, dict) or resource not in batteries
                or not isinstance(batteries[resource], dict)):
            raise BackendError("Configured stationary battery is missing in EOS", reason='resource_missing')
        desired = {"min_soc_percentage": minimum, "max_soc_percentage": maximum}
        if capacity_wh is not None:
            desired['capacity_wh']=capacity_wh
        if charge_w is not None: desired['max_charge_power_w']=charge_w
        if discharge_w is not None: desired['max_discharge_power_w']=discharge_w
        desired=limits_patch(batteries[resource],desired)
        if matches(batteries[resource],desired):
            confirmed(batteries[resource],desired)
            return
        updated = updated_collection(batteries,resource,desired)
        # Updating the collection avoids EOS versions rejecting a raw leaf dict.
        request(self.url + "/v1/config/devices/batteries", method="PUT", payload=updated)
        returned = request(self.url + "/v1/config").get("devices", {}).get("batteries", {}).get(resource)
        confirmed(returned,desired)

    def set_vehicle_charging_limits(self, resource, maximum, minimum, rates, active, capacity_wh=None):
        """EOS requires positive maximum power; disable an absent EV via rates.

        ``capacity_wh`` follows the vehicle connected to the wallbox where several
        vehicles share wallboxes; otherwise the configured EOS capacity stays.
        Schema: devices/settings/batterysettings.py in Akkudoktor-EOS/EOS.
        """
        if capacity_wh is not None and (isinstance(capacity_wh, bool) or number(capacity_wh) is None
                                        or not 100 <= capacity_wh <= 1000000):
            raise ValueError('Invalid vehicle capacity')
        if (type(active) is not bool or not isinstance(rates, (tuple,list)) or not rates
                or (active and (maximum is None or minimum is None))
                or any(isinstance(rate,bool) or number(rate) is None or not 0<=rate<=1 for rate in rates)
                or (maximum is not None and (number(maximum) is None or not 0<maximum<=25000))
                or (minimum is not None and (number(minimum) is None or maximum is None or not 0<minimum<=maximum))):
            raise ValueError('Invalid vehicle charging limits')
        with self._configuration_lock:
            configuration = request(self.url + '/v1/config')
            vehicles = configuration.get('devices',{}).get('electric_vehicles')
            if not isinstance(vehicles,dict) or not isinstance(vehicles.get(resource),dict):
                raise BackendError('Configured vehicle is missing in EOS', reason='resource_missing')
            desired = {'charge_rates':list(rates) if active else [0.]}
            if capacity_wh is not None: desired['capacity_wh']=capacity_wh
            if maximum is not None: desired['max_charge_power_w']=maximum
            if minimum is not None: desired['min_charge_power_w']=minimum
            if not active:
                desired.update(min_soc_percentage=0,max_soc_percentage=100 if profiled(vehicles[resource]) else 0,
                               min_soc_deadline_datetime=None,min_soc_max_duration_h=None)
            desired=limits_patch(vehicles[resource],desired)
            if matches(vehicles[resource],desired):
                confirmed(vehicles[resource],desired)
                return
            updated = updated_collection(vehicles,resource,desired)
            request(self.url + '/v1/config/devices/electric_vehicles',method='PUT',payload=updated)
            returned = request(self.url + '/v1/config').get('devices',{}).get('electric_vehicles',{}).get(resource)
            confirmed(returned,desired)

    def set_vehicle_goal(self, resource, target, departure):
        with self._configuration_lock:
            self._set_vehicle_goal(resource, target, departure)

    def _set_vehicle_goal(self, resource, target, departure):
        configuration = request(self.url + "/v1/config")
        vehicles = configuration["devices"]["electric_vehicles"]
        if resource not in vehicles or not isinstance(vehicles[resource], dict):
            raise BackendError("Fahrzeug fehlt in EOS", reason='resource_missing')
        current = vehicles[resource]
        desired = {"min_soc_percentage": target, "max_soc_percentage": target,
                   "min_soc_deadline_datetime": departure.isoformat() if departure else None}
        if departure is None:
            desired["min_soc_max_duration_h"] = None
        if all(current.get(key) == value for key, value in desired.items()):
            return
        updated = updated_collection(vehicles,resource,desired)
        request(self.url + "/v1/config/devices/electric_vehicles", method="PUT", payload=updated)
        confirmed = request(self.url + "/v1/config")["devices"]["electric_vehicles"][resource]
        if (confirmed.get("min_soc_percentage") != target or confirmed.get("max_soc_percentage") != target
                or instant(confirmed.get("min_soc_deadline_datetime")) != departure
                or (departure is None and confirmed.get("min_soc_max_duration_h") is not None)):
            raise BackendError("EOS hat das Ladeziel nicht bestätigt", reason='goal_unconfirmed', fields=desired.keys())


class Influx:
    def __init__(self, url, database, user, password):
        self.url = base_url(url) if url else None
        self.database = database
        encoded = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.headers = {"Authorization": "Basic " + encoded} if user else {}

    def history(self, entity, measurements, reducer="mean", field="value", *, start=None, end=None):
        if not self.url or not ENTITY.fullmatch(entity):
            return []
        domain, entity_id = entity.split(".")
        if field not in {"value", "state"} or reducer not in {"mean", "last"}:
            raise ValueError("Ungültige Verlaufsabfrage")
        bounds = "time >= now() - 24h"
        if start is not None or end is not None:
            first, last = instant(start), instant(end)
            if first is None or last is None or not 0 < (last-first).total_seconds() <= 367*86400:
                raise ValueError("Invalid historical time range")
            bounds = f"time >= '{first.isoformat()}' AND time < '{last.isoformat()}'"
        for measurement, scale in measurements:
            if measurement not in {"W", "kW", "%", "EUR/kWh", "€/kWh", "ct/kWh", "state"}:
                raise ValueError("Ungültiges Measurement")
            # InfluxQL identifiers are restricted by ENTITY and the allowlists above.
            query = (f'SELECT {reducer}("{field}") FROM "{measurement}" WHERE "domain"=\'{domain}\' '  # nosec B608
                     f'AND "entity_id"=\'{entity_id}\' AND {bounds} GROUP BY time(5m) fill(none)')
            result = request(self.url + "/query?" + urlencode({"db": self.database, "q": query}),
                             headers=self.headers)["results"][0]
            if "error" in result:
                raise ValueError("InfluxDB-Abfrage fehlgeschlagen")
            if result.get("series"):
                return [[ts, value if scale is None else value * scale]
                        for ts, value in result["series"][0]["values"]
                        if value is not None and (scale is None or number(value) is not None)]
        return []
