"""The setup wizard writes the heat pump and its heating zone only to an EOS that plans them."""
from unittest.mock import patch

import pytest

from custom_components.eos_energiezentrale.energy.adapters.eos_api import EOS
from custom_components.eos_energiezentrale.energy.eos.setup import EOSSetup
from custom_components.eos_energiezentrale.energy.heating.presets import profile
from custom_components.eos_energiezentrale.energy.heating.room_model import heat_w
from custom_components.eos_energiezentrale.energy.sdk.failures import BackendError
from helpers.eos_setup import Backend, HARDWARE, LOCATION, ohmrakel42_api

SENSORS = {'room': True, 'outdoor': True, 'power': True}
ROOM_MODEL = {'room_loss_per_hour': 0.05, 'room_mass_exchange_per_hour': 0.8, 'mass_capacity_ratio': 6.0,
              'heat_gain_kelvin_per_kwh': 0.9}
WOLF_CURVE = {'heat_curve_type': 'wolf', 'heat_base_flow_c': 20, 'heat_start_c': 18, 'heat_norm_outdoor_c': -16,
              'heat_flow_at_norm_c': 55, 'heat_adjustment': 0, 'heat_room_c': 20}


@pytest.fixture
def backend():
    backend = Backend()
    ohmrakel42_api(backend)
    with patch('custom_components.eos_energiezentrale.energy.eos.setup.request', side_effect=backend.request):
        yield backend


def wizard(sensors=SENSORS):
    setup = EOSSetup(EOS('http://eos'))
    return setup, setup.load(HARDWARE, LOCATION, sensors)


def heat_pump(values, **changes):
    values['heat'].update({'enabled': True, 'model': 'wolf_cha07', 'curve': dict(WOLF_CURVE), **changes})
    return values


def rejected(setup, values, backend, sensors=SENSORS):
    with pytest.raises(BackendError) as error:
        setup.preview(values, HARDWARE, sensors)
    assert not any(method == 'PUT' for method, _, _ in backend.calls)
    return error.value.reason, list(error.value.fields)


def test_an_eos_without_thermal_planning_offers_no_heat_pump_and_writes_none():
    backend = Backend()
    with patch('custom_components.eos_energiezentrale.energy.eos.setup.request', side_effect=backend.request):
        setup, loaded = wizard()
        assert loaded['heat']['supported'] is False and loaded['draft']['heat']['enabled'] is False
        preview = setup.preview(loaded['draft'], HARDWARE, SENSORS)
        assert not any(row['path'].startswith(('thermal', 'measurement', 'devices/heat_sources')) for row in preview['changes'])
        assert rejected(setup, heat_pump(loaded['draft']), backend) == ('setup_unsupported', ['heat'])


def test_the_wizard_offers_the_documented_models_and_the_eos_presets(backend):
    _, loaded = wizard()
    heat = loaded['heat']
    assert heat['supported'] is True and heat['existing'] is False
    assert {'wolf_cha07', 'wolf_cha10', 'lambda_eu08l', 'lambda_eu35l'} <= {row['key'] for row in heat['models']}
    assert 'lambda_10L' in heat['presets'] and heat['sensors'] == SENSORS
    assert loaded['draft']['heat']['enabled'] is False and loaded['draft']['heat']['model'] == 'wolf_cha07'


def test_a_documented_model_is_written_as_profile_with_curve_zone_shadow_mode_and_channels(backend):
    setup, loaded = wizard()
    values = heat_pump(loaded['draft'], max_electric_w=4800, min_electric_w=500,
                       comfort_min_c=20, comfort_target_c=21, comfort_max_c=22.5)
    preview = setup.preview(values, HARDWARE, SENSORS)
    rows = {row['path']: row for row in preview['changes']}
    # The review names the model instead of listing every map point.
    assert rows['devices/heat_sources/heatpump1/heat_pump/custom_profile']['after'] == 'Wolf CHA-07/400V'
    assert rows['thermal/mode'] == {'path': 'thermal/mode', 'before': None, 'after': 'shadow'}
    assert setup.apply(preview['token'], HARDWARE)['ok']

    source = backend.current['devices']['heat_sources']['heatpump1']
    assert source['kind'] == 'heat_pump' and source['enabled'] is True and source['zone_ids'] == ['zone1']
    assert (source['max_electric_power_w'], source['min_electric_power_w']) == (4800, 500)
    assert source['electric_power_measurement_key'] == 'heatpump1-electric-power-w'
    assert source['heat_pump']['custom_profile'] == profile('wolf_cha07') and source['heat_pump']['preset'] is None
    assert source['heat_pump']['electrical'] == {'standby_power_w': 13, 'extras_are_outside_cop': True}
    assert source['heat_pump']['heating_curve'] == {
        'design_outdoor_temperature_c': -16, 'heating_limit_outdoor_temperature_c': 18, 'min_flow_temperature_c': 20,
        'max_flow_temperature_c': 55, 'reference_room_temperature_c': 20, 'room_target_correction_gain': 3.5}
    thermal = backend.current['thermal']
    assert thermal['mode'] == 'shadow'
    assert thermal['zones']['zone1'] == {
        # EOS 0.4.0rc4 rejects an enabled zone without model_reference with HTTP 422.
        'zone_id': 'zone1', 'enabled': True, 'model_reference': 'energiezentrale',
        'room_temperature_measurement_key': 'heatpump1-room-temperature-c',
        'outdoor_temperature_measurement_key': 'heatpump1-outdoor-temperature-c',
        'comfort': {'min_temperature_c': 20, 'target_temperature_c': 21, 'max_temperature_c': 22.5}}
    assert backend.current['measurement']['channels'] == {
        'heatpump1-room-temperature-c': {'quantity': 'temperature', 'unit': 'degC'},
        'heatpump1-outdoor-temperature-c': {'quantity': 'temperature', 'unit': 'degC'},
        # EOS requires the integration semantics of every power channel.
        'heatpump1-electric-power-w': {'quantity': 'power', 'unit': 'W', 'integration_method': 'hold',
                                       'max_gap_seconds': 300}}


def test_a_configured_heat_pump_is_shown_again_and_kept_unchanged(backend):
    setup, loaded = wizard()
    setup.apply(setup.preview(heat_pump(loaded['draft']), HARDWARE, SENSORS)['token'], HARDWARE)
    setup, loaded = wizard()
    heat = loaded['draft']['heat']
    assert heat['enabled'] is True and heat['model'] == 'keep' and loaded['heat']['existing'] is True
    # EOS keeps no controller parameters; the curve comes back as its EOS values.
    assert heat['curve'] == {'heat_curve_type': 'manual', 'heat_norm_outdoor_c': -16, 'heat_limit_c': 18,
                             'heat_flow_min_c': 20, 'heat_flow_max_c': 55, 'heat_room_c': 20, 'heat_gain': 3.5}
    preview = setup.preview(loaded['draft'], HARDWARE, SENSORS)
    assert not any(row['path'].startswith(('thermal', 'measurement', 'devices/heat_sources')) for row in preview['changes'])
    assert setup.apply(preview['token'], HARDWARE)['ok']
    assert backend.current['devices']['heat_sources']['heatpump1']['heat_pump']['custom_profile'] == profile('wolf_cha07')


def test_keeping_an_eos_preset_sends_it_with_changed_settings(backend):
    # EOS validates every heat_pump block of a write on its own (HTTP 422 without preset or profile).
    setup, loaded = wizard()
    setup.apply(setup.preview(heat_pump(loaded['draft'], model='eos:lambda_10L', max_electric_w=3900),
                              HARDWARE, SENSORS)['token'], HARDWARE)
    setup, loaded = wizard()
    assert loaded['draft']['heat']['model'] == 'keep'
    loaded['draft']['heat']['standby_w'] = 40
    assert setup.apply(setup.preview(loaded['draft'], HARDWARE, SENSORS)['token'], HARDWARE)['ok']
    pump = backend.current['devices']['heat_sources']['heatpump1']['heat_pump']
    assert (pump['preset'], pump['custom_profile']) == ('lambda_10L', None)
    assert pump['electrical']['standby_power_w'] == 40


def test_a_model_reference_set_in_eos_is_kept(backend):
    setup, loaded = wizard()
    setup.apply(setup.preview(heat_pump(loaded['draft']), HARDWARE, SENSORS)['token'], HARDWARE)
    backend.current['thermal']['zones']['zone1']['model_reference'] = 'own-model'
    setup, loaded = wizard()
    loaded['draft']['heat']['comfort_target_c'] = 21.5
    preview = setup.preview(loaded['draft'], HARDWARE, SENSORS)
    assert not any(row['path'].endswith('model_reference') for row in preview['changes'])
    setup.apply(preview['token'], HARDWARE)
    assert backend.current['thermal']['zones']['zone1']['model_reference'] == 'own-model'


def test_an_eos_preset_replaces_the_documented_profile(backend):
    setup, loaded = wizard()
    setup.apply(setup.preview(heat_pump(loaded['draft']), HARDWARE, SENSORS)['token'], HARDWARE)
    setup, loaded = wizard()
    loaded['draft']['heat']['model'] = 'eos:lambda_10L'
    preview = setup.preview(loaded['draft'], HARDWARE, SENSORS)
    assert {'path': 'devices/heat_sources/heatpump1/heat_pump/custom_profile', 'before': 'Wolf CHA-07/400V',
            'after': None} in preview['changes']
    setup.apply(preview['token'], HARDWARE)
    pump = backend.current['devices']['heat_sources']['heatpump1']['heat_pump']
    assert (pump['preset'], pump['custom_profile']) == ('lambda_10L', None)


def test_switching_the_heat_pump_off_keeps_zone_and_profile(backend):
    setup, loaded = wizard()
    setup.apply(setup.preview(heat_pump(loaded['draft']), HARDWARE, SENSORS)['token'], HARDWARE)
    setup, loaded = wizard()
    loaded['draft']['heat']['enabled'] = False
    preview = setup.preview(loaded['draft'], HARDWARE, SENSORS)
    assert {'path': 'devices/heat_sources/heatpump1/enabled', 'before': True, 'after': False} in preview['changes']
    setup.apply(preview['token'], HARDWARE)
    assert backend.current['devices']['heat_sources']['heatpump1']['heat_pump']['custom_profile'] == profile('wolf_cha07')
    assert backend.current['thermal']['zones']['zone1']['enabled'] is True


def test_without_a_power_sensor_eos_gets_no_power_key(backend):
    sensors = {**SENSORS, 'power': False}
    setup, loaded = wizard(sensors)
    setup.apply(setup.preview(heat_pump(loaded['draft']), HARDWARE, sensors)['token'], HARDWARE)
    assert backend.current['devices']['heat_sources']['heatpump1']['electric_power_measurement_key'] is None
    assert 'heatpump1-electric-power-w' not in backend.current['measurement']['channels']


@pytest.mark.parametrize(('changes', 'sensors', 'expected'), [
    ({}, {**SENSORS, 'outdoor': False}, ('heat_sensors_missing', ['outdoor_temperature_entity', 'room_temperature_entity'])),
    ({'model': 'eos:unknown'}, SENSORS, ('invalid_type', ['heat_model'])),
    ({'model': 'keep'}, SENSORS, ('invalid_type', ['heat_model'])),
    ({'max_electric_w': 50}, SENSORS, ('out_of_range', ['heat_max_electric_w'])),
    ({'max_electric_w': 3000, 'min_electric_w': 3500}, SENSORS, ('out_of_range', ['heat_min_electric_w'])),
    ({'comfort_min_c': 22, 'comfort_target_c': 21}, SENSORS, ('out_of_range', ['comfort_target_c'])),
    ({'comfort_max_c': float('nan')}, SENSORS, ('out_of_range', ['comfort_max_c'])),
    ({'curve': {**WOLF_CURVE, 'heat_start_c': -20}}, SENSORS, ('out_of_range', ['heat_start_c'])),
    ({'curve': {'heat_curve_type': 'other'}}, SENSORS, ('invalid_type', ['heat_curve_type'])),
    ({'room_model': {**ROOM_MODEL, 'room_loss_per_hour': 0}}, SENSORS, ('out_of_range', ['room_model'])),
    ({'room_model': {**ROOM_MODEL, 'electric_gain_kelvin_per_kwh': 1}}, SENSORS, ('invalid_type', ['room_model'])),
    ({'room_model': [0.05, 0.8, 6, 0.9]}, SENSORS, ('invalid_type', ['room_model'])),
])
def test_invalid_heat_pump_settings_are_rejected_before_writing(backend, changes, sensors, expected):
    setup, loaded = wizard()
    assert rejected(setup, heat_pump(loaded['draft'], **changes), backend, sensors) == expected


def test_unknown_heat_pump_fields_are_rejected(backend):
    setup, loaded = wizard()
    loaded['draft']['heat']['entity'] = 'sensor.private'
    assert rejected(setup, loaded['draft'], backend) == ('unknown_fields', ['heat'])
    del loaded['draft']['heat']
    assert rejected(setup, loaded['draft'], backend)[0] == 'unknown_fields'


def test_a_model_without_documented_standby_power_writes_no_electrical_settings(backend):
    setup, loaded = wizard()
    draft = heat_pump(loaded['draft'], model='lambda_eu08l', standby_w=None)
    setup.apply(setup.preview(draft, HARDWARE, SENSORS)['token'], HARDWARE)
    pump = backend.current['devices']['heat_sources']['heatpump1']['heat_pump']
    assert pump['custom_profile'] == profile('lambda_eu08l') and 'electrical' not in pump


def test_the_standby_power_can_be_raised_to_the_measured_idle_consumption(backend):
    setup, loaded = wizard()
    assert loaded['draft']['heat']['standby_w'] == 13
    setup.apply(setup.preview(heat_pump(loaded['draft'], standby_w=40), HARDWARE, SENSORS)['token'], HARDWARE)
    pump = backend.current['devices']['heat_sources']['heatpump1']['heat_pump']
    assert pump['electrical'] == {'standby_power_w': 40, 'extras_are_outside_cop': True}
    setup, loaded = wizard()
    assert loaded['draft']['heat']['standby_w'] == 40
    assert setup.room_model_inputs(loaded['draft']['heat'], SENSORS)['standby_w'] == 40


@pytest.mark.parametrize('value', [-1, 501, float('inf'), True, '40'])
def test_an_invalid_standby_power_is_rejected(backend, value):
    setup, loaded = wizard()
    assert rejected(setup, heat_pump(loaded['draft'], standby_w=value), backend)[1] == ['heat_standby_w']


def test_estimated_building_parameters_are_written_to_the_zone_and_shown_again(backend):
    setup, loaded = wizard()
    assert loaded['draft']['heat']['room_model'] is None
    preview = setup.preview(heat_pump(loaded['draft'], room_model=dict(ROOM_MODEL)), HARDWARE, SENSORS)
    assert {'path': 'thermal/zones/zone1/model_parameters/heat_gain_kelvin_per_kwh', 'before': None,
            'after': 0.9} in preview['changes']
    setup.apply(preview['token'], HARDWARE)
    assert backend.current['thermal']['zones']['zone1']['model_parameters'] == ROOM_MODEL
    setup, loaded = wizard()
    assert loaded['draft']['heat']['room_model'] == ROOM_MODEL
    # Without new values the parameters in EOS stay as they are.
    loaded['draft']['heat']['room_model'] = None
    preview = setup.preview(loaded['draft'], HARDWARE, SENSORS)
    assert not any('model_parameters' in row['path'] for row in preview['changes'])


def test_legacy_electrical_room_parameters_are_not_taken_as_building_parameters(backend):
    setup, loaded = wizard()
    setup.apply(setup.preview(heat_pump(loaded['draft']), HARDWARE, SENSORS)['token'], HARDWARE)
    backend.current['thermal']['zones']['zone1']['model_parameters'] = {
        **{key: value for key, value in ROOM_MODEL.items() if key != 'heat_gain_kelvin_per_kwh'},
        'electric_gain_kelvin_per_kwh': 3.0}
    assert wizard()[1]['draft']['heat']['room_model'] is None


def test_the_estimate_gets_profile_standby_curve_and_room_target_without_writing(backend):
    setup, loaded = wizard()
    heat = heat_pump(loaded['draft'], comfort_target_c=21.5)['heat']
    inputs = setup.room_model_inputs(heat, SENSORS)
    assert inputs['profile'] == profile('wolf_cha07') and inputs['standby_w'] == 13
    assert inputs['curve']['max_flow_temperature_c'] == 55 and inputs['room_target_c'] == 21.5
    # The configured device is used as EOS has it.
    setup.apply(setup.preview(heat_pump(loaded['draft']), HARDWARE, SENSORS)['token'], HARDWARE)
    setup, loaded = wizard()
    inputs = setup.room_model_inputs(loaded['draft']['heat'], SENSORS)
    assert inputs['profile'] == profile('wolf_cha07') and inputs['standby_w'] == 13
    # An EOS preset has no profile here; the estimate reports that itself.
    assert setup.room_model_inputs({**heat, 'model': 'eos:lambda_10L'}, SENSORS)['profile'] is None
    before = len([call for call in backend.calls if call[0] == 'PUT'])
    with pytest.raises(BackendError) as error:
        setup.room_model_inputs(heat, {**SENSORS, 'power': False})
    assert error.value.reason == 'heat_sensors_missing' and 'heat_entity' in error.value.fields
    with pytest.raises(BackendError) as error:
        setup.room_model_inputs({'model': 'wolf_cha07'}, SENSORS)
    assert error.value.reason == 'unknown_fields'
    assert len([call for call in backend.calls if call[0] == 'PUT']) == before


def test_an_eos_preset_is_replaced_by_a_documented_model_as_a_whole_group(backend):
    # EOS drops null values in PUT /v1/config; preset and profile together are refused with HTTP 400.
    setup, loaded = wizard()
    setup.apply(setup.preview(heat_pump(loaded['draft'], model='eos:lambda_10L', max_electric_w=3900),
                              HARDWARE, SENSORS)['token'], HARDWARE)
    assert backend.current['devices']['heat_sources']['heatpump1']['heat_pump']['preset'] == 'lambda_10L'
    setup, loaded = wizard()
    assert loaded['draft']['heat']['model'] == 'keep'
    # Only a documented model has a COP map for the building estimate.
    with pytest.raises(BackendError) as error:
        heat_w(setup.room_model_inputs(loaded['draft']['heat'], SENSORS)['profile'], {}, None, 20, [1], [500])
    assert error.value.reason == 'heat_model_profile'
    values = heat_pump(loaded['draft'], model='wolf_cha07', room_model=dict(ROOM_MODEL))
    values['heat']['max_electric_w'] = 3900
    backend.calls.clear()
    setup.apply(setup.preview(values, HARDWARE, SENSORS)['token'], HARDWARE)
    writes = [(path, payload) for method, path, payload in backend.calls if method == 'PUT']
    assert [path for path, _ in writes] == ['/v1/config/devices/heat_sources', '/v1/config', '/v1/config/file']
    group = writes[0][1]
    assert group['heatpump1']['heat_pump']['preset'] is None
    assert 'heat_sources' not in writes[1][1].get('devices', {})
    source = backend.current['devices']['heat_sources']['heatpump1']
    assert (source['heat_pump']['preset'], source['heat_pump']['custom_profile']) == (None, profile('wolf_cha07'))
    assert source['max_electric_power_w'] == 3900 and source['zone_ids'] == ['zone1']
    assert source['heat_pump']['heating_curve']['max_flow_temperature_c'] == 55
    assert backend.current['thermal']['zones']['zone1']['model_parameters'] == ROOM_MODEL


def test_the_run_pattern_is_written_to_the_thermal_planning_and_loaded_again(backend):
    setup, loaded = wizard()
    assert loaded['heat']['pattern'] == ['block_s', 'polish_s'] and loaded['heat']['blocks'] == [900, 1800, 2700, 3600]
    # Without a configured block the wizard leaves the EOS default untouched.
    assert (loaded['draft']['heat']['block_s'], loaded['draft']['heat']['polish_s']) == (None, 0)
    setup.apply(setup.preview(heat_pump(loaded['draft']), HARDWARE, SENSORS)['token'], HARDWARE)
    assert 'electric_power_block_seconds' not in backend.current['thermal']
    setup, loaded = wizard()
    setup.apply(setup.preview(heat_pump(loaded['draft'], block_s=3600, polish_s=15), HARDWARE, SENSORS)['token'], HARDWARE)
    thermal = backend.current['thermal']
    assert (thermal['electric_power_block_seconds'], thermal['pattern_polish_seconds']) == (3600, 15)
    assert type(thermal['electric_power_block_seconds']) is int
    _, loaded = wizard()
    assert (loaded['draft']['heat']['block_s'], loaded['draft']['heat']['polish_s']) == (3600, 15)


@pytest.mark.parametrize(('changes', 'field'), [
    ({'block_s': 1200}, 'heat_block_s'), ({'block_s': 1800.0}, 'heat_block_s'), ({'block_s': True}, 'heat_block_s'),
    ({'polish_s': 31}, 'heat_polish_s'), ({'polish_s': -1}, 'heat_polish_s'), ({'polish_s': None}, 'heat_polish_s')])
def test_an_invalid_run_pattern_is_rejected(backend, changes, field):
    setup, loaded = wizard()
    assert rejected(setup, heat_pump(loaded['draft'], **changes), backend) == ('out_of_range', [field])


def test_an_eos_without_run_pattern_settings_gets_none_written(backend):
    thermal = backend.api['components']['schemas']['ThermalCommonSettings']['properties']
    for name in ('electric_power_block_seconds', 'pattern_polish_seconds'):
        thermal.pop(name)
    setup, loaded = wizard()
    assert loaded['heat']['pattern'] == []
    setup.apply(setup.preview(heat_pump(loaded['draft'], block_s=3600, polish_s=15), HARDWARE, SENSORS)['token'], HARDWARE)
    assert not {'electric_power_block_seconds', 'pattern_polish_seconds'} & backend.current['thermal'].keys()


METERED = {**SENSORS, 'thermal': True}


def test_a_heat_meter_is_bound_and_allows_startup_losses(backend):
    setup, loaded = wizard(METERED)
    assert (loaded['draft']['heat']['startup_wh'], loaded['draft']['heat']['warmup_s']) == (None, None)
    draft = heat_pump(loaded['draft'], startup_wh=25, warmup_s=120)
    setup.apply(setup.preview(draft, HARDWARE, METERED)['token'], HARDWARE)
    source = backend.current['devices']['heat_sources']['heatpump1']
    assert source['thermal_power_measurement_key'] == 'heatpump1-thermal-power-w'
    assert source['heat_pump']['electrical'] == {'standby_power_w': 13, 'startup_energy_wh': 25,
                                                 'startup_warmup_seconds': 120, 'extras_are_outside_cop': True}
    assert backend.current['measurement']['channels']['heatpump1-thermal-power-w']['quantity'] == 'power'
    _, loaded = wizard(METERED)
    assert (loaded['draft']['heat']['startup_wh'], loaded['draft']['heat']['warmup_s']) == (25, 120)


@pytest.mark.parametrize(('changes', 'field'), [({'startup_wh': 5001}, 'heat_startup_wh'), ({'warmup_s': 901}, 'heat_warmup_s'),
                                                ({'startup_wh': -1}, 'heat_startup_wh'), ({'warmup_s': '60'}, 'heat_warmup_s')])
def test_invalid_startup_losses_are_rejected(backend, changes, field):
    setup, loaded = wizard(METERED)
    assert rejected(setup, heat_pump(loaded['draft'], **changes), backend, METERED) == ('out_of_range', [field])


def test_without_a_heat_meter_startup_losses_are_refused_because_eos_would_stop_planning(backend):
    setup, loaded = wizard()
    assert rejected(setup, heat_pump(loaded['draft'], startup_wh=25), backend) == ('heat_sensors_missing', ['heat_thermal_entity'])
    setup.apply(setup.preview(heat_pump(loaded['draft'], startup_wh=0), HARDWARE, SENSORS)['token'], HARDWARE)
    source = backend.current['devices']['heat_sources']['heatpump1']
    assert source.get('thermal_power_measurement_key') is None
    assert 'heatpump1-thermal-power-w' not in backend.current['measurement']['channels']


def test_a_removed_heat_meter_is_unbound_and_its_startup_losses_are_cleared(backend):
    setup, loaded = wizard(METERED)
    setup.apply(setup.preview(heat_pump(loaded['draft'], startup_wh=25, warmup_s=120), HARDWARE, METERED)['token'], HARDWARE)
    setup, loaded = wizard()
    # The draft still shows the configured losses; they cannot stay without the meter.
    with pytest.raises(BackendError) as error:
        setup.preview(heat_pump(loaded['draft'], model='keep'), HARDWARE, SENSORS)
    assert list(error.value.fields) == ['heat_thermal_entity']
    draft = heat_pump(loaded['draft'], model='keep', startup_wh=None, warmup_s=None)
    setup.apply(setup.preview(draft, HARDWARE, SENSORS)['token'], HARDWARE)
    source = backend.current['devices']['heat_sources']['heatpump1']
    assert source.get('thermal_power_measurement_key') is None
    electrical = source['heat_pump']['electrical']
    assert (electrical['startup_energy_wh'], electrical['startup_warmup_seconds']) == (0, 0)
    assert source['heat_pump']['custom_profile'] == profile('wolf_cha07')
