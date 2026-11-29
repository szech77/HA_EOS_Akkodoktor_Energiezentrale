"""Estimated savings against a home without EOS Energiezentrale.

The comparison home has the same consumption, PV generation and prices, but no
control: PV covers the load first, its surplus charges a virtual battery and the
rest is exported; a deficit discharges the virtual battery and the rest comes from
the grid. It never charges from the grid, never exports from the battery and ignores
prices. Its battery therefore only ever holds PV surplus, whose value is the feed-in
tariff it did not earn, so the cash balance below values it correctly by itself.

A vehicle in the comparison home charges at full power from plug-in until it holds
the energy needed for its target SoC, and at least as much as it actually received.
If it is unplugged after receiving less than the comparison home charged, the excess
is credited back at its average cost, so both homes always deliver the same energy.

Costs are cash: grid import x grid price - export x feed-in tariff. The grid base fee is
the same in both homes and left out. Amounts are kWh/EUR on the AC side.
"""
from .domain import number
from .efficiency_curves import efficiency

# Two scenarios: 'rest' runs house and heat pump only, 'full' adds the vehicles that
# charge at once. Their difference is the vehicles' share of the comparison cost.
SCENARIOS = ('rest', 'full')
FIELDS = ('actual_eur', 'rest_eur', 'full_eur', 'inventory_eur', 'pv_eur', 'car_actual_kwh', 'car_baseline_kwh',
          'estimated_seconds', 'seconds')
# Real costs and consumption of the ledger consumers in the same intervals.
SPLITS = ('costs', 'energy')


# Stored comparisons of another version are discarded and started again.
VERSION = 2
# Below this comparison cost a percentage would mislead, e.g. a home that mostly exports.
MIN_COMPARISON_EUR = .01


def empty():
    return {**dict.fromkeys(FIELDS, 0.), 'vehicles': {}, **{key: {} for key in SPLITS}}


def add(target, source):
    for key in FIELDS:
        target[key] = target.get(key, 0.) + source.get(key, 0.)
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


def step(content, pv_w, load_w, hours, window):
    """One interval of the comparison home: (grid import kWh, export kWh, new content kWh).

    ``content`` is the virtual battery's stored energy; without a battery window the
    comparison home has no battery.
    """
    surplus = (pv_w - load_w) * hours / 1000
    if window is None:
        return max(0., -surplus), max(0., surplus), content
    effective = window['effective']
    if surplus >= 0:
        power = min(window['charge_w'], surplus * 1000 / hours) if hours > 0 else 0.
        rate = efficiency(effective, 'charge', power)
        room = max(0., window['max_kwh'] - content)
        stored = min(power * hours / 1000, room / rate if rate > 0 else 0.)
        return 0., surplus - stored, content + stored * rate
    deficit = -surplus
    power = min(window['discharge_w'], deficit * 1000 / hours) if hours > 0 else 0.
    rate = efficiency(effective, 'discharge', power)
    available = max(0., content - window['min_kwh'])
    delivered = min(power * hours / 1000, available * rate)
    return deficit - delivered, 0., content - (delivered / rate if rate > 0 else 0.)


def cash(imported, exported, price_ct, feed_in_ct):
    return imported * (price_ct or 0.) / 100 - exported * (feed_in_ct or 0.) / 100


class SavingsModel:
    """Incremental comparison home; its state is a JSON-compatible dict."""

    def __init__(self, state=None):
        state = state if isinstance(state, dict) else {}
        self.content = {key: number((state.get('content') or {}).get(key)) for key in SCENARIOS}
        sessions = state.get('sessions')
        self.sessions = {key: dict(value) for key, value in sessions.items()
                         if isinstance(key, str) and isinstance(value, dict)} if isinstance(sessions, dict) else {}

    def state(self):
        return {'version': VERSION, 'content': dict(self.content),
                'sessions': {key: dict(value) for key, value in self.sessions.items()}}

    def start(self, soc, window):
        """Begin both virtual batteries at the real battery's content."""
        value = number(soc)
        if window is None or value is None:
            return
        energy = min(window['max_kwh'], max(window['min_kwh'], window['capacity_kwh'] * value / 100))
        for key in SCENARIOS:
            if self.content[key] is None:
                self.content[key] = energy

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

    def interval(self, row, hours, price_ct, feed_in_ct, window, vehicles, stored_kwh=0., stock_rate=None, ledger=None):
        """Book one interval; returns its amounts or None when the inputs are incomplete.

        ``vehicles`` maps a vehicle key to (actual charging power in W, context).
        ``stored_kwh`` is the real battery's content change in this interval and
        ``stock_rate`` its book value in EUR/kWh: a battery that ends fuller than the
        virtual one keeps energy it has already paid for, which counts in its favour.
        ``ledger`` holds the ledger's amounts of this interval per consumer.
        """
        pv, grid, load = number(row.get('solar')), number(row.get('grid')), number(row.get('house_total'))
        if pv is None or grid is None or load is None or hours <= 0:
            return None
        if window is not None:
            self.start(row.get('battery_soc'), window)
        windows = {key: window if self.content[key] is not None else None for key in SCENARIOS}
        amount = empty()
        amount['seconds'] = hours * 3600
        if row.get('estimated'):
            amount['estimated_seconds'] = amount['seconds']
        amount['actual_eur'] = cash(max(0., grid) * hours / 1000, max(0., -grid) * hours / 1000, price_ct, feed_in_ct)
        # PV has the same value in both homes: the feed-in tariff, as in the ledger.
        amount['pv_eur'] = max(0., pv) * hours / 1000 * (feed_in_ct or 0.) / 100
        for name, value in (ledger or {}).items():
            if name == 'car' or name.startswith('car/'):
                amount['costs'][name] = number(value.get('cost_eur')) or 0.
            elif name in ('house', 'heat'):
                amount['energy'][name] = number(value.get('kwh')) or 0.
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
        before = self.content['full']
        for key in SCENARIOS:
            imported, exported, content = step(self.content[key] or 0., pv, loads[key], hours, windows[key])
            if windows[key] is not None:
                self.content[key] = content
            amount[key + '_eur'] = cash(imported, exported, price_ct, feed_in_ct)
        total = sum(baseline.values())
        marginal = amount['full_eur'] - amount['rest_eur']
        for key, energy in baseline.items():
            share = marginal * energy / total if total > 0 else 0.
            self.sessions[key]['marginal_eur'] += share
            amount['vehicles'][key] = {'eur': share, 'kwh': energy}
        amount['car_baseline_kwh'] = total
        virtual = (self.content['full'] - before) if before is not None and self.content['full'] is not None else 0.
        if number(stock_rate) is not None and number(stored_kwh) is not None:
            amount['inventory_eur'] = (stored_kwh - virtual) * stock_rate
        for key, energy, cost in credits:
            amount['car_baseline_kwh'] += energy
            amount['full_eur'] += cost
            entry = amount['vehicles'].setdefault(key, {'eur': 0., 'kwh': 0.})
            entry['eur'] += cost
            entry['kwh'] += energy
        return amount



def entry(comparison, saving, estimated):
    """One report row: costs without and with control, the saving and its share."""
    return {'comparison_eur': comparison, 'actual_eur': comparison - saving, 'saving_eur': saving,
            'percent': saving / comparison * 100 if comparison >= MIN_COMPARISON_EUR else None,
            'estimated': estimated}


def report(total):
    """Savings of a period from its booked amounts.

    Costs are energy costs of the consumption as in the ledger: grid import at its price,
    PV at the feed-in tariff and export credited with it. This adds the same PV value to
    both homes, so the saving equals the cash difference, while the cost without control
    stays a meaningful base for the percentage. The booked ``inventory_eur`` values the
    difference between the real and the virtual battery's content change.

    The vehicles' comparison cost is the extra cost of charging them at once and their
    actual cost comes from the ledger; the rest belongs to house and heat pump, which
    share it and its saving by their consumption.
    """
    costs, energy = total.get('costs') or {}, total.get('energy') or {}
    estimated = total['estimated_seconds'] > 0
    comparison = total['full_eur'] + total['pv_eur']
    actual = total['actual_eur'] - total['inventory_eur'] + total['pv_eur']
    overall = entry(comparison, comparison - actual, estimated)
    vehicles = total.get('vehicles') or {}
    car_comparison = total['full_eur'] - total['rest_eur']
    car = entry(car_comparison, car_comparison - (costs.get('car') or 0.), estimated)
    other = entry(total['rest_eur'] + total['pv_eur'], overall['saving_eur'] - car['saving_eur'], estimated)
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
            'seconds': total['seconds'], 'consumers': consumers}
