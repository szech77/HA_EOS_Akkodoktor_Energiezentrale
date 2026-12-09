import { describe, expect, it } from 'vitest'
import { heatCurveChart } from '@/utils/heatCurveChart'

describe('heating curve chart', () => {
  it('draws cold on the left and hot flow at the top', () => {
    const chart = heatCurveChart([{ outdoor_c: -20, eos_c: 55, device_c: 57 }, { outdoor_c: 20, eos_c: 25, device_c: 25 }])!
    const [cold, warm] = chart.eos.split(' ').map(point => point.split(',').map(Number))
    expect(cold![0]).toBeLessThan(warm![0]!)
    expect(cold![1]).toBeLessThan(warm![1]!)
    expect(chart.device).not.toBeNull()
    expect(chart.xTicks.map(tick => tick.label)).toEqual([-20, -10, 0, 10, 20])
    expect(chart.yTicks.map(tick => tick.label)).toEqual([30, 40, 50, 60])
  })

  it('shows only the EOS line without controller values and nothing without a range', () => {
    expect(heatCurveChart([{ outdoor_c: -10, eos_c: 40 }, { outdoor_c: 15, eos_c: 40 }])!.device).toBeNull()
    expect(heatCurveChart([{ outdoor_c: 0, eos_c: 40 }])).toBeNull()
  })
})
