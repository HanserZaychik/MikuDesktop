"""向后兼容同对象模块别名（已归位至 miku_services.desktop_connection）。"""
import importlib; import sys
from typing import TYPE_CHECKING
if TYPE_CHECKING: from miku_services.desktop_connection import *  # noqa: F403
sys.modules[__name__] = importlib.import_module("miku_services.desktop_connection")
