"""三维声像的试听：用内置示例句按当前参数即时渲染 3–5 秒并播放。

设计要点：

- 示例句固定（随包 ``resources/audio/spatial_preview.wav``），A/B 才有可比性；
  找不到素材时按钮置灰，不影响正式混音。
- 渲染走真实混音函数 ``mix_with_numpy``，所以听到的和出片用的是同一套参数
  （含基础角度、等功率声像、对白倾斜、对侧延迟）。
- 播放用 ``winsound``（Windows 自带，无第三方依赖）；非 Windows 上自动降级
  为"不可用"，不影响面板其余部分。
"""
import os
import sys
import tempfile
import wave

from ..steps.audio_utils.decode import load_audio_segment
from ..steps.audio_utils.mixing import mix_with_numpy

SAMPLE_RELATIVE = os.path.join("resources", "audio", "spatial_preview.wav")

try:  # pragma: no cover - 仅 Windows 有
    import winsound
except ImportError:  # pragma: no cover
    winsound = None


def sample_candidates():
    """随包素材的候选路径：打包版先看 ``_MEIPASS``，再看 exe 同级目录。"""
    paths = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            paths.append(os.path.join(meipass, SAMPLE_RELATIVE))
        paths.append(os.path.join(os.path.dirname(sys.executable), SAMPLE_RELATIVE))
    else:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        paths.append(os.path.join(root, SAMPLE_RELATIVE))
    return paths


def find_sample():
    for path in sample_candidates():
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return path
    return None


def available():
    return winsound is not None and find_sample() is not None


class SpatialPreview:
    """把示例句按参数渲染成 WAV 并播放。"""

    def __init__(self, sample=None):
        self._sample = sample
        self._clip = None
        self._sample_rate = None
        self._temp = os.path.join(tempfile.gettempdir(), "baudio_spatial_preview.wav")
        self._playing = False

    # ---------- 素材 ----------
    def load(self):
        path = self._sample or find_sample()
        if not path:
            return False
        try:
            self._clip = load_audio_segment(path)
        except Exception:
            self._clip = None
            return False
        if self._clip.channels > 1:
            self._clip = self._clip.set_channels(1)
        self._sample_rate = self._clip.frame_rate
        return True

    def duration_ms(self):
        return len(self._clip) if self._clip is not None else 0

    # ---------- 渲染 ----------
    def render(self, spatial, angle_deg, compare=False):
        """渲染成临时 WAV；``compare`` 为真时先出旧声像再出三维，便于 A/B。

        返回文件路径；没有素材时返回 None。
        """
        if self._clip is None and not self.load():
            return None
        from pydub import AudioSegment

        bed = AudioSegment.silent(duration=len(self._clip), frame_rate=self._sample_rate)
        bed = bed.set_channels(2)
        spatial_params = dict(spatial or {})
        spatial_params["enabled"] = True
        pieces = []
        if compare:
            pieces.append(mix_with_numpy(bed, [(self._clip, 0, angle_deg)],
                                         volume_db=0.0, auto_volume="off",
                                         align_onset=False, spatial=None))
            pieces.append(AudioSegment.silent(duration=260, frame_rate=self._sample_rate))
        pieces.append(mix_with_numpy(bed, [(self._clip, 0, angle_deg)],
                                     volume_db=0.0, auto_volume="off",
                                     align_onset=False, spatial=spatial_params))
        mixed = pieces[0]
        for piece in pieces[1:]:
            mixed += piece
        mixed = mixed.set_frame_rate(44100).set_sample_width(2).set_channels(2)
        mixed.export(self._temp, format="wav")
        return self._temp

    # ---------- 播放 ----------
    def play(self, path=None, loop=False):
        if winsound is None:
            return False
        target = path or self._temp
        if not os.path.isfile(target):
            return False
        flags = winsound.SND_FILENAME | winsound.SND_ASYNC
        if loop:
            flags |= winsound.SND_LOOP
        try:
            winsound.PlaySound(target, flags)
        except Exception:
            return False
        self._playing = True
        return True

    def stop(self):
        if winsound is not None:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        self._playing = False

    @property
    def playing(self):
        return self._playing

    def cleanup(self):
        self.stop()
        try:
            if os.path.isfile(self._temp):
                os.remove(self._temp)
        except OSError:
            pass


def wav_duration(path):
    """读一下 WAV 时长（毫秒），用于循环与进度显示。"""
    try:
        with wave.open(path, "rb") as handle:
            rate = handle.getframerate() or 1
            return int(handle.getnframes() * 1000 / rate)
    except Exception:
        return 0
