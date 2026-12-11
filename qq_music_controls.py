"""向后兼容同对象模块别名（已归位至 miku_services.qq_music_controls）。"""
import importlib; import sys
from typing import TYPE_CHECKING
if TYPE_CHECKING: from miku_services.qq_music_controls import *  # noqa: F403
sys.modules[__name__] = importlib.import_module("miku_services.qq_music_controls")
