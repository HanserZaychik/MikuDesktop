"""Local comfort gestures. The standing hug and its animation clock stay independent."""
from copy import copy
from dataclasses import replace
import math

from skin_manifest import all_skin_gifts, skin_gift_catalog


GIFTS = skin_gift_catalog("kimono")
PAJAMA_GIFTS = skin_gift_catalog("pajama")
FESTIVAL_GIFTS = {"new_year": "gift_red_envelope", "lantern_festival": "gift_tangyuan",
                  "mid_autumn": "gift_mooncake", "dragon_boat": "gift_zongzi"}
_FESTIVAL_GIFT_NAMES = {
    "gift_red_envelope": "红包",
    "gift_mooncake": "月饼",
    "gift_zongzi": "粽子",
    "gift_halloween_candy": "南瓜糖",
    "gift_tangyuan": "元宵",
}
# 具备独立 512×512 手绘道具贴图（gift_assets/*.png）的礼物集合；
# 睡衣专属礼物（如 gift_rice）由皮肤内置视频动作演出，不走 GiftArt 贴图管线。
ARTWORK_GIFTS = {**GIFTS, **_FESTIVAL_GIFT_NAMES}
GIFT_NAMES = {
    **all_skin_gifts(),
    **GIFTS,
    **PAJAMA_GIFTS,
    **_FESTIVAL_GIFT_NAMES,
}


def _ease(value):
    u = min(1., max(0., value))
    return u*u*(3.-2.*u)


def _envelope(t, begin, up, down, end):
    return _ease((t-begin)/(up-begin)) * _ease((end-t)/(end-down))


def follow_stroke(pose, fraction_x):
    lean = math.tanh(8*fraction_x)
    return replace(pose, head_angle=pose.head_angle+2.5*lean,
                   head_x=pose.head_x+1.6*lean, gaze_x=pose.gaze_x+.12*lean)


class ComfortReaction:
    def __init__(self):
        self.kind = None
        self.start = 0.
        self.waiting_for_hands = False
        self._puppets = {}
        self._gift_stage = None

    def clear_costume_cache(self):
        self._puppets.clear()
        self._gift_stage = None

    def begin(self, kind, now, *, wait_for_hands=False):
        if kind != "soothed" and kind not in GIFT_NAMES:
            raise ValueError(kind)
        self.kind, self.start = kind, now
        self.waiting_for_hands = wait_for_hands

    @property
    def duration(self):
        return 3.6 if self.kind == "soothed" else 5.9

    def pose(self, base, now, *, hands_busy=False):
        if not self.kind:
            return base
        if self.waiting_for_hands:
            self.start = now
            self.waiting_for_hands = hands_busy
            return base
        t = now - self.start
        if t >= self.duration:
            self.kind = None
            return base
        if t <= 0:
            return base
        if self.kind == "soothed":
            relax = _envelope(t, .04, .74, 2.14, 3.6)
            cuddle = _envelope(t, .47, 1.21, 1.94, 3.12)
            return replace(base, head_angle=base.head_angle-7.4*relax+1.5*cuddle,
                           head_x=base.head_x-2.4*relax, head_y=base.head_y+2.9*relax,
                           body_angle=base.body_angle-.85*relax, gaze_x=base.gaze_x-.24*cuddle,
                           gesture_l=base.gesture_l+4.5*relax, gesture_r=base.gesture_r-3.6*relax,
                           blink=max(base.blink, .88*cuddle), touch_smile=max(base.touch_smile, .94*relax),
                           action_mix=max(base.action_mix, relax))
        grip = _envelope(t, .04, .9, 5.03, 5.88)
        show = _envelope(t, .30, 1.09, 4.93, 5.65)
        lift = _envelope(t, .52, 1.66, 4.64, 5.42)
        contact = _envelope(t, 1.81, 2.63, 3.36, 4.12)
        pleased = _envelope(t, 1.70, 2.62, 4.06, 5.52)
        if self.kind == "gift_red_envelope":
            # Take the envelope in both hands, inspect the seal, then bow in thanks.
            bow = _envelope(t, 2.48, 3.09, 3.23, 4.01)
            return replace(base, fufu_show=show, fufu_lift=lift, fufu_nuzzle=contact,
                           fufu_press=.17*contact, fufu_grip=grip, fufu_support=grip,
                           head_y=base.head_y+1.6*lift+6.8*bow, head_angle=base.head_angle-4.2*pleased,
                           bob=base.bob+1.8*bow, gaze_y=base.gaze_y+.64*lift,
                           blink=max(base.blink, .96*bow), touch_smile=max(base.touch_smile, .91*pleased),
                           action_mix=max(base.action_mix, grip))
        eating = self.kind != "gift_leek"
        # Continue chewing as the sweet comes down from her lips.
        tasting = _envelope(t, 2.07, 2.54, 4.34, 4.86) if eating else 0.
        tempo = 6.35 if self.kind == "gift_zongzi" else 8.4
        chew = (.5+.5*math.cos((t-2.60)*tempo))*tasting
        bite = _ease((t-2.65)/.23) if self.kind in ("gift_mooncake", "gift_zongzi", "gift_tangyuan") else 0.
        return replace(base, fufu_show=show, fufu_lift=lift, fufu_nuzzle=contact,
                       fufu_press=contact*.40, fufu_grip=grip, fufu_support=grip,
                       head_angle=base.head_angle+5.9*pleased, head_y=base.head_y+2.4*lift+1.7*chew,
                       head_x=base.head_x+1.7*pleased, body_angle=base.body_angle+.85*pleased,
                       gaze_y=base.gaze_y+.38*lift, blink=max(base.blink, .90*pleased),
                       mouth_open=max(base.mouth_open, .67*chew), tasting=tasting, gift_bite=bite,
                       touch_smile=max(base.touch_smile, .88*pleased),
                       action_mix=max(base.action_mix, grip))

    def renderer(self, base):
        if self.waiting_for_hands or self.kind not in ARTWORK_GIFTS:
            return base
        if self.kind not in self._puppets:
            from gift_art import GiftArt
            # Share immutable textures and mesh caches, but bind a personal
            # hand/prop stage. The normal doll keeps its own daytime fufu.
            puppet = copy(base)
            puppet._fufu_art = GiftArt(base, self.kind, self._gift_stage)
            self._gift_stage = puppet._fufu_art
            self._puppets[self.kind] = puppet
        return self._puppets[self.kind]
