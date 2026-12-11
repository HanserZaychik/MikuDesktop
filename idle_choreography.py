"""Authored timing for four small daytime performances, in seconds and rig units."""
import math
from enum import IntEnum


class Scene(IntEnum):
    NONE = 0
    PETAL = 1
    RHYTHM = 2
    SKIRT = 3
    PINWHEEL = 4


SCENES = {"catch_petal": Scene.PETAL, "tap_rhythm": Scene.RHYTHM,
          "skirt_turn": Scene.SKIRT, "blow_pinwheel": Scene.PINWHEEL}
SKIRT_MARKS = (0., .45, .92, 1.30, 1.68, 2.06, 2.48, 2.92, 3.36, 3.76, 4.16)
DURATIONS = {"catch_petal": 5.2, "tap_rhythm": 4.8, "skirt_turn": SKIRT_MARKS[-1], "blow_pinwheel": 5.8}
BEATS = ((.84, -1), (1.29, 1), (1.75, -1), (2.00, -1), (2.56, 1), (3.03, -1), (3.51, 1))


def smooth(x):
    x = min(1., max(0., x))
    return x*x*(3.-2.*x)


def ramp(t, a, b):
    return smooth((t-a)/(b-a))


def phrase(t, enter, up, release, end):
    return ramp(t, enter, up) * (1-ramp(t, release, end))


def skirt_gesture(t):
    lift = phrase(t,.22,1.68,2.04,3.78)
    swing = (-.24*phrase(t,.20,.47,.50,1.10)
             + phrase(t,.78,1.87,2.04,3.02)
             - .31*phrase(t,2.58,3.17,3.23,3.98))
    return lift, swing


def pinwheel_angle(t):
    """Integrated angular velocity of two breaths. Angle stays monotone as the wheel coasts."""
    # Integrals of an ease from zero to one followed by an exponential coast.
    def revolution(start, accelerate, coast, rate):
        u = max(0., t-start)
        q = min(1., u/accelerate)
        distance = accelerate*(q**3-.5*q**4)
        if u > accelerate:
            distance += coast*(-math.expm1(-(u-accelerate)/coast))
        return rate*distance
    return 9. + revolution(1.38,.51,.71,310.) + revolution(2.86,.36,.66,430.)


def author(name, t, envelope, values):
    """Set body offsets and return the engine's left/right sleeve, mouth and two wrist targets."""
    if name == "catch_petal":
        follow = ramp(t,.38,1.78)
        reach = phrase(t,.74,1.88,3.30,4.60)
        receive = phrase(t,1.62,2.29,2.92,3.55)
        goodbye = phrase(t,3.37,3.87,4.14,4.84)
        values.update(gaze_x=(-.58+1.20*follow)*envelope, gaze_y=(-.53+.92*receive-.21*goodbye)*envelope,
                      head_angle=(-3.8+8.7*follow)*envelope, head_x=2.15*reach, head_y=2.7*receive,
                      turn=.35*reach-.17*envelope*(1-follow), body_angle=1.9*reach,
                      bob=-1.1*reach+1.8*receive, eyes=.12*receive)
        return 2.1*receive, 13.2*reach-3.8*receive+2.8*goodbye, .17*reach, -2.*receive, -6.*reach+3.4*goodbye
    if name == "tap_rhythm":
        left = right = rise = 0.
        for beat, side in BEATS:
            press = phrase(t,beat-.14,beat+.04,beat+.05,beat+.25)
            if side < 0:
                left += press
            else:
                right += press
            rise += phrase(t,beat-.29,beat-.10,beat-.09,beat+.03)
        balance = right-left
        ready = phrase(t,.02,.64,3.78,4.58)
        values.update(body_angle=1.85*balance, head_angle=-2.4*ready+3.8*balance,
                      head_y=2.1*(left+right), gaze_x=.42*balance, gaze_y=.39*ready,
                      foot_l=-5.3*left, foot_r=5.3*right, bob=1.1*(left+right)-.88*rise,
                      turn=-.16*ready+.12*balance, eyes=.13*(left+right))
        return -11.1*ready+15.6*left, 10.9*ready-15.9*right, .16*(left+right), 8.2*left-3.*rise, -8.2*right+3.*rise
    if name == "skirt_turn":
        lift, sweep = skirt_gesture(t)
        values.update(body_angle=2.7*sweep, head_y=1.7*lift,
                      foot_l=-5.*sweep, foot_r=4.7*sweep, eyes=.20*lift,
                      bob=1.4*lift-1.15*abs(sweep))
        return 5.4*lift-7.9*sweep, -5.4*lift-7.9*sweep, .10*lift, 5.8*lift-2.8*sweep, -5.8*lift-2.8*sweep
    present = phrase(t,.16,1.17,4.28,5.48)
    breath = phrase(t,1.25,1.65,1.88,2.40) + phrase(t,2.68,3.05,3.35,3.90)
    delight = phrase(t,3.55,3.94,4.35,5.03)
    values.update(body_angle=1.7*present+.75*breath, head_angle=4.4*present+1.9*breath,
                  head_x=1.1*present+1.4*breath, head_y=1.3*breath-.7*delight,
                  gaze_x=.66*present, gaze_y=.06*present, turn=.36*present,
                  eyes=.41*breath+.21*delight, bob=1.4*breath)
    return 4.0*present, 12.8*present, .33*breath+.08*delight, -2.6*present, -4.5*present
