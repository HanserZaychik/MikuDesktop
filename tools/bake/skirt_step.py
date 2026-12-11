"""Contact timing and secondary motion for Miku's small pivot to her right."""
from bisect import bisect_right
from functools import lru_cache
import math
from typing import NamedTuple

from idle_choreography import SKIRT_MARKS, phrase, ramp, smooth


class Foot(NamedTuple):
    x: float = 0.
    y: float = 0.
    yaw: float = 0.       # Drawing angle, from front to three-quarter.
    heel: float = 0.      # Rise over the ball of the foot, independently of travel.


class Drawing(NamedTuple):
    weight: float
    dip: float
    turn: float
    lean: float
    lift: float
    trail: float
    hair: float
    eyelid: float
    left: Foot
    right: Foot


@lru_cache(maxsize=16)
def _tangents(keys):
    rates = [(y2-y1)/(t2-t1) for (t1,y1),(t2,y2) in zip(keys,keys[1:])]
    # Monotone cubic through each run; a genuine change of direction has zero velocity.
    interior = [2*l*r/(l+r) if l*r>0 else 0. for l,r in zip(rates,rates[1:])]
    return (0.,*interior,0.)


def curve(t, keys):
    i = bisect_right(keys,(t,math.inf))-1
    if i < 0:
        return keys[0][1]
    if i >= len(keys)-1:
        return keys[-1][1]
    x,y = keys[i]
    end,z = keys[i+1]
    h = end-x
    u = (t-x)/h
    slopes = _tangents(keys)
    return y+(z-y)*u*u*(3.-2.*u)+h*u*(1.-u)*((1.-u)*slopes[i]-u*slopes[i+1])


def arch(t, start, end):
    if not start < t < end:
        return 0.
    return math.sin(math.pi*(t-start)/(end-start))**2


def at(t):
    right_out = ramp(t,.63,1.14)
    right_in = ramp(t,3.04,3.53)
    right = Foot(20.*(right_out-right_in),
                 -15.*arch(t,.48,1.28)-11.*arch(t,2.89,3.68),
                 .79*phrase(t,.55,1.19,3.03,3.62)+.15*arch(t,1.36,2.53),
                 .68*arch(t,.34,.97)+.50*arch(t,1.34,2.23)+.40*arch(t,2.75,3.33))
    # Brush the free toe behind the supporting shoe, then return via a lower
    # arc. The right forefoot bears weight throughout this entire flourish.
    left = Foot(27.*phrase(t,1.46,2.11,2.20,2.69),
                -17.*arch(t,1.30,2.86)-4.*arch(t,1.36,1.98),
                .88*phrase(t,1.38,2.03,2.32,2.82),
                .83*arch(t,1.14,2.40))
    return Drawing(
        curve(t,((0.,0.),(.45,-9.),(.77,-8.),(1.27,5.),(1.72,23.),(2.10,26.),
                 (2.54,16.),(2.90,2.),(3.24,-5.),(3.67,-1.8),(4.10,0.))),
        curve(t,((0.,0.),(.40,3.4),(.84,-2.),(1.22,2.),(1.63,-1.3),
                 (2.08,-2.8),(2.66,1.7),(3.18,-.9),(3.61,1.2),(4.12,0.))),
        curve(t,((0.,0.),(.40,-.16),(.83,.13),(1.33,.72),(1.77,1.),
                 (2.06,.95),(2.48,.53),(2.98,.04),(3.32,-.11),(3.94,0.))),
        curve(t,((0.,0.),(.40,-2.1),(1.06,.1),(1.71,2.4),(2.23,.7),
                 (2.82,-1.4),(3.46,-.6),(4.06,0.))),
        curve(t,((0.,0.),(.49,.06),(1.05,.27),(1.61,.70),(1.96,1.),
                 (2.34,.85),(2.83,.46),(3.23,.24),(3.70,.09),(4.16,0.))),
        curve(t,((0.,0.),(.62,.10),(1.04,-.25),(1.65,-.89),(1.99,-1.),
                 (2.41,-.47),(2.90,.41),(3.25,.53),(3.67,.09),(4.16,0.))),
        curve(t,((0.,0.),(.60,.08),(1.06,-.31),(1.54,-.74),(1.88,-.94),
                 (2.28,-.66),(2.81,.11),(3.22,.47),(3.65,.16),(4.16,0.))),
        phrase(t,2.34,2.42,2.44,2.56), left, right)


KEYS = tuple(at(t) for t in SKIRT_MARKS[:-1])


def sample(a, b, t):
    if a == b:
        return KEYS[a]
    last = len(KEYS)-1
    if abs(a-b)==1 or {a,b}=={0,last}:
        start,end = SKIRT_MARKS[a],SKIRT_MARKS[b]
        if {a,b} == {0,last}:
            if a == 0:
                start = SKIRT_MARKS[-1]
            else:
                end = SKIRT_MARKS[-1]
        return at(start+(end-start)*t)
    # Interruption books may join any marked drawing to rest. Recover the
    # raised foot first and keep the other ball planted until it can lift.
    key,release = (b,1.-t) if a==0 else (a,t)
    d = KEYS[key]
    w = 1.-smooth(release)
    first_left = d.left.y < d.right.y
    def recovering(foot, first):
        u = ramp(release,0.,.54) if first else ramp(release,.54,1.)
        return Foot(foot.x*(1.-smooth(u)),foot.y*(1.-u)-min(10.,abs(foot.x)*.45)*arch(u,0.,1.),
                    foot.yaw*(1.-u),foot.heel*(1.-u))
    return Drawing(*(v*w for v in d[:-2]),recovering(d.left,first_left),
                   recovering(d.right,not first_left))
