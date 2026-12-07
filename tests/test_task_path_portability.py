"""任务记录路径可迁移性守卫（2026-12-07 P0-2）。

背景：task.json 过去一律存绝对路径，项目从 G: 迁到 E: 后 7 个任务的
step2_output 全部失效，启动时被判为"输出不存在"而重置为待执行。现在工作区内
路径按相对 workspace_root 落盘，并在恢复时对历史失效路径按目录名兜底改写。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from src.task_manager import STEP_DONE, STEP_PENDING, STEP_SKIPPED, TaskInfo, TaskQueue


class TaskPathPortabilityTests(unittest.TestCase):
    def _prepare(self, root):
        workspace = Path(root) / "workspace"
        workspace.mkdir()
        source = Path(root) / "source.wav"
        source.write_bytes(b"source")
        subtitle = Path(root) / "source.lrc"
        subtitle.write_bytes(b"subtitle")
        queue = TaskQueue(str(workspace))
        task = queue.add_task(str(source))
        return workspace, source, subtitle, queue, task

    def _record(self, task):
        return json.loads(Path(task.task_json_path).read_text(encoding="utf-8"))

    def _write_record(self, task, record):
        Path(task.task_json_path).write_text(
            json.dumps(record, ensure_ascii=False), encoding="utf-8")

    def test_workspace_paths_are_stored_relative(self):
        with tempfile.TemporaryDirectory() as root:
            workspace, source, _subtitle, _queue, task = self._prepare(root)
            voice = workspace / "abcd1234"
            voice.mkdir()
            outside = Path(root) / "clips"
            outside.mkdir()

            task.step2_status = STEP_DONE
            task.step2_output = str(voice)
            task.custom_mix_folder = str(outside)
            task.save()

            record = self._record(task)
            self.assertEqual(record["step2_output"], "abcd1234",
                             "工作区内的路径应按相对路径落盘")
            self.assertTrue(os.path.isabs(record["custom_mix_folder"]),
                            "工作区外的路径保持绝对路径")
            self.assertTrue(os.path.isabs(record["source_path"]))
            self.assertEqual(task.step2_output, str(voice),
                             "内存对象仍应是绝对路径")

    def test_relative_paths_are_resolved_on_load(self):
        with tempfile.TemporaryDirectory() as root:
            workspace, _source, subtitle, _queue, task = self._prepare(root)
            voice = workspace / "abcd1234"
            voice.mkdir()
            task.step1_status = STEP_DONE
            task.step1_output = str(subtitle)
            task.step2_status = STEP_DONE
            task.step2_output = str(voice)
            task.save()

            record = self._record(task)
            direct = TaskInfo(**record)          # 直接用 json 构造也要还原
            self.assertEqual(direct.step2_output, str(voice))

            restored = TaskQueue(str(workspace))
            self.assertEqual(restored.restore_tasks(), (1, 0))
            self.assertEqual(restored.tasks[0].step2_output, str(voice))

    def test_stale_absolute_voice_dir_is_rebased(self):
        with tempfile.TemporaryDirectory() as root:
            workspace, _source, subtitle, _queue, task = self._prepare(root)
            voice = workspace / "3bb1e2ae"
            voice.mkdir()
            (voice / "0001.wav").write_bytes(b"clip")

            record = self._record(task)
            record["step1_status"] = STEP_DONE
            record["step1_output"] = str(subtitle)
            record["step2_status"] = STEP_DONE
            record["step2_output"] = r"G:\code\old\workspace\3bb1e2ae"
            self._write_record(task, record)

            restored = TaskQueue(str(workspace))
            self.assertEqual(restored.restore_tasks(), (1, 0))
            recovered = restored.tasks[0]
            self.assertEqual(recovered.step2_output, str(voice),
                             "旧盘符路径应按目录名改写到当前工作区")
            self.assertEqual(recovered.step2_status, STEP_DONE,
                             "配音目录实际存在时不得被重置")
            self.assertEqual(self._record(recovered)["step2_output"], "3bb1e2ae",
                             "改写结果要落盘，重启后不再指回旧盘")

    def test_stale_path_without_matching_dir_still_resets(self):
        with tempfile.TemporaryDirectory() as root:
            workspace, _source, subtitle, _queue, task = self._prepare(root)

            record = self._record(task)
            record["step1_status"] = STEP_DONE
            record["step1_output"] = str(subtitle)
            record["step2_status"] = STEP_DONE
            record["step2_output"] = r"G:\code\old\workspace\deadbeef"
            self._write_record(task, record)

            restored = TaskQueue(str(workspace))
            self.assertEqual(restored.restore_tasks(), (1, 0))
            recovered = restored.tasks[0]
            self.assertEqual(recovered.step2_status, STEP_PENDING,
                             "当前工作区没有同名目录时不得凭猜测改写")
            self.assertEqual(recovered.step2_output, "")

    def test_skipped_step_with_relative_voice_dir_survives_restore(self):
        with tempfile.TemporaryDirectory() as root:
            workspace, _source, subtitle, _queue, task = self._prepare(root)
            voice = workspace / "5f5c31f9"
            voice.mkdir()
            (voice / "0001.wav").write_bytes(b"clip")

            record = self._record(task)
            record["step1_status"] = STEP_SKIPPED
            record["step1_output"] = str(subtitle)
            record["step2_status"] = STEP_SKIPPED
            record["step2_output"] = "5f5c31f9"
            self._write_record(task, record)

            restored = TaskQueue(str(workspace))
            self.assertEqual(restored.restore_tasks(), (1, 0))
            recovered = restored.tasks[0]
            self.assertEqual(recovered.step2_status, STEP_SKIPPED)
            self.assertEqual(recovered.step2_output, str(voice))


if __name__ == "__main__":
    unittest.main()
