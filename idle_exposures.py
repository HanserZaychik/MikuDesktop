"""Exposure sheets for the four illustrated daytime actions (seconds, key drawing)."""
from bisect import bisect_right
from functools import lru_cache

from idle_choreography import Scene, SKIRT_MARKS


# Zero is the normal, hands-down drawing. Higher numbers index each action's paintings.
SHEETS = {
    Scene.PETAL: ((0., 0), (.62, 1), (1.60, 2), (2.10, 5), (2.68, 3), (2.96, 3),
                  (3.83, 4), (4., 4), (4.48, 6), (4.91, 1), (5.2, 0)),
    Scene.RHYTHM: ((0., 0), (.28, 6), (.56, 5), (.82, 1), (1.16, 2), (1.46, 3), (1.78, 4),
                   (2.13, 3), (2.49, 4), (2.84, 3), (3.22, 2), (3.55, 3),
                   (3.91, 4), (4.22, 5), (4.54, 6), (4.8, 0)),
    Scene.SKIRT: tuple((t,i) for i,t in enumerate(SKIRT_MARKS[:-1])) + ((SKIRT_MARKS[-1],0),),
    Scene.PINWHEEL: ((0., 0), (.68, 1), (1.40, 2), (1.95, 3), (2.42, 4),
                     (2.84, 2), (3.40, 3), (4.27, 4), (4.69, 4), (5.8, 0)),
}
STEPS = 24


def smooth(t):
    t = max(0., min(1., t))
    return t * t * (3. - 2. * t)


@lru_cache(maxsize=4)
def _times(scene):
    return tuple(t for t, _ in SHEETS[scene])


def exposure(scene, elapsed, release=0.):
    """Return along the current arc if it already joins the standing drawing."""
    sheet = SHEETS[scene]
    i = min(len(sheet)-2, max(0, bisect_right(_times(scene), elapsed)-1))
    start, a = sheet[i]
    end, b = sheet[i+1]
    progress = (elapsed-start) / (end-start)
    # The pivot drawings already carry the timing of the step, wrist and hem.
    # Easing again here would stop all three at every exposure boundary.
    t = max(0., min(1., progress)) if scene == Scene.SKIRT else smooth(progress)
    if release > 0.:
        ease = smooth(release)
        if a == 0:
            return a, b, t * (1. - ease)
        if b == 0:
            return a, b, t + (1. - t) * ease
        nearest = a if t < .5 else b
        if release < .27:
            t += ((0. if nearest == a else 1.) - t) * smooth(release / .27)
        else:
            a, b, t = nearest, 0, smooth((release-.27) / .73)
    return a, b, t


def pairs_for(scene):
    poses = [key for _, key in SHEETS[scene]]
    pairs = {(0, key) for key in poses if key}
    pairs.update(tuple(sorted((a, b))) for a, b in zip(poses, poses[1:]) if a != b)
    return sorted(pairs)
