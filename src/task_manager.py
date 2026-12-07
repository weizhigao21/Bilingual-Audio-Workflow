"""任务管理：目录约定、状态记录、多任务队列数据模型。

目录约定（现行结构）：
  workspace/
    <task_id>/task.json      # 任务状态，update_task() 时落盘
    <配音配置签名目录>/*.wav  # TTS 输出，目录名 = md5(字幕内容 | 配音配置签名)[:8]，
                             # 见 steps/tts_profile.dir_name（换模型/声音会换目录）
    源文件同目录/*.lrc       # 字幕与混音输出均落在源文件所在目录

任务状态写入 task.json，启动时可恢复任务与文件夹组。
"""
import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime

from PyQt6.QtCore import QObject, pyqtSignal

from .steps.tts_profile import dir_name, legacy_dir_name, profile_matches, save_profile

# 步骤状态枚举
STEP_PENDING = "pending"
STEP_RUNNING = "running"
STEP_DONE = "done"
STEP_FAILED = "failed"
STEP_SKIPPED = "skipped"

# 源文件夹被重命名时需要同步改写的路径字段（rename_mixin 复用同一份定义）
TASK_PATH_FIELDS = ("source_path", "import_folder", "custom_subtitle",
                    "custom_mix_folder", "step1_output", "step2_output",
                    "step3_output")


def generated_import_reason(root: str, source_path: str, custom_output: str = "") -> str:
    """指出目录扫描中疑似混音成品的原因；显式选择根目录本身不受目录规则影响。"""
    root = os.path.normcase(os.path.abspath(root))
    source_path = os.path.normcase(os.path.abspath(source_path))
    source_dir = os.path.dirname(source_path)
    if custom_output:
        custom = os.path.normcase(os.path.abspath(custom_output))
        try:
            if custom != root and os.path.commonpath([root, custom]) == root:
                if os.path.commonpath([custom, source_dir]) == custom:
                    return "位于自定义导出目录"
        except ValueError:
            pass
    try:
        relative_dir = os.path.relpath(source_dir, root)
    except ValueError:
        relative_dir = "."
    if relative_dir != ".":
        for part in relative_dir.split(os.sep):
            if part == "双语" or part.startswith("双语-"):
                return "位于疑似混音输出目录"
            if part.startswith(".whisper-selected-"):
                return "位于字幕提取临时目录"
    if os.path.isfile(source_path + ".mix.json"):
        return "存在混音制作记录"
    if os.path.splitext(os.path.basename(source_path))[0].endswith("_mixed"):
        return "文件名以 _mixed 结尾"
    return ""


def migrate_voice_dir(old_dir, new_dir, tts_config):
    """把历史命名的配音目录改名到新命名，命中返回新路径。

    只做同盘 rename（不复制文件）；目标已存在或改名失败时返回空串，
    由调用方按"没有可复用配音"处理——宁可重新生成，也不让
    step2_output 指向旧名字的目录（否则检测到的目录与生成目录会分叉）。
    """
    if not new_dir or os.path.exists(new_dir):
        return ""
    try:
        os.rename(old_dir, new_dir)
    except OSError:
        return ""
    try:
        if tts_config is not None:
            # 目录名换了，顺带把 manifest 按当前配置重写一份
            save_profile(new_dir, tts_config)
    except OSError:
        pass
    return new_dir


def _normalize_task_paths(data: dict) -> bool:
    """把历史记录里 "E:\\...\\album\\." 这类冗余路径归一为 "E:\\...\\album"。

    旧版重命名逻辑会把与被重命名文件夹自身相等的字段（import_folder 等）
    写成 "新目录\\."，其 basename 是 "."，会让"已带双语-前缀则跳过"的判断失真，
    导致每次批量都重新把已重命名的文件夹当重命名对象（重复命名 + 反复重试失败）。
    这里在恢复时一次性修复并落盘。返回是否发生修改。
    """
    changed = False
    for key in TASK_PATH_FIELDS:
        value = data.get(key)
        if isinstance(value, str) and value:
            fixed = os.path.normpath(value)
            if fixed != value:
                data[key] = fixed
                changed = True
    return changed


def _to_stored_path(path: str, workspace_root: str) -> str:
    """把工作区内的路径转成相对路径后再落盘。

    项目整体换盘或换目录后，绝对路径会整批失效（2026-12-07 体检：7 个任务的
    step2_output 仍指向 G:，启动即被判为失效并重置）。工作区内的路径按相对
    workspace_root 存储；工作区外的路径（源文件、成品等）保持绝对路径不变。
    """
    if not path or not workspace_root:
        return path
    try:
        relative = os.path.relpath(os.path.abspath(path),
                                   os.path.abspath(workspace_root))
    except ValueError:      # 不同盘符，relpath 无法计算
        return path
    if (relative == os.curdir or relative == os.pardir
            or relative.startswith(os.pardir + os.sep)):
        return path
    return relative


def _from_stored_path(value: str, workspace_root: str) -> str:
    """把落盘的相对路径还原成绝对路径；绝对路径原样返回。"""
    if not value or not workspace_root or os.path.isabs(value):
        return value
    return os.path.normpath(os.path.join(workspace_root, value))


def _rebase_stale_workspace_paths(data: dict, workspace_root: str) -> bool:
    """把指向旧工作区、已失效的配音目录改写到当前工作区（按目录名兜底）。

    只处理 step2_output：按约定它就是 workspace 的直接子目录，因此"旧路径不存在
    + 同名目录在当前工作区存在"足以判定为同一目录。源文件与混音成品位于工作区
    外，不做猜测性改写。返回是否发生修改。
    """
    if not workspace_root:
        return False
    value = data.get("step2_output")
    if not isinstance(value, str) or not value or not os.path.isabs(value):
        return False
    if os.path.isdir(value):
        return False
    candidate = os.path.join(workspace_root,
                             os.path.basename(os.path.normpath(value)))
    if candidate == value or not os.path.isdir(candidate):
        return False
    data["step2_output"] = candidate
    return True


@dataclass
class TaskInfo:
    """单个任务的信息。"""
    task_id: str                       # 目录名（时间戳_视频名）
    source_path: str                   # 原始视频/音频路径
    source_name: str                   # 视频名（不含扩展名）
    workspace_root: str                # workspace 根目录
    created_at: str = ""               # 创建时间

    # 用户自定义输入（跳过对应步骤）
    custom_subtitle: str = ""          # 自定义字幕文件路径（跳过步骤1）
    custom_mix_folder: str = ""        # 自定义配音目录（跳过步骤2）

    # 各步骤状态
    step1_status: str = STEP_PENDING   # 字幕提取
    step2_status: str = STEP_PENDING   # 配音
    step3_status: str = STEP_PENDING   # 混音

    # 各步骤输出（成功后填入）
    step1_output: str = ""             # 字幕文件路径
    step2_output: str = ""             # 配音目录（task_id 子目录）
    step3_output: str = ""             # 混音输出文件
    mix_metadata: dict = field(default_factory=dict)  # 无法嵌入的字段及重混音时沿用的编辑值
    mix_version: str = ""               # 混音时的程序版本
    mix_metadata_editor_version: str = ""  # 最近一次信息编辑的程序版本

    # 错误信息
    step1_error: str = ""
    step2_error: str = ""
    step3_error: str = ""
    force_remix: bool = False             # TTS 参数变化后已有混音需重做

    from_folder: bool = False           # 是否来自文件夹导入（用于混音输出前缀判断）
    import_folder: str = ""             # 拖入的原始文件夹路径（用于完成后的重命名）
    group_id: str = ""                  # 所属文件夹任务组 ID（空=散任务）

    def __post_init__(self):
        if not self.created_at:
            self.created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 落盘时工作区内的路径是相对路径，这里统一还原成绝对路径，
        # 保证内存中的任务对象始终可直接使用（TaskInfo(**json) 同样适用）。
        for key in TASK_PATH_FIELDS:
            value = getattr(self, key)
            if isinstance(value, str) and value:
                setattr(self, key, _from_stored_path(value, self.workspace_root))

    # 目录路径
    @property
    def task_dir(self) -> str:
        return os.path.join(self.workspace_root, self.task_id)

    @property
    def subtitle_dir(self) -> str:
        return os.path.join(self.task_dir, "01_字幕")

    @property
    def tts_dir(self) -> str:
        return self.task_dir

    @property
    def mixer_dir(self) -> str:
        return os.path.join(self.task_dir, "03_混音")

    @property
    def task_json_path(self) -> str:
        return os.path.join(self.task_dir, "task.json")

    def to_dict(self) -> dict:
        data = asdict(self)
        for key in TASK_PATH_FIELDS:
            value = data.get(key)
            if isinstance(value, str) and value:
                data[key] = _to_stored_path(value, self.workspace_root)
        return data

    def save(self) -> bool:
        """将任务状态持久化到 task.json，返回是否保存成功。"""
        task_dir = self.task_dir
        if not os.path.exists(task_dir):
            os.makedirs(task_dir, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=task_dir,
                                             prefix=".task-", suffix=".json", delete=False) as f:
                temp_path = f.name
                json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
            os.replace(temp_path, self.task_json_path)
            return True
        except OSError as e:
            logging.getLogger(__name__).warning("保存任务状态失败: %s", e)
            return False
        finally:
            if temp_path and os.path.exists(temp_path):
                os.unlink(temp_path)

    def forget(self):
        """仅撤销任务恢复记录，不删除任务目录或生成文件。"""
        try:
            os.unlink(self.task_json_path)
        except FileNotFoundError:
            pass
        except OSError as e:
            logging.getLogger(__name__).warning("移除任务记录失败: %s", e)

    def step_status(self, step: int) -> str:
        return [self.step1_status, self.step2_status, self.step3_status][step - 1]

    def set_step_status(self, step: int, status: str):
        if step == 1:
            self.step1_status = status
        elif step == 2:
            self.step2_status = status
        elif step == 3:
            self.step3_status = status

    def set_step_output(self, step: int, output: str):
        if step == 1:
            self.step1_output = output
        elif step == 2:
            self.step2_output = output
        elif step == 3:
            self.step3_output = output

    def set_step_error(self, step: int, error: str):
        if step == 1:
            self.step1_error = error
        elif step == 2:
            self.step2_error = error
        elif step == 3:
            self.step3_error = error

    def reset_from(self, step: int):
        """输入变化或显式重跑时，使本步及其下游结果失效。保留磁盘文件。"""
        for current in range(step, 4):
            self.set_step_status(current, STEP_PENDING)
            self.set_step_output(current, "")
            self.set_step_error(current, "")
        self.force_remix = True

    def finish_step(self, step: int, success: bool, message: str, cancelled=False):
        """统一完成、失败与取消的状态写回；取消后允许直接重试。"""
        self.set_step_status(step, STEP_DONE if success else (
            STEP_PENDING if cancelled else STEP_FAILED))
        self.set_step_output(step, message if success else "")
        self.set_step_error(step, "" if success else message)
        if step == 3 and success:
            self.force_remix = False

    def overall_status(self) -> str:
        statuses = [self.step_status(step) for step in (1, 2, 3)]
        if STEP_RUNNING in statuses:
            return STEP_RUNNING
        if STEP_FAILED in statuses:
            return STEP_FAILED
        if self.step3_status in (STEP_DONE, STEP_SKIPPED):
            return STEP_DONE
        return STEP_PENDING

    def is_step_ready(self, step: int) -> bool:
        """检查某步骤是否可以执行（前置步骤已完成或跳过）。"""
        def _prev_done(s):
            return s in (STEP_DONE, STEP_SKIPPED)
        if step == 1:
            return True
        if step == 2:
            return _prev_done(self.step1_status)
        if step == 3:
            return _prev_done(self.step2_status)
        return False

    def apply_custom_inputs(self, tts_config=None):
        """检测已存在的文件，自动跳过对应步骤。

        检测顺序：
        1. 自定义字幕（custom_subtitle）→ 跳过步骤1
        2. 字幕MD5文件夹中是否有已生成的语音文件 → 跳过步骤2
        3. 自定义配音目录（custom_mix_folder）→ 跳过步骤2
        4. 源文件目录下的"双语"文件夹中是否有已生成的混音文件 → 跳过步骤3
        """
        # --- 步骤1：检测字幕文件 ---
        if self.custom_subtitle and os.path.exists(self.custom_subtitle):
            self.step1_status = STEP_SKIPPED
            self.step1_output = self.custom_subtitle

        # --- 步骤2：检测已生成的语音文件 ---
        # 优先检测自定义配音目录
        if self.custom_mix_folder and os.path.isdir(self.custom_mix_folder):
            self.step2_status = STEP_SKIPPED
            self.step2_output = self.custom_mix_folder
        # 没有自定义配音时，检测字幕MD5文件夹
        elif self.step1_status == STEP_SKIPPED:
            tts_dir = self._detect_tts_by_subtitle_md5(tts_config)
            if tts_dir:
                self.step2_status = STEP_SKIPPED
                self.step2_output = tts_dir
            elif tts_config is not None and self.step2_status == STEP_SKIPPED:
                self.step2_status = STEP_PENDING
                self.step2_output = ""
            if not tts_dir and tts_config is not None:
                self.force_remix = self.force_remix or bool(self._detect_mix_output())
                if self.step3_status == STEP_SKIPPED:
                    self.step3_status = STEP_PENDING
                    self.step3_output = ""

        # --- 步骤3：检测已生成的混音文件 ---
        mix_output = (self._detect_mix_output()
                      if not self.force_remix and self.step2_status in (STEP_DONE, STEP_SKIPPED)
                      else "")
        if mix_output:
            self.step3_status = STEP_SKIPPED
            self.step3_output = mix_output

    def _detect_tts_by_subtitle_md5(self, tts_config=None):
        """根据字幕内容 + 配音配置签名检查 workspace 中是否有已生成的语音文件。

        目录名规则见 tts_profile.dir_name：md5(字幕内容 | 配置签名)[:8]，
        因此换模型/声音后不会命中旧模型的目录。仍保留对旧命名
        （只哈希字幕内容）的查找，签名匹配时原地迁移，避免整批重新生成。

        Returns:
            str: 语音文件夹路径，未找到则返回空字符串
        """
        if not self.step1_output or not os.path.exists(self.step1_output):
            return ""
        try:
            with open(self.step1_output, 'rb') as f:
                content = f.read()
        except OSError:
            return ""

        names = []
        if tts_config is not None:
            names.append(dir_name(content, tts_config))
        names.append(legacy_dir_name(content))

        for index, name in enumerate(names):
            tts_dir = os.path.join(self.workspace_root, name)
            if not os.path.isdir(tts_dir):
                continue
            if tts_config is not None and not profile_matches(tts_dir, tts_config):
                continue
            wavs = [f for f in os.listdir(tts_dir) if f.endswith((".wav", ".mp3"))]
            if not wavs:
                continue
            if index > 0:
                # 命中旧命名目录 → 迁移到新命名；迁移失败视为不可复用
                migrated = migrate_voice_dir(
                    tts_dir, os.path.join(self.workspace_root, names[0]), tts_config)
                return migrated
            return tts_dir
        return ""

    def _detect_mix_output(self):
        """检查已有混音输出，兼容三种目录结构：
        1. 源目录下"双语"子目录（默认）
        2. 父目录下"双语-<源文件夹名>"（输出前缀配置开启时的输出位置）
        3. 源目录本身已带"双语-"前缀时，输出直接在其根目录

        Returns:
            str: 混音文件路径，未找到则返回空字符串
        """
        source_dir = os.path.dirname(self.source_path)
        candidates = []
        if self.from_folder and os.path.basename(source_dir).startswith("双语-"):
            # 源文件夹已带前缀：输出直接在其根目录
            candidates.append(source_dir)
        else:
            candidates.append(os.path.join(source_dir, "双语"))
            if self.from_folder:
                parent = os.path.dirname(source_dir)
                dir_name = os.path.basename(source_dir)
                if parent and dir_name:
                    candidates.append(os.path.join(parent, f"双语-{dir_name}"))
        # 找匹配源文件名的输出，常见格式
        common_exts = {".mp4", ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".mkv", ".aac"}
        for bilingual_dir in candidates:
            if not os.path.isdir(bilingual_dir):
                continue
            for c in os.listdir(bilingual_dir):
                c_path = os.path.join(bilingual_dir, c)
                if not os.path.isfile(c_path):
                    continue
                name, ext = os.path.splitext(c)
                if ext.lower() not in common_exts:
                    continue
                # 匹配 source_name 或 source_name_mixed
                stem = name.removesuffix("_mixed")
                if stem == self.source_name:
                    return c_path
        return ""

    def overall_progress(self) -> float:
        """整体进度 0~1。"""
        if self.overall_status() == STEP_DONE:
            return 1.0
        scores = {
            STEP_PENDING: 0.0, STEP_RUNNING: 0.0,
            STEP_FAILED: 0.0, STEP_SKIPPED: 1.0, STEP_DONE: 1.0,
        }
        return (scores[self.step1_status] + scores[self.step2_status] + scores[self.step3_status]) / 3.0


@dataclass
class TaskGroup:
    """文件夹任务组：包含一个文件夹内扫描出的多个音频任务。

    组节点只作为组织与汇总容器，真正执行时遍历其 tasks 逐个处理。
    """
    group_id: str                       # 唯一 ID
    group_name: str                     # 文件夹名
    folder_path: str                    # 文件夹绝对路径
    tasks: list = field(default_factory=list)   # List[TaskInfo]

    def add_task(self, task: TaskInfo):
        self.tasks.append(task)

    def remove_task(self, task_id: str):
        for i, t in enumerate(self.tasks):
            if t.task_id == task_id:
                self.tasks.pop(i)
                break

    def progress(self) -> float:
        """组整体进度 0~1（子任务整体进度的平均）。"""
        if not self.tasks:
            return 0.0
        return sum(t.overall_progress() for t in self.tasks) / len(self.tasks)

    def done_count(self) -> int:
        """已完成混音的子任务数。"""
        return sum(1 for t in self.tasks if t.overall_status() == STEP_DONE)

    def overall_status(self) -> str:
        if not self.tasks:
            return STEP_PENDING
        if any(t.step_status(s) == STEP_RUNNING for t in self.tasks for s in (1, 2, 3)):
            return STEP_RUNNING
        if any(t.step_status(s) == STEP_FAILED for t in self.tasks for s in (1, 2, 3)):
            return STEP_FAILED
        if all(t.overall_status() == STEP_DONE for t in self.tasks):
            return STEP_DONE
        return STEP_PENDING


def _sanitize_name(name: str) -> str:
    """清理文件名中的非法字符。"""
    return re.sub(r'[\\/:*?"<>|]', "_", name).strip()


def create_task(workspace_root: str, source_path: str,
                subtitle_path: str = "", mix_folder: str = "", tts_config=None) -> TaskInfo:
    """根据源视频/音频路径创建新任务。

    Args:
        workspace_root: workspace 根目录
        source_path: 原始视频/音频路径
        subtitle_path: 可选，自定义字幕文件（跳过步骤1）
        mix_folder: 可选，自定义配音目录（跳过步骤2）
    """
    source_name = os.path.splitext(os.path.basename(source_path))[0]
    source_name = _sanitize_name(source_name)
    # Windows 时钟可能连续两次返回相同微秒；追加随机标识避免任务目录碰撞。
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    task_id = f"{timestamp}_{uuid.uuid4().hex[:8]}_{source_name}"

    task = TaskInfo(
        task_id=task_id,
        source_path=os.path.abspath(source_path),
        source_name=source_name,
        workspace_root=workspace_root,
        custom_subtitle=os.path.abspath(subtitle_path) if subtitle_path else "",
        custom_mix_folder=os.path.abspath(mix_folder) if mix_folder else "",
    )
    # 应用自定义输入（检测已存在文件，自动跳过对应步骤）
    task.apply_custom_inputs(tts_config)
    return task


def _natural_key(s: str) -> list:
    """自然排序 key：把字符串中的数字段按整数解析，使 Track2 排在 Track10 之前。"""
    parts = re.split(r"(\d+)", s)
    return [int(p) if p.isdigit() else p.lower() for p in parts]


def sort_tasks_by_name(tasks: list) -> list:
    """按 source_name 自然排序（升序），返回新列表。"""
    return sorted(tasks, key=lambda t: _natural_key(t.source_name))



class TaskQueue(QObject):
    """多任务队列模型（Qt 信号通知变化）。"""
    task_added = pyqtSignal(object)       # TaskInfo
    task_removed = pyqtSignal(str)        # task_id
    task_updated = pyqtSignal(object)     # TaskInfo
    current_changed = pyqtSignal(object)  # 当前选中任务（可能为 None）
    group_added = pyqtSignal(object)      # TaskGroup
    group_removed = pyqtSignal(str)       # group_id

    # 源媒体文件扩展名（与 GUI 保持一致）
    VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".flv", ".wmv", ".webm", ".ts",
                  ".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac"}

    def __init__(self, workspace_root: str, tts_config=None):
        super().__init__()
        self.workspace_root = workspace_root
        self.tts_config = tts_config
        self.tasks: list = []            # 所有叶子任务（散任务 + 组内任务，扁平）
        self.groups: list = []           # List[TaskGroup]
        self._current: TaskInfo | None = None

    def restore_tasks(self) -> tuple:
        """从工作区的 task.json 恢复任务和分组，返回(恢复数,忽略数)。"""
        if not os.path.isdir(self.workspace_root):
            return 0, 0
        restored = []
        ignored = 0
        names = {f.name for f in fields(TaskInfo)}
        existing = {task.task_id for task in self.tasks}
        for entry in os.scandir(self.workspace_root):
            if not entry.is_dir(follow_symlinks=False):
                continue
            state_path = os.path.join(entry.path, "task.json")
            if not os.path.isfile(state_path):
                continue
            try:
                with open(state_path, encoding="utf-8") as f:
                    data = json.load(f)
                if (not isinstance(data, dict) or data.get("task_id") != entry.name
                        or not isinstance(data.get("source_path"), str)
                        or not isinstance(data.get("source_name"), str)
                        or entry.name in existing):
                    raise ValueError("任务记录字段无效或 ID 重复")
                data = {key: value for key, value in data.items() if key in names}
                data["workspace_root"] = self.workspace_root
                repaired = _normalize_task_paths(data)
                # 换盘/换目录后残留的旧绝对路径先按目录名兜底改写，
                # 否则下面的失效判定会把已完成的配音直接重置掉。
                repaired = _rebase_stale_workspace_paths(
                    data, self.workspace_root) or repaired
                task = TaskInfo(**data)
                if self._reconcile_restored_task(task) or repaired:
                    task.save()
                restored.append(task)
                existing.add(task.task_id)
            except (OSError, ValueError, TypeError) as e:
                logging.getLogger(__name__).warning("忽略无效任务记录 %s: %s", state_path, e)
                ignored += 1

        # 先恢复分组，再发任务信号；列表控件需要先有父节点。
        for task in restored:
            if task.group_id and not self.get_group(task.group_id):
                folder = task.import_folder or os.path.dirname(task.source_path)
                group = TaskGroup(task.group_id, os.path.basename(folder) or folder, folder)
                self.groups.append(group)
                self.group_added.emit(group)
        for task in sorted(restored, key=lambda t: (_natural_key(t.source_name), t.task_id)):
            group = self.get_group(task.group_id) if task.group_id else None
            if group:
                group.add_task(task)
            self.tasks.append(task)
            self.task_added.emit(task)
        return len(restored), ignored

    def _reconcile_restored_task(self, task: TaskInfo) -> bool:
        """将中断与失效的输出调整为可重试状态。"""
        changed = False
        valid = {STEP_PENDING, STEP_RUNNING, STEP_DONE, STEP_FAILED, STEP_SKIPPED}
        for step in (1, 2, 3):
            status = task.step_status(step)
            output = task.step1_output if step == 1 else task.step2_output if step == 2 else task.step3_output
            available = os.path.isdir(output) if step == 2 else os.path.isfile(output)
            if status not in valid or status == STEP_RUNNING or (status in (STEP_DONE, STEP_SKIPPED) and not available):
                task.set_step_status(step, STEP_PENDING)
                task.set_step_output(step, "")
                if status == STEP_RUNNING:
                    task.set_step_error(step, "上次运行中断，可重新执行")
                changed = True
        if task.step2_status in (STEP_DONE, STEP_SKIPPED) and not task.custom_mix_folder:
            if self.tts_config is not None and not profile_matches(task.step2_output, self.tts_config):
                task.step2_status = STEP_PENDING
                task.step2_output = ""
                task.force_remix = True
                changed = True
        if task.step1_status not in (STEP_DONE, STEP_SKIPPED) and not task.custom_mix_folder:
            if task.step2_status in (STEP_DONE, STEP_SKIPPED):
                task.step2_status = STEP_PENDING
                task.step2_output = ""
                changed = True
        if task.step2_status not in (STEP_DONE, STEP_SKIPPED):
            if task.step3_status in (STEP_DONE, STEP_SKIPPED):
                task.step3_status = STEP_PENDING
                task.step3_output = ""
                changed = True
            if task._detect_mix_output() and not task.force_remix:
                task.force_remix = True
                changed = True
        if task.force_remix and task.step3_status in (STEP_DONE, STEP_SKIPPED):
            task.reset_from(3)
            changed = True
        # 旧命名的配音目录（只哈希字幕内容）迁移到新命名，避免重跑时另起目录
        if self._migrate_legacy_voice_dir(task):
            changed = True
        return changed

    def _migrate_legacy_voice_dir(self, task: TaskInfo) -> bool:
        """把任务指向的旧命名配音目录迁移到新命名，并更新 step2_output。

        仅当"目录名恰好等于当前字幕内容的旧命名 + 配置签名匹配"时才动手，
        因此字幕内容或配音配置变过的历史目录不受影响。返回是否发生迁移。
        """
        tts_config = self.tts_config
        current = task.step2_output
        if tts_config is None or not current or not os.path.isdir(current):
            return False
        if os.path.dirname(os.path.abspath(current)) != os.path.abspath(self.workspace_root):
            return False  # 自定义配音目录或不在工作区内，不动
        if not task.step1_output or not os.path.isfile(task.step1_output):
            return False
        try:
            with open(task.step1_output, 'rb') as f:
                content = f.read()
        except OSError:
            return False
        if os.path.basename(current) != legacy_dir_name(content):
            return False  # 已是新命名或来自其它字幕，不动
        if not profile_matches(current, tts_config):
            return False
        target = os.path.join(self.workspace_root, dir_name(content, tts_config))
        migrated = migrate_voice_dir(current, target, tts_config)
        if not migrated:
            return False
        task.step2_output = migrated
        return True

    def add_task(self, source_path: str,
                 subtitle_path: str = "", mix_folder: str = "",
                 group_id: str = "") -> TaskInfo:
        """添加新任务，按 source_name 插入到正确位置保持列表有序。

        group_id 非空时任务加入对应文件夹组，并自动标记 from_folder。
        """
        task = create_task(self.workspace_root, source_path,
                           subtitle_path=subtitle_path, mix_folder=mix_folder,
                           tts_config=self.tts_config)
        if group_id:
            group = self.get_group(group_id)
            if group:
                task.group_id = group_id
                task.from_folder = True
                task.import_folder = group.folder_path
                group.add_task(task)
        # 按 source_name 自然顺序找到插入位置（二分查找：
        # 任务量大时避免每次插入都线性全扫已有任务）
        new_key = _natural_key(task.source_name)
        lo, hi = 0, len(self.tasks)
        while lo < hi:
            mid = (lo + hi) // 2
            if _natural_key(self.tasks[mid].source_name) <= new_key:
                lo = mid + 1
            else:
                hi = mid
        self.tasks.insert(lo, task)
        task.save()
        self.task_added.emit(task)
        return task

    # ---------- 文件夹组管理 ----------
    @staticmethod
    def scan_folder_media(folder: str, include_generated=False,
                          custom_output="") -> list:
        """递归扫描文件夹中的媒体文件，返回绝对路径列表（自然排序）。"""
        media = []
        for root, dirs, files in os.walk(folder):
            if not include_generated:
                dirs[:] = [d for d in dirs if not generated_import_reason(
                    folder, os.path.join(root, d, "candidate.mp3"), custom_output
                )]
            for f in files:
                if os.path.splitext(f)[1].lower() in TaskQueue.VIDEO_EXTS:
                    path = os.path.join(root, f)
                    if include_generated or not generated_import_reason(
                        folder, path, custom_output
                    ):
                        media.append(path)
        return sorted(media, key=_natural_key)

    def create_group(self, folder_path: str) -> TaskGroup:
        """创建文件夹任务组（不含任务），并通知界面。"""
        folder_path = os.path.abspath(folder_path)
        group = TaskGroup(
            group_id=f"grp_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{len(self.groups)}",
            group_name=os.path.basename(folder_path) or folder_path,
            folder_path=folder_path,
        )
        self.groups.append(group)
        self.group_added.emit(group)
        return group

    def get_group(self, group_id: str) -> TaskGroup | None:
        for g in self.groups:
            if g.group_id == group_id:
                return g
        return None

    def tasks_in_group_folder(self, group_id: str, relative_folder: str) -> list:
        """返回组内指定子目录及其后代的任务，不依赖界面节点。"""
        group = self.get_group(group_id)
        if not group or not relative_folder or os.path.isabs(relative_folder):
            return []
        root = os.path.normcase(os.path.abspath(group.folder_path))
        target = os.path.normcase(os.path.abspath(os.path.join(root, relative_folder)))
        try:
            if target == root or os.path.commonpath([root, target]) != root:
                return []
        except ValueError:
            return []
        matches = []
        for task in group.tasks:
            source_dir = os.path.normcase(os.path.abspath(os.path.dirname(task.source_path)))
            try:
                if os.path.commonpath([source_dir, target]) == target:
                    matches.append(task)
            except ValueError:
                continue
        return matches

    def remove_group_folder(self, group_id: str, relative_folder: str) -> int:
        """仅移除子目录任务与恢复记录，不删除源文件或生成文件。"""
        tasks = self.tasks_in_group_folder(group_id, relative_folder)
        for task in list(tasks):
            self.remove_task(task.task_id)
        return len(tasks)

    def remove_group(self, group_id: str):
        """移除文件夹组及其全部子任务（仅列表，不删目录）。"""
        group = self.get_group(group_id)
        if not group:
            return
        for t in list(group.tasks):
            self.remove_task(t.task_id)
        self.groups.remove(group)
        self.group_removed.emit(group_id)

    def set_task_custom_subtitle(self, task_id: str, subtitle_path: str):
        """为已有任务设置/更新自定义字幕，运行中拒绝修改，返回是否成功。"""
        task = self.get_task(task_id)
        if not task or any(task.step_status(s) == STEP_RUNNING for s in (1, 2, 3)):
            return False
        task.custom_subtitle = os.path.abspath(subtitle_path) if subtitle_path else ""
        task.reset_from(1)
        task.apply_custom_inputs(self.tts_config)
        self.update_task(task)
        return True

    def set_task_custom_mix_folder(self, task_id: str, mix_folder: str):
        """为已有任务设置/更新配音目录，运行中拒绝修改，返回是否成功。"""
        task = self.get_task(task_id)
        if not task or any(task.step_status(s) == STEP_RUNNING for s in (1, 2, 3)):
            return False
        task.custom_mix_folder = os.path.abspath(mix_folder) if mix_folder else ""
        task.reset_from(2)
        task.apply_custom_inputs(self.tts_config)
        self.update_task(task)
        return True

    def remove_task(self, task_id: str):
        """移除任务（仅从列表移除，不删目录）。"""
        for i, t in enumerate(self.tasks):
            if t.task_id == task_id:
                self.tasks.pop(i)
                t.forget()
                # 同步从所属文件夹组移除
                if t.group_id:
                    group = self.get_group(t.group_id)
                    if group:
                        group.remove_task(task_id)
                self.task_removed.emit(task_id)
                if self._current and self._current.task_id == task_id:
                    self._current = self.tasks[0] if self.tasks else None
                    self.current_changed.emit(self._current)
                break

    def clear_all(self, delete_files: bool = False) -> int:
        """清空所有任务。

        Args:
            delete_files: True 时同时删除各任务在 workspace 下的任务目录
                （含 task.json）。混音输出与语音缓存按内容寻址、可被其他
                任务复用，不在删除范围内。

        Returns:
            实际删除的任务目录数（delete_files=False 时为 0）。
        """
        removed_ids = [t.task_id for t in self.tasks]
        removed_group_ids = [g.group_id for g in self.groups]
        deleted_dirs = 0
        if delete_files:
            for task in self.tasks:
                task_dir = task.task_dir
                if os.path.isdir(task_dir):
                    try:
                        shutil.rmtree(task_dir)
                        deleted_dirs += 1
                    except Exception:
                        pass
        for task in self.tasks:
            task.forget()
        self.tasks.clear()
        self.groups.clear()
        self._current = None
        for tid in removed_ids:
            self.task_removed.emit(tid)
        for gid in removed_group_ids:
            self.group_removed.emit(gid)
        self.current_changed.emit(None)
        return deleted_dirs

    def get_task(self, task_id: str) -> TaskInfo | None:
        for t in self.tasks:
            if t.task_id == task_id:
                return t
        return None

    def set_current(self, task_id: str | None):
        if task_id is None:
            self._current = None
        else:
            self._current = self.get_task(task_id)
        self.current_changed.emit(self._current)

    @property
    def current(self) -> TaskInfo | None:
        return self._current

    def update_task(self, task: TaskInfo):
        """通知任务状态变化，并持久化到磁盘。"""
        task.save()
        self.task_updated.emit(task)
