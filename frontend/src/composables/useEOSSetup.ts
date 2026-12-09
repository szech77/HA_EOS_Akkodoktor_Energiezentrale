/** A local commissioning draft. Coordinates stay here until an explicit preview request. */
import { onBeforeUnmount, ref, shallowRef, toRaw, watch } from 'vue'
import type { Host } from '@/types/host'
import { RequestError } from '@/utils/bridge'

export interface SetupDevice {
  kind: 'batteries' | 'electric_vehicles'
  resource: string
  name: string
  capacity_wh: number
  charge_w: number
  discharge_w?: number
  profile: string
  min_soc: number
  max_soc: number
  locked?: string[]
}
export interface Plane {
  source: string
  name: string
  peakpower: number
  surface_tilt: number
  surface_azimuth: number
  inverter_paco: number
  loss: number
}
/** A fixed gross price from `start` (HH:MM) until the next zone; the last one runs past midnight. */
export interface PriceZone {
  start: string
  price_ct: number
}
/** Controller parameters of one heating curve type; the backend converts them to the EOS curve. */
export type HeatCurve = { heat_curve_type: 'wolf' | 'viessmann' | 'manual' } & Record<string, string | number>
export interface HeatDraft {
  enabled: boolean
  /** A documented model key, `eos:<preset>` or `keep` for the profile already in EOS. */
  model: string
  max_electric_w: number
  min_electric_w: number
  curve: HeatCurve
  comfort_min_c: number
  comfort_target_c: number
  comfort_max_c: number
  /** EOS building parameters of the zone; without them EOS does not plan the heat pump. */
  room_model: RoomModel | null
  /** Input with the compressor off [W], outside the COP; null writes no standby setting. */
  standby_w: number | null
  /** Constant-power block of the thermal plan [s]; null keeps the value configured in EOS. */
  block_s: number | null
  /** Seconds of the planning budget spent on improving the on/off pattern; 0 is off. */
  polish_s: number
  /** Extra electricity per start [Wh] and warm-up [s]; positive values need a heat meter. */
  startup_wh: number | null
  warmup_s: number | null
}
export const ROOM_MODEL_KEYS = ['room_loss_per_hour', 'room_mass_exchange_per_hour', 'mass_capacity_ratio',
  'heat_gain_kelvin_per_kwh'] as const
export type RoomModel = Record<(typeof ROOM_MODEL_KEYS)[number], number>
/** Building parameters estimated by the backend from the recorder history, with the held-out error. */
export interface RoomModelResult {
  model_parameters: RoomModel
  mae_c: number
  training_windows: number
  validation_windows: number
  start: string
  end: string
  /** Measured input with the compressor off [W]; null when the history shows no idle phase. */
  idle_w: number | null
  /** Heat from the heat meter or computed from the electrical power with the COP map. */
  heat_basis: 'measured' | 'computed'
}
/** Recorder minutes sent to EOS per sensor; EOS samples already present are not counted. */
export interface HeatHistoryResult {
  sent: Partial<Record<'room' | 'outdoor' | 'power' | 'thermal', number>>
  start: string
  end: string
}
export interface HeatModel {
  key: string
  label: string
  manufacturer: string
  max_electric_power_w: number
  standby_power_w: number | null
  source: { document: string; version: string; pages: string; url?: string }
  rated: { outdoor_c: number; flow_c: number; heat_w: number; cop: number; electric_w: number; basis: string }[]
}
export interface HeatMeta {
  supported: boolean
  existing: boolean
  models: HeatModel[]
  presets: string[]
  curve_types: HeatCurve['heat_curve_type'][]
  curve_defaults: Record<HeatCurve['heat_curve_type'], HeatCurve>
  sensors: { room: boolean; outdoor: boolean; power: boolean; thermal: boolean }
  /** Run pattern settings this EOS knows (`block_s`, `polish_s`). */
  pattern: ('block_s' | 'polish_s')[]
  blocks: number[]
  polish_max_s: number
}
export interface HeatCurveResult {
  heating_curve: Record<string, number>
  points: { outdoor_c: number; eos_c: number; device_c?: number }[]
  max_deviation_k: number | null
}
export interface SetupDraft {
  [key: string]: unknown
  devices: SetupDevice[]
  planes: Plane[]
  price_zones: PriceZone[]
  heat: HeatDraft
}
export interface SetupLoad {
  draft: SetupDraft
  providers: Record<string, string[]>
  profiles: { battery: string[]; inverter: string[] }
  current_providers: Record<string, string | null>
  ha_location: { latitude: number; longitude: number; timezone: string }
  heat: HeatMeta
}
export interface SetupPreview {
  token: string
  changes: { path: string; before: unknown; after: unknown }[]
  expires_seconds: number
}

/** Wizard steps; the review is the last one. */
export const STEPS = ['intro', 'location', 'pv', 'hardware', 'prices', 'heat', 'planning', 'review'] as const
export const REVIEW_STEP = STEPS.length - 1

function failure(host: Host, error: unknown) {
  const reason = error instanceof RequestError ? error.reason : null
  const explanation = reason ? host.lookup(`wizard.error_${reason}`) : undefined
  let text = explanation ?? host.t('wizard.error_request')
  const fields = error instanceof RequestError ? error.fields : []
  if (fields.length) text += ` ${fields.map(key => host.lookup(`wizard.field_${key}`) ?? host.t('wizard.check_fields')).join(', ')}`
  return text
}

export function useEOSSetup(host: Host) {
  const loaded = shallowRef<SetupLoad | null>(null)
  const draft = ref<SetupDraft | null>(null)
  const preview = shallowRef<SetupPreview | null>(null)
  const step = ref(0)
  const busy = ref(false)
  const message = ref('')
  const done = ref(false)
  const confirmed = ref(false)
  const locating = ref(false)
  const locationMessage = ref('')
  const curve = shallowRef<HeatCurveResult | null>(null)
  const curveMessage = ref('')
  const roomModel = shallowRef<RoomModelResult | null>(null)
  const roomModelMessage = ref('')
  const estimating = ref(false)
  const history = shallowRef<HeatHistoryResult | null>(null)
  const historyMessage = ref('')
  const sendingHistory = ref(false)
  let mounted = true
  let locationGeneration = 0
  let curveGeneration = 0
  let roomModelGeneration = 0
  onBeforeUnmount(() => { mounted = false; locationGeneration++; curveGeneration++; roomModelGeneration++ })
  watch(draft, () => { preview.value = null; confirmed.value = false; done.value = false }, { deep: true })

  async function run(action: () => Promise<void>) {
    if (busy.value) return
    busy.value = true
    message.value = ''
    try { await action() } catch (error) {
      if (!mounted) return
      message.value = failure(host, error)
    } finally { if (mounted) busy.value = false }
  }

  const load = () => run(async () => {
    const response = await host.request<SetupLoad>('eos_setup', { operation: 'load' })
    if (!mounted) return
    loaded.value = response
    draft.value = structuredClone(response.draft)
    step.value = 1
    done.value = false
  })
  const review = () => run(async () => {
    if (!draft.value) return
    const response = await host.request<SetupPreview>('eos_setup', { operation: 'preview', draft: structuredClone(toRaw(draft.value)) })
    if (!mounted) return
    preview.value = response
    confirmed.value = false
    step.value = REVIEW_STEP
  })
  /** The backend converts the controller's curve; only the latest request may show its result. */
  async function calculateCurve() {
    const values = draft.value?.heat.curve
    if (!values) return
    const generation = ++curveGeneration
    try {
      const result = await host.request<HeatCurveResult>('eos_setup', { operation: 'heating_curve', curve: structuredClone(toRaw(values)) })
      if (!mounted || generation !== curveGeneration) return
      curve.value = result
      curveMessage.value = ''
    } catch (error) {
      if (!mounted || generation !== curveGeneration) return
      curve.value = null
      curveMessage.value = failure(host, error)
    }
  }
  /** Read-only estimate; the result only enters the draft and is written after the review. */
  async function estimateRoomModel() {
    const heat = draft.value?.heat
    if (!heat || estimating.value) return
    const generation = ++roomModelGeneration
    estimating.value = true
    roomModelMessage.value = ''
    try {
      const result = await host.request<RoomModelResult>('eos_setup', { operation: 'room_model', heat: structuredClone(toRaw(heat)) })
      if (!mounted || generation !== roomModelGeneration || !draft.value) return
      roomModel.value = result
      draft.value.heat.room_model = { ...result.model_parameters }
      // A higher measured idle input would otherwise count as heat and stop EOS from planning.
      const standby = draft.value.heat.standby_w
      if (result.idle_w !== null && (standby === null || result.idle_w > standby)) draft.value.heat.standby_w = result.idle_w
    } catch (error) {
      if (!mounted || generation !== roomModelGeneration) return
      roomModel.value = null
      roomModelMessage.value = failure(host, error)
    } finally { if (mounted && generation === roomModelGeneration) estimating.value = false }
  }
  /** Writes recorded heat pump measurements EOS lacks; configuration is not touched. */
  async function sendHistory() {
    if (sendingHistory.value) return
    sendingHistory.value = true
    historyMessage.value = ''
    try {
      const result = await host.request<HeatHistoryResult>('eos_setup', { operation: 'heat_history' })
      if (mounted) history.value = result
    } catch (error) {
      if (!mounted) return
      history.value = null
      historyMessage.value = failure(host, error)
    } finally { if (mounted) sendingHistory.value = false }
  }
  const apply = () => run(async () => {
    if (!preview.value || !confirmed.value) return
    const token = preview.value.token
    // A failed/timed-out apply needs a new review, never an automatic retry.
    preview.value = null
    confirmed.value = false
    await host.request('eos_setup', { operation: 'apply', token, confirm: true })
    if (!mounted) return
    done.value = true
    await host.refresh()
  })
  const release = () => run(async () => { await host.request('control', { enabled: false }); await host.refresh() })

  function useHomeLocation() {
    if (!draft.value || !loaded.value) return
    locationGeneration++
    locating.value = false
    Object.assign(draft.value, loaded.value.ha_location)
    locationMessage.value = host.t('wizard.location_home_used')
  }
  function locate() {
    if (locating.value || !draft.value) return
    if (!window.isSecureContext) { locationMessage.value = host.t('wizard.location_secure'); return }
    if (!navigator.geolocation) { locationMessage.value = host.t('wizard.location_unavailable'); return }
    locating.value = true
    locationMessage.value = ''
    const generation = ++locationGeneration
    try { navigator.geolocation.getCurrentPosition(position => {
      if (!mounted || !draft.value || generation !== locationGeneration) return
      draft.value['latitude'] = position.coords.latitude
      draft.value['longitude'] = position.coords.longitude
      locating.value = false
      locationMessage.value = host.t('wizard.location_used', { accuracy: host.decimal(position.coords.accuracy, 0) })
    }, error => {
      if (!mounted || generation !== locationGeneration) return
      locating.value = false
      locationMessage.value = host.t(error.code === 1 ? 'wizard.location_denied' : 'wizard.location_unavailable')
    }, { enableHighAccuracy: true, maximumAge: 0, timeout: 15000 }) } catch {
      locating.value = false
      locationMessage.value = host.t('wizard.location_unavailable')
    }
  }
  return { loaded, draft, preview, step, busy, message, done, confirmed, locating, locationMessage, curve, curveMessage,
    roomModel, roomModelMessage, estimating, load, review, apply, release, useHomeLocation, locate, calculateCurve,
    estimateRoomModel, history, historyMessage, sendingHistory, sendHistory }
}
