"""Estimated savings against a home without EOS Energiezentrale.

The comparison home takes only the real load curve of all consumers and the real PV
generation; everything else is simulated. PV covers the load first, its surplus charges
a virtual battery up to its charging power and the rest is exported; a deficit
discharges the virtual battery down to its minimum SoC and up to its discharging power,
and the rest comes from the grid. Nobody controls it: it never charges from the grid and
never exports from the battery. The virtual battery starts empty at its minimum SoC.

A vehicle in the comparison home charges at full power from plug-in until it holds
the energy needed for its target SoC, and at least as much as it actually received.
If it is unplugged after receiving less than the comparison home charged, the excess
is credited back at its average cost, so both homes always deliver the same energy.

Costs are valued like the ledger values consumption: grid import at the grid price,
PV used directly at the feed-in tariff, battery energy at the cost of its charge and
export credited with the feed-in tariff. The virtual battery only holds PV surplus, so
its energy costs the feed-in tariff of the PV that charged it, divided by the charging
and discharging efficiencies at the power of the moment. The real costs come from the
ledger report of the same hours, so they match its net cost without the grid base fee,
which is the same in both homes. Amounts are kWh/EUR on the AC side.
"""
from .domain import number
from .efficiency_curves import efficiency

# Two scenarios: 'rest' runs house and heat pump only, 'full' adds the vehicles that
# charge at once. Their difference is the vehicles' share of the comparison cost.
SCENARIOS = ('rest', 'full')
FIELDS = ('actual_eur', 'rest_eur', 'full_eur', 'car_actual_kwh', 'car_baseline_kwh', 'estimated_seconds', 'seconds')
# Energy flows of the real home (measured) and of the simulated home ('full' scenario) for the
# comparison view, in kWh on the AC side; sim_battery_eur is the value of the virtual battery's energy.
FLOWS = ('pv_kwh', 'real_load_kwh', 'real_import_kwh', 'real_export_kwh', 'real_charge_kwh', 'real_discharge_kwh',
         'sim_load_kwh', 'sim_import_kwh', 'sim_export_kwh', 'sim_direct_kwh', 'sim_charge_kwh', 'sim_discharge_kwh',
         'sim_battery_eur')
# Real costs and consumption of the ledger consumers in the same hours, added by the report.
SPLITS = ('costs', 'energy')


# Stored comparisons of another version are discarded and started again.
VERSION = 4
# Below this comparison cost a percentage would mislead, e.g. a home that mostly exports.
MIN_COMPARISON_EUR = .01


def empty():
    return {**dict.fromkeys(FIELDS + FLOWS, 0.), 'vehicles': {}, **{key: {} for key in SPLITS}, 'soc': {}}


def add(target, source):
    """Add ``source`` to ``target``; amounts are summed, the battery SoCs keep the latest value."""
    for key in FIELDS + FLOWS:
        target[key] = target.get(key, 0.) + source.get(key, 0.)
    soc = target.setdefault('soc', {})
    soc.update({key: value for key, value in (source.get('soc') or {}).items() if value is not None})
    for split in SPLITS:
        values = target.setdefault(split, {})
        for key, value in (source.get(split) or {}).items():
            values[key] = values.get(key, 0.) + value
    vehicles = target.setdefault('vehicles', {})
    for key, value in (source.get('vehicles') or {}).items():
        entry = vehicles.setdefault(key, {'eur': 0., 'kwh': 0.})
        entry['eur'] += value.get('eur', 0.)
        entry['kwh'] += value.get('kwh', 0.)
    return target


def battery_window(effective, limits):
    """Usable content of the virtual battery in kWh and its power limits in W, or None."""
    if not isinstance(effective, dict) or not isinstance(limits, dict):
        return None
    capacity = number(effective.get('capacity_wh'))
    low, high = number(limits.get('min_soc')), number(limits.get('max_soc'))
    charge, discharge = number(limits.get('charge_w')), number(limits.get('discharge_w'))
    if (capacity is None or capacity <= 0 or low is None or high is None or not 0 <= low < high <= 100
            or charge is None or discharge is None or charge < 0 or discharge < 0):
        return None
    return {'capacity_kwh': capacity / 1000, 'min_kwh': capacity * low / 100000, 'max_kwh': capacity * high / 100000,
            'charge_w': charge, 'discharge_w': discharge, 'effective': effective}


def step(battery, pv_w, load_w, hours, window, price_ct, feed_in_ct):
    """One interval of the comparison home.

    ``battery`` is the virtual battery's stored energy in kWh and the value of the part
    above its minimum in EUR, or None without a battery. Returns the energy flows, the
    energy cost of the interval and the new battery.
    """
    pv, load = max(0., pv_w), max(0., load_w)
    feed = (feed_in_ct or 0.) / 100
    direct = min(pv, load) * hours / 1000
    surplus = (pv - load) * hours / 1000
    result = {'direct_kwh': direct, 'import_kwh': max(0., -surplus), 'export_kwh': max(0., surplus),
              'charge_kwh': 0., 'battery_kwh': 0., 'battery_eur': 0., 'battery': battery}
    if window is not None and battery is not None and hours > 0:
        content, value = battery
        effective = window['effective']
        if surplus > 0:
            power = min(window['charge_w'], surplus * 1000 / hours)
            rate = efficiency(effective, 'charge', power)
            room = max(0., window['max_kwh'] - content)
            stored = min(power * hours / 1000, room / rate if rate > 0 else 0.)
            # The stored PV would otherwise have earned the feed-in tariff.
            result.update(export_kwh=surplus - stored, charge_kwh=stored,
                          battery=(content + stored * rate, value + stored * feed))
        elif surplus < 0:
            deficit = -surplus
            power = min(window['discharge_w'], deficit * 1000 / hours)
            rate = efficiency(effective, 'discharge', power)
            available = max(0., content - window['min_kwh'])
            delivered = min(power * hours / 1000, available * rate)
            withdrawn = delivered / rate if rate > 0 else 0.
            cost = value * withdrawn / available if available > 0 else 0.
            result.update(import_kwh=deficit - delivered, battery_kwh=delivered, battery_eur=cost,
                          battery=(content - withdrawn, value - cost))
    result['cost_eur'] = (result['import_kwh'] * (price_ct or 0.) / 100 + direct * feed + result['battery_eur']
                          - result['export_kwh'] * feed)
    return result


class SavingsModel:
    """Incremental comparison home; its state is a JSON-compatible dict."""

    def __init__(self, state=None):
        state = state if isinstance(state, dict) else {}
        self.content = {key: number((state.get('content') or {}).get(key)) for key in SCENARIOS}
        self.value = {key: number((state.get('value') or {}).get(key)) or 0. for key in SCENARIOS}
        sessions = state.get('sessions')
        self.sessions = {key: dict(value) for key, value in sessions.items()
                         if isinstance(key, str) and isinstance(value, dict)} if isinstance(sessions, dict) else {}

    def state(self):
        return {'version': VERSION, 'content': dict(self.content), 'value': dict(self.value),
                'sessions': {key: dict(value) for key, value in self.sessions.items()}}

    def start(self, window):
        """Begin both virtual batteries empty, at their minimum SoC."""
        for key in SCENARIOS:
            if self.content[key] is None:
                self.content[key], self.value[key] = window['min_kwh'], 0.

    def vehicle(self, key, context, actual_w, hours):
        """Energy the comparison vehicle takes in this interval, in kWh."""
        session = self.sessions.get(key)
        if context.get('connected') is False:
            return None
        if session is None:
            need = 0.
            soc, target = number(context.get('soc')), number(context.get('target_soc'))
            capacity, rate = number(context.get('capacity_wh')), number(context.get('efficiency'))
            # Only a confirmed plug-in starts charging to the target; with an unknown plug
            # state the comparison vehicle only follows the energy it really received.
            if context.get('connected') is True and None not in (soc, target, capacity) and target > soc:
                need = (target - soc) * capacity / 100000 / (rate if rate and 0 < rate <= 1 else 1)
            session = self.sessions[key] = {'need_kwh': need, 'actual_kwh': 0., 'baseline_kwh': 0.,
                                            'marginal_eur': 0., 'power_w': 0.}
        energy = max(0., actual_w or 0.) * hours / 1000
        session['actual_kwh'] += energy
        session['power_w'] = max(session['power_w'], number(context.get('max_power_w')) or 0., max(0., actual_w or 0.))
        wanted = max(session['need_kwh'], session['actual_kwh']) - session['baseline_kwh']
        delivered = max(0., min(wanted, session['power_w'] * hours / 1000))
        session['baseline_kwh'] += delivered
        return delivered

    def finish(self, key):
        """(kWh, EUR) to credit back for what the comparison vehicle charged beyond the
        real session, or None."""
        session = self.sessions.pop(key, None)
        if not session:
            return None
        excess = session['baseline_kwh'] - session['actual_kwh']
        if excess <= 1e-9 or session['baseline_kwh'] <= 0:
            return None
        return key, -excess, -excess * session['marginal_eur'] / session['baseline_kwh']

    def flows(self, amount, row, result, load_w, sim_w, pv_w, hours, window):
        """Book the measured flows of the real home and the simulated ones of this interval."""
        kwh = hours / 1000
        grid = number(row.get('grid'))
        charge, discharge = number(row.get('battery_charge')), number(row.get('battery_discharge'))
        amount.update(pv_kwh=pv_w * kwh, real_load_kwh=load_w * kwh, sim_load_kwh=sim_w * kwh,
                      real_import_kwh=max(0., grid or 0.) * kwh, real_export_kwh=max(0., -(grid or 0.)) * kwh,
                      real_charge_kwh=max(0., charge or 0.) * kwh, real_discharge_kwh=max(0., discharge or 0.) * kwh,
                      sim_import_kwh=result['import_kwh'], sim_export_kwh=result['export_kwh'],
                      sim_direct_kwh=result['direct_kwh'], sim_charge_kwh=result['charge_kwh'],
                      sim_discharge_kwh=result['battery_kwh'], sim_battery_eur=result['battery_eur'])
        real = number(row.get('battery_soc'))
        content = self.content['full']
        amount['soc'] = {'real': real if real is not None and 0 <= real <= 100 else None,
                         'sim': content / window['capacity_kwh'] * 100
                         if window is not None and content is not None else None}

    def interval(self, row, hours, price_ct, feed_in_ct, window, vehicles):
        """Book one interval of the comparison home; returns its amounts or None when the
        inputs are incomplete.

        Only the real load and PV generation of ``row`` are used. ``vehicles`` maps a
        vehicle key to (actual charging power in W, context).
        """
        pv, load = number(row.get('solar')), number(row.get('house_total'))
        if pv is None or load is None or hours <= 0:
            return None
        if window is not None:
            self.start(window)
        amount = empty()
        amount['seconds'] = hours * 3600
        if row.get('estimated'):
            amount['estimated_seconds'] = amount['seconds']
        actual_car = sum(max(0., value or 0.) for value, _ in vehicles.values())
        rest = max(0., load - actual_car)
        baseline, credits = {}, []
        for key, (watts, context) in vehicles.items():
            energy = self.vehicle(key, context, watts, hours)
            if energy is None:
                credit = self.finish(key)
                if credit:
                    credits.append(credit)
            else:
                baseline[key] = energy
                amount['car_actual_kwh'] += max(0., watts or 0.) * hours / 1000
        for key in [key for key in self.sessions if key not in vehicles]:
            credit = self.finish(key)
            if credit:
                credits.append(credit)
        loads = {'rest': rest, 'full': rest + sum(baseline.values()) * 1000 / hours}
        for key in SCENARIOS:
            battery = (self.content[key], self.value[key]) if self.content[key] is not None else None
            result = step(battery, pv, loads[key], hours, window, price_ct, feed_in_ct)
            if result['battery'] is not None:
                self.content[key], self.value[key] = result['battery']
            amount[key + '_eur'] = result['cost_eur']
            if key == 'full':
                self.flows(amount, row, result, max(0., load), loads['full'], max(0., pv), hours, window)
        total = sum(baseline.values())
        marginal = amount['full_eur'] - amount['rest_eur']
        for key, energy in baseline.items():
            share = marginal * energy / total if total > 0 else 0.
            self.sessions[key]['marginal_eur'] += share
            amount['vehicles'][key] = {'eur': share, 'kwh': energy}
        amount['car_baseline_kwh'] = total
        for key, energy, cost in credits:
            amount['car_baseline_kwh'] += energy
            amount['full_eur'] += cost
            entry = amount['vehicles'].setdefault(key, {'eur': 0., 'kwh': 0.})
            entry['eur'] += cost
            entry['kwh'] += energy
        return amount


def coverage(booked, consumers):
    """Share of a ledger hour that the comparison covers, 0..1.

    The comparison may cover only part of an hour, e.g. the hour it started in or an
    interval with incomplete readings. The ledger hour is then scaled by the real
    consumption of the covered intervals, or by their duration without consumption.
    """
    main = [value for name, value in consumers.items() if '/' not in name]
    seconds = max((number(value.get('seconds')) or 0. for value in main), default=0.)
    covered = number(booked.get('seconds')) or 0.
    if seconds <= 0 or covered >= seconds - 1:
        return 1.
    used = sum(number(value.get('kwh')) or 0. for value in main)
    load = number(booked.get('real_load_kwh')) or 0.
    if used > 1e-3 and load > 0:
        return min(1., load / used)
    return min(1., covered / seconds)


def ledger_amounts(consumers, export=None, share=1.):
    """Real costs of one hour from the ledger report's amounts per consumer.

    ``actual_eur`` is the net energy cost like the ledger's net cost without the grid
    base fee: consumer costs, battery energy at its book price, less the feed-in credit.
    ``share`` scales the hour to the part the comparison covers (see ``coverage``).
    """
    amount = {'actual_eur': 0., 'costs': {}, 'energy': {}}
    for name, value in consumers.items():
        cost = (number(value.get('cost_eur')) or 0.) * share
        if name == 'car' or name.startswith('car/'):
            amount['costs'][name] = cost
        elif name in ('house', 'heat'):
            amount['energy'][name] = (number(value.get('kwh')) or 0.) * share
        if '/' not in name:
            amount['actual_eur'] += cost
    if export is not None:
        amount['actual_eur'] -= (number(export.get('cost_eur')) or 0.) * share
    return amount


def _percent(part, whole):
    return min(100., max(0., (1 - part / whole) * 100)) if whole > 1e-6 else None


def compare(total):
    """Real and simulated home side by side: energy flows, costs, autarky and self-consumption.

    Autarky is the share of the consumption not drawn from the grid, self-consumption the
    share of the PV generation not exported; the SoCs are those at the end of the period.
    """
    pv, soc = total.get('pv_kwh', 0.), total.get('soc') or {}
    homes = {}
    for home, cost in (('real', total['actual_eur']), ('sim', total['full_eur'])):
        value = {name: total.get(f'{home}_{name}_kwh', 0.) for name in ('load', 'import', 'export', 'charge', 'discharge')}
        homes[home] = {**{name + '_kwh': amount for name, amount in value.items()}, 'cost_eur': cost,
                       'autarky_percent': _percent(value['import'], value['load']),
                       'self_consumption_percent': _percent(value['export'], pv), 'soc': soc.get(home)}
    homes['sim'].update(direct_kwh=total.get('sim_direct_kwh', 0.), battery_eur=total.get('sim_battery_eur', 0.))
    return {'pv_kwh': pv, **homes}


def entry(comparison, saving, estimated):
    """One report row: costs without and with control, the saving and its share."""
    return {'comparison_eur': comparison, 'actual_eur': comparison - saving, 'saving_eur': saving,
            'percent': saving / comparison * 100 if comparison >= MIN_COMPARISON_EUR else None,
            'estimated': estimated}


def report(total):
    """Savings of a period from its booked amounts and the ledger's real costs.

    The vehicles' comparison cost is the extra cost of charging them at once and their
    actual cost comes from the ledger; the rest belongs to house and heat pump, which
    share it and its saving by their consumption.
    """
    costs, energy = total.get('costs') or {}, total.get('energy') or {}
    estimated = total['estimated_seconds'] > 0
    comparison = total['full_eur']
    overall = entry(comparison, comparison - total['actual_eur'], estimated)
    vehicles = total.get('vehicles') or {}
    car_comparison = total['full_eur'] - total['rest_eur']
    car = entry(car_comparison, car_comparison - (costs.get('car') or 0.), estimated)
    other = entry(total['rest_eur'], overall['saving_eur'] - car['saving_eur'], estimated)
    consumers = {'car': car}
    for key, value in vehicles.items():
        if key != 'car':
            consumers[key] = entry(value['eur'], value['eur'] - (costs.get(key) or 0.), estimated)
    used = {key: max(0., energy.get(key) or 0.) for key in ('house', 'heat')}
    for key, kwh in used.items():
        share = kwh / sum(used.values()) if sum(used.values()) > 0 else (1. if key == 'house' else 0.)
        consumers[key] = entry(other['comparison_eur'] * share, other['saving_eur'] * share, estimated)
    return {**overall, 'car_eur': car['saving_eur'], 'other_eur': other['saving_eur'],
            'car_actual_kwh': total['car_actual_kwh'], 'car_baseline_kwh': total['car_baseline_kwh'],
            'seconds': total['seconds'], 'compare': compare(total), 'consumers': consumers}
