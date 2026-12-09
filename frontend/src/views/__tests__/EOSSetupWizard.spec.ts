import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, h, shallowRef, type App } from 'vue'
import EOSSetupWizard from '@/components/settings/EOSSetupWizard.vue'
import { createSettingsStore, SETTINGS_STORE, type SettingsSnapshot } from '@/stores/settings'
import { flush, testContext, type TestContext } from '@/test/host'
import type { HeatMeta, SetupLoad } from '@/composables/useEOSSetup'
import type { BackendRequest, PanelSnapshot } from '@/types/host'
import { RequestError } from '@/utils/bridge'

const response: SetupLoad = {
  draft: { latitude: 48, longitude: 11, timezone: 'Europe/Berlin', devices: [], planes: [], pv_provider: 'keep',
    weather_provider: 'keep', price_provider: 'keep', price_zones: [{ start: '00:00', price_ct: 30 }], fee_ct: 0, vat_percent: 19, bidding_zone: 'DE-LU',
    feedin_provider: 'keep', feedin_ct: 8.2, load_provider: 'keep', annual_kwh: 5000, inverter_id: 'inverter1',
    inverter_profile: 'generic-hybrid', inverter_power_w: 10000, horizon_hours: 24, prediction_hours: 72, interval_seconds: 300,
    heat: { enabled: false, model: 'wolf_cha07', max_electric_w: 4800, min_electric_w: 0, comfort_min_c: 20, comfort_target_c: 21, comfort_max_c: 23,
      curve: { heat_curve_type: 'manual', heat_norm_outdoor_c: -14, heat_limit_c: 16, heat_flow_min_c: 25, heat_flow_max_c: 45, heat_room_c: 20, heat_gain: 1 }, room_model: null, standby_w: 13, block_s: null, polish_s: 0, startup_wh: null, warmup_s: null } },
  providers: { pvforecast: ['PVForecastAkkudoktor'], weather: ['BrightSky', 'ClearOutside'], elecprice: ['ElecPriceFixed'], load: ['LoadAkkudoktor'] },
  profiles: { battery: ['generic-lfp'], inverter: ['generic-hybrid'] },
  current_providers: { pvforecast: null, weather: 'BrightSky', elecprice: 'ElecPriceFixed', feedintariff: 'FeedInTariffFixed', load: 'LoadAkkudoktor' },
  ha_location: { latitude: 0, longitude: 0, timezone: 'UTC' },
  heat: { supported: false, existing: false, models: [], presets: [], curve_types: ['wolf', 'viessmann', 'manual'],
    curve_defaults: {
      wolf: { heat_curve_type: 'wolf', heat_base_flow_c: 20, heat_start_c: 18, heat_norm_outdoor_c: -16, heat_flow_at_norm_c: 55, heat_adjustment: 0, heat_room_c: 20 },
      viessmann: { heat_curve_type: 'viessmann', heat_slope: 1.4, heat_level: 0, heat_room_c: 20, heat_norm_outdoor_c: -14, heat_limit_c: 16, heat_flow_min_c: 20, heat_flow_max_c: 55 },
      manual: { heat_curve_type: 'manual', heat_norm_outdoor_c: -14, heat_limit_c: 16, heat_flow_min_c: 25, heat_flow_max_c: 45, heat_room_c: 20, heat_gain: 1 } },
    sensors: { room: true, outdoor: true, power: true, thermal: false }, pattern: [], blocks: [900, 1800, 2700, 3600], polish_max_s: 30 },
}
const heatPump: HeatMeta = { ...response.heat, supported: true, presets: ['lambda_10L'], pattern: ['block_s', 'polish_s'], models: [
  { key: 'wolf_cha07', label: 'Wolf CHA-07/400V', manufacturer: 'Wolf', max_electric_power_w: 4800, standby_power_w: 13,
    source: { document: 'WOLF CHA Betriebsanleitung', version: '3066072_201912', pages: 'S. 99' },
    rated: [{ outdoor_c: 2, flow_c: 35, heat_w: 5150, cop: 4.54, electric_w: 1134, basis: 'EN 14511' }] },
  { key: 'lambda_eu13l', label: 'Lambda EU13L', manufacturer: 'Lambda', max_electric_power_w: 5300, standby_power_w: 7,
    source: { document: 'LAMBDA TEC', version: '2026/4', pages: 'S. 3' }, rated: [] }] }
const curveResult = { heating_curve: { design_outdoor_temperature_c: -14, heating_limit_outdoor_temperature_c: 16, min_flow_temperature_c: 24.9,
  max_flow_temperature_c: 52.3, reference_room_temperature_c: 20, room_target_correction_gain: 2.4 },
  points: [{ outdoor_c: -19, eos_c: 52.3, device_c: 55 }, { outdoor_c: 0, eos_c: 39, device_c: 41 }, { outdoor_c: 21, eos_c: 24.9, device_c: 24.9 }],
  max_deviation_k: 2.1 }
let app: App
let root: HTMLElement
let host: TestContext
let request: ReturnType<typeof vi.fn>
let gps: ReturnType<typeof vi.fn>

function mount(controlActive = false, code: 'de' | 'en' = 'de') {
  host = testContext({ snapshot: {} as PanelSnapshot, request: request as BackendRequest, now: 0, code })
  const settings = createSettingsStore({ ...host, locale: host.getLocale }, shallowRef<SettingsSnapshot>({}), { toast: vi.fn(), costsChanged: vi.fn() })
  app = createApp({ render: () => h(EOSSetupWizard, { controlActive }) })
  app.provide(SETTINGS_STORE, settings)
  app.mount(root)
}
const click = async (text: string) => {
  const button = [...root.querySelectorAll<HTMLButtonElement>('button')].find(row => row.textContent?.trim() === text)
  expect(button).toBeDefined()
  button!.click()
  await flush()
}
const submit = async () => { root.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })); await flush() }
async function review() {
  await click(host.t('wizard.start'))
  for (let index = 0; index < 6; index++) await submit()
}

beforeEach(() => {
  root = document.createElement('div'); document.body.append(root)
  gps = vi.fn()
  Object.defineProperty(navigator, 'geolocation', { configurable: true, value: { getCurrentPosition: gps } })
  Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true })
  request = vi.fn(async (_action: string, values: Record<string, unknown> = {}) => {
    if (values['operation'] === 'load') return structuredClone(response)
    if (values['operation'] === 'preview') return { token: 'review-token', changes: [{ path: 'general/latitude', before: 48, after: 0 }], expires_seconds: 600 }
    return { ok: true }
  })
})
afterEach(() => { app?.unmount(); root.remove(); vi.restoreAllMocks() })

describe('EOS setup wizard', () => {
  it('loads only after starting and preserves zero-valued Home Assistant coordinates', async () => {
    mount()
    expect(request).not.toHaveBeenCalled()
    await click(host.t('wizard.start'))
    expect(gps).not.toHaveBeenCalled()
    await click(host.t('wizard.location_home'))
    expect(root.querySelector<HTMLInputElement>('[name="latitude"]')!.value).toBe('0')
    expect(root.querySelector<HTMLInputElement>('[name="longitude"]')!.value).toBe('0')
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('requests GPS only on explicit input and keeps coordinates local until review', async () => {
    mount()
    await click(host.t('wizard.start'))
    gps.mockImplementation((success: PositionCallback) => success({ coords: { latitude: 0, longitude: 0, accuracy: 5 } } as GeolocationPosition))
    await click(host.t('wizard.locate'))
    expect(gps).toHaveBeenCalledWith(expect.any(Function), expect.any(Function), { enableHighAccuracy: true, maximumAge: 0, timeout: 15000 })
    expect(root.querySelector<HTMLInputElement>('[name="latitude"]')!.value).toBe('0')
    expect(request).toHaveBeenCalledTimes(1)
    expect(root.textContent).toContain('5 m')
  })

  it('offers manual input after denied GPS and does not request GPS over plain HTTP', async () => {
    mount()
    await click(host.t('wizard.start'))
    Object.defineProperty(window, 'isSecureContext', { configurable: true, value: false })
    await click(host.t('wizard.locate'))
    expect(gps).not.toHaveBeenCalled()
    expect(root.textContent).toContain(host.t('wizard.location_secure'))
    Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true })
    gps.mockImplementation((_success: PositionCallback, error: PositionErrorCallback) => error({ code: 1 } as GeolocationPositionError))
    await click(host.t('wizard.locate'))
    expect(root.textContent).toContain(host.t('wizard.location_denied'))
    expect(root.querySelector<HTMLInputElement>('[name="latitude"]')!.disabled).toBe(false)
  })

  it('does not load or write until control is explicitly released', async () => {
    mount(true)
    await click(host.t('wizard.start'))
    expect(request).not.toHaveBeenCalled()
    await click(host.t('wizard.release'))
    expect(request).toHaveBeenCalledWith('control', { enabled: false })
    expect(request).not.toHaveBeenCalledWith('eos_setup', expect.anything())
  })

  it('requires server preview and a checked confirmation before a single apply', async () => {
    mount()
    await review()
    expect(request).toHaveBeenCalledWith('eos_setup', expect.objectContaining({ operation: 'preview', draft: expect.objectContaining({ latitude: 48 }) }))
    await click(host.t('wizard.apply'))
    expect(request.mock.calls.some(call => call[1]?.['operation'] === 'apply')).toBe(false)
    const checkbox = root.querySelector<HTMLInputElement>('input[type="checkbox"]')!
    checkbox.checked = true; checkbox.dispatchEvent(new Event('change', { bubbles: true })); await flush()
    await click(host.t('wizard.apply'))
    expect(request).toHaveBeenCalledWith('eos_setup', { operation: 'apply', token: 'review-token', confirm: true })
    expect(root.textContent).toContain(host.t('wizard.success'))
    expect(request.mock.calls.filter(call => call[1]?.['operation'] === 'apply')).toHaveLength(1)
  })

  it('invalidates the preview when editing and never silently retries a failed apply', async () => {
    mount()
    await review()
    const checkbox = root.querySelector<HTMLInputElement>('input[type="checkbox"]')!
    checkbox.checked = true; checkbox.dispatchEvent(new Event('change', { bubbles: true })); await flush()
    request.mockRejectedValueOnce(new RequestError('private backend text', 'invalid_settings', 'eos_setup', { reason: 'setup_conflict' }))
    await click(host.t('wizard.apply'))
    expect(root.textContent).toContain(host.t('wizard.error_setup_conflict'))
    expect(root.textContent).not.toContain('private backend text')
    expect(root.textContent).not.toContain(host.t('wizard.success'))
    expect(root.querySelector('input[type="checkbox"]')).toBeNull()
    expect(request.mock.calls.filter(call => call[1]?.['operation'] === 'apply')).toHaveLength(1)
  })

  it('offers no unsaveable keep option when EOS has no weather provider yet', async () => {
    request.mockImplementationOnce(async () => {
      const loaded = structuredClone(response)
      loaded.draft['weather_provider'] = 'ClearOutside'
      loaded.current_providers['weather'] = null
      return loaded
    })
    mount()
    await click(host.t('wizard.start'))
    await submit()
    const select = [...root.querySelectorAll<HTMLSelectElement>('select')]
      .find(row => row.parentElement?.textContent?.includes(host.t('wizard.field_weather_provider')))!
    expect([...select.options].map(option => option.value)).toEqual(['BrightSky', 'ClearOutside'])
    expect(select.value).toBe('ClearOutside')
  })

  it('edits daily price zones of a fixed tariff and shows the reviewed time windows', async () => {
    mount()
    await click(host.t('wizard.start'))
    for (let index = 0; index < 3; index++) await submit()
    const provider = root.querySelector<HTMLSelectElement>('select')!
    provider.value = 'ElecPriceFixed'; provider.dispatchEvent(new Event('change')); await flush()
    expect(root.querySelectorAll('[data-price-zone]')).toHaveLength(1)
    expect(root.textContent).not.toContain(host.t('wizard.remove_price_zone'))
    await click(host.t('wizard.add_price_zone'))
    const input = (name: string) => root.querySelector<HTMLInputElement>(`[name="${name}"]`)!
    expect(input('zone_start_1').value).toBe('01:00')
    for (const [name, value] of [['zone_start_0', '00:30'], ['zone_price_0', '8.5'], ['zone_start_1', '05:30'], ['zone_price_1', '28']]) {
      input(name!).value = value!; input(name!).dispatchEvent(new Event('input')); await flush()
    }
    request.mockImplementation(async (_action: string, values: Record<string, unknown> = {}) => values['operation'] === 'preview'
      ? { token: 'review-token', expires_seconds: 600, changes: [{ path: 'elecprice/elecpricefixed/elecprice_marketprice_amt_kwh/windows',
        before: [{ start: '00:00', end: '24:00', value: .3 }],
        after: [{ start: '00:00', end: '00:30', value: .28 }, { start: '00:30', end: '05:30', value: .085 }, { start: '05:30', end: '24:00', value: .28 }] }] }
      : structuredClone(response))
    await submit(); await submit(); await submit()
    const sent = request.mock.calls.find(call => call[1]?.['operation'] === 'preview')![1]['draft']
    expect(sent['price_provider']).toBe('ElecPriceFixed')
    expect(sent['price_zones']).toEqual([{ start: '00:30', price_ct: 8.5 }, { start: '05:30', price_ct: 28 }])
    const row = root.querySelector('.wizard-review tbody tr')!.textContent!
    expect(row).toContain(`0,3 ${host.t('wizard.all_day')}`)
    expect(row).toContain('00:30–05:30: 0,085')
    expect(row).toContain('05:30–24:00: 0,28')
  })

  it('renders the same guided steps in English', async () => {
    mount(false, 'en')
    await review()
    expect(root.textContent).toContain('Review & apply')
    expect(root.textContent).toContain('Latitude (°)')
    expect(root.textContent).not.toMatch(/wizard\.(field|step)_/)
  })

  it('explains that an older EOS plans no heat pump and sends the step unchanged', async () => {
    mount()
    await click(host.t('wizard.start'))
    for (let index = 0; index < 4; index++) await submit()
    expect(root.textContent).toContain(host.t('wizard.heat_unsupported'))
    expect(root.querySelector('[name="heat_enabled"]')).toBeNull()
    await submit(); await submit()
    const sent = request.mock.calls.find(call => call[1]?.['operation'] === 'preview')![1]['draft']
    expect(sent['heat']).toEqual(response.draft.heat)
  })

  it('configures the heat pump from a documented model and a calculated Viessmann curve', async () => {
    request.mockImplementation(async (_action: string, values: Record<string, unknown> = {}) => {
      if (values['operation'] === 'load') return { ...structuredClone(response), heat: structuredClone(heatPump) }
      if (values['operation'] === 'heating_curve') return structuredClone(curveResult)
      return { token: 'review-token', expires_seconds: 600, changes: [
        { path: 'devices/heat_sources/heatpump1/heat_pump/custom_profile', before: null, after: 'Lambda EU13L' },
        { path: 'thermal/mode', before: 'off', after: 'shadow' }] }
    })
    mount()
    await click(host.t('wizard.start'))
    for (let index = 0; index < 4; index++) await submit()
    const input = (name: string) => root.querySelector<HTMLInputElement>(`[name="${name}"]`)!
    const select = (name: string) => root.querySelector<HTMLSelectElement>(`[name="${name}"]`)!
    input('heat_enabled').checked = true; input('heat_enabled').dispatchEvent(new Event('change')); await flush()
    expect(root.querySelector('[data-heat-model]')!.textContent).toContain('1.134 W')
    select('heat_model').value = 'lambda_eu13l'; select('heat_model').dispatchEvent(new Event('change')); await flush()
    expect(input('heat_max_electric_w').value).toBe('5300')
    select('heat_curve_type').value = 'viessmann'; select('heat_curve_type').dispatchEvent(new Event('change')); await flush()
    input('heat_slope').value = '1.2'; input('heat_slope').dispatchEvent(new Event('input'))
    await new Promise(resolve => setTimeout(resolve, 450)); await flush()
    const calculations = request.mock.calls.filter(call => call[1]?.['operation'] === 'heating_curve')
    // Edits within the delay cause one calculation with the latest values.
    expect(calculations.at(-1)![1]['curve']).toEqual({ ...heatPump.curve_defaults.viessmann, heat_slope: 1.2 })
    expect(root.querySelector('[data-heat-curve] polyline.heat-curve-device')).not.toBeNull()
    expect(root.textContent).toContain(host.t('wizard.heat_curve_deviation', { kelvin: '2,1' }))
    await submit(); await submit()
    const sent = request.mock.calls.find(call => call[1]?.['operation'] === 'preview')![1]['draft']
    expect(sent['heat']).toMatchObject({ enabled: true, model: 'lambda_eu13l', max_electric_w: 5300, curve: { heat_curve_type: 'viessmann', heat_slope: 1.2 } })
    expect(root.textContent).toContain(`${host.t('wizard.change_custom_profile')} · heatpump1`)
    expect(root.textContent).toContain(host.t('wizard.change_thermal_mode'))
  })

  it('warns about missing temperature sensors and shows curve errors from the backend', async () => {
    request.mockImplementation(async (_action: string, values: Record<string, unknown> = {}) => {
      if (values['operation'] === 'heating_curve') throw new RequestError('private', 'invalid_settings', 'eos_setup', { reason: 'out_of_range', fields: ['heat_limit_c'] })
      return { ...structuredClone(response), heat: { ...structuredClone(heatPump), sensors: { room: false, outdoor: true, power: false } } }
    })
    mount()
    await click(host.t('wizard.start'))
    for (let index = 0; index < 4; index++) await submit()
    const enabled = root.querySelector<HTMLInputElement>('[name="heat_enabled"]')!
    enabled.checked = true; enabled.dispatchEvent(new Event('change')); await flush()
    expect(root.textContent).toContain(host.t('wizard.heat_sensors_missing'))
    expect(root.textContent).toContain(host.t('wizard.heat_power_missing'))
    await new Promise(resolve => setTimeout(resolve, 450)); await flush()
    expect(root.textContent).toContain(`${host.t('wizard.error_out_of_range')} ${host.t('wizard.field_heat_limit_c')}`)
    expect(root.textContent).not.toContain('private')
    // Without all three sensors there is nothing to estimate from.
    expect(root.querySelector<HTMLButtonElement>('[name="room_model_estimate"]')!.disabled).toBe(true)
    expect(root.textContent).toContain(host.t('wizard.room_model_sensors'))
  })

  it('takes the estimated building model into the reviewed draft and shows its held-out error', async () => {
    const estimate = { model_parameters: { room_loss_per_hour: 0.05, room_mass_exchange_per_hour: 0.8, mass_capacity_ratio: 6,
      heat_gain_kelvin_per_kwh: 0.9 }, mae_c: 0.21, training_windows: 96, validation_windows: 40, start: '2026-12-02T12:00+00:00', end: '2026-12-09T12:00+00:00', idle_w: 40, heat_basis: 'computed' as const }
    let fail = true
    request.mockImplementation(async (_action: string, values: Record<string, unknown> = {}) => {
      if (values['operation'] === 'load') return { ...structuredClone(response), heat: structuredClone(heatPump) }
      if (values['operation'] === 'heating_curve') return structuredClone(curveResult)
      if (values['operation'] === 'room_model') {
        if (fail) throw new RequestError('private', 'invalid_settings', 'eos_setup', { reason: 'heat_history_missing', fields: ['outdoor_temperature_entity'] })
        return structuredClone(estimate)
      }
      return { token: 'review-token', expires_seconds: 600, changes: [] }
    })
    mount()
    await click(host.t('wizard.start'))
    for (let index = 0; index < 4; index++) await submit()
    const enabled = root.querySelector<HTMLInputElement>('[name="heat_enabled"]')!
    enabled.checked = true; enabled.dispatchEvent(new Event('change')); await flush()
    expect(root.textContent).toContain(host.t('wizard.room_model_missing'))
    await click(host.t('wizard.room_model_estimate'))
    expect(root.textContent).toContain(`${host.t('wizard.error_heat_history_missing')} ${host.t('wizard.field_outdoor_temperature_entity')}`)
    expect(root.textContent).not.toContain('private')
    fail = false
    await click(host.t('wizard.room_model_estimate'))
    const sentHeat = request.mock.calls.filter(call => call[1]?.['operation'] === 'room_model').at(-1)![1]['heat']
    expect(sentHeat).toMatchObject({ enabled: true, model: 'wolf_cha07', room_model: null, standby_w: 13 })
    expect(root.textContent).not.toContain(host.t('wizard.room_model_missing'))
    expect(root.querySelector('[data-room-model-quality]')!.textContent).toContain(
      host.t('wizard.room_model_quality', { kelvin: '0,21', hours: '48', windows: 40 }))
    // The measured idle input is higher than the datasheet standby and replaces it.
    expect(root.querySelector<HTMLInputElement>('[name="heat_standby_w"]')!.value).toBe('40')
    expect(root.querySelector('[data-room-model-idle]')!.textContent).toContain(host.t('wizard.room_model_idle', { watts: '40' }))
    // Choosing a model again keeps the higher measured standby instead of the datasheet value.
    const model = root.querySelector<HTMLSelectElement>('[name="heat_model"]')!
    for (const key of ['lambda_eu13l', 'wolf_cha07']) { model.value = key; model.dispatchEvent(new Event('change')); await flush() }
    expect(root.querySelector<HTMLInputElement>('[name="heat_standby_w"]')!.value).toBe('40')
    await submit(); await submit()
    const sent = request.mock.calls.find(call => call[1]?.['operation'] === 'preview')![1]['draft']
    expect(sent['heat']['room_model']).toEqual(estimate.model_parameters)
    expect(sent['heat']['standby_w']).toBe(40)
  })

  it('offers the run pattern this EOS knows and sends the chosen block and polish time', async () => {
    request.mockImplementation(async (_action: string, values: Record<string, unknown> = {}) => {
      if (values['operation'] === 'load') return { ...structuredClone(response), heat: structuredClone(heatPump) }
      if (values['operation'] === 'heating_curve') return structuredClone(curveResult)
      return { token: 'review-token', expires_seconds: 600, changes: [] }
    })
    mount()
    await click(host.t('wizard.start'))
    for (let index = 0; index < 4; index++) await submit()
    const enabled = root.querySelector<HTMLInputElement>('[name="heat_enabled"]')!
    enabled.checked = true; enabled.dispatchEvent(new Event('change')); await flush()
    const block = root.querySelector<HTMLSelectElement>('[name="heat_block_s"]')!
    // A block length the wizard does not offer stays as EOS has it until one is chosen.
    expect(block.value).toBe('')
    expect([...block.options].map(option => option.textContent)).toEqual([host.t('wizard.heat_block_keep'),
      ...[15, 30, 45, 60].map(minutes => host.t('wizard.heat_block_minutes', { minutes }))])
    block.value = '3600'; block.dispatchEvent(new Event('change')); await flush()
    const polish = root.querySelector<HTMLInputElement>('[name="heat_polish_s"]')!
    polish.value = '15'; polish.dispatchEvent(new Event('input')); await flush()
    expect([...block.options].map(option => option.value)).toEqual(['900', '1800', '2700', '3600'])
    await submit(); await submit()
    const sent = request.mock.calls.find(call => call[1]?.['operation'] === 'preview')![1]['draft']
    expect(sent['heat']).toMatchObject({ block_s: 3600, polish_s: 15 })
  })

  it('offers startup losses only with a heat meter and sends them', async () => {
    let meter = false
    request.mockImplementation(async (_action: string, values: Record<string, unknown> = {}) => {
      if (values['operation'] === 'load') return { ...structuredClone(response),
        heat: { ...structuredClone(heatPump), sensors: { room: true, outdoor: true, power: true, thermal: meter } } }
      if (values['operation'] === 'heating_curve') return structuredClone(curveResult)
      return { token: 'review-token', expires_seconds: 600, changes: [] }
    })
    const open = async () => {
      mount()
      await click(host.t('wizard.start'))
      for (let index = 0; index < 4; index++) await submit()
      const enabled = root.querySelector<HTMLInputElement>('[name="heat_enabled"]')!
      enabled.checked = true; enabled.dispatchEvent(new Event('change')); await flush()
    }
    await open()
    expect(root.querySelector('[name="heat_startup_wh"]')).toBeNull()
    expect(root.querySelector('[data-heat-startup]')!.textContent).toContain(host.t('wizard.heat_startup_meter'))
    expect(root.querySelector('[data-heat-meter]')!.textContent).toBe(host.t('wizard.heat_meter_missing'))
    app.unmount()
    meter = true
    await open()
    expect(root.querySelector('[data-heat-meter]')!.textContent).toBe(host.t('wizard.heat_meter_bound'))
    for (const [name, value] of [['heat_startup_wh', '25'], ['heat_warmup_s', '120']] as const) {
      const input = root.querySelector<HTMLInputElement>(`[name="${name}"]`)!
      input.value = value; input.dispatchEvent(new Event('input')); await flush()
    }
    const warmup = root.querySelector<HTMLInputElement>('[name="heat_warmup_s"]')!
    warmup.value = ''; warmup.dispatchEvent(new Event('input')); await flush()
    await submit(); await submit()
    const sent = request.mock.calls.find(call => call[1]?.['operation'] === 'preview')![1]['draft']
    expect(sent['heat']).toMatchObject({ startup_wh: 25, warmup_s: null })
  })

  it('shows no run pattern for an EOS without these settings', async () => {
    request.mockImplementation(async (_action: string, values: Record<string, unknown> = {}) => {
      if (values['operation'] === 'load') return { ...structuredClone(response), heat: { ...structuredClone(heatPump), pattern: [] } }
      if (values['operation'] === 'heating_curve') return structuredClone(curveResult)
      return { token: 'review-token', expires_seconds: 600, changes: [] }
    })
    mount()
    await click(host.t('wizard.start'))
    for (let index = 0; index < 4; index++) await submit()
    const enabled = root.querySelector<HTMLInputElement>('[name="heat_enabled"]')!
    enabled.checked = true; enabled.dispatchEvent(new Event('change')); await flush()
    expect(root.querySelector('[data-heat-pattern]')).toBeNull()
  })

  it('sends the recorded history of a configured heat pump to EOS and shows only counts', async () => {
    let fail = true
    request.mockImplementation(async (_action: string, values: Record<string, unknown> = {}) => {
      if (values['operation'] === 'load') return { ...structuredClone(response), heat: { ...structuredClone(heatPump), existing: true } }
      if (values['operation'] === 'heating_curve') return structuredClone(curveResult)
      if (values['operation'] === 'heat_history') {
        if (fail) throw new RequestError('private', 'invalid_settings', 'eos_setup', { reason: 'heat_keys_missing', fields: [] })
        return { sent: { room: 1380, outdoor: 1380, power: 1200 }, start: '2026-12-08T18:00:00+00:00', end: '2026-12-09T18:00:00+00:00' }
      }
      return { token: 'review-token', expires_seconds: 600, changes: [] }
    })
    mount()
    await click(host.t('wizard.start'))
    for (let index = 0; index < 4; index++) await submit()
    const enabled = root.querySelector<HTMLInputElement>('[name="heat_enabled"]')!
    if (!enabled.checked) { enabled.checked = true; enabled.dispatchEvent(new Event('change')); await flush() }
    await click(host.t('wizard.heat_history_send'))
    expect(root.textContent).toContain(host.t('wizard.error_heat_keys_missing'))
    expect(root.textContent).not.toContain('private')
    fail = false
    await click(host.t('wizard.heat_history_send'))
    expect(request.mock.calls.filter(call => call[1]?.['operation'] === 'heat_history').at(-1)![1]).toEqual({ operation: 'heat_history' })
    expect(root.querySelector('[data-heat-history-result]')!.textContent).toContain(
      host.t('wizard.heat_history_sent', { room: 1380, outdoor: 1380, power: 1200 }))
    expect(root.textContent).not.toContain(host.t('wizard.error_heat_keys_missing'))
  })
})
