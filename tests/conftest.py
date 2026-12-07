"""测试隔离：把 TTS 缓存与日志目录重定向到临时目录。

`tts_cache` / `tts_logger` 的目录常量在 **import 时**就固定成真实
`resources/` 路径，不隔离的话跑一次测试就会往用户真实缓存目录写垃圾文件、
生成一份假日志（2026-12-07 体检实测：一次全量测试在真实缓存目录留下 5 个
8 字节文件并生成 `tts_20261207.log`）。

conftest 在任何测试模块导入之前执行，所以可以先改写常量、再让被测模块导入；
个别用例自己 `patch.object(tts_cache, "CACHE_DIR", ...)` 仍然照常生效。
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_TMP = tempfile.TemporaryDirectory(prefix="baw-tests-")
_ISOLATED = os.path.join(_TMP.name, "isolated")
CACHE_DIR = os.path.join(_ISOLATED, "tts_audio_cache")
LOG_DIR = os.path.join(_ISOLATED, "logs")
OUTPUT_DIR = os.path.join(_ISOLATED, "batch_tts_output")
CACHE_DB_PATH = os.path.join(_ISOLATED, "configs", "tts_audio_cache.db")
for _folder in (CACHE_DIR, LOG_DIR, OUTPUT_DIR, os.path.dirname(CACHE_DB_PATH)):
    os.makedirs(_folder, exist_ok=True)

from src.steps import tts_cache  # noqa: E402

tts_cache.CACHE_DIR = CACHE_DIR
tts_cache.OUTPUT_DIR = OUTPUT_DIR
tts_cache.CACHE_DB_PATH = CACHE_DB_PATH
# 默认参数在 def 时就绑定了旧值，必须一并改写，否则 AudioCache() 仍会连真实库
tts_cache.AudioCache.__init__.__defaults__ = (CACHE_DB_PATH,)
# tts_logger 在 import 时调用它计算 LOG_DIR，必须先改写再导入
tts_cache.get_resource_path = lambda relative_path: os.path.join(_ISOLATED, relative_path)

from src.steps import tts_logger  # noqa: E402

tts_logger.LOG_DIR = LOG_DIR


def pytest_sessionfinish(session, exitstatus):
    """会话结束后释放临时目录（失败也不影响测试结论）。"""
    try:
        _TMP.cleanup()
    except OSError:
        pass
