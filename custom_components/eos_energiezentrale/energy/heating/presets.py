"""Heat pump models from manufacturer documents, sent to EOS as a custom heat pump profile.

Every value comes from the named document. EOS 0.4.0rc4 plans a heat pump only where the COP
and capacity maps enclose each operating point: two flow levels around the flow of the heating
curve, each with points on both sides of the outdoor temperature (``_map_value``; planning does
not accept clamped ratings). Sparse rated points therefore do not suffice.

For the Wolf CHA, the maps are a grid:

- Capacity: the minimum and maximum curves of the diagrams "Heizleistung bei Vorlauf" for
  25/35/45/55/65 °C flow, taken from the vector paths of the PDF and rounded to 0.1 kW.
- COP: the part-load COPd of the ErP data (EN 14825, average climate) at Tj = −10/−7/+2/+7/+12 °C
  for the low (35 °C) and medium (55 °C) temperature application. EN 14825 fixes their flow
  temperatures (variable outlet: 34/30/27/24 °C and 52/42/36/30 °C; at TOL = −10 °C extrapolated
  as the standard prescribes, 35.3 and 55.3 °C). Between the two points of a Tj the Carnot
  efficiency COP·(flow − outdoor)/(flow + 273.15) is interpolated along the flow and held beyond
  them; below −10 °C the efficiency of −10 °C is held, above +12 °C the COP of +12 °C.

Other models keep the rated points. A flow temperature with a single point is only used where
that bound is conservative: at the coldest documented outdoor temperature. Electrical power at a
rated point is heating capacity divided by its COP.

EOS profile format: Akkudoktor-EOS 0.4.0rc4, ``HeatPumpProfile`` (devices/heatpump.py).
"""
from dataclasses import dataclass

WOLF_MANUAL = {
    'document': 'WOLF Monoblock-Luft/Wasser-Wärmepumpe CHA-07/400V, CHA-10/400V, '
                'Betriebsanleitung für die Fachkraft',
    'version': '3066072_201912',
    'pages': 'Technische Daten S. 99-100; Heizleistung bei Vorlauf S. 120-121; '
             'Technische Parameter nach (EU) Nr. 813/2013 S. 127',
}

# Abb. 17.14, S. 120: (outdoor °C, minimum kW, maximum kW) per flow °C.
WOLF_CHA07_DIAGRAM = {
    25: ((-20, 1.9, 5.0), (-15, 1.8, 5.7), (-10, 1.6, 6.7), (-7, 1.7, 6.9), (-5, 1.8, 7.0), (0, 2.3, 7.1), (2, 2.4, 7.1), (5, 2.5, 7.0), (7, 2.5, 7.0), (10, 2.5, 7.0), (15, 2.3, 7.1), (20, 2.2, 7.1), (25, 2.2, 7.0), (30, 2.2, 6.9), (35, 2.2, 6.9)),
    35: ((-20, 3.0, 4.5), (-15, 2.8, 5.5), (-10, 2.5, 6.5), (-7, 2.5, 6.8), (-5, 2.4, 7.0), (0, 2.3, 6.9), (2, 2.3, 6.9), (5, 2.3, 7.0), (7, 2.3, 7.0), (10, 2.3, 6.9), (15, 2.4, 6.9), (20, 2.6, 6.9), (25, 2.8, 6.9), (30, 2.9, 7.0), (35, 3.1, 7.0)),
    45: ((-20, 3.6, 4.7), (-15, 3.2, 5.4), (-10, 2.8, 6.3), (-7, 2.6, 6.7), (-5, 2.5, 6.9), (0, 2.2, 7.1), (2, 2.0, 7.2), (5, 1.9, 7.1), (7, 1.8, 7.0), (10, 2.2, 7.1), (15, 2.2, 7.1), (20, 2.3, 7.0), (25, 2.7, 7.0), (30, 3.1, 7.0), (35, 3.2, 7.0)),
    55: ((-20, 3.4, 4.5), (-15, 3.1, 5.3), (-10, 2.9, 6.1), (-7, 2.7, 6.4), (-5, 2.6, 6.6), (0, 2.4, 7.0), (2, 2.3, 7.1), (5, 2.1, 7.2), (7, 2.1, 7.1), (10, 2.2, 7.2), (15, 2.1, 7.2), (20, 2.1, 7.2), (25, 2.5, 7.2), (30, 2.9, 7.1), (35, 3.0, 7.1)),
    65: ((-10, 2.4, 5.1), (-7, 2.3, 5.5), (-5, 2.3, 5.8), (0, 2.4, 6.8), (2, 2.4, 7.0), (5, 2.2, 7.1), (7, 2.0, 7.0), (10, 2.0, 7.1), (15, 1.8, 7.0), (20, 1.8, 7.0), (25, 2.2, 7.0), (30, 2.5, 7.1), (35, 2.7, 7.1)),
}
# Abb. 17.15, S. 121: (outdoor °C, minimum kW, maximum kW) per flow °C.
WOLF_CHA10_DIAGRAM = {
    25: ((-20, 1.7, 6.3), (-15, 1.8, 8.0), (-10, 2.0, 9.5), (-7, 2.3, 9.9), (-5, 2.4, 10.1), (0, 3.0, 9.9), (2, 3.2, 9.9), (5, 3.5, 9.9), (7, 3.7, 10.0), (10, 3.7, 9.9), (15, 3.7, 10.0), (20, 3.7, 10.0), (25, 3.5, 10.0), (30, 3.7, 9.9), (35, 4.9, 10.0)),
    35: ((-20, 1.8, 6.3), (-15, 1.7, 7.8), (-10, 2.0, 9.4), (-7, 2.2, 9.8), (-5, 2.3, 10.1), (0, 2.8, 9.9), (2, 3.0, 10.0), (5, 3.3, 10.0), (7, 3.5, 10.1), (10, 3.7, 10.0), (15, 4.1, 10.1), (20, 4.4, 10.1), (25, 4.6, 10.1), (30, 4.6, 10.1), (35, 4.6, 10.1)),
    45: ((-20, 2.4, 6.8), (-15, 2.3, 7.7), (-10, 2.3, 9.0), (-7, 2.4, 9.4), (-5, 2.4, 9.7), (0, 2.7, 10.1), (2, 2.8, 10.2), (5, 3.1, 10.1), (7, 3.3, 10.0), (10, 3.5, 10.1), (15, 3.8, 10.0), (20, 4.1, 9.9), (25, 4.4, 10.0), (30, 4.7, 10.1), (35, 5.0, 10.1)),
    55: ((-20, 4.7, 6.0), (-15, 2.8, 7.1), (-10, 2.4, 8.3), (-7, 2.4, 8.8), (-5, 2.3, 9.1), (0, 2.5, 9.7), (2, 2.6, 9.9), (5, 2.7, 10.0), (7, 2.9, 10.0), (10, 3.2, 10.0), (15, 3.4, 9.9), (20, 3.7, 9.9), (25, 4.0, 10.0), (30, 4.2, 10.0), (35, 4.5, 10.0)),
    65: ((-15, 5.3, 6.7), (-10, 3.5, 7.5), (-7, 3.0, 8.1), (-5, 2.6, 8.5), (0, 2.4, 9.7), (2, 2.3, 9.9), (5, 2.4, 10.2), (7, 2.7, 10.0), (10, 2.8, 10.1), (15, 3.1, 10.1), (20, 3.4, 10.1), (25, 3.5, 10.1), (30, 3.6, 10.1), (35, 4.0, 10.1)),
}
# Technische Parameter nach (EU) Nr. 813/2013, S. 127: (Tj °C, flow °C, COPd); flow per EN 14825.
WOLF_CHA07_COPD = ((-10, 35.3, 2.55), (-7, 34, 2.95), (2, 30, 5.08), (7, 27, 6.27), (12, 24, 6.85),
                   (-10, 55.3, 1.86), (-7, 52, 2.22), (2, 42, 3.68), (7, 36, 5.11), (12, 30, 6.01))
WOLF_CHA10_COPD = ((-10, 35.3, 2.52), (-7, 34, 2.92), (2, 30, 4.69), (7, 27, 6.89), (12, 24, 7.43),
                   (-10, 55.3, 1.75), (-7, 52, 2.09), (2, 42, 3.45), (7, 36, 5.07), (12, 30, 6.60))
GRID_FLOWS = tuple(range(25, 66, 5))  # 5 K steps keep EOS linear interpolation within 3 % of COPd.
GRID_OUTDOOR = (-20, -15, -10, -7, 2, 7, 12, 35)
KELVIN = 273.15
LAMBDA_2026 = {
    'document': 'LAMBDA Wärmepumpen, Technisches Datenblatt EU-L Serie',
    'version': '2026/4',
    'pages': 'Technisches Datenblatt S. 3-4; Effizienzkennwerte nach EN14511 S. 7',
    'url': 'https://www.lambda-wp.com/fileadmin/userdaten/docs/downloads/eu-l_serie/DE_TEC-Datenblatt_EU35L_.pdf',
}
LAMBDA_2024 = {
    'document': 'LAMBDA Wärmepumpen, Technisches Datenblatt EU08L, EU13L, EU15L, EU20L',
    'version': 'ohne Versionsangabe, PDF vom 08.01.2024',
    'pages': 'Datenblatt S. 1 und 3',
    'url': 'https://www.lambda-wp.com/fileadmin/userdaten/bilder/news/EU20L-Technisches-Datenblatt.pdf',
}


@dataclass(frozen=True)
class Model:
    """One heat pump: rated points, capacity ranges and limits from one document.

    ``rated`` rows are (outdoor °C, flow °C, heating capacity kW, COP, rating basis);
    ``ranges`` rows are (outdoor °C, flow °C, minimum kW, maximum kW).
    """

    label: str
    manufacturer: str
    source: dict
    rated: tuple
    ranges: tuple
    max_electric_kw: float
    standby_w: float | None
    outdoor_c: tuple
    flow_c: tuple
    # Grid of the maps (Wolf): COPd rows (Tj, flow, COPd) and capacity curves per flow.
    copd: tuple = ()
    diagram: dict | None = None


EN14511 = 'EN 14511'
EN14825_TOL = 'EN 14825 Tj=TOL'

MODELS = {
    'wolf_cha07': Model(
        'Wolf CHA-07/400V', 'Wolf', WOLF_MANUAL,
        rated=((-7, 35, 5.88, 2.73, EN14511), (2, 35, 5.15, 4.54, EN14511), (7, 35, 4.50, 5.47, EN14511),
               (10, 35, 2.97, 5.88, EN14511),
               # Medium temperature application at the operating limit: the only point at 55 °C flow.
               (-10, 55, 5.9, 1.86, EN14825_TOL)),
        ranges=((-7, 35, 1.6, 6.8), (2, 35, 1.9, 7.0), (7, 35, 2.2, 7.0)),
        max_electric_kw=4.8, standby_w=13, outdoor_c=(-22, 40), flow_c=(20, 70),
        copd=WOLF_CHA07_COPD, diagram=WOLF_CHA07_DIAGRAM),
    'wolf_cha10': Model(
        'Wolf CHA-10/400V', 'Wolf', WOLF_MANUAL,
        rated=((-7, 35, 7.95, 2.88, EN14511), (2, 35, 5.75, 4.65, EN14511), (7, 35, 4.10, 5.72, EN14511),
               (10, 35, 3.75, 6.05, EN14511),
               (-10, 55, 7.4, 1.75, EN14825_TOL)),
        ranges=((-7, 35, 2.2, 9.8), (2, 35, 3.0, 10.0), (7, 35, 3.5, 10.0)),
        max_electric_kw=5.75, standby_w=13, outdoor_c=(-22, 40), flow_c=(20, 70),
        copd=WOLF_CHA10_COPD, diagram=WOLF_CHA10_DIAGRAM),
    'lambda_eu08l': Model(
        'Lambda EU08L', 'Lambda', LAMBDA_2024,
        rated=((7, 35, 4.1, 5.77, EN14511), (2, 35, 8.2, 5.19, EN14511), (-7, 35, 8.4, 3.79, EN14511),
               (-15, 35, 6.7, 3.02, EN14511), (7, 45, 4.6, 4.46, EN14511), (7, 55, 4.4, 3.55, EN14511),
               (-7, 55, 8.1, 2.55, EN14511)),
        ranges=((7, 35, 2.2, 10.9), (2, 35, 2.0, 10.3), (-7, 35, 2.1, 8.4), (-7, 55, 2.1, 8.1)),
        max_electric_kw=3.7, standby_w=None, outdoor_c=(-22, 40), flow_c=(12, 70)),
    'lambda_eu10l': Model(
        'Lambda EU10L', 'Lambda', LAMBDA_2026,
        rated=((7, 35, 3.6, 6.02, EN14511), (2, 35, 5.6, 5.21, EN14511), (-7, 35, 9.7, 3.68, EN14511),
               (-15, 35, 7.8, 2.82, EN14511), (7, 45, 6.5, 4.76, EN14511), (7, 55, 4.7, 3.68, EN14511),
               (-7, 55, 9.4, 2.42, EN14511)),
        ranges=((7, 35, 2.1, 13.7), (2, 35, 1.7, 10.9), (-7, 35, 1.3, 9.2), (-7, 55, 1.1, 8.5)),
        max_electric_kw=4.9, standby_w=7, outdoor_c=(-22, 40), flow_c=(12, 70)),
    'lambda_eu13l': Model(
        'Lambda EU13L', 'Lambda', LAMBDA_2026,
        rated=((7, 35, 5.2, 6.04, EN14511), (2, 35, 8.3, 5.22, EN14511), (-7, 35, 13.0, 3.70, EN14511),
               (-15, 35, 10.8, 3.05, EN14511), (7, 45, 5.2, 4.61, EN14511), (7, 55, 5.4, 3.77, EN14511),
               (-7, 55, 12.4, 2.62, EN14511)),
        ranges=((7, 35, 3.3, 16.8), (2, 35, 2.9, 13.5), (-7, 35, 3.3, 12.9), (-7, 55, 3.3, 12.4)),
        max_electric_kw=5.3, standby_w=7, outdoor_c=(-22, 40), flow_c=(12, 70)),
    'lambda_eu15l': Model(
        'Lambda EU15L', 'Lambda', LAMBDA_2026,
        rated=((7, 35, 6.0, 5.89, EN14511), (2, 35, 10.1, 5.11, EN14511), (-7, 35, 14.9, 3.83, EN14511),
               (-15, 35, 15.0, 3.19, EN14511), (7, 45, 6.3, 4.47, EN14511), (7, 55, 6.1, 3.47, EN14511),
               (-7, 55, 14.8, 2.71, EN14511)),
        ranges=((7, 35, 5.1, 20.4), (2, 35, 4.5, 15.7), (-7, 35, 3.9, 15.3), (-7, 55, 3.7, 15.1)),
        max_electric_kw=5.7, standby_w=7, outdoor_c=(-22, 40), flow_c=(12, 70)),
    'lambda_eu20l': Model(
        'Lambda EU20L', 'Lambda', LAMBDA_2026,
        rated=((7, 35, 10.1, 5.74, EN14511), (2, 35, 12.0, 5.04, EN14511), (-7, 35, 20.0, 3.70, EN14511),
               (-15, 35, 17.9, 3.10, EN14511), (7, 45, 10.6, 4.56, EN14511), (7, 55, 12.1, 3.69, EN14511),
               (-7, 55, 21.0, 2.62, EN14511)),
        ranges=((7, 35, 6.7, 28.3), (2, 35, 5.6, 25.1), (-7, 35, 4.6, 20.8), (-7, 55, 4.6, 20.1)),
        max_electric_kw=10.0, standby_w=7, outdoor_c=(-22, 40), flow_c=(12, 70)),
    'lambda_eu35l': Model(
        'Lambda EU35L', 'Lambda', LAMBDA_2026,
        rated=((7, 35, 12.1, 6.01, EN14511), (2, 35, 18.0, 5.21, EN14511), (-7, 35, 32.0, 3.53, EN14511),
               (-15, 35, 28.5, 2.87, EN14511), (7, 45, 20.5, 4.67, EN14511), (7, 55, 15.1, 3.86, EN14511),
               (-7, 55, 32.0, 2.59, EN14511)),
        ranges=((7, 35, 8.5, 40.0), (2, 35, 7.0, 37.7), (-7, 35, 6.1, 34.1), (-7, 55, 6.2, 33.4)),
        max_electric_kw=18.8, standby_w=7, outdoor_c=(-22, 40), flow_c=(12, 70)),
}


def usable(points):
    """Points of the flow temperatures EOS can interpolate without overstating performance.

    ``points`` are (outdoor, flow, value) rows. A flow temperature with one point only stays
    when that point lies at the coldest outdoor temperature of the whole map.
    """
    coldest = min(outdoor for outdoor, _, _ in points)
    by_flow = {}
    for row in points:
        by_flow.setdefault(row[1], []).append(row)
    return [row for rows in by_flow.values() if len(rows) > 1 or rows[0][0] <= coldest for row in rows]


def _between(rows, x):
    """Linear interpolation in sorted (x, y) rows, holding the end values."""
    if x <= rows[0][0]:
        return rows[0][1]
    if x >= rows[-1][0]:
        return rows[-1][1]
    for (x0, y0), (x1, y1) in zip(rows, rows[1:]):
        if x0 <= x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    raise ValueError(x)


def efficiency(cop, outdoor, flow):
    """Carnot efficiency (Gütegrad) of a COP between outdoor air and flow."""
    return cop * (flow - outdoor) / (flow + KELVIN)


def cop_grid(copd):
    """COP rows (outdoor, flow, COP) on ``GRID_OUTDOOR`` × ``GRID_FLOWS`` from EN 14825 COPd."""
    by_tj = {}
    for tj, flow, value in copd:
        by_tj.setdefault(tj, []).append((flow, efficiency(value, tj, flow)))
    tjs = sorted(by_tj)

    def eta(outdoor, flow):
        return _between([(tj, _between(sorted(by_tj[tj]), flow)) for tj in tjs], outdoor)
    rows = []
    for outdoor in GRID_OUTDOOR:
        for flow in GRID_FLOWS:
            if outdoor > tjs[-1]:
                # Small temperature lifts would inflate a Carnot value; the warmest COP is held.
                value = eta(tjs[-1], flow) * (flow + KELVIN) / (flow - tjs[-1])
            else:
                value = eta(outdoor, flow) * (flow + KELVIN) / (flow - outdoor)
            rows.append((outdoor, flow, round(value, 2)))
    return rows


def capacity_grid(diagram):
    """(outdoor, flow, minimum kW, maximum kW) rows of the capacity curves."""
    return [(outdoor, flow, low, high) for flow, rows in sorted(diagram.items()) for outdoor, low, high in rows]


def profile(key):
    """The EOS ``HeatPumpProfile`` of one model, or KeyError for an unknown model."""
    model = MODELS[key]
    if model.copd and model.diagram:
        cop = cop_grid(model.copd)
        capacity = capacity_grid(model.diagram)
        maximum = [(outdoor, flow, high) for outdoor, flow, _, high in capacity]
        minimum = [(outdoor, flow, low) for outdoor, flow, low, _ in capacity]
        assumptions = [
            'COP: EN 14825 COPd (average climate) at the standard flow temperatures; Carnot '
            'efficiency interpolated along the flow and held beyond; COP held above +12 °C.',
            'Capacity: minimum and maximum curves of the manufacturer diagrams, rounded to 0.1 kW.',
            'Constant COP across modulation.',
        ]
        defrost = True  # EN 14825 part-load tests include defrost cycles.
    else:
        cop = usable([(outdoor, flow, value) for outdoor, flow, _, value, _ in model.rated])
        maximum = usable([(outdoor, flow, high) for outdoor, flow, _, high in model.ranges])
        minimum = usable([(outdoor, flow, low) for outdoor, flow, low, _ in model.ranges])
        assumptions = [
            'COP and capacity per flow temperature as rated; constant COP across modulation.',
            'A flow temperature with a single rated point is only used at the coldest outdoor temperature.',
        ]
        defrost = None
    source = model.source
    return {
        'profile_id': key,
        'heat_pump_type': 'air_to_water',
        'cop_points': [{'outdoor_temperature_c': o, 'delivery_temperature_c': f, 'cop': v} for o, f, v in cop],
        'thermal_max_points': [{'outdoor_temperature_c': o, 'delivery_temperature_c': f, 'thermal_power_w': v * 1000}
                               for o, f, v in maximum],
        'thermal_min_points': [{'outdoor_temperature_c': o, 'delivery_temperature_c': f, 'thermal_power_w': v * 1000}
                               for o, f, v in minimum],
        'cop_includes_defrost': defrost,
        'minimum_operating_outdoor_temperature_c': model.outdoor_c[0],
        'maximum_operating_outdoor_temperature_c': model.outdoor_c[1],
        'provenance': {
            'source': f"{source['document']}, {source['version']}, {source['pages']}",
            'quality': 'manufacturer_documented',
            'electric_power_basis': 'unspecified',
            'assumptions': assumptions,
        },
    }


def catalogue():
    """Models for the setup wizard: label, limits, suggested powers and rated points with input power."""
    return [{
        'key': key, 'label': model.label, 'manufacturer': model.manufacturer,
        'max_electric_power_w': round(model.max_electric_kw * 1000),
        'standby_power_w': model.standby_w,
        'outdoor_c': list(model.outdoor_c), 'flow_c': list(model.flow_c),
        'source': {key: value for key, value in model.source.items()},
        'rated': [{'outdoor_c': outdoor, 'flow_c': flow, 'heat_w': round(heat * 1000), 'cop': cop,
                   'electric_w': round(heat * 1000 / cop), 'basis': basis}
                  for outdoor, flow, heat, cop, basis in model.rated],
    } for key, model in MODELS.items()]
