"""向后兼容同对象模块别名（已归位至 miku_render.pajama_rig）。"""
import importlib; import sys
from typing import TYPE_CHECKING
if TYPE_CHECKING: from miku_render.pajama_rig import *  # noqa: F403
sys.modules[__name__] = importlib.import_module("miku_render.pajama_rig")
