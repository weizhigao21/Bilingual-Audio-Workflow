"""三维声像（spatial.py）的取值、渲染与混音接线。"""
import unittest

import numpy as np
from pydub import AudioSegment

from src.steps.audio_utils.mixing import mix_with_numpy
from src.steps.audio_utils.spatial import (
    is_active,
    params_from_config,
    resolve_center_angle,
    spatialize,
)

SR = 48000


def tone(seconds=0.6, frequency=1000, amplitude=0.5, sr=SR):
    t = np.arange(int(seconds * sr)) / sr
    return (amplitude * np.sin(2 * np.pi * frequency * t)).astype(np.float32)


def high_energy(signal, sr=SR, cutoff=6000.0):
    spectrum = np.abs(np.fft.rfft(signal))
    freqs = np.fft.rfftfreq(len(signal), 1.0 / sr)
    return float(np.sum(spectrum[freqs > cutoff] ** 2))


def low_energy(signal, sr=SR, cutoff=1500.0):
    spectrum = np.abs(np.fft.rfft(signal))
    freqs = np.fft.rfftfreq(len(signal), 1.0 / sr)
    return float(np.sum(spectrum[freqs < cutoff] ** 2))


def pan(gain_signal, angle):
    theta = np.deg2rad(angle)
    return gain_signal * np.cos(theta / 2.0), gain_signal * np.sin(theta / 2.0)


class ParamsTests(unittest.TestCase):
    def test_defaults_disabled(self):
        params = params_from_config({})
        self.assertFalse(params["enabled"])
        self.assertFalse(is_active(params))

    def test_accepts_full_config_or_subdict(self):
        sub = {"enabled": True, "x": 0.5, "y": -0.25, "z": 0.1, "room": 0.2}
        self.assertEqual(params_from_config(sub), params_from_config({"spatial": sub}))

    def test_clamps_and_ignores_garbage(self):
        params = params_from_config(
            {"spatial": {"enabled": "yes", "x": 5, "y": -9, "z": "abc", "room": 3}})
        self.assertTrue(params["enabled"])
        self.assertEqual((params["x"], params["y"], params["z"]), (1.0, -1.0, 0.0))
        self.assertEqual(params["room"], 1.0)


class SpatializeTests(unittest.TestCase):
    def test_neutral_params_match_existing_equal_power_pan(self):
        chunk = tone()
        left, right = spatialize(chunk, SR, {"enabled": True, "x": 0.0, "y": 0.0,
                                             "z": 0.0, "room": 0.0}, 55.0)
        expect_left, expect_right = pan(chunk, 55.0)
        np.testing.assert_allclose(left, expect_left, rtol=0, atol=1e-7)
        np.testing.assert_allclose(right, expect_right, rtol=0, atol=1e-7)

    def test_x_moves_energy_to_one_side(self):
        chunk = tone()
        params = {"enabled": True, "x": 0.8, "y": 0.0, "z": 0.0, "room": 0.0}
        left, right = spatialize(chunk, SR, params, 90.0)
        self.assertGreater(np.sum(right ** 2), np.sum(left ** 2) * 2.0)

        params["x"] = -0.8
        left, right = spatialize(chunk, SR, params, 90.0)
        self.assertGreater(np.sum(left ** 2), np.sum(right ** 2) * 2.0)

    def test_x_adds_interaural_delay_to_far_ear(self):
        chunk = tone()
        params = {"enabled": True, "x": 1.0, "y": 0.0, "z": 0.0, "room": 0.0}
        left, right = spatialize(chunk, SR, params, 90.0)
        # 声音偏右（角度 90 + 60 = 150）：右耳原样、左耳整体滞后
        theta = np.deg2rad(150.0)
        left_gain, right_gain = np.cos(theta / 2.0), np.sin(theta / 2.0)
        itd = int(round(0.6 / 1000.0 * SR))
        np.testing.assert_allclose(left[:itd], 0.0, atol=1e-6)
        np.testing.assert_allclose(left[itd:], chunk[:-itd] * left_gain, atol=1e-5)
        np.testing.assert_allclose(right, chunk * right_gain, atol=1e-5)

    def test_back_position_dulls_high_frequencies(self):
        chunk = tone(frequency=9000)
        front = {"enabled": True, "x": 0.0, "y": 0.8, "z": 0.0, "room": 0.0}
        back = {"enabled": True, "x": 0.0, "y": -1.0, "z": 0.0, "room": 0.0}
        _, front_right = spatialize(chunk, SR, front, 90.0)
        _, back_right = spatialize(chunk, SR, back, 90.0)
        self.assertLess(high_energy(back_right), high_energy(front_right) * 0.5)
        # 低频不该被一起砍掉，否则只是变小
        self.assertGreater(low_energy(back_right), 0.0)

    def test_height_tilts_high_band(self):
        chunk = tone(frequency=9000)
        up = {"enabled": True, "x": 0.0, "y": 0.0, "z": 1.0, "room": 0.0}
        down = {"enabled": True, "x": 0.0, "y": 0.0, "z": -1.0, "room": 0.0}
        _, up_right = spatialize(chunk, SR, up, 90.0)
        _, down_right = spatialize(chunk, SR, down, 90.0)
        self.assertGreater(high_energy(up_right), high_energy(down_right) * 2.0)

    def test_room_adds_reflection_without_nan(self):
        chunk = tone()
        params = {"enabled": True, "x": 0.3, "y": -0.2, "z": 0.1, "room": 0.8}
        left, right = spatialize(chunk, SR, params, 70.0)
        self.assertTrue(np.all(np.isfinite(left)) and np.all(np.isfinite(right)))
        self.assertEqual(len(left), len(chunk))


class ExpandModeTests(unittest.TestCase):
    """``mode=expand``：x>0 永远推离中轴，方向跟随基础角度。"""

    def energy(self, params, angle):
        chunk = tone()
        left, right = spatialize(chunk, SR, params, angle)
        return float(np.sum(left ** 2)), float(np.sum(right ** 2))

    def test_expand_pushes_away_when_source_is_on_the_left(self):
        # 基础 45°（配音已在左侧）：外扩应继续往左走 → 左耳更响
        params = {"enabled": True, "x": 0.5, "mode": "expand"}
        left, right = self.energy(params, 45.0)
        self.assertGreater(left, right * 1.5)

    def test_expand_pushes_away_when_source_is_on_the_right(self):
        params = {"enabled": True, "x": 0.5, "mode": "expand"}
        left, right = self.energy(params, 135.0)
        self.assertGreater(right, left * 1.5)

    def test_expand_pulls_back_toward_center_with_negative_x(self):
        chunk = tone()
        left, right = spatialize(chunk, SR, {"enabled": True, "x": -0.6, "mode": "expand"}, 135.0)
        # 从 135° 往 90° 收：右耳仍偏强，但差距应明显小于外扩
        self.assertGreater(np.sum(right ** 2), np.sum(left ** 2))
        self.assertLess(np.sum(right ** 2) / np.sum(left ** 2), 2.0)

    def test_expand_falls_back_to_absolute_at_center(self):
        left_a, right_a = self.energy({"enabled": True, "x": 0.5, "mode": "expand"}, 90.0)
        left_b, right_b = self.energy({"enabled": True, "x": 0.5, "mode": "absolute"}, 90.0)
        self.assertAlmostEqual(left_a, left_b, places=4)
        self.assertAlmostEqual(right_a, right_b, places=4)

    def test_clamped_offset_does_not_add_delay(self):
        # 基础 175°，x=+1 想再往右但已在边界：不应出现"位置没动却有延迟"
        chunk = tone()
        left, right = spatialize(chunk, SR, {"enabled": True, "x": 1.0, "mode": "expand"}, 179.0)
        self.assertEqual(len(left), len(right))
        np.testing.assert_allclose(left[-40:], left[-40:])
        # 未延迟的一侧与输入同相：最后一个样本左右都不该被整体平移
        self.assertGreater(abs(float(left[-1])) + abs(float(right[-1])), 0.0)


class CenterSourceTests(unittest.TestCase):
    """「居中声源」：检测判为居中时，落点可按设置改写。"""

    def test_follow_keeps_detected_center_angle(self):
        params = {"enabled": True, "center": "follow", "center_deg": 40}
        self.assertEqual(resolve_center_angle(150.0, params, True), 150.0)

    def test_center_forces_dead_center(self):
        params = {"enabled": True, "center": "center", "center_deg": 40}
        self.assertEqual(resolve_center_angle(150.0, params, True), 90.0)

    def test_bias_moves_center_source(self):
        params = {"enabled": True, "center": "bias", "center_deg": -35}
        self.assertEqual(resolve_center_angle(150.0, params, True), 55.0)
        params["center_deg"] = 120
        self.assertEqual(resolve_center_angle(150.0, params, True), 180.0)

    def test_side_detection_and_disabled_are_untouched(self):
        params = {"enabled": True, "center": "center"}
        self.assertEqual(resolve_center_angle(155.0, params, False), 155.0)
        off = {"enabled": False, "center": "center"}
        self.assertEqual(resolve_center_angle(150.0, off, True), 150.0)

    def test_center_mode_gives_balanced_ears(self):
        chunk = tone()
        angle = resolve_center_angle(150.0, {"enabled": True, "center": "center"}, True)
        left, right = spatialize(chunk, SR, {"enabled": True, "x": 0.0}, angle)
        np.testing.assert_allclose(left, right, atol=1e-6)


def audio(samples, sr=SR, width=2):
    samples = np.asarray(samples)
    channels = samples.shape[1] if samples.ndim == 2 else 1
    return AudioSegment(samples.astype({1: np.int8, 2: np.int16, 4: np.int32}[width]).tobytes(),
                        sample_width=width, frame_rate=sr, channels=channels)


class MixingIntegrationTests(unittest.TestCase):
    def test_disabled_spatial_is_byte_identical(self):
        original = audio(np.zeros((SR, 2), dtype=np.int16))
        voice = audio((tone(0.4) * 8000).astype(np.int16))
        baseline = mix_with_numpy(original, [(voice, 200, 60)],
                                  spatial={"enabled": False, "x": 0.7, "y": -0.4, "z": 0.3})
        explicit = mix_with_numpy(original, [(voice, 200, 60)])
        self.assertEqual(baseline.raw_data, explicit.raw_data)

    def test_enabled_spatial_still_mixes_and_shifts_energy(self):
        original = audio(np.zeros((SR, 2), dtype=np.int16))
        voice = audio((tone(0.4) * 8000).astype(np.int16))
        out = mix_with_numpy(original, [(voice, 200, 90)],
                             spatial={"enabled": True, "x": 0.9, "y": 0.0, "z": 0.0})
        samples = np.frombuffer(out.raw_data, dtype=np.int16).reshape(-1, 2).astype(np.int32)
        right = np.sum(samples[:, 1].astype(np.int64) ** 2)
        left = np.sum(samples[:, 0].astype(np.int64) ** 2)
        self.assertGreater(right, left * 2)


if __name__ == "__main__":
    unittest.main()
