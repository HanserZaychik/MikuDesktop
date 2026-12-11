"""居家睡衣皮肤旧版分层骨骼道具动作回退绘制兼容门面（按需惰性加载）。

具体绘制与 JSON 配置加载已拆入 `miku_render.pajama_props.*` 与
`assets/skins/pajama/rig/fallback_props.json`；本模块保持根目录门面兼容，
且绝不在 `pajama_rig` 冷启动时被预导入。
"""
from __future__ import annotations

from miku_render.pajama_props.action_daily import (
    _paint_eating_steam_and_sparkles,
    render_eating,
    render_pet_cat,
)
from miku_render.pajama_props.action_music import (
    _paint_dj_deck,
    _paint_dj_live_notes,
    _paint_dj_scratch_ik,
    render_dj,
    render_maracas,
    render_singing,
    render_tambourine,
)
from miku_render.pajama_props.action_sports import (
    _paint_boxing_arm_cel,
    _paint_gaming_arms_pad,
    _paint_gaming_body,
    render_baseball,
    render_boxing,
    render_gaming,
)
from miku_render.pajama_props.common import (
    DJ_DECK_RECT,
    _paint_arm_cel,
    _paint_collar_clipped,
    _paint_hearts,
    init_baseball_cels,
    init_boxing_arm_cels,
    init_dj_arm_cels,
    init_eating_arm_cels,
    init_maracas_cels,
    init_pet_cat_cels,
    init_singing_arm_cels,
    init_tambourine_cels,
    make_baseball_springs,
    make_boxing_springs,
    make_dj_springs,
    make_eating_springs,
    make_gaming_springs,
    make_maracas_springs,
    make_pet_cat_springs,
    make_singing_springs,
    make_tambourine_springs,
)
