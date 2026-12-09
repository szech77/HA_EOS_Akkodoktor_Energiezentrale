"""A synthetic house for the building estimate; no recorded measurements."""
from math import pi, sin
import random

from custom_components.eos_energiezentrale.energy.heating.room_model import transition

HOUSE = (0.05, 0.8, 6.0, 0.9)


def simulate(days=4, house=HOUSE, noise=0.03, seed=1):
    """Room, outdoor and delivered heat of a house that heats in 45-minute bursts."""
    step = transition(house)
    rng = random.Random(seed)
    room, outdoor, heat = [], [], []
    r = m = 20.5
    for k in range(days * 288):
        o = 2 + 5 * sin(2 * pi * k / 288)
        h = 4000.0 if (k // 9) % 3 == 0 and r < 21.5 else 0.0
        room.append(r + rng.gauss(0, noise))
        outdoor.append(o)
        heat.append(h)
        r, m = (step[0][0] * r + step[0][1] * m + step[0][2] * h + step[0][3] * o,
                step[1][0] * r + step[1][1] * m + step[1][2] * h + step[1][3] * o)
    return room, outdoor, heat
