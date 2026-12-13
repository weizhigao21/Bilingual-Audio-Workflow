"""混音工具库。

由 audio_utils.py 拆分为包结构，本模块保持原有导入接口不变：
    from .audio_utils import get_mix_audio_files, mix_with_numpy, ...
"""
from .common import HAS_NUMPY, _get_pan_detect_executor, logger, np
from .detection import (
    _detect_voice_channel_from_samples,
    detect_angles_parallel,
    detect_voice_channel,
    detect_voice_onset,
    find_nearest_onset,
)
from .ffmpeg_utils import (
    _run_ffmpeg,
    export_audio_ffmpeg,
    extract_audio_from_video,
    replace_audio_in_video,
    resample_audio,
)
from .mix_files import (
    _mix_files_cache,
    clear_mix_cache,
    get_mix_audio_files,
    parse_filename,
)
from .mixing import mix_with_numpy
from .panning import (
    CENTER_BIAS_CHOICES,
    CENTER_BIAS_LABELS,
    CENTER_BIAS_MAX,
    CENTER_BIAS_MIN,
    SEPARATION_MAX,
    angles_from_config,
    center_bias_label,
    config_from_legacy,
    describe,
    params_from_config,
)
from .rms import (
    _mono_float_from_frames,
    compute_rms_db,
    compute_rms_envelope,
    interpolate_envelope,
)
from .spatial import is_active as spatial_active
from .spatial import params_from_config as spatial_params
from .spatial import resolve_center_angle

__all__ = [
    "HAS_NUMPY", "np", "logger", "_get_pan_detect_executor",
    "_mix_files_cache", "parse_filename", "get_mix_audio_files", "clear_mix_cache",
    "_detect_voice_channel_from_samples", "detect_voice_channel",
    "detect_voice_onset", "find_nearest_onset", "detect_angles_parallel",
    "CENTER_BIAS_CHOICES", "CENTER_BIAS_LABELS",
    "CENTER_BIAS_MAX", "CENTER_BIAS_MIN",
    "SEPARATION_MAX", "angles_from_config", "center_bias_label",
    "config_from_legacy", "describe", "params_from_config",
    "compute_rms_db", "_mono_float_from_frames",
    "compute_rms_envelope", "interpolate_envelope",
    "mix_with_numpy",
    "spatial_active", "spatial_params", "resolve_center_angle",
    "extract_audio_from_video",
    "export_audio_ffmpeg", "resample_audio",
    "replace_audio_in_video", "_run_ffmpeg",
]
