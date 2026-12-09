<script setup lang="ts">
import { computed, onBeforeUnmount, watch } from 'vue'
import { useSettingsStore } from '@/stores/settings'
import { ROOM_MODEL_KEYS } from '@/composables/useEOSSetup'
import type { HeatCurve, HeatCurveResult, HeatDraft, HeatHistoryResult, HeatMeta, RoomModelResult } from '@/composables/useEOSSetup'
import { heatCurveChart } from '@/utils/heatCurveChart'

/** Heat pump and heating zone for the EOS thermal planning; the backend validates and converts. */
const props = defineProps<{ heat: HeatDraft; meta: HeatMeta; curve: HeatCurveResult | null; curveMessage: string
  roomModel: RoomModelResult | null; roomModelMessage: string; estimating: boolean
  history: HeatHistoryResult | null; historyMessage: string; sendingHistory: boolean }>()
const emit = defineEmits<{ calculate: []; estimate: []; history: [] }>()
const { host } = useSettingsStore()
const { t } = host

type Field = readonly [key: string, min: number, max: number, step: number | 'any']
// Input hints only; the backend enforces the same ranges.
const CURVE_FIELDS: Record<HeatCurve['heat_curve_type'], readonly Field[]> = {
  wolf: [['heat_base_flow_c', 10, 60, 'any'], ['heat_start_c', -10, 30, 'any'], ['heat_norm_outdoor_c', -30, 5, 'any'],
    ['heat_flow_at_norm_c', 20, 80, 'any'], ['heat_adjustment', -4, 4, 1], ['heat_room_c', 10, 30, 'any']],
  viessmann: [['heat_slope', 0.2, 3.5, 0.1], ['heat_level', -13, 40, 1], ['heat_room_c', 10, 30, 'any'],
    ['heat_norm_outdoor_c', -30, 5, 'any'], ['heat_limit_c', -10, 30, 'any'], ['heat_flow_min_c', 10, 60, 'any'],
    ['heat_flow_max_c', 20, 80, 'any']],
  manual: [['heat_norm_outdoor_c', -30, 5, 'any'], ['heat_limit_c', -10, 30, 'any'], ['heat_flow_min_c', 10, 60, 'any'],
    ['heat_flow_max_c', 20, 80, 'any'], ['heat_room_c', 10, 30, 'any'], ['heat_gain', 0, 10, 'any']],
}
const COMFORT: readonly Field[] = [['comfort_min_c', 5, 30, 0.5], ['comfort_target_c', 5, 30, 0.5], ['comfort_max_c', 5, 30, 0.5]]
const EOS_CURVE = ['design_outdoor_temperature_c', 'heating_limit_outdoor_temperature_c', 'min_flow_temperature_c',
  'max_flow_temperature_c', 'reference_room_temperature_c', 'room_target_correction_gain'] as const

const manufacturers = computed(() => [...new Set(props.meta.models.map(model => model.manufacturer))])
const model = computed(() => props.meta.models.find(row => row.key === props.heat.model) ?? null)
const sensorsMissing = computed(() => !props.meta.sensors.room || !props.meta.sensors.outdoor)
const canEstimate = computed(() => !sensorsMissing.value && props.meta.sensors.power)
// The values shown are the draft's: estimated now or already configured in EOS.
const estimated = computed(() => props.roomModel !== null && props.heat.room_model !== null
  && ROOM_MODEL_KEYS.every(key => props.heat.room_model?.[key] === props.roomModel?.model_parameters[key]))
const chart = computed(() => (props.curve ? heatCurveChart(props.curve.points) : null))

function number(event: Event) {
  const value = (event.target as HTMLInputElement).value
  return value === '' ? value : Number(value)
}
function setCurve(key: string, event: Event) { props.heat.curve[key] = number(event) }
function setHeat(key: keyof HeatDraft, event: Event) { (props.heat as unknown as Record<string, unknown>)[key] = number(event) }
// Empty means no standby setting is written.
function setStandby(event: Event) {
  const value = number(event)
  props.heat.standby_w = value === '' ? null : value as number
}
// Empty writes no startup setting; without a heat meter the fields are not offered.
function setStartup(key: 'startup_wh' | 'warmup_s', event: Event) {
  const value = number(event)
  props.heat[key] = value === '' ? null : value as number
}
// A block length the wizard does not offer stays as configured in EOS (null).
function setBlock(event: Event) {
  const value = (event.target as HTMLSelectElement).value
  props.heat.block_s = value === '' ? null : Number(value)
}
function curveType(event: Event) {
  const kind = (event.target as HTMLSelectElement).value as HeatCurve['heat_curve_type']
  props.heat.curve = structuredClone(props.meta.curve_defaults[kind])
}
// A documented model brings its maximum electrical and standby input as a suggestion. The datasheet
// standby never lowers a higher value (configured or measured): EOS would count that idle draw as heat.
watch(() => props.heat.model, key => {
  const row = props.meta.models.find(item => item.key === key)
  if (!row) return
  props.heat.max_electric_w = row.max_electric_power_w
  const standby = row.standby_power_w
  if (standby !== null && (props.heat.standby_w === null || props.heat.standby_w < standby)) props.heat.standby_w = standby
})
const idleTaken = computed(() => props.roomModel?.idle_w != null && props.heat.standby_w === props.roomModel.idle_w)
let timer: ReturnType<typeof setTimeout> | undefined
watch(() => [props.heat.enabled, props.heat.curve], () => {
  clearTimeout(timer)
  if (props.heat.enabled && props.meta.supported) timer = setTimeout(() => emit('calculate'), 400)
}, { deep: true, immediate: true })
onBeforeUnmount(() => clearTimeout(timer))
</script>

<template>
  <p class="footnote">{{ t('wizard.heat_note') }}</p>
  <p v-if="!meta.supported" role="status">{{ t('wizard.heat_unsupported') }}</p>
  <template v-else>
    <label class="switch"><input v-model="heat.enabled" name="heat_enabled" type="checkbox"><span>{{ t('wizard.heat_enabled') }}</span></label>
    <template v-if="heat.enabled">
      <p v-if="sensorsMissing" class="wizard-warning" role="alert">{{ t('wizard.heat_sensors_missing') }}</p>
      <p v-if="!meta.sensors.power" class="footnote">{{ t('wizard.heat_power_missing') }}</p>
      <p class="footnote" data-heat-meter>{{ t(meta.sensors.thermal ? 'wizard.heat_meter_bound' : 'wizard.heat_meter_missing') }}</p>
      <div class="fields">
        <label>{{ t('wizard.field_heat_model') }}<select v-model="heat.model" name="heat_model">
          <option v-if="meta.existing" value="keep">{{ t('wizard.heat_keep_model') }}</option>
          <optgroup v-for="name in manufacturers" :key="name" :label="name">
            <option v-for="row in meta.models.filter(item => item.manufacturer === name)" :key="row.key" :value="row.key">{{ row.label }}</option>
          </optgroup>
          <optgroup v-if="meta.presets.length" :label="t('wizard.heat_eos_presets')">
            <option v-for="name in meta.presets" :key="name" :value="`eos:${name}`">{{ name }}</option>
          </optgroup>
        </select></label>
        <label>{{ t('wizard.field_heat_max_electric_w') }}<input name="heat_max_electric_w" :value="heat.max_electric_w" type="number" min="100" max="50000" step="any" required @input="setHeat('max_electric_w', $event)"></label>
        <label>{{ t('wizard.field_heat_min_electric_w') }}<input name="heat_min_electric_w" :value="heat.min_electric_w" type="number" min="0" max="50000" step="any" required @input="setHeat('min_electric_w', $event)"></label>
        <label>{{ t('wizard.field_heat_standby_w') }}<input name="heat_standby_w" :value="heat.standby_w ?? ''" type="number" min="0" max="500" step="any" @input="setStandby($event)"></label>
      </div>
      <div v-if="model" class="wizard-review" data-heat-model>
        <table>
          <caption>{{ t('wizard.heat_rated', { model: model.label }) }}</caption>
          <thead><tr><th>{{ t('wizard.heat_point') }}</th><th>{{ t('wizard.heat_output') }}</th><th>COP</th><th>{{ t('wizard.heat_input') }}</th><th>{{ t('wizard.heat_basis') }}</th></tr></thead>
          <tbody><tr v-for="row in model.rated" :key="`${row.outdoor_c}/${row.flow_c}`">
            <th scope="row">A{{ row.outdoor_c }}/W{{ row.flow_c }}</th><td>{{ host.decimal(row.heat_w, 0) }} W</td><td>{{ host.decimal(row.cop, 2) }}</td><td>{{ host.decimal(row.electric_w, 0) }} W</td><td>{{ row.basis }}</td>
          </tr></tbody>
        </table>
        <p class="footnote">{{ t('wizard.heat_source', { document: model.source.document, version: model.source.version, pages: model.source.pages }) }}</p>
      </div>
      <fieldset class="wizard-device">
        <legend>{{ t('wizard.heat_curve') }}</legend>
        <div class="fields">
          <label>{{ t('wizard.field_heat_curve_type') }}<select name="heat_curve_type" :value="heat.curve.heat_curve_type" @change="curveType">
            <option v-for="kind in meta.curve_types" :key="kind" :value="kind">{{ t(`wizard.heat_curve_${kind}`) }}</option>
          </select></label>
          <label v-for="[key, min, max, increment] in CURVE_FIELDS[heat.curve.heat_curve_type]" :key="key">{{ t(`wizard.field_${key}`) }}<input :name="key" :value="heat.curve[key]" type="number" :min="min" :max="max" :step="increment" required @input="setCurve(key, $event)"></label>
        </div>
        <p class="footnote">{{ t(`wizard.heat_curve_${heat.curve.heat_curve_type}_note`) }}</p>
        <p v-if="curveMessage" class="field-error" role="alert">{{ curveMessage }}</p>
        <figure v-else-if="curve" class="heat-curve" data-heat-curve>
          <svg v-if="chart" :viewBox="`0 0 ${chart.width} ${chart.height}`" role="img" :aria-label="t('wizard.heat_curve_chart')">
            <line v-for="tick in chart.yTicks" :key="`y${tick.label}`" :x1="chart.left" :x2="chart.width - chart.right" :y1="tick.y" :y2="tick.y" stroke="var(--edge)" />
            <text v-for="tick in chart.yTicks" :key="`yl${tick.label}`" :x="chart.left - 6" :y="tick.y + 4" text-anchor="end">{{ tick.label }}</text>
            <text v-for="tick in chart.xTicks" :key="`x${tick.label}`" :x="tick.x" :y="chart.height - 6" text-anchor="middle">{{ tick.label }}</text>
            <polyline v-if="chart.device" class="heat-curve-device" :points="chart.device" />
            <polyline class="heat-curve-eos" :points="chart.eos" />
          </svg>
          <figcaption class="series-legend">
            <span><i class="heat-curve-eos"></i>{{ t('wizard.heat_curve_eos') }}</span>
            <span v-if="chart?.device"><i class="heat-curve-device dashed"></i>{{ t('wizard.heat_curve_device') }}</span>
          </figcaption>
          <dl class="heat-curve-values">
            <template v-for="key in EOS_CURVE" :key="key"><dt>{{ t(`wizard.change_${key}`) }}</dt><dd>{{ host.decimal(curve.heating_curve[key] ?? 0, 2) }}</dd></template>
          </dl>
          <p v-if="curve.max_deviation_k !== null" class="footnote">{{ t('wizard.heat_curve_deviation', { kelvin: host.decimal(curve.max_deviation_k, 1) }) }}</p>
        </figure>
      </fieldset>
      <div class="fields">
        <label v-for="[key, min, max, increment] in COMFORT" :key="key">{{ t(`wizard.field_${key}`) }}<input :name="key" :value="heat[key as keyof HeatDraft]" type="number" :min="min" :max="max" :step="increment" required @input="setHeat(key as keyof HeatDraft, $event)"></label>
      </div>
      <fieldset v-if="meta.pattern.length" class="wizard-device" data-heat-pattern>
        <legend>{{ t('wizard.heat_pattern') }}</legend>
        <div class="fields">
          <label v-if="meta.pattern.includes('block_s')">{{ t('wizard.field_heat_block_s') }}<select name="heat_block_s" :value="heat.block_s ?? ''" @change="setBlock">
            <option v-if="heat.block_s === null" value="">{{ t('wizard.heat_block_keep') }}</option>
            <option v-for="seconds in meta.blocks" :key="seconds" :value="seconds">{{ t('wizard.heat_block_minutes', { minutes: seconds / 60 }) }}</option>
          </select></label>
          <label v-if="meta.pattern.includes('polish_s')">{{ t('wizard.field_heat_polish_s') }}<input name="heat_polish_s" :value="heat.polish_s" type="number" min="0" :max="meta.polish_max_s" step="1" required @input="setHeat('polish_s', $event)"></label>
        </div>
        <p class="footnote">{{ t('wizard.heat_pattern_note') }}</p>
      </fieldset>
      <fieldset class="wizard-device" data-heat-startup>
        <legend>{{ t('wizard.heat_startup') }}</legend>
        <div v-if="meta.sensors.thermal" class="fields">
          <label>{{ t('wizard.field_heat_startup_wh') }}<input name="heat_startup_wh" :value="heat.startup_wh ?? ''" type="number" min="0" max="5000" step="any" @input="setStartup('startup_wh', $event)"></label>
          <label>{{ t('wizard.field_heat_warmup_s') }}<input name="heat_warmup_s" :value="heat.warmup_s ?? ''" type="number" min="0" max="900" step="1" @input="setStartup('warmup_s', $event)"></label>
        </div>
        <p class="footnote">{{ t(meta.sensors.thermal ? 'wizard.heat_startup_note' : 'wizard.heat_startup_meter') }}</p>
      </fieldset>
      <fieldset class="wizard-device" data-room-model>
        <legend>{{ t('wizard.room_model') }}</legend>
        <p class="footnote">{{ t('wizard.room_model_note') }}</p>
        <p v-if="!heat.room_model" class="wizard-warning" role="status">{{ t('wizard.room_model_missing') }}</p>
        <p v-if="!canEstimate" class="footnote">{{ t('wizard.room_model_sensors') }}</p>
        <button type="button" name="room_model_estimate" :disabled="!canEstimate || estimating" @click="emit('estimate')">
          {{ t(estimating ? 'wizard.room_model_estimating' : 'wizard.room_model_estimate') }}</button>
        <p v-if="roomModelMessage" class="field-error" role="alert">{{ roomModelMessage }}</p>
        <template v-if="heat.room_model">
          <dl class="heat-curve-values">
            <template v-for="key in ROOM_MODEL_KEYS" :key="key"><dt>{{ t(`wizard.change_${key}`) }}</dt><dd>{{ host.decimal(heat.room_model[key], 3) }}</dd></template>
          </dl>
          <p v-if="estimated && roomModel" class="footnote" data-room-model-quality>{{ t('wizard.room_model_quality', {
            kelvin: host.decimal(roomModel.mae_c, 2), hours: host.decimal(roomModel.training_windows / 2, 0),
            windows: roomModel.validation_windows }) }} {{ t(`wizard.room_model_heat_${roomModel.heat_basis}`) }}</p>
          <p v-else class="footnote">{{ t('wizard.room_model_configured') }}</p>
          <p v-if="idleTaken && roomModel" class="footnote" data-room-model-idle>{{ t('wizard.room_model_idle', {
            watts: host.decimal(roomModel.idle_w ?? 0, 0) }) }}</p>
        </template>
      </fieldset>
      <fieldset v-if="meta.existing" class="wizard-device" data-heat-history>
        <legend>{{ t('wizard.heat_history') }}</legend>
        <p class="footnote">{{ t('wizard.heat_history_note') }}</p>
        <button type="button" name="heat_history_send" :disabled="sensorsMissing || sendingHistory" @click="emit('history')">
          {{ t(sendingHistory ? 'wizard.heat_history_sending' : 'wizard.heat_history_send') }}</button>
        <p v-if="historyMessage" class="field-error" role="alert">{{ historyMessage }}</p>
        <p v-if="history" class="footnote" role="status" data-heat-history-result>{{ t('wizard.heat_history_sent', {
          room: history.sent.room ?? 0, outdoor: history.sent.outdoor ?? 0, power: history.sent.power ?? 0 }) }}
          <template v-if="history.sent.thermal !== undefined">{{ t('wizard.heat_history_sent_thermal', { thermal: history.sent.thermal }) }}</template></p>
      </fieldset>
      <p class="footnote">{{ t('wizard.heat_shadow_note') }}</p>
    </template>
  </template>
</template>
