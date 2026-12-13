"""混音配置面板（声笺风格设置分组卡片）。

修改配置后自动保存到 WorkflowConfig，并发 config_changed 信号。
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont, QFontMetrics, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..steps.audio_utils.panning import (
    CENTER_BIAS_DEFAULT,
    CENTER_BIAS_MAX,
    CENTER_BIAS_MIN,
    SEPARATION_MAX,
    angles_from_config,
    describe,
    params_from_config,
)
from ..steps.audio_utils.spatial import resolve_center_angle
from ..ui_theme import FONT_AUX, FONT_FAMILY
from .settings_group import PathRow, SettingsGroup
from .spatial_audition import SpatialPreview
from .spatial_audition import available as audition_available
from .spatial_stage import SpatialStage

# 分离度读数的"最宽可能"样例（偏转 90° 时左右角度取到 180°/0°），用于给标签定最小宽度。
_READOUT_SAMPLE = "偏转 90° → 180° / 0°"
_CENTER_READOUT_SAMPLE = "180° · 偏右"


def _readout_min_width(sample: str = _READOUT_SAMPLE) -> int:
    """读数标签的最小宽度。

    读数必须**完整可见**，所以按最宽文案算一个像素宽度钉住它。不能给它套
    ``Ignored`` 尺寸策略——那样布局会忽略 sizeHint，而滑块（stretch=1）会把整行
    吃光，读数只剩一条 1px 的竖线（v2.2.6 离屏实测：滑块沟槽一直画到 x≈662，
    读数区仅剩 ~28px，文字被裁到只剩一个笔画）。
    """
    font = QFont(FONT_FAMILY)
    font.setPixelSize(FONT_AUX)
    return QFontMetrics(font).horizontalAdvance(sample) + 6


class MixerConfigPanel(QWidget):
    """混音配置面板：导出格式、音量、声道等。"""

    config_changed = pyqtSignal()

    # 质量档位 → (比特率, 采样率, 声道数)
    PRESET_PARAMS = {
        "low": ("128k", 44100, 2),
        "standard": ("192k", 44100, 2),
        "high": ("256k", 44100, 2),
        "extreme": ("320k", 48000, 2),
    }

    def __init__(self, config, parent=None):
        super().__init__(parent)
        self.config = config
        self._build_ui()
        # 兼容旧引用：导出目录输入框
        self.output_edit = self.output_row.edit
        self._load_values()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        layout.setSpacing(12)

        # 导出
        export = SettingsGroup("导出", "输出位置、封装格式与音频质量。")
        self.output_row = PathRow("留空=输出到源文件同目录下的\"双语\"文件夹")
        self.output_row.text_changed.connect(self._save)
        export.add_wide_row("导出目录", "", self.output_row)

        self.format_combo = QComboBox()
        self.format_combo.addItem("MP4（视频，H.264）", "mp4")
        self.format_combo.addItem("MP3（音频）", "mp3")
        self.format_combo.addItem("M4A（AAC 音频）", "m4a")
        self.format_combo.addItem("WAV（无损音频）", "wav")
        self.format_combo.addItem("AAC（音频）", "aac")
        self.format_combo.currentIndexChanged.connect(self._save)
        export.add_row("导出格式", "", self.format_combo)

        self.preset_combo = QComboBox()
        self.preset_combo.addItem("标准（192k / 44.1kHz）", "standard")
        self.preset_combo.addItem("低（128k / 44.1kHz）", "low")
        self.preset_combo.addItem("高（256k / 44.1kHz）", "high")
        self.preset_combo.addItem("极致（320k / 48kHz）", "extreme")
        self.preset_combo.addItem("自定义", "custom")
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        export.add_row("音频质量", "选择预设后自动联动比特率/采样率/声道",
                       self.preset_combo)

        self.bitrate_combo = QComboBox()
        for b in ("128k", "192k", "256k", "320k"):
            self.bitrate_combo.addItem(b, b)
        self.bitrate_combo.currentIndexChanged.connect(self._on_quality_param_changed)
        self._bitrate_row = export.add_row("比特率", "仅自定义质量可用", self.bitrate_combo)

        self.sr_combo = QComboBox()
        self.sr_combo.addItem("44100 Hz", 44100)
        self.sr_combo.addItem("48000 Hz", 48000)
        self.sr_combo.currentIndexChanged.connect(self._on_quality_param_changed)
        self._sr_row = export.add_row("采样率", "", self.sr_combo)

        self.channels_combo = QComboBox()
        self.channels_combo.addItem("立体声（2 声道）", 2)
        self.channels_combo.addItem("单声道（1 声道）", 1)
        self.channels_combo.currentIndexChanged.connect(self._on_quality_param_changed)
        self._channels_row = export.add_row("声道", "", self.channels_combo)

        self.depth_combo = QComboBox()
        for d in (16, 24, 32):
            self.depth_combo.addItem(f"{d} bit", d)
        self.depth_combo.currentIndexChanged.connect(self._save)
        export.add_row("WAV 位深", "仅 WAV 输出生效", self.depth_combo)
        layout.addWidget(export)

        # 音量与对齐
        volume = SettingsGroup("音量与对齐", "配音相对原音频的电平与空间定位。")
        self.volume_spin = QDoubleSpinBox()
        self.volume_spin.setRange(-30.0, 30.0)
        self.volume_spin.setSingleStep(0.5)
        self.volume_spin.setSuffix(" dB")
        self.volume_spin.valueChanged.connect(self._save)
        volume.add_row("配音音量", "在自动音量基础上的附加增益", self.volume_spin)

        self.auto_vol_combo = QComboBox()
        self.auto_vol_combo.addItem("匹配原音频人声 RMS", "fixed")
        self.auto_vol_combo.addItem("跟随原音频人声 RMS", "auto")
        self.auto_vol_combo.addItem("仅使用配音音量增益", "off")
        self.auto_vol_combo.currentIndexChanged.connect(self._save)
        volume.add_row("音量模式", "", self.auto_vol_combo)

        self.peak_combo = QComboBox()
        self.peak_combo.addItem("保真峰值保护（整段统一衰减）", "peak")
        self.peak_combo.addItem("软限幅（保留旧版听感）", "soft")
        self.peak_combo.setToolTip(
            "保真模式将超出 -1 dBFS 的样本峰值统一降低，保留动态和声像；"
            "尖峰可能让整段更轻。不是过采样真峰值限幅。")
        self.peak_combo.currentIndexChanged.connect(self._save)
        volume.add_row("峰值保护", "", self.peak_combo)

        self.channel_detect_check = QCheckBox("启用声道检测（根据原音频位置自动定位）")
        self.channel_detect_check.toggled.connect(self._save)
        volume.add_widget_row(self.channel_detect_check)

        # 声道角度：一个「分离度」滑块 + 一个「原音居中时角度」滑块。
        #
        # 旧版是三个各自独立的 0–180° 数字框（channel_map.left/both/right），
        # 用户实际总把它们调成 45–135° 的"软声像"——等于**手动把三个参数收敛成
        # 了一个**；后来收敛成「分离度 + 三档居中偏置」，但三档仍然不够细。
        # 现在居中偏置改为 0–180° 连续滑块，保存时减去 90° 得到偏置。
        # 参数语义与换算见 steps/audio_utils/panning.py。
        chan_box = QHBoxLayout()
        chan_box.setSpacing(10)
        self.sep_slider = QSlider(Qt.Orientation.Horizontal)
        self.sep_slider.setRange(0, int(SEPARATION_MAX))
        self.sep_slider.setSingleStep(1)
        self.sep_slider.setPageStep(15)
        self.sep_slider.setTickInterval(15)
        self.sep_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.sep_slider.setToolTip(
            "检测到原音人声偏左/偏右时，配音放到**对侧**的偏转角。\n"
            "0° = 始终居中；90° = 完全放到对侧（0°/180°，对侧完全听不到）。")
        self.sep_slider.valueChanged.connect(self._on_separation_changed)
        chan_box.addWidget(self.sep_slider, 1)
        self.sep_readout = QLabel()
        self.sep_readout.setProperty("role", "secondary")
        self.sep_readout.setMinimumWidth(_readout_min_width())
        self.sep_readout.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        chan_box.addWidget(self.sep_readout)
        chan_widget = QWidget()
        chan_widget.setLayout(chan_box)
        volume.add_wide_row(
            "配音分离度", "原音人声偏左/偏右时，配音放到对侧的幅度", chan_widget)

        center_box = QHBoxLayout()
        center_box.setSpacing(10)
        self.center_slider = QSlider(Qt.Orientation.Horizontal)
        self.center_slider.setRange(
            int(CENTER_BIAS_MIN + 90), int(CENTER_BIAS_MAX + 90))
        self.center_slider.setValue(int(CENTER_BIAS_DEFAULT + 90))
        self.center_slider.setSingleStep(1)
        self.center_slider.setPageStep(15)
        self.center_slider.setTickInterval(45)
        self.center_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.center_slider.setToolTip(
            "原音人声在中间、或检测不出声道时，配音的实际角度。\n"
            "0° = 极左（右耳听不到）；90° = 正中；180° = 极右（左耳听不到）。")
        self.center_slider.valueChanged.connect(self._on_center_changed)
        center_box.addWidget(self.center_slider, 1)
        self.center_readout = QLabel()
        self.center_readout.setProperty("role", "secondary")
        self.center_readout.setMinimumWidth(
            _readout_min_width(_CENTER_READOUT_SAMPLE))
        self.center_readout.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        center_box.addWidget(self.center_readout)
        center_widget = QWidget()
        center_widget.setLayout(center_box)
        volume.add_wide_row(
            "原音居中时", "原音人声在中间、或检测不出声道时的配音角度", center_widget)

        self.align_check = QCheckBox("起始对齐（对齐配音起拍点到原音频）")
        self.align_check.toggled.connect(self._save)
        volume.add_widget_row(self.align_check)

        self.content_align_check = QCheckBox("内容对齐（用原音频人声起始点纠正时间戳）")
        self.content_align_check.toggled.connect(self._save)
        volume.add_widget_row(self.content_align_check)

        self.fit_gap_check = QCheckBox("字幕密集时自动加速配音（避免相邻片段重叠）")
        self.fit_gap_check.setToolTip(
            "上一条配音长于“到下一字幕起点”的间隔时，按间隔做保持音高的加速；"
            "达到最大倍率仍超长时截掉尾部，保证不压住下一条。")
        self.fit_gap_check.toggled.connect(self._on_fit_toggle)
        volume.add_widget_row(self.fit_gap_check)

        self.fit_speed_spin = QDoubleSpinBox()
        self.fit_speed_spin.setRange(1.0, 3.0)
        self.fit_speed_spin.setSingleStep(0.1)
        self.fit_speed_spin.setDecimals(1)
        self.fit_speed_spin.setSuffix("×")
        self.fit_speed_spin.setToolTip(
            "配音最多加速到该倍数；设为 1.0 表示不加速，只截断超出间隔的尾部。")
        self.fit_speed_spin.valueChanged.connect(self._save)
        volume.add_row(
            "最大加速", "超过字幕间隔的配音最多加速到该倍数，仍超长则截断尾部",
            self.fit_speed_spin)
        layout.addWidget(volume)

        # 三维声像：默认开在正中，此时不进入 spatial.py 的任何滤波分支，
        # 输出与旧版逐样本一致；拖一下圆点才开始改变声像。
        spatial = SettingsGroup(
            "三维声像",
            "按左右 / 前后 / 高度摆放配音位置；只影响空间感觉，不改音量匹配。")
        self.spatial_check = QCheckBox("启用三维声像")
        self.spatial_check.setToolTip(
            "在原有声像角度上叠加左右偏移，再用高频倾斜与双耳延迟模拟前后、高度。\n"
            "不是 HRTF 双耳渲染：耳机下更明显，音箱外放前后/高度差异较弱。\n"
            "停在正中时输出与关闭功能完全一致。")
        self.spatial_check.toggled.connect(self._on_spatial_toggle)
        spatial.add_widget_row(self.spatial_check)

        toggle_row = QHBoxLayout()
        toggle_row.setSpacing(16)
        toggle_row.addWidget(self.spatial_check)
        self.spatial_mirror = QCheckBox("左右镜像")
        self.spatial_mirror.setToolTip(
            "勾选后横向拖动是「左右对称外扩」：往哪边拖都会把配音推离中轴、更贴同侧耳朵，"
            "左右两侧不用分别调。\n取消勾选则退回绝对左右（往右就是右），与旧版行为一致。")
        self.spatial_mirror.toggled.connect(self._on_spatial_mode)
        toggle_row.addWidget(self.spatial_mirror)
        toggle_row.addStretch(1)
        toggle_widget = QWidget()
        toggle_widget.setLayout(toggle_row)
        spatial.add_widget_row(toggle_widget)

        stage_row = QHBoxLayout()
        stage_row.setSpacing(10)
        self.spatial_pad = SpatialStage()
        self.spatial_pad.value_changed.connect(self._on_spatial_moved)
        self.spatial_pad.setToolTip(
            "拖动圆点 · 同时改该视图两轴；滚轮 · 高度；方向键 · 微调（Shift 5%）；Alt · 不吸附；0 · 回正中")
        stage_row.addWidget(self.spatial_pad, 1)
        side = QVBoxLayout()
        side.setSpacing(6)
        self.spatial_readout = QLabel()
        self.spatial_readout.setProperty("role", "secondary")
        self.spatial_readout.setWordWrap(True)
        side.addWidget(self.spatial_readout)
        side.addStretch(1)
        pad_side = QWidget()
        pad_side.setLayout(side)
        pad_side.setFixedWidth(104)
        stage_row.addWidget(pad_side)
        stage_widget = QWidget()
        stage_widget.setLayout(stage_row)
        spatial.add_wide_row(
            "配音位置", "正视看左右×高度，侧视看前后×高度，顶视看左右×前后", stage_widget)

        # 精确输入：三轴数值框，与三视图双向绑定
        self.spatial_x_spin = QDoubleSpinBox()
        self.spatial_x_spin.setRange(-60.0, 60.0)
        self.spatial_x_spin.setDecimals(0)
        self.spatial_x_spin.setSingleStep(1.0)
        self.spatial_x_spin.setSuffix("°")
        self.spatial_x_spin.setToolTip("左右偏移：相对原有声像角度再偏多少度")
        self.spatial_y_spin = QDoubleSpinBox()
        self.spatial_y_spin.setRange(-100.0, 100.0)
        self.spatial_y_spin.setDecimals(0)
        self.spatial_y_spin.setSingleStep(5.0)
        self.spatial_y_spin.setSuffix("%")
        self.spatial_y_spin.setToolTip("前后：正数偏前、负数偏后")
        self.spatial_z_spin = QDoubleSpinBox()
        self.spatial_z_spin.setRange(-100.0, 100.0)
        self.spatial_z_spin.setDecimals(0)
        self.spatial_z_spin.setSingleStep(5.0)
        self.spatial_z_spin.setSuffix("%")
        self.spatial_z_spin.setToolTip("高度：正数偏高、负数偏低")
        for spin in (self.spatial_x_spin, self.spatial_y_spin, self.spatial_z_spin):
            spin.setFixedWidth(86)
            spin.valueChanged.connect(self._on_spatial_spin)
        spin_row = QHBoxLayout()
        spin_row.setSpacing(6)
        for label, spin in (("左右", self.spatial_x_spin),
                            ("前后", self.spatial_y_spin),
                            ("高度", self.spatial_z_spin)):
            tag = QLabel(label)
            tag.setProperty("role", "muted")
            spin_row.addWidget(tag)
            spin_row.addWidget(spin)
        spin_row.addStretch(1)
        spin_widget = QWidget()
        spin_widget.setLayout(spin_row)
        spatial.add_wide_row("精确位置", "吸附步进 15° / 25%，按住 Alt 可自由拖", spin_widget)

        presets = (
            ("正中", (0.0, 0.0, 0.0)),
            ("正前", (0.0, 0.8, 0.0)),
            ("正前上", (0.0, 0.7, 0.6)),
            ("左前", (-0.6, 0.7, 0.0)),
            ("右前", (0.6, 0.7, 0.0)),
            ("贴左耳", (-0.95, 0.25, 0.0)),
            ("贴右耳", (0.95, 0.25, 0.0)),
            ("左后", (-0.7, -0.75, 0.0)),
            ("右后", (0.7, -0.75, 0.0)),
            ("头顶", (0.0, 0.1, 1.0)),
            ("身后", (0.0, -0.95, 0.0)),
            ("身后低", (0.0, -0.8, -0.6)),
        )
        self.spatial_preset = QComboBox()
        self.spatial_preset.addItem("自定义", None)
        for label, values in presets:
            self.spatial_preset.addItem(label, values)
        self.spatial_preset.setFixedWidth(120)
        self.spatial_preset.setToolTip("选一个常用位置直接套用；手动拖动或改数值后自动回到「自定义」")
        self.spatial_preset.currentIndexChanged.connect(self._on_spatial_preset)
        spatial.add_row("位置预设", "12 个常用摆位，选完还能再微调", self.spatial_preset)

        # 居中声源：检测判不出左右时（原音居中 / 单声道 / 置信度不足）的落点
        self.spatial_center = QComboBox()
        self.spatial_center.addItem("跟随声道检测", "follow")
        self.spatial_center.addItem("强制正中", "center")
        self.spatial_center.addItem("单独偏置", "bias")
        self.spatial_center.setFixedWidth(120)
        self.spatial_center.setToolTip(
            "检测判为居中（或判不出左右）的配音怎么放：\n"
            "跟随声道检测 = 沿用上面的「原音居中时」角度；\n"
            "强制正中 = 不管上面设成多少度，都放到正中间；\n"
            "单独偏置 = 用右侧数字单独指定，正数偏右、负数偏左。")
        self.spatial_center.currentIndexChanged.connect(self._on_spatial_center)
        self.spatial_center_deg = QDoubleSpinBox()
        self.spatial_center_deg.setRange(-90.0, 90.0)
        self.spatial_center_deg.setDecimals(0)
        self.spatial_center_deg.setSingleStep(5.0)
        self.spatial_center_deg.setSuffix("°")
        self.spatial_center_deg.setFixedWidth(86)
        self.spatial_center_deg.setToolTip("居中声源的偏移：正数偏右、负数偏左（0 = 正中）")
        self.spatial_center_deg.valueChanged.connect(self._on_spatial_center)
        center_widget = QWidget()
        center_row = QHBoxLayout(center_widget)
        center_row.setContentsMargins(0, 0, 0, 0)
        center_row.setSpacing(8)
        center_row.addWidget(self.spatial_center)
        center_row.addWidget(self.spatial_center_deg)
        center_row.addStretch(1)
        spatial.add_row("居中声源", "声音在中间时放哪边", center_widget)

        # 试听条：用随包示例句按当前参数即时渲染，不写缓存也不进任务目录
        self.spatial_preview = SpatialPreview()
        self.audition_btn = QPushButton("▶ 试听")
        self.audition_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.audition_btn.clicked.connect(self._on_audition)
        self.audition_btn.setEnabled(audition_available())
        self.audition_btn.setToolTip(
            "按当前参数渲染随包示例句并播放；再点一次停止。" if audition_available()
            else "缺少示例音频（resources/audio/spatial_preview.wav），试听不可用。")
        self.audition_mode = QComboBox()
        self.audition_mode.addItem("只播三维", "spatial")
        self.audition_mode.addItem("与旧声像对比", "compare")
        self.audition_base = QComboBox()
        self.audition_base.addItem("原音居中", "both")
        self.audition_base.addItem("原音在左", "left")
        self.audition_base.addItem("原音在右", "right")
        self.audition_base.setToolTip("试听时假设原音人声在哪一侧；正式混音由声道检测逐句决定")
        self.audition_loop = QCheckBox("循环")
        self.audition_loop.toggled.connect(lambda _=False: self._audition_restart())
        bar_row = QHBoxLayout()
        bar_row.setSpacing(8)
        bar_row.addWidget(self.audition_btn)
        bar_row.addWidget(self.audition_mode)
        bar_row.addWidget(self.audition_base)
        bar_row.addWidget(self.audition_loop)
        self.audition_hint = QLabel("")
        self.audition_hint.setProperty("role", "muted")
        bar_row.addWidget(self.audition_hint)
        bar_row.addStretch(1)
        bar_widget = QWidget()
        bar_widget.setLayout(bar_row)
        spatial.add_widget_row(bar_widget, 0)
        shortcut = QShortcut(QKeySequence("Space"), bar_widget)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self._on_audition)

        layout.addWidget(spatial)
        output = SettingsGroup("输出选项", "命名规则、跳过策略与作品信息。")
        self.suffix_check = QCheckBox("输出文件添加 _mixed 后缀")
        self.suffix_check.toggled.connect(self._save)
        output.add_widget_row(self.suffix_check)

        self.folder_prefix_check = QCheckBox(
            "文件夹导入混音后自动重命名源文件夹（添加\"双语-\"前缀）")
        self.folder_prefix_check.toggled.connect(self._save)
        output.add_widget_row(self.folder_prefix_check)

        self.output_prefix_check = QCheckBox("输出目录带源文件夹名前缀（双语 → 双语-文件夹名，仅文件夹导入）")
        self.output_prefix_check.toggled.connect(self._save)
        output.add_widget_row(self.output_prefix_check)

        self.skip_check = QCheckBox("跳过已存在的输出文件")
        self.skip_check.toggled.connect(self._save)
        output.add_widget_row(self.skip_check)

        metadata_row = QHBoxLayout()
        metadata_row.setSpacing(8)
        self.metadata_check = QCheckBox("导出时写入作品信息")
        self.metadata_check.setToolTip("控制标题、艺术家、专辑、备注及版本标签；工作区任务记录仍会保存混音版本。")
        self.metadata_check.toggled.connect(self._save)
        metadata_btn = QPushButton("编辑信息…")
        metadata_btn.setToolTip("选择导出时写入的字段并设置内容")
        metadata_btn.clicked.connect(self._edit_metadata_settings)
        metadata_row.addWidget(self.metadata_check)
        metadata_row.addWidget(metadata_btn)
        metadata_row.addStretch(1)
        metadata_widget = QWidget()
        metadata_widget.setLayout(metadata_row)
        output.add_widget_row(metadata_widget)
        layout.addWidget(output)

        # 高级
        advanced = SettingsGroup("高级", "重采样质量与内存策略。")
        self.resample_check = QCheckBox("高质量重采样（采样率不同时更慢）")
        self.resample_check.setToolTip(
            "配音和输出采样率转换使用 FFmpeg 64 点滤波；关闭后配音使用快速转换。"
            "视频画面直接复制，音频编码不依赖 GPU。")
        self.resample_check.toggled.connect(self._save)
        advanced.add_widget_row(self.resample_check)

        # 并行线程数已整合到设置「常规 → 性能」区（P2-5）

        self.streaming_spin = QSpinBox()
        self.streaming_spin.setRange(0, 240)
        self.streaming_spin.setSuffix(" 分钟")
        self.streaming_spin.setSpecialValueText("始终使用磁盘缓冲")
        self.streaming_spin.setToolTip(
            "达到此时长后使用磁盘缓冲混音，降低内存占用，"
            "但需要更多临时磁盘空间。设为 0 可始终启用。")
        self.streaming_spin.valueChanged.connect(self._save)
        advanced.add_row("长音频磁盘缓冲", "超过该时长走磁盘缓冲混音", self.streaming_spin)

        self.batch_parallel_check = QCheckBox("批量执行时多任务并行混音")
        self.batch_parallel_check.toggled.connect(self._save)
        advanced.add_widget_row(self.batch_parallel_check)
        layout.addWidget(advanced)
        layout.addStretch(1)

    def _on_preset_changed(self):
        """档位预设切换：联动参数控件；预设下隐藏三个参数行而非灰显。"""
        preset = self.preset_combo.currentData()
        if preset in self.PRESET_PARAMS:
            br, sr, ch = self.PRESET_PARAMS[preset]
            for w, val in ((self.bitrate_combo, br),
                           (self.sr_combo, sr),
                           (self.channels_combo, ch)):
                idx = w.findData(val)
                if idx >= 0:
                    w.blockSignals(True)
                    w.setCurrentIndex(idx)
                    w.blockSignals(False)
        is_custom = preset == "custom"
        for w in (self.bitrate_combo, self.sr_combo, self.channels_combo):
            w.setEnabled(is_custom)
        self._set_quality_rows_visible(is_custom)
        self._save()

    def _set_quality_rows_visible(self, visible: bool):
        """预设已决定参数值时，三行参数不再占据设置页高度。"""
        for row in (getattr(self, "_bitrate_row", None),
                    getattr(self, "_sr_row", None),
                    getattr(self, "_channels_row", None)):
            if row is not None:
                row.setVisible(visible)

    def _on_quality_param_changed(self):
        """手动修改任意参数后，档位自动切换为"自定义"。"""
        preset = self.preset_combo.currentData()
        if preset in self.PRESET_PARAMS:
            idx = self.preset_combo.findData("custom")
            if idx >= 0:
                self.preset_combo.blockSignals(True)
                self.preset_combo.setCurrentIndex(idx)
                self.preset_combo.blockSignals(False)
        for w in (self.bitrate_combo, self.sr_combo, self.channels_combo):
            w.setEnabled(True)
        self._set_quality_rows_visible(True)
        self._save()

    def _refresh_center_readout(self, angle: int):
        """显示居中配音的实际角度，而不是滑块裸坐标。"""
        if angle < 90:
            side = "偏左"
        elif angle > 90:
            side = "偏右"
        else:
            side = "正中"
        self.center_readout.setText(f"{angle}° · {side}")
        self.center_readout.setToolTip(
            f"原音居中时的配音角度：{angle}°（{side}）。"
            "0° = 极左，90° = 正中，180° = 极右。")

    def _refresh_separation_readout(self, value: int):
        """把分离度换算成实际混音角度显示出来（滑块位置本身没有意义，角度才有）。"""
        bias = self.center_slider.value() - 90
        angles = angles_from_config({
            "channel_separation": value, "channel_center_bias": bias})
        self.sep_readout.setText(
            f"偏转 {value}° → {angles['left']:.0f}° / {angles['right']:.0f}°")
        self.sep_readout.setToolTip(describe(value, bias))

    def _on_separation_changed(self, value: int):
        self._refresh_separation_readout(value)
        self._save()

    def _on_center_changed(self, value: int):
        self._refresh_center_readout(value)
        self._refresh_separation_readout(self.sep_slider.value())
        self._save()

    def _on_fit_toggle(self, checked: bool):
        """关闭字幕间隔变速时，最大倍率不再有意义，灰显但保留数值。"""
        self.fit_speed_spin.setEnabled(checked)
        self._save()

    def _spatial_values_text(self) -> str:
        """把三维坐标翻译成人话：面板上看到的就是混音实际用的。"""
        x, y, z = self.spatial_pad.values()
        lines = []
        if abs(x) < 0.05:
            lines.append("左右 · 正中")
        else:
            lines.append(f"左右 · {'右' if x > 0 else '左'} {abs(x) * 100:.0f}%")
        if abs(y) < 0.05:
            lines.append("前后 · 居中")
        else:
            lines.append(f"前后 · {'前' if y > 0 else '后'} {abs(y) * 100:.0f}%")
        if abs(z) < 0.05:
            lines.append("高度 · 水平")
        else:
            lines.append(f"高度 · {'高' if z > 0 else '低'} {abs(z) * 100:.0f}%")
        return "\n".join(lines)

    def _refresh_spatial(self):
        x, y, z = self.spatial_pad.values()
        enabled = self.spatial_check.isChecked()
        self.spatial_readout.setText(self._spatial_values_text())
        for spin, value in ((self.spatial_x_spin, x * 60.0),
                            (self.spatial_y_spin, y * 100.0),
                            (self.spatial_z_spin, z * 100.0)):
            spin.blockSignals(True)
            spin.setValue(round(value))
            spin.blockSignals(False)
            spin.setEnabled(enabled)
        self.spatial_pad.setEnabled(enabled)
        self.spatial_mirror.setEnabled(enabled)
        self.spatial_preset.setEnabled(enabled)
        self.spatial_center.setEnabled(enabled)
        self.spatial_center_deg.setEnabled(
            enabled and self.spatial_center.currentData() == "bias")
        self.audition_btn.setEnabled(enabled and audition_available())

    def _on_spatial_toggle(self, checked: bool):
        if not checked:
            self._stop_audition()
        self._refresh_spatial()
        self._save()

    def _reset_preset_choice(self):
        """手动改过位置后，预设下拉回到「自定义」。"""
        self.spatial_preset.blockSignals(True)
        if self.spatial_preset.currentIndex() != 0:
            self.spatial_preset.setCurrentIndex(0)
        self.spatial_preset.blockSignals(False)

    def _on_spatial_moved(self, *_):
        self._reset_preset_choice()
        if self.spatial_preview.playing and self.audition_loop.isChecked():
            self._audition_restart()
        self._refresh_spatial()
        self._save()

    def _on_spatial_spin(self, *_):
        x = self.spatial_x_spin.value() / 60.0
        y = self.spatial_y_spin.value() / 100.0
        z = self.spatial_z_spin.value() / 100.0
        self.spatial_pad.set_values(x, y, z, notify=False)
        self._reset_preset_choice()
        if self.spatial_preview.playing and self.audition_loop.isChecked():
            self._audition_restart()
        self._refresh_spatial()
        self._save()

    def _on_spatial_mode(self, *_):
        self._save()

    def _on_spatial_preset(self, *_):
        values = self.spatial_preset.currentData()
        if not values:
            return
        self.spatial_pad.set_values(*values, notify=False)
        if self.spatial_preview.playing and self.audition_loop.isChecked():
            self._audition_restart()
        self._refresh_spatial()
        self._save()

    def _on_spatial_center(self, *_):
        if self.spatial_preview.playing and self.audition_loop.isChecked():
            self._audition_restart()
        self._refresh_spatial()
        self._save()

    # ---------- 试听 ----------
    def _preview_angle(self):
        """试听用的基础角度：与正式混音同一套推导（声道检测 + 分离度/居中偏置 + 居中声源）。"""
        cfg = self.config.mixer_cfg
        angles = angles_from_config(cfg)
        if not self.channel_detect_check.isChecked():
            key = "both"
        else:
            key = self.audition_base.currentData() or "both"
        angle = angles.get(key, angles["both"])
        return resolve_center_angle(angle, self._current_spatial(), key == "both")

    def _current_spatial(self):
        x, y, z = self.spatial_pad.values()
        old = (self.config.mixer_cfg.get("spatial") or {})
        return {"enabled": True, "x": x, "y": y, "z": z,
                "room": old.get("room", 0.0),
                "mode": "expand" if self.spatial_mirror.isChecked() else "absolute",
                "center": self.spatial_center.currentData() or "follow",
                "center_deg": float(self.spatial_center_deg.value())}

    def _stop_audition(self):
        self.spatial_preview.stop()
        self.audition_btn.setText("▶ 试听")
        self.audition_hint.setText("")

    def _on_audition(self):
        if self.spatial_preview.playing:
            self._stop_audition()
            return
        compare = (self.audition_mode.currentData() or "spatial") == "compare"
        path = self.spatial_preview.render(self._current_spatial(),
                                           self._preview_angle(), compare=compare)
        if not path:
            self.audition_hint.setText("示例音频不可用")
            return
        self.spatial_preview.play(path, loop=self.audition_loop.isChecked())
        self.audition_btn.setText("■ 停止")
        self.audition_hint.setText("对比：先旧声像、后三维" if compare else "")

    def _audition_restart(self):
        """循环开着时，改参数立刻按新参数重放。"""
        if not self.spatial_preview.playing:
            return
        compare = (self.audition_mode.currentData() or "spatial") == "compare"
        path = self.spatial_preview.render(self._current_spatial(),
                                           self._preview_angle(), compare=compare)
        if path:
            self.spatial_preview.play(path, loop=self.audition_loop.isChecked())

    def _load_values(self):
        cfg = self.config.mixer_cfg
        widgets = [self.output_row.edit, self.format_combo, self.preset_combo,
                   self.bitrate_combo, self.sr_combo, self.channels_combo,
                   self.depth_combo, self.volume_spin,
                   self.auto_vol_combo, self.peak_combo, self.channel_detect_check,
                   self.sep_slider, self.center_slider,
                   self.align_check, self.content_align_check, self.resample_check,
                   self.fit_gap_check, self.fit_speed_spin,
                   self.suffix_check, self.folder_prefix_check,
                   self.output_prefix_check,
                   self.skip_check, self.streaming_spin,
                   self.batch_parallel_check, self.metadata_check,
                   self.spatial_check, self.spatial_pad, self.spatial_mirror,
                   self.spatial_preset, self.spatial_center, self.spatial_center_deg,
                   self.spatial_x_spin, self.spatial_y_spin, self.spatial_z_spin]
        for w in widgets:
            w.blockSignals(True)
        try:
            # 导出目录
            self.output_row.setText(cfg.get("output_folder", ""))
            # 导出格式
            fmt = cfg.get("output_format", "mp4")
            idx = self.format_combo.findData(fmt)
            if idx >= 0:
                self.format_combo.setCurrentIndex(idx)
            # 音频质量
            bitrate = cfg.get("audio_bitrate", "192k")
            sample_rate = cfg.get("audio_sample_rate", 44100)
            channels = cfg.get("audio_channels", 2)
            for w, val in ((self.bitrate_combo, bitrate),
                           (self.sr_combo, sample_rate),
                           (self.channels_combo, channels),
                           (self.depth_combo, cfg.get("wav_bit_depth", 16))):
                idx = w.findData(val)
                if idx >= 0:
                    w.setCurrentIndex(idx)
            # 根据参数匹配档位，不匹配则显示"自定义"
            preset = "custom"
            for p, params in self.PRESET_PARAMS.items():
                if params == (bitrate, sample_rate, channels):
                    preset = p
                    break
            idx = self.preset_combo.findData(preset)
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)
            is_custom = preset == "custom"
            self.bitrate_combo.setEnabled(is_custom)
            self.sr_combo.setEnabled(is_custom)
            self.channels_combo.setEnabled(is_custom)
            self._set_quality_rows_visible(is_custom)
            # 音量
            self.volume_spin.setValue(cfg.get("volume_db", 0.0))
            # 自动音量
            av = cfg.get("auto_volume", "fixed")
            idx = self.auto_vol_combo.findData(av)
            if idx >= 0:
                self.auto_vol_combo.setCurrentIndex(idx)
            self.peak_combo.setCurrentIndex(max(0, self.peak_combo.findData(cfg.get("peak_mode", "peak"))))
            # 声道检测
            self.channel_detect_check.setChecked(cfg.get("channel_detect", True))
            # 声道角度（新版：分离度 + 居中偏置；旧 channel_map 三角度自动迁移）
            sep_value, bias_value = params_from_config(cfg)
            self.sep_slider.setValue(sep_value)
            self.center_slider.setValue(int(round(90 + bias_value)))
            self._refresh_center_readout(self.center_slider.value())
            self._refresh_separation_readout(sep_value)
            # 其他选项
            self.align_check.setChecked(cfg.get("align_onset", True))
            self.content_align_check.setChecked(cfg.get("content_alignment", False))
            fit_enabled = cfg.get("fit_clip_to_gap", True)
            self.fit_gap_check.setChecked(fit_enabled)
            self.fit_speed_spin.setValue(float(cfg.get("fit_clip_max_speed", 2.0)))
            self.fit_speed_spin.setEnabled(fit_enabled)
            self.resample_check.setChecked(cfg.get("high_quality_resample", True))
            self.suffix_check.setChecked(cfg.get("add_suffix", True))
            self.folder_prefix_check.setChecked(cfg.get("folder_prefix", False))
            self.output_prefix_check.setChecked(cfg.get("output_folder_prefix", False))
            self.skip_check.setChecked(cfg.get("skip_existing", True))
            self.metadata_check.setChecked(cfg.get("metadata_enabled", True))
            self.streaming_spin.setValue(cfg.get("streaming_threshold_minutes", 20))
            self.batch_parallel_check.setChecked(cfg.get("enable_batch_parallel", True))
            spatial = cfg.get("spatial") or {}
            self.spatial_check.setChecked(bool(spatial.get("enabled", False)))
            self.spatial_mirror.setChecked(spatial.get("mode", "expand") != "absolute")
            idx = self.spatial_center.findData(spatial.get("center", "follow"))
            self.spatial_center.setCurrentIndex(max(0, idx))
            self.spatial_center_deg.setValue(float(spatial.get("center_deg", 0.0)))
            self.spatial_preset.setCurrentIndex(0)
            self.spatial_pad.set_values(spatial.get("x", 0.0),
                                        spatial.get("y", 0.0),
                                        spatial.get("z", 0.0), notify=False)
            self._refresh_spatial()
        finally:
            for w in widgets:
                w.blockSignals(False)

    def _save(self):
        cfg = self.config.mixer_cfg
        cfg["output_folder"] = self.output_row.text().strip()
        cfg["output_format"] = self.format_combo.currentData()
        cfg["export_preset"] = self.preset_combo.currentData()
        cfg["audio_bitrate"] = self.bitrate_combo.currentData()
        cfg["audio_sample_rate"] = self.sr_combo.currentData()
        cfg["audio_channels"] = self.channels_combo.currentData()
        cfg["wav_bit_depth"] = self.depth_combo.currentData()
        cfg["volume_db"] = self.volume_spin.value()
        cfg["auto_volume"] = self.auto_vol_combo.currentData()
        cfg["peak_mode"] = self.peak_combo.currentData()
        cfg["channel_detect"] = self.channel_detect_check.isChecked()
        # 声道角度：保存两个语义参数。混音侧（step3 / stream_mixer）用
        # angles_from_config() 把它们换算成 channel_map——面板与混音共用同一
        # 个函数，避免"面板上看到的"和"实际混音用的"不是一套。
        cfg["channel_separation"] = self.sep_slider.value()
        cfg["channel_center_bias"] = self.center_slider.value() - 90
        cfg["align_onset"] = self.align_check.isChecked()
        cfg["content_alignment"] = self.content_align_check.isChecked()
        cfg["fit_clip_to_gap"] = self.fit_gap_check.isChecked()
        cfg["fit_clip_max_speed"] = self.fit_speed_spin.value()
        cfg["high_quality_resample"] = self.resample_check.isChecked()
        cfg["add_suffix"] = self.suffix_check.isChecked()
        cfg["folder_prefix"] = self.folder_prefix_check.isChecked()
        cfg["output_folder_prefix"] = self.output_prefix_check.isChecked()
        cfg["skip_existing"] = self.skip_check.isChecked()
        cfg["metadata_enabled"] = self.metadata_check.isChecked()
        cfg["streaming_threshold_minutes"] = self.streaming_spin.value()
        cfg["enable_batch_parallel"] = self.batch_parallel_check.isChecked()
        x, y, z = self.spatial_pad.values()
        cfg["spatial"] = {
            "enabled": self.spatial_check.isChecked(),
            "x": round(x, 3), "y": round(y, 3), "z": round(z, 3),
            "room": (cfg.get("spatial") or {}).get("room", 0.0),
            "mode": "expand" if self.spatial_mirror.isChecked() else "absolute",
            "center": self.spatial_center.currentData() or "follow",
            "center_deg": float(self.spatial_center_deg.value()),
        }
        self.config.save()
        self.config_changed.emit()

    def _edit_metadata_settings(self):
        from .mix_metadata_settings import MixMetadataSettingsDialog
        dialog = MixMetadataSettingsDialog(self.config, self)
        if dialog.exec() == dialog.DialogCode.Accepted:
            self.config_changed.emit()

    def _on_browse_output(self):
        from PyQt6.QtWidgets import QFileDialog
        folder = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if folder:
            self.output_row.setText(folder)
