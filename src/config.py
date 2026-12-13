"""工作流配置管理。

管理字幕提取项目路径、workspace 根目录、各步骤默认参数。
首次启动时弹出引导对话框让用户指定路径。
"""
import copy
import json
import os
import sys
import tempfile
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .ui_theme import repolish
from .widgets.settings_group import SettingsGroup


def get_base_path():
    """返回主控项目根目录（打包后返回 exe 所在目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).parent.parent


def get_config_path():
    return str(get_base_path() / "resources" / "configs" / "workflow_config.json")


def get_default_config_path():
    """随仓库/安装包分发的配置模板（不含本机路径）。

    真实配置 `workflow_config.json` 属于本机运行状态，不入库（见 .gitignore）；
    缺失时以模板为起点，模板里刻意不含 workspace_dir 等本机相关键，
    由代码内置默认值补齐。

    打包后模板被 PyInstaller 放进 ``_internal/resources/configs``（即
    ``sys._MEIPASS``），而 exe 同级目录才是运行时可写的位置，故两处都要找。
    """
    filename = os.path.join("resources", "configs", "workflow_config.default.json")
    candidates = [get_base_path()]
    if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None):
        candidates.append(Path(sys._MEIPASS))
    for base in candidates:
        candidate = os.path.join(str(base), filename)
        if os.path.exists(candidate):
            return candidate
    return str(get_base_path() / filename)


LEGACY_WHISPER_MEDIA_SUFFIXES = "wav,flac,mp3,mp4,mkv,avi,mov"
WHISPER_MEDIA_SUFFIXES = (
    "mp3,wav,flac,m4a,aac,ogg,wma,mp4,mkv,avi,mov,webm,flv,wmv,ts"
)

# 已废弃、无任何代码读取的历史配置键：加载时剔除并回写，
# 避免配置文件里长期留着"看起来能调、其实不生效"的选项。
DEPRECATED_CONFIG_KEYS = {
    "mixer": ("use_gpu", "pipeline_mix_workers"),
}

# 默认配置
DEFAULT_CONFIG = {
    "setup_completed": False,
    "subprojects": {
        "whisper_dir": "",
    },
    "workspace_dir": str(get_base_path() / "workspace"),
    "whisper": {
        "device": "auto",
        "compute_type": "auto",
        "sub_formats": "lrc",
        "audio_suffixes": WHISPER_MEDIA_SUFFIXES,
        "enable_batching": False,
        "overwrite": False,
        "vad_threshold": 0.5,
        "vad_min_silence_duration_ms": 500,
        "vad_min_speech_duration_ms": 0,
        "vad_speech_pad_ms": 400,
        "merge_segments": True,
        "merge_max_gap_ms": 300,
        "merge_max_duration_ms": 30000,
    },
    "tts": {
        "tts_mode": "edge",
        "edge_voice": "zh-CN-XiaoxiaoNeural",
        "edge_rate": "+0%",
        "edge_volume": "+0%",
        # 只跳过“整条字幕只有数字”的片段；句内数字不删。默认关闭，避免
        # 改变既有任务的听感/时长。
        "filter_pure_number_lines": False,
        # 线程池容量与请求闸门取同一个值：池 < 闸门时闸门永不触发（旧默认
        # 5/8 让「全局并发上限」形同虚设），池 > 闸门时多余线程空转排队。
        # 运行时 TTSWorker 仍按 min(池, 闸门) 兜底兼容旧配置文件。
        "edge_threads": 8,
        "edge_max_concurrent": 8,
        "pipeline_tts_workers": 2,
        "use_bulk_api": True,
        "bulk_batch_size": 20,
        "use_multi_api": False,
        "current_api_index": 0,
        "api_configs": [
            {
                "name": "本地服务器",
                "url": "http://127.0.0.1:8000",
                "model": "八重神子_ZH",
                "model_tag": "",
                "status": "success"
            }
        ],
    },
    "mixer": {
        "volume_db": 0.0,
        "output_format": "mp4",
        "export_preset": "standard",
        "audio_bitrate": "192k",
        "audio_sample_rate": 44100,
        "audio_channels": 2,
        "wav_bit_depth": 16,
        "channel_detect": True,
        "align_onset": True,
        "content_alignment": False,
        # 字幕密集时，按“到下一字幕起点”的间隔给超长配音加速；超过最大
        # 倍率仍超长则截断尾部，保证不重叠。默认开启，可单独关闭。
        "fit_clip_to_gap": True,
        "fit_clip_max_speed": 2.0,
        "auto_volume": "fixed",
        "peak_mode": "peak",
        "high_quality_resample": True,
        "add_suffix": True,
        "skip_existing": True,
        "output_folder": "",
        "output_folder_prefix": False,
        "thread_count": 4,
        "streaming_threshold_minutes": 20,
        "enable_batch_parallel": True,
        # 默认关闭：重命名用户源文件夹是破坏性副作用，首次使用应在设置里
        # 显式勾选；开启后即为自动执行，不再每次运行确认。
        "folder_prefix": False,
        # 声道角度：新版为"分离度（度数 0–90）+ 居中偏置（-90..90）"两个语义参数
        # （panning.py），旧的 channel_map 三角度仅在两个新键都缺失时迁移读取
        "channel_separation": 45,
        "channel_center_bias": 30,
        # 三维声像（audio_utils/spatial.py）：x 左右、y 前后（负=后）、
        # z 高度，均为 -1..1；room 是附加反射量；mode 决定 x 的方向语义
        # （expand=推离中轴/贴耳，absolute=绝对左右）。默认开启但停在正中
        # （0,0,0）——此时不进入任何滤波分支，混音结果与旧版逐样本一致，
        # 面板上拖一下才开始改变声像。
        "spatial": {"enabled": True, "x": 0.0, "y": 0.0, "z": 0.0,
                    "room": 0.0, "mode": "expand",
                    "center": "follow", "center_deg": 0.0},
        "metadata_enabled": True,
        "metadata_fields": {
            "title": True, "artist": True, "album": True,
            "comment": True, "version": True,
        },
        "metadata_values": {
            "title": "{文件名}", "artist": "", "album": "", "comment": "",
        },
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    """递归合并：override 覆盖 base。"""
    result = dict(base)
    for k, v in override.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


class WorkflowConfig:
    """工作流配置管理器。"""

    def __init__(self):
        # 必须深拷贝：dict() 浅拷贝会与 DEFAULT_CONFIG 共享嵌套字典，
        # 后续任何对 config 嵌套结构的写入都会污染模块级默认值
        self.config = copy.deepcopy(DEFAULT_CONFIG)
        self._load()
        # 确保工作区目录存在
        ws_dir = self.config.get("workspace_dir", "")
        if ws_dir:
            os.makedirs(ws_dir, exist_ok=True)

    def _load(self):
        path = get_config_path()
        migrated = False
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    saved = json.load(f)
                self.config = _deep_merge(DEFAULT_CONFIG, saved)
                # 旧版未提供格式编辑入口；升级旧默认值以覆盖导入器支持的格式。
                if self.config["whisper"].get("audio_suffixes") == LEGACY_WHISPER_MEDIA_SUFFIXES:
                    self.config["whisper"]["audio_suffixes"] = WHISPER_MEDIA_SUFFIXES
                    migrated = True
            except Exception as e:
                print(f"[配置] 加载失败，使用默认配置: {e}")
        else:
            # 真实配置缺失（首次运行 / 换机）：以随包模板为起点。
            # 只读不写盘，避免在只读目录或测试环境留下副作用。
            template = get_default_config_path()
            if os.path.exists(template):
                try:
                    with open(template, encoding="utf-8") as f:
                        saved = json.load(f)
                    self.config = _deep_merge(DEFAULT_CONFIG, saved)
                except Exception as e:
                    print(f"[配置] 模板加载失败，使用内置默认值: {e}")
        if self._drop_deprecated_keys():
            migrated = True
        if migrated:
            # 迁移结果必须落盘：否则 audio_suffixes 每次启动都要重新升级，
            # 用户翻看配置文件时也会看到早已失效的旧值。
            try:
                self.save()
            except OSError as e:
                print(f"[配置] 迁移保存失败: {e}")

    def _drop_deprecated_keys(self) -> bool:
        """剔除已无代码读取的历史配置键，返回是否发生修改。"""
        changed = False
        for section, keys in DEPRECATED_CONFIG_KEYS.items():
            block = self.config.get(section)
            if not isinstance(block, dict):
                continue
            for key in keys:
                if key in block:
                    block.pop(key, None)
                    changed = True
        return changed

    def save(self):
        path = get_config_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                             dir=os.path.dirname(path), prefix=".config-",
                                             suffix=".json", delete=False) as f:
                temp_path = f.name
                json.dump(self.config, f, ensure_ascii=False, indent=2)
            os.replace(temp_path, path)
        finally:
            if temp_path and os.path.exists(temp_path):
                os.unlink(temp_path)

    def is_configured(self) -> bool:
        """检查字幕提取项目路径是否已正确配置。"""
        return self._validate_subproject("whisper_dir", self.whisper_dir)

    def needs_setup(self) -> bool:
        """保留旧配置兼容性；用户主动跳过后不再重复弹出引导。"""
        return not self.config.get("setup_completed", False) and not self.is_configured()

    @staticmethod
    def _validate_subproject(key: str, path: str) -> bool:
        if not path or not os.path.isdir(path):
            return False
        checks = {
            "whisper_dir": ["infer.exe"],
        }
        return all(os.path.isfile(os.path.join(path, f)) for f in checks.get(key, []))

    # 便捷访问
    @property
    def whisper_dir(self): return self.config["subprojects"]["whisper_dir"]
    @property
    def workspace_dir(self): return self.config["workspace_dir"]
    @property
    def whisper_cfg(self): return self.config["whisper"]
    @property
    def tts_cfg(self): return self.config["tts"]
    @property
    def mixer_cfg(self): return self.config["mixer"]

    def run_setup_dialog(self, app) -> bool:
        """首次启动引导对话框，保存或主动跳过均可进入主界面。"""
        dialog = SetupDialog(self)
        return dialog.exec() == QDialog.DialogCode.Accepted


class SetupDialog(QDialog):
    """首次启动配置对话框。"""

    def __init__(self, config: WorkflowConfig):
        super().__init__()
        self.config = config
        self.setWindowTitle("首次启动配置 - 双语音声工作流")
        self.setMinimumWidth(680)
        self._build_ui()
        self._load_existing()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        # 标题层级与 SettingsDialog 一致：23px 标题 + 12px 说明
        title = QLabel("首次配置")
        title.setProperty("role", "title")
        layout.addWidget(title)
        hint = QLabel("请指定字幕提取项目的路径，也可以跳过，稍后通过工具栏的“配置”补充。")
        hint.setWordWrap(True)
        hint.setProperty("role", "muted")
        layout.addWidget(hint)

        group = SettingsGroup(
            "路径",
            "字幕提取项目需包含 infer.exe；工作区目录用于存放全部任务的中间产物与成品。",
        )
        self.whisper_edit = self._add_path_row(
            group, "字幕提取项目 (含 infer.exe)：",
            "whisper_dir", is_file=False
        )
        self.workspace_edit = self._add_path_row(
            group, "工作区目录 (任务输出根目录)：",
            "workspace_dir", is_file=False
        )
        layout.addWidget(group)

        # 校验结果紧贴路径行下方（就近说明原因，而不是飘在按钮之后）
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)

        # 按钮区：主操作 + 取消靠右，"验证路径"作为次要文字按钮附在其左侧
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        verify_btn = QPushButton("验证路径")
        verify_btn.setProperty("kind", "text")
        verify_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        verify_btn.clicked.connect(self._verify_all)
        btn_layout.addWidget(verify_btn)

        ok_btn = QPushButton("保存并开始")
        ok_btn.setProperty("kind", "primary")
        ok_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ok_btn.clicked.connect(self._on_accept)
        cancel_btn = QPushButton("取消")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(ok_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

        skip_hint = QLabel(
            "跳过后字幕提取及完整自动流水线不可用，需要自行准备字幕。"
            "可通过“+ 添加字幕”关联，或将同名字幕放在音频旁，再生成语音和混音。"
        )
        skip_hint.setWordWrap(True)
        skip_hint.setProperty("role", "muted")
        layout.addWidget(skip_hint)
        self.skip_btn = QPushButton("跳过字幕提取，进入主界面")
        self.skip_btn.setProperty("kind", "text")
        self.skip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.skip_btn.clicked.connect(self._on_skip)
        skip_row = QHBoxLayout()
        skip_row.addWidget(self.skip_btn)
        skip_row.addStretch()
        layout.addLayout(skip_row)

    def _add_path_row(self, group, label_text, key, is_file=False) -> QLineEdit:
        """向设置分组卡片追加一行“标签 + 路径输入 + 浏览”。"""
        edit = QLineEdit()
        browse_btn = QPushButton("浏览...")
        browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        browse_btn.clicked.connect(lambda: self._browse(edit, is_file))
        wrapper = QWidget()
        row = QHBoxLayout(wrapper)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(edit, 1)
        row.addWidget(browse_btn)
        group.add_wide_row(label_text, "", wrapper)
        return edit

    def _browse(self, edit: QLineEdit, is_file: bool):
        if is_file:
            path, _ = QFileDialog.getOpenFileName(self, "选择文件")
        else:
            path = QFileDialog.getExistingDirectory(self, "选择目录")
        if path:
            edit.setText(path)

    def _load_existing(self):
        sp = self.config.config.get("subprojects", {})
        self.whisper_edit.setText(sp.get("whisper_dir", ""))
        self.workspace_edit.setText(self.config.config.get("workspace_dir", ""))

    def _verify_all(self) -> bool:
        values = {
            "whisper_dir": self.whisper_edit.text().strip(),
        }
        workspace = self.workspace_edit.text().strip()
        # 校验提示用中文显示名，不把配置键名（whisper_dir 等）甩给用户
        display_names = {"whisper_dir": "字幕提取程序目录"}
        errors = []
        for key, path in values.items():
            if not WorkflowConfig._validate_subproject(key, path):
                errors.append(
                    f"  - {display_names.get(key, key)}：路径无效或缺少必要文件（infer.exe）")
        if not workspace:
            errors.append("  - 工作区目录：未指定")
        if errors:
            self._set_status("验证失败：\n" + "\n".join(errors), ok=False)
            return False
        self._set_status("验证通过！", ok=True)
        return True

    def _set_status(self, text: str, ok: bool):
        """状态文案走主题角色（error/success），不使用内联颜色。"""
        self._status_label.setText(text)
        self._status_label.setProperty("role", "success" if ok else "error")
        repolish(self._status_label)

    def _on_accept(self):
        if not self._verify_all():
            QMessageBox.warning(self, "提示", "请先通过路径验证。")
            return
        self._save_settings(self.whisper_edit.text().strip())

    def _on_skip(self):
        self._save_settings("")

    def _save_settings(self, whisper_dir):
        ws_dir = self.workspace_edit.text().strip() or self.config.workspace_dir
        previous = copy.deepcopy(self.config.config)
        try:
            os.makedirs(ws_dir, exist_ok=True)
            self.config.config["subprojects"]["whisper_dir"] = whisper_dir
            self.config.config["workspace_dir"] = ws_dir
            self.config.config["setup_completed"] = True
            self.config.save()
        except OSError as error:
            self.config.config = previous
            QMessageBox.warning(self, "保存失败", f"无法创建工作区或保存配置：\n{error}")
            return
        self.accept()
