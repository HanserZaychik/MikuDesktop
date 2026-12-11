"""向后兼容同对象模块别名（已归位至 miku_services.voice_local_supervisor）。"""
import importlib; import sys
from typing import TYPE_CHECKING
if TYPE_CHECKING: from miku_services.voice_local_supervisor import *  # noqa: F403
sys.modules[__name__] = importlib.import_module("miku_services.voice_local_supervisor")
