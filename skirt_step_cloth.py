# -*- coding: utf-8 -*-
"""离线烘焙模块根路径兼容别名（主实现已迁入 tools/bake/skirt_step_cloth.py）。"""
import sys as _sys

from tools.bake import skirt_step_cloth as _impl

_sys.modules[__name__] = _impl
