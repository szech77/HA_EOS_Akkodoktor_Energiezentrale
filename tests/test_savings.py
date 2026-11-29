"""Savings against a comparison home without EOS Energiezentrale."""
from contextlib import closing
from datetime import timedelta
import json
from zoneinfo import ZoneInfo

import pytest

from custom_components.eos_energiezentrale.energy import savings
from custom_components.eos_energiezentrale.energy.accounting import Accounting
from test_accounting import sample
from test_energy import NOW, temporary_project_directory

EFFECTIVE = {'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.}
LIMITS = {'min_soc': 10, 'max_soc': 90, 'charge_w': 3000, 'discharge_w': 2000}
WINDOW = savings.battery_window(EFFECTIVE, LIMITS)


def test_the_virtual_battery_stores_pv_surplus_within_its_limits_and_losses():
    # 4 kW surplus for one hour: 3 kW charging limit, 90 % charge efficiency.
    imported, exported, content = savings.step(1., 5000, 1000, 1, WINDOW)
    assert (imported, exported, content) == pytest.approx((0, 1., 1. + 2.7))
    # Full at 90 %: the rest is exported.
    imported, exported, content = savings.step(8.5, 5000, 1000, 1, WINDOW)
    assert content == pytest.approx(9.) and exported == pytest.approx(4 - .5 / .9)


def test_the_virtual_battery_covers_a_deficit_down_to_its_minimum_then_the_grid():
    imported, exported, content = savings.step(5., 0, 3000, 1, WINDOW)
    assert (imported, exported, content) == pytest.approx((1., 0, 3.))
    imported, exported, content = savings.step(1.5, 0, 1000, 1, WINDOW)
    assert (imported, content) == pytest.approx((.5, 1.))


def test_without_battery_limits_the_comparison_home_has_no_battery():
    assert savings.battery_window(EFFECTIVE, None) is None
    assert savings.battery_window(EFFECTIVE, {**LIMITS, 'min_soc': 95}) is None
    assert savings.step(2., 500, 1500, 1, None) == pytest.approx((1., 0, 2.))


def test_the_comparison_never_charges_from_the_grid_and_ignores_prices():
    model = savings.SavingsModel()
    night = model.interval({'solar': 0, 'grid': 4000, 'house_total': 1000, 'battery_soc': 50}, 1, 10, 8, WINDOW, {})
    # Reality charged 3 kWh cheaply at night; the comparison only discharged for the house.
    assert night['actual_eur'] == pytest.approx(.4) and night['full_eur'] == 0
    assert model.content['full'] == pytest.approx(4.)


def test_a_comparison_vehicle_charges_at_full_power_from_plug_in_to_its_target():
    model = savings.SavingsModel()
    context = {'connected': True, 'soc': 50, 'target_soc': 80, 'capacity_wh': 40000, 'efficiency': 1.,
               'max_power_w': 11000}
    first = model.interval({'solar': 0, 'grid': 500, 'house_total': 500}, 1, 30, 8, None, {'car': (0, context)})
    # 12 kWh are needed; 11 kWh in the first hour although reality waited.
    assert first['car_baseline_kwh'] == pytest.approx(11) and first['full_eur'] == pytest.approx(11.5 * .3)
    second = model.interval({'solar': 0, 'grid': 500, 'house_total': 500}, 1, 30, 8, None, {'car': (0, context)})
    assert second['car_baseline_kwh'] == pytest.approx(1)
    # Reality charged 12 kWh later and cheaper: the comparison vehicle got the same energy.
    cheap = model.interval({'solar': 0, 'grid': 12500, 'house_total': 12500}, 1, 10, 8, None,
                           {'car': (12000, context)})
    assert cheap['car_baseline_kwh'] == 0 and cheap['actual_eur'] == pytest.approx(1.25)
    total = savings.add(savings.add(first, second), cheap)
    total['costs'] = {'car': 1.2}
    result = savings.report(total)
    assert result['car_eur'] == pytest.approx(12 * .3 - 1.2)
    assert result['saving_eur'] == pytest.approx(result['car_eur'] + result['other_eur'])
    car = result['consumers']['car']
    assert car['comparison_eur'] == pytest.approx(3.6) and car['actual_eur'] == pytest.approx(1.2)
    assert car['percent'] == pytest.approx((3.6 - 1.2) / 3.6 * 100)


def test_a_vehicle_charged_less_than_the_comparison_gets_the_excess_credited_on_unplug():
    model = savings.SavingsModel()
    context = {'connected': True, 'soc': 20, 'target_soc': 80, 'capacity_wh': 50000, 'efficiency': 1.,
               'max_power_w': 11000}
    model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None, {'car': (0, context)})
    model.interval({'solar': 0, 'grid': 4000, 'house_total': 4000}, 1, 30, 8, None, {'car': (4000, context)})
    # Unplugged after 4 kWh; the comparison vehicle had taken 22 kWh.
    done = model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None,
                          {'car': (0, {**context, 'connected': False})})
    assert done['car_baseline_kwh'] == pytest.approx(-18) and done['full_eur'] == pytest.approx(-18 * .3)
    assert model.sessions == {}


@pytest.mark.parametrize('context', [{'connected': True, 'max_power_w': 11000},
                                     {'connected': None, 'soc': 20, 'target_soc': 80, 'capacity_wh': 50000,
                                      'max_power_w': 11000}])
def test_without_a_known_goal_or_plug_in_the_comparison_vehicle_follows_the_real_energy(context):
    model = savings.SavingsModel()
    amount = model.interval({'solar': 0, 'grid': 2000, 'house_total': 2000}, .5, 30, 8, None,
                            {'car': (2000, context)})
    assert amount['car_baseline_kwh'] == pytest.approx(1.)


def test_a_battery_ending_fuller_than_the_virtual_one_keeps_its_paid_energy():
    model = savings.SavingsModel()
    amount = model.interval({'solar': 0, 'grid': 4000, 'house_total': 1000, 'battery_soc': 50}, 1, 10, 8,
                            WINDOW, {}, stored_kwh=2.7, stock_rate=.11)
    # The real battery gained 2.7 kWh, the virtual one lost 1 kWh: 3.7 kWh at the book rate.
    assert amount['inventory_eur'] == pytest.approx(3.7 * .11)
    result = savings.report(amount)
    assert result['saving_eur'] == pytest.approx(amount['full_eur'] - amount['actual_eur'] + 3.7 * .11)


def test_incomplete_readings_book_nothing():
    model = savings.SavingsModel()
    assert model.interval({'solar': None, 'grid': 100, 'house_total': 100}, 1, 30, 8, WINDOW, {}) is None


def test_the_ledger_reports_savings_and_keeps_the_comparison_across_restarts():
    zone = ZoneInfo('Europe/Berlin')
    context = {'battery': LIMITS, 'vehicle': {'connected': True, 'soc': 50, 'target_soc': 60,
                                              'capacity_wh': 40000, 'efficiency': 1., 'max_power_w': 11000}}
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        ledger.configure({'pv_price_source': 'manual', 'pv_price_ct': 8, 'efficiency_source': 'manual',
                          'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.})
        ledger.observe(sample(battery_soc=50, car=0, house_total=2700, grid=900), (), context)
        ledger.observe(sample(NOW + timedelta(minutes=1), battery_soc=50, car=0, house_total=2700, grid=900), (), context)
        state = ledger.savings.state()
        assert state['sessions']['car']['baseline_kwh'] > 0
        result = ledger.report({'period': 'day'}, NOW)['savings']
        assert result['saving_eur'] == pytest.approx(result['car_eur'] + result['other_eur'])
        assert set(result['consumers']) == {'car', 'house', 'heat'}
        parts = sum(result['consumers'][key]['saving_eur'] for key in ('car', 'house', 'heat'))
        assert parts == pytest.approx(result['saving_eur'])
        assert 'consumers' not in result['bins'][0]
        # The comparison vehicle charged at once; reality has not charged yet.
        assert result['car_baseline_kwh'] > 0 and result['car_actual_kwh'] == 0
        assert result['bins'] and not result['estimated']
        restarted = Accounting(directory, zone)
        assert restarted.savings.state() == state


def test_a_session_ends_without_credit_when_reality_charged_as_much_or_the_vehicle_is_gone():
    model = savings.SavingsModel()
    context = {'connected': True, 'max_power_w': 11000}
    model.interval({'solar': 0, 'grid': 2000, 'house_total': 2000}, 1, 30, 8, None, {'car': (2000, context)})
    done = model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None,
                          {'car': (0, {**context, 'connected': False})})
    assert done['car_baseline_kwh'] == 0 and done['full_eur'] == 0 and model.sessions == {}
    model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None,
                   {'car/a': (0, {**context, 'soc': 50, 'target_soc': 60, 'capacity_wh': 40000})})
    # A vehicle removed from the configuration ends its session and gets its excess credited.
    gone = model.interval({'solar': 0, 'grid': 0, 'house_total': 0}, 1, 30, 8, None, {})
    assert gone['car_baseline_kwh'] == pytest.approx(-4) and model.sessions == {}


def test_house_and_heat_pump_share_the_other_saving_by_consumption_and_vehicles_get_their_own():
    total = {**savings.empty(), 'actual_eur': 3., 'rest_eur': 4., 'full_eur': 7., 'pv_eur': 1., 'seconds': 3600,
             'vehicles': {'car/a': {'eur': 2., 'kwh': 8.}, 'car/b': {'eur': 1., 'kwh': 4.}},
             'costs': {'car': 1.5, 'car/a': 1., 'car/b': .5}, 'energy': {'house': 3., 'heat': 1.}}
    result = savings.report(total)
    consumers = result['consumers']
    # Energy costs value PV at the feed-in tariff in both homes: 8 EUR without, 4 EUR with control.
    assert result['saving_eur'] == pytest.approx(4.) and result['percent'] == pytest.approx(50)
    assert (result['comparison_eur'], result['actual_eur']) == pytest.approx((8., 4.))
    assert consumers['car']['saving_eur'] == pytest.approx(1.5)
    assert consumers['car/a']['saving_eur'] == pytest.approx(1.) and consumers['car/b']['percent'] == pytest.approx(50)
    assert consumers['house']['saving_eur'] == pytest.approx(2.5 * .75)
    assert consumers['heat']['comparison_eur'] == pytest.approx(5. * .25)
    assert consumers['house']['percent'] == consumers['heat']['percent'] == pytest.approx(50)


def test_the_percentage_is_relative_and_negative_when_control_was_more_expensive():
    total = {**savings.empty(), 'actual_eur': 10.5, 'rest_eur': 10., 'full_eur': 10., 'pv_eur': 0.}
    result = savings.report(total)
    assert result['saving_eur'] == pytest.approx(-.5) and result['percent'] == pytest.approx(-5)


def test_no_percentage_without_a_meaningful_comparison_cost():
    total = {**savings.empty(), 'actual_eur': -2., 'rest_eur': -1., 'full_eur': -1.}
    result = savings.report(total)
    assert result['saving_eur'] == pytest.approx(1.) and result['percent'] is None


def test_the_ledger_books_real_consumer_costs_in_the_same_intervals_as_the_comparison():
    zone = ZoneInfo('Europe/Berlin')
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        ledger.configure({'pv_price_source': 'manual', 'pv_price_ct': 8, 'efficiency_source': 'manual',
                          'capacity_wh': 10000, 'charge_efficiency': .9, 'discharge_efficiency': 1.})
        ledger.observe(sample(NOW, battery_soc=50), (), {'battery': LIMITS})
        ledger.observe(sample(NOW + timedelta(minutes=1), battery_soc=50), (), {'battery': LIMITS})
        booked = savings.empty()
        with closing(ledger.connect()) as db:
            for (payload,) in db.execute('SELECT payload FROM savings'):
                savings.add(booked, json.loads(payload))
        report = ledger.report({'period': 'day'}, NOW)
        # The real costs come from the same intervals as the comparison, not from the whole day.
        assert booked['costs']['car'] == pytest.approx(report['consumers']['car']['total']['cost_eur'])
        assert booked['energy']['house'] == pytest.approx(report['consumers']['house']['total']['kwh'])
        assert booked['pv_eur'] == pytest.approx(1.8 / 60 * .08)
        car = report['savings']['consumers']['car']
        assert car['actual_eur'] == pytest.approx(booked['costs']['car'])


def test_a_comparison_stored_by_another_version_starts_again():
    zone = ZoneInfo('Europe/Berlin')
    with temporary_project_directory() as directory:
        ledger = Accounting(directory, zone)
        with closing(ledger.connect()) as db, db:
            db.execute("INSERT INTO savings VALUES (0,'2026-11-01','{}')")
            db.execute("INSERT OR REPLACE INTO meta VALUES ('savings',?)", (json.dumps({'content': {'full': 3.}}),))
        restarted = Accounting(directory, zone)
        assert restarted.savings.content['full'] is None
        with closing(restarted.connect()) as db:
            assert db.execute('SELECT COUNT(*) FROM savings').fetchone()[0] == 0
        assert restarted.savings.state()['version'] == savings.VERSION
