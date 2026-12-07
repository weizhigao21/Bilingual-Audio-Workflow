"""缓存索引路径守卫（2026-12-07 P0-1）。

背景：``audio_path`` 曾经存绝对路径，项目从 G: 迁到 E: 后 14794/14796 行索引
指向不存在的文件——缓存整体失效、"清除缓存"删不到文件。现在改为只存文件名，
并在打开数据库时做一次幂等迁移。

覆盖：历史绝对路径迁移后可用、新写入只存文件名、文件不在当前目录时不误改写、
清除缓存能删掉索引文件与未索引残留（且不误删正在写入的文件）、测试不碰真实
resources 目录。
"""
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src.steps import tts_cache, tts_logger


class CachePathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)
        self.cache_dir = self.folder / "cache"
        self.cache_dir.mkdir()
        self.db = str(self.folder / "cache.db")
        patcher = patch.object(tts_cache, "CACHE_DIR", str(self.cache_dir))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _open(self):
        cache = tts_cache.AudioCache(self.db)
        self.addCleanup(cache.close)
        return cache

    def _stored_path(self):
        conn = sqlite3.connect(self.db)
        try:
            return conn.execute("SELECT audio_path FROM audio_cache").fetchone()[0]
        finally:
            conn.close()

    def _insert_legacy_row(self, text_hash, audio_path, text="文本"):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute(
                "INSERT INTO audio_cache (text_hash, text_content, audio_path,"
                " model_name, api_url, file_size) VALUES (?, ?, ?, '', '', 8)",
                (text_hash, text, audio_path),
            )
            conn.commit()
        finally:
            conn.close()

    def test_legacy_absolute_path_is_migrated_and_hits(self):
        cache = self._open()
        text, model, version = "你好", "edge_tts", "1"
        key = cache.get_text_hash(text, model, version)
        cache.close()
        (self.cache_dir / f"{key}.wav").write_bytes(b"AUDIO123")
        # 模拟迁盘前写下的旧索引：文件其实在当前缓存目录里
        self._insert_legacy_row(key, rf"G:\code\old\resources\tts_audio_cache\{key}.wav")

        reopened = self._open()
        self.assertEqual(self._stored_path(), f"{key}.wav")
        self.assertEqual(reopened.get_cached_audio(text, model, version),
                         str(self.cache_dir / f"{key}.wav"))

    def test_new_entries_store_file_name_only(self):
        cache = self._open()
        source = self.folder / "src.wav"
        source.write_bytes(b"x" * 64)
        self.assertTrue(cache.save_audio_cache("文本", str(source), "edge_tts", ""))

        stored = self._stored_path()
        self.assertFalse(os.path.isabs(stored), "新索引不应再存绝对路径")
        self.assertEqual(stored, f"{cache.get_text_hash('文本', 'edge_tts', '')}.wav")
        self.assertEqual(cache.get_cached_audio("文本", "edge_tts", ""),
                         str(self.cache_dir / stored))

    def test_stale_path_without_file_is_not_rewritten(self):
        cache = self._open()
        key = cache.get_text_hash("缺失", "m", "")
        cache.close()
        self._insert_legacy_row(key, rf"G:\gone\{key}.wav")

        reopened = self._open()
        self.assertEqual(self._stored_path(), rf"G:\gone\{key}.wav",
                         "文件不在当前缓存目录时不得凭猜测改写")
        self.assertIsNone(reopened.get_cached_audio("缺失", "m", ""))
        conn = sqlite3.connect(self.db)
        try:
            rows = conn.execute("SELECT COUNT(*) FROM audio_cache").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(rows, 0, "命中失败的死索引应被清掉")

    def test_clear_cache_removes_indexed_and_unindexed_files(self):
        cache = self._open()
        source = self.folder / "src.wav"
        source.write_bytes(b"x" * 64)
        cache.save_audio_cache("文本", str(source), "m", "")
        indexed = Path(cache.get_cached_audio("文本", "m", ""))

        orphan = self.cache_dir / "orphan.wav"          # 索引外的历史残留
        orphan.write_bytes(b"y" * 64)
        stale = time.time() - 3600
        os.utime(orphan, (stale, stale))
        fresh = self.cache_dir / "fresh.wav"            # 保护窗口内，可能尚未登记
        fresh.write_bytes(b"z" * 64)
        inflight = self.cache_dir / ".cache-1234"       # 其他线程正在写入
        inflight.write_bytes(b"t")

        count, files = cache.clear_cache()

        self.assertEqual(count, 1)
        self.assertEqual(files, 2, "索引文件与未索引残留都要删掉")
        self.assertFalse(indexed.exists())
        self.assertFalse(orphan.exists())
        self.assertTrue(fresh.exists(), "刚写入的文件不能误删")
        self.assertTrue(inflight.exists(), "写入中的临时文件不能误删")
        self.assertEqual(cache.get_cache_stats()["total_count"], 0)

    def test_tests_never_touch_real_resource_dirs(self):
        project = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        real = os.path.normcase(os.path.join(project, "resources"))
        self.assertFalse(os.path.normcase(tts_cache.CACHE_DIR).startswith(real),
                         "缓存目录必须被 conftest 隔离，否则测试会污染真实缓存")
        self.assertFalse(os.path.normcase(tts_logger.LOG_DIR).startswith(real),
                         "日志目录必须被 conftest 隔离，否则测试会生成假日志")


if __name__ == "__main__":
    unittest.main()
