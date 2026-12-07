"""主控界面可复用组件：步骤面板、任务列表、各配置面板。

由 widgets.py 拆分为包结构，本模块保持原有导入接口不变：
    from .widgets import StepPanel, TaskListWidget, TTSConfigPanel, ...
"""
from .common import (
    EDGE_TTS_VOICES,
    RATE_PRESETS,
    STATUS_COLOR,
    STATUS_TEXT,
    VOLUME_PRESETS,
    _natural_sort_key,
)
from .mixer_panel import MixerConfigPanel
from .step_panel import StepPanel
from .task_list import TaskListWidget
from .toast import ToastPopup
from .tts_panel import ApiConfigDialog, TTSConfigPanel
from .whisper_panel import WhisperConfigPanel

__all__ = [
    "_natural_sort_key",
    "EDGE_TTS_VOICES", "RATE_PRESETS", "VOLUME_PRESETS",
    "STATUS_TEXT", "STATUS_COLOR",
    "StepPanel",
    "TaskListWidget",
    "ToastPopup",
    "TTSConfigPanel", "ApiConfigDialog",
    "MixerConfigPanel",
    "WhisperConfigPanel",
]
