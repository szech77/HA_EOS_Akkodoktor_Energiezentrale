<script setup lang="ts">
import { computed } from 'vue'
import KpiCards from '@/components/device/KpiCards.vue'
import CompareChart from '@/components/usage/CompareChart.vue'
import { useViewport } from '@/composables/useViewport'
import { useUsageStore } from '@/stores/usage'
import type { CompareHome } from '@/types/usage'
import { isNumber } from '@/utils/format'
import { COMPARE_COLORS, compareOf, createCompareCharts, type CompareBin } from '@/utils/simulationCharts'
import { slotsOf, type Slot } from '@/utils/usageCharts'

/**
 * Real operation beside the simulated home without control (savings.py): key figures, a table of
 * real, simulated and difference values, and charts per hour, day or month. All values come
 * from the backend; this view only formats and draws them.
 */
const store = useUsageStore()
const { host, text, period, report } = store
const { t, decimal } = host
const viewport = useViewport()
const charts = createCompareCharts(decimal)

const savings = computed(() => report.value?.savings ?? null)
const view = computed(() => savings.value?.compare ?? null)
const bins = computed<readonly CompareBin[]>(() => savings.value?.bins ?? [])
const slots = computed(() => slotsOf(report.value, period.value, host.locale(), store.zone()))
const approx = computed(() => (savings.value?.estimated ? '≈ ' : ''))

const money = (value: number | null | undefined) => (isNumber(value) ? approx.value + text.money(value) : '—')
const energy = (value: number | null | undefined) => (isNumber(value) ? text.energy(value) : '—')
const percent = (value: number | null | undefined) => (isNumber(value) ? `${decimal(value, 0)} %` : '—')
const signed = (value: number, format: (amount: number) => string) => `${value > 0 ? '+' : value < 0 ? '−' : '±'}${format(Math.abs(value))}`

const cards = computed(() => {
  const value = savings.value
  const homes = view.value
  if (!value || !homes) return []
  return [
    { title: t('usage.simulation_cost_real'), value: money(homes.real.cost_eur), context: t('usage.simulation_cost_real_note') },
    { title: t('usage.simulation_cost_sim'), value: money(homes.sim.cost_eur), context: t('usage.simulation_cost_sim_note') },
    { title: t('usage.control_savings_total'), value: text.savingsText(value), context: t('usage.simulation_saving_note') },
    { title: t('usage.simulation_autarky'), value: percent(homes.real.autarky_percent), context: t('usage.simulation_vs', { value: percent(homes.sim.autarky_percent) }) },
  ]
})

type Row = { label: string; real: string; sim: string; diff: string; sum?: boolean }
/** Table rows: real, simulated and the difference real − simulated. */
const rows = computed<Row[]>(() => {
  const homes = view.value
  if (!homes) return []
  const kwh = (label: string, key: keyof CompareHome): Row => {
    const real = (homes.real[key] as number | undefined) ?? 0
    const sim = (homes.sim[key] as number | undefined) ?? 0
    return { label, real: energy(real), sim: energy(sim), diff: signed(real - sim, text.energy) }
  }
  const share = (label: string, key: 'autarky_percent' | 'self_consumption_percent'): Row => {
    const real = homes.real[key]
    const sim = homes.sim[key]
    return { label, real: percent(real), sim: percent(sim), diff: isNumber(real) && isNumber(sim) ? signed(real - sim, value => `${decimal(value, 0)} %`) : '—' }
  }
  const soc = (homes.real.soc ?? null) !== null || (homes.sim.soc ?? null) !== null
  return [
    { label: t('usage.simulation_pv'), real: energy(homes.pv_kwh), sim: energy(homes.pv_kwh), diff: '' },
    kwh(t('usage.simulation_load'), 'load_kwh'),
    kwh(t('usage.import'), 'import_kwh'),
    kwh(t('usage.feed_in'), 'export_kwh'),
    kwh(t('usage.simulation_charge'), 'charge_kwh'),
    kwh(t('usage.simulation_discharge'), 'discharge_kwh'),
    share(t('usage.simulation_autarky'), 'autarky_percent'),
    share(t('usage.simulation_self_consumption'), 'self_consumption_percent'),
    ...(soc ? [{ label: t('usage.simulation_soc_end'), real: percent(homes.real.soc), sim: percent(homes.sim.soc), diff: '' }] : []),
    { label: t('usage.simulation_cost'), real: money(homes.real.cost_eur), sim: money(homes.sim.cost_eur), diff: signed(homes.real.cost_eur - homes.sim.cost_eur, text.money), sum: true },
  ]
})

const real = t('usage.simulation_real')
const sim = t('usage.simulation_sim')
const home = (bin: CompareBin) => compareOf(bin)
const line = (slot: Slot, parts: string[]) => [slot.label, ...parts].join(' · ')

const costChart = computed(() => charts.bars(t('usage.simulation_cost_chart'), bins.value, slots.value, [
  { label: real, color: COMPARE_COLORS.real, value: bin => bin.actual_eur },
  { label: sim, color: COMPARE_COLORS.sim, value: bin => bin.comparison_eur },
], (bin, slot) => line(slot, [`${real} ${money(bin.actual_eur)}`, `${sim} ${money(bin.comparison_eur)}`, `${t('usage.control_savings_total')} ${money(bin.saving_eur)}`]),
viewport.value, 2))

const savingChart = computed(() => charts.lines(t('usage.simulation_saving_chart'), bins.value, slots.value, [
  { label: t('usage.simulation_cumulative'), color: COMPARE_COLORS.saving, value: bin => bin.cumulative_saving_eur ?? null },
], (bin, slot) => line(slot, [`${t('usage.simulation_cumulative')} ${money(bin.cumulative_saving_eur)}`, `${t('usage.simulation_in_bin')} ${money(bin.saving_eur)}`]),
viewport.value, undefined, 2))

const gridChart = computed(() => charts.bars(t('usage.simulation_grid_chart'), bins.value, slots.value, [
  { label: `${t('usage.import')} · ${real}`, color: COMPARE_COLORS.import, value: bin => home(bin)?.real.import_kwh ?? null },
  { label: `${t('usage.import')} · ${sim}`, color: COMPARE_COLORS.importSim, value: bin => home(bin)?.sim.import_kwh ?? null },
  { label: `${t('usage.feed_in')} · ${real}`, color: COMPARE_COLORS.export, value: bin => -(home(bin)?.real.export_kwh ?? 0) },
  { label: `${t('usage.feed_in')} · ${sim}`, color: COMPARE_COLORS.exportSim, value: bin => -(home(bin)?.sim.export_kwh ?? 0) },
], (bin, slot) => {
  const value = home(bin)
  return line(slot, [`${t('usage.import')} ${energy(value?.real.import_kwh)} / ${energy(value?.sim.import_kwh)}`,
    `${t('usage.feed_in')} ${energy(value?.real.export_kwh)} / ${energy(value?.sim.export_kwh)}`, t('usage.simulation_real_sim')])
}, viewport.value))

// The day shows the battery SoC at the end of each hour; months and years the discharged energy.
const batteryChart = computed(() => (period.value === 'day'
  ? charts.lines(t('usage.simulation_soc_chart'), bins.value, slots.value, [
    { label: real, color: COMPARE_COLORS.battery, value: bin => home(bin)?.real.soc ?? null },
    { label: sim, color: COMPARE_COLORS.sim, value: bin => home(bin)?.sim.soc ?? null, dashed: true },
  ], (bin, slot) => line(slot, [`${real} ${percent(home(bin)?.real.soc)}`, `${sim} ${percent(home(bin)?.sim.soc)}`]), viewport.value, [0, 100], 0)
  : charts.bars(t('usage.simulation_discharge_chart'), bins.value, slots.value, [
    { label: real, color: COMPARE_COLORS.battery, value: bin => home(bin)?.real.discharge_kwh ?? null },
    { label: sim, color: COMPARE_COLORS.sim, value: bin => home(bin)?.sim.discharge_kwh ?? null },
  ], (bin, slot) => line(slot, [`${real} ${energy(home(bin)?.real.discharge_kwh)}`, `${sim} ${energy(home(bin)?.sim.discharge_kwh)}`]), viewport.value)))

const legends = computed(() => ({
  pair: [{ label: real, color: COMPARE_COLORS.real }, { label: sim, color: COMPARE_COLORS.sim }],
  saving: [{ label: t('usage.simulation_cumulative'), color: COMPARE_COLORS.saving }],
  grid: [
    { label: `${t('usage.import')} · ${real}`, color: COMPARE_COLORS.import },
    { label: `${t('usage.import')} · ${sim}`, color: COMPARE_COLORS.importSim },
    { label: `${t('usage.feed_in')} · ${real}`, color: COMPARE_COLORS.export },
    { label: `${t('usage.feed_in')} · ${sim}`, color: COMPARE_COLORS.exportSim },
  ],
  battery: [{ label: real, color: COMPARE_COLORS.battery }, { label: sim, color: COMPARE_COLORS.sim, dashed: period.value === 'day' }],
}))
const hint = computed(() => t('usage.simulation_hint'))
const virtualPrice = computed(() => {
  const value = view.value?.sim
  return value && (value.discharge_kwh ?? 0) > 0.001 && isNumber(value.battery_eur)
    ? t('usage.simulation_virtual_battery', { energy: energy(value.discharge_kwh), cost: money(value.battery_eur) })
    : ''
})
</script>

<template>
  <div id="simulation-report">
    <p v-if="!savings || !view" class="empty-state">{{ t('usage.simulation_empty') }}</p>
    <template v-else>
      <KpiCards :cards="cards" />
      <section class="plan-panel">
        <div class="panel-heading"><h2>{{ t('usage.simulation_table') }}</h2></div>
        <div class="compare-table" role="table" :aria-label="t('usage.simulation_table')">
          <div class="compare-row head" role="row">
            <span role="columnheader"></span><span role="columnheader">{{ real }}</span><span role="columnheader">{{ sim }}</span><span role="columnheader">{{ t('usage.simulation_diff') }}</span>
          </div>
          <div v-for="(row, index) in rows" :key="index" class="compare-row" :class="{ sum: row.sum }" role="row">
            <span role="rowheader">{{ row.label }}</span><span class="num" role="cell">{{ row.real }}</span><span class="num" role="cell">{{ row.sim }}</span><span class="num dim" role="cell">{{ row.diff }}</span>
          </div>
        </div>
        <p v-if="virtualPrice" class="footnote">{{ virtualPrice }}</p>
      </section>
      <section class="chart-panel compare-charts">
        <CompareChart v-if="costChart" :model="costChart" :legend="legends.pair" :hint="hint" />
        <CompareChart v-if="savingChart" :model="savingChart" :legend="legends.saving" :hint="hint" />
        <CompareChart v-if="gridChart" :model="gridChart" :legend="legends.grid" :hint="hint" />
        <CompareChart v-if="batteryChart" :model="batteryChart" :legend="legends.battery" :hint="hint" />
      </section>
      <p class="footnote">{{ t('usage.simulation_note') }}</p>
    </template>
  </div>
</template>
