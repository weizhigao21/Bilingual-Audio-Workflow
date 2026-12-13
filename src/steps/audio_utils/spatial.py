"""实验性三维声像：用「左右 / 前后 / 高度」三个维度摆放配音。

这不是 HRTF 双耳渲染——没有头相关脉冲响应、没有房间声学模型。它只做三件在
立体声里**稳定可闻**的事：

1. **左右**：等功率声像（沿用现有 cos/sin 公式），再加最多 0.6ms 的对侧延迟，
   让声音有"贴到某一边耳朵"的感觉（Haas 效应）。
2. **前后**：后方 = 高频衰减（越后越闷）+ 轻微降电平；前方 = 高频略微提亮。
   人耳判断前后本来靠耳廓的频谱染色，这里用一个一阶倾斜近似它。
3. **高度**：在 6kHz 以上做 ±5dB 的倾斜，偏上更亮、偏下更暗。

另外还有一个"居中声源"开关：检测判为居中/判不出左右时，可以选择沿用声道
检测的居中角度（默认）、强制放到正中，或单独偏左/偏右若干度。

所有滤波都是一阶低通（短 FIR 卷积），单个片段毫秒级。中性参数（x=y=z=room=0）
时**不进入任何滤波分支**，输出与原有声像逐样本一致。
"""
import math

import numpy as np

# x=±1 时相对原有角度的最大偏移（度）。60° 足以从"正中"跨到"明显偏一侧"，
# 又不会把原有的人声定位检测结果整个推翻。
MAX_AZIMUTH_OFFSET = 60.0
# 对侧最大延迟（毫秒）。超过 1ms 会被听成回声而不是定位。
MAX_ITD_MS = 0.6
# 后方最大降幅 / 前方最大提升（dB）
BACK_LEVEL_DB = 1.5
FRONT_LEVEL_DB = 0.8

DEFAULT = {"enabled": False, "x": 0.0, "y": 0.0, "z": 0.0, "room": 0.0,
           "mode": "expand", "center": "follow", "center_deg": 0.0}
# 检测判为居中（或判不出左右）时的落点：
# - ``follow``——沿用声道检测的「原音居中时」角度（旧行为，默认）；
# - ``center``——强制放到正中（90°），不再吃居中偏置；
# - ``bias``——按 ``center_deg`` 单独偏左/偏右（负=偏左、正=偏右）。
CENTER_MODES = ("follow", "center", "bias")
# 偏移语义：
# - ``expand``（默认）——x>0 永远把配音推离中轴（更贴耳），x<0 拉回中间；
#   方向由基础角度决定，所以"声道检测"给出的左/右不会和手动偏移打架。
# - ``absolute``——x>0 永远向右、x<0 永远向左，旧版行为。
MODES = ("expand", "absolute")

_LOWPASS_KERNELS = {}


def params_from_config(cfg):
    """从混音配置里取出三维声像参数；非法值一律夹到安全范围。

    ``cfg`` 既可以是整个混音配置（含 ``"spatial"`` 子字典），也可以直接是
    子字典本身——面板与混音两侧调用方式不同，这里统一收口。
    """
    raw = cfg or {}
    if isinstance(raw.get("spatial"), dict):
        raw = raw["spatial"]

    def number(key, low, high):
        try:
            value = float(raw.get(key, 0.0))
        except (TypeError, ValueError):
            value = 0.0
        if value != value:  # NaN
            value = 0.0
        return max(low, min(high, value))

    return {
        "enabled": bool(raw.get("enabled", False)),
        "x": number("x", -1.0, 1.0),
        "y": number("y", -1.0, 1.0),
        "z": number("z", -1.0, 1.0),
        "room": number("room", 0.0, 1.0),
        "mode": raw.get("mode") if raw.get("mode") in MODES else "expand",
        "center": raw.get("center") if raw.get("center") in CENTER_MODES else "follow",
        "center_deg": number("center_deg", -90.0, 90.0),
    }


def resolve_center_angle(angle_deg, params, centered):
    """检测判为居中时，按「居中声源」设置改写落点。

    ``centered`` 表示检测器给的是"居中/判不出左右"，而不是真的在某一侧。
    只有功能开启且模式不是 ``follow`` 时才改写，保证旧配置输出不变。
    """
    if not centered or not is_active(params):
        return angle_deg
    mode = params.get("center", "follow")
    if mode == "center":
        return 90.0
    if mode == "bias":
        return max(0.0, min(180.0, 90.0 + float(params.get("center_deg", 0.0))))
    return angle_deg


def is_active(params):
    return bool(params and params.get("enabled"))


def _lowpass_kernel(frame_rate, cutoff):
    """一阶低通的截断脉冲响应，1% 能量残差即截断。"""
    key = (int(frame_rate), int(cutoff))
    kernel = _LOWPASS_KERNELS.get(key)
    if kernel is None:
        alpha = 1.0 - math.exp(-2.0 * math.pi * cutoff / frame_rate)
        length = 1
        while (1.0 - alpha) ** length > 0.01 and length < 256:
            length += 1
        kernel = alpha * (1.0 - alpha) ** np.arange(length)
        kernel = kernel / kernel.sum()
        _LOWPASS_KERNELS[key] = kernel
    return kernel


def _lowpass(signal, frame_rate, cutoff):
    cutoff = max(200.0, min(frame_rate / 2.0 - 100.0, float(cutoff)))
    kernel = _lowpass_kernel(frame_rate, cutoff)
    filtered = np.convolve(signal, kernel)[: len(signal)]
    return filtered


def _shelf(signal, frame_rate, cutoff, gain_db):
    """一阶高架：cutoff 以上按 gain_db 提亮/压暗，以下保持不动。"""
    if abs(gain_db) < 0.01:
        return signal
    low = _lowpass(signal, frame_rate, cutoff)
    return low + (signal - low) * (10.0 ** (gain_db / 20.0))


def _tilt(signal, frame_rate, back, height):
    """前后与高度共用一个高频倾斜 + 后方低通。

    返回 (信号, 电平增益)。两者都只依赖标量参数，方便单测。
    """
    out = signal
    gain = 1.0
    if back < -0.001:
        # 越靠后，截止频率从 9kHz 指数滑向 4.5kHz：足够"退到身后"，
        # 但保留 4kHz 以下的辅音能量，不至于糊成一团。
        amount = min(1.0, -back)
        cutoff = 9000.0 * (4500.0 / 9000.0) ** amount
        out = _shelf(_lowpass(out, frame_rate, cutoff), frame_rate, 4000.0, -1.5 * amount)
        gain = 10.0 ** (BACK_LEVEL_DB * back / 20.0)
    elif back > 0.001:
        out = _shelf(out, frame_rate, 4000.0, 2.5 * min(1.0, back))
        gain = 10.0 ** (FRONT_LEVEL_DB * back / 20.0)
    if abs(height) > 0.001:
        # 偏上：3.5kHz 以上更亮（耳廓对上方声源的共振）；偏下反之
        out = _shelf(out, frame_rate, 3500.0, 4.5 * height)
    return out, gain


def _delayed(signal, samples):
    if samples <= 0:
        return signal
    if samples >= len(signal):
        return np.zeros_like(signal)
    return np.concatenate((np.zeros(samples, dtype=signal.dtype),
                           signal[: len(signal) - samples]))


def spatialize(chunk, frame_rate, params, angle_deg):
    """把单声道片段渲染成 (left, right)。

    ``angle_deg`` 是原有声像角度（0=极左、90=正中、180=极右），x 在它之上叠加
    偏移；这样保留"按原音位置自动定位"的结果，同时允许手动微调。
    """
    x = float(params.get("x", 0.0))
    y = float(params.get("y", 0.0))
    z = float(params.get("z", 0.0))
    room = float(params.get("room", 0.0))
    mode = params.get("mode") if params.get("mode") in MODES else "expand"

    base = max(0.0, min(180.0, float(angle_deg)))
    offset = x * MAX_AZIMUTH_OFFSET
    if mode == "expand":
        # 以基础角度为中轴参考：x>0 外扩（更贴耳）、x<0 内收（回到中间）。
        # 正中（判不出左右）时没有"外"可言，退回绝对方向。
        lean = 90.0 - base
        if abs(lean) >= 1.0:
            offset = x * MAX_AZIMUTH_OFFSET * (-1.0 if lean > 0 else 1.0)
    angle = max(0.0, min(180.0, base + offset))
    effective = angle - base
    theta = math.radians(angle)
    left_gain = math.cos(theta / 2.0)
    right_gain = math.sin(theta / 2.0)

    signal = chunk
    gain = 1.0
    if abs(y) > 0.001 or abs(z) > 0.001:
        signal, gain = _tilt(signal, frame_rate, y, z)
    if gain != 1.0:
        signal = signal * gain

    # 双耳延迟跟随"实际挪动的方向"：被夹在中轴边界时 effective 为 0，
    # 不引入相位差，避免出现"左右不动却有延迟"的怪声。
    amount = min(1.0, abs(effective) / MAX_AZIMUTH_OFFSET) if MAX_AZIMUTH_OFFSET else 0.0
    itd = int(round(amount * MAX_ITD_MS / 1000.0 * frame_rate))
    if itd > 0 and effective < 0:
        left, right = signal, _delayed(signal, itd)
    elif itd > 0 and effective > 0:
        left, right = _delayed(signal, itd), signal
    else:
        left = right = signal

    left = left * left_gain
    right = right * right_gain

    if room > 0.001:
        # 对侧墙的一次反射：给"离耳朵多远"补一点空间尺寸感
        reflection = _delayed(signal, int(0.028 * frame_rate)) * (0.3 * room)
        if angle <= 90.0:
            right = right + reflection * 0.5
        else:
            left = left + reflection * 0.5

    dtype = chunk.dtype
    return np.asarray(left, dtype=dtype), np.asarray(right, dtype=dtype)
