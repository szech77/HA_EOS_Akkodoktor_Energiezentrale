/** Geometry of the heating curve preview: flow temperature over outdoor temperature. */
import type { HeatCurveResult } from '@/composables/useEOSSetup'

export interface HeatCurveChart {
  width: number
  height: number
  left: number
  right: number
  top: number
  bottom: number
  eos: string
  device: string | null
  xTicks: { x: number; label: number }[]
  yTicks: { y: number; label: number }[]
}

const WIDTH = 360
const HEIGHT = 200
const PAD = { left: 36, right: 8, top: 8, bottom: 24 }

function ticks(low: number, high: number, step: number) {
  const result: number[] = []
  for (let value = Math.ceil(low / step) * step; value <= high; value += step) result.push(value)
  return result
}

export function heatCurveChart(points: HeatCurveResult['points']): HeatCurveChart | null {
  if (points.length < 2) return null
  const outdoor = points.map(row => row.outdoor_c)
  const flows = points.flatMap(row => (row.device_c === undefined ? [row.eos_c] : [row.eos_c, row.device_c]))
  const [x0, x1] = [Math.min(...outdoor), Math.max(...outdoor)]
  const y0 = Math.floor(Math.min(...flows) / 5) * 5
  const y1 = Math.max(y0 + 5, Math.ceil(Math.max(...flows) / 5) * 5)
  // Cold on the left like the manufacturers' diagrams.
  const x = (value: number) => PAD.left + ((value - x0) / (x1 - x0)) * (WIDTH - PAD.left - PAD.right)
  const y = (value: number) => HEIGHT - PAD.bottom - ((value - y0) / (y1 - y0)) * (HEIGHT - PAD.top - PAD.bottom)
  const line = (key: 'eos_c' | 'device_c') => points.map(row => `${x(row.outdoor_c).toFixed(1)},${y(row[key] ?? 0).toFixed(1)}`).join(' ')
  return {
    width: WIDTH, height: HEIGHT, left: PAD.left, right: PAD.right, top: PAD.top, bottom: PAD.bottom,
    eos: line('eos_c'),
    device: points.every(row => row.device_c !== undefined) ? line('device_c') : null,
    xTicks: ticks(x0, x1, 10).map(value => ({ x: x(value), label: value })),
    yTicks: ticks(y0, y1, y1 - y0 > 30 ? 10 : 5).map(value => ({ y: y(value), label: value })),
  }
}
