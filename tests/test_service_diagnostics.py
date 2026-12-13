"""声笺服务自报状态的读取与批次摘要（只做诊断，不影响配音结果）。"""
import unittest

from src.steps.local_voice_client import job_summary, read_health


class _Response:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class _Session:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if self.error:
            raise self.error
        return self.response


class ReadHealthTests(unittest.TestCase):
    def test_returns_empty_dict_when_service_unreachable(self):
        session = _Session(error=ConnectionError("refused"))
        self.assertEqual(read_health(session, "http://127.0.0.1:8765"), {})

    def test_returns_empty_dict_when_body_is_not_object(self):
        session = _Session(_Response(200, ["unexpected"]))
        self.assertEqual(read_health(session, "http://127.0.0.1:8765"), {})

    def test_reads_version_and_capabilities(self):
        body = {"version": "0.19.24", "capabilities": ["workflow_record_only"]}
        session = _Session(_Response(200, body))
        self.assertEqual(read_health(session, "http://127.0.0.1:8765/")["version"], "0.19.24")


class JobSummaryTests(unittest.TestCase):
    JOB = "abc123"

    def _records(self, rows):
        return _Session(_Response(200, rows))

    def test_aggregates_backends_cache_and_fallback(self):
        rows = [
            {"job_id": self.JOB, "status": "done", "cached": 1,
             "generation_seconds": 1.5, "inference": {"backend": "qwen3_batch", "batch_size": 8}},
            {"job_id": self.JOB, "status": "done", "cached": 0,
             "generation_seconds": 4.25, "inference": {"backend": "native",
                                                       "fallback_reason": "显存不足"}},
            {"job_id": self.JOB, "status": "failed", "inference": None},
            {"job_id": "other", "status": "done", "inference": {"backend": "native"}},
        ]
        text = job_summary(self._records(rows), "http://127.0.0.1:8765", self.JOB)
        self.assertIn("3 段", text)
        self.assertIn("批量×8 1 段", text)
        self.assertIn("原生·回退 1 段", text)
        self.assertIn("缓存命中 1 段", text)
        self.assertIn("失败 1 段", text)
        self.assertIn("最长单段 4.2s", text)
        self.assertIn("回退原因：显存不足", text)
        self.assertNotIn("other", text)

    def test_returns_empty_on_http_error(self):
        session = _Session(_Response(500, {}))
        self.assertEqual(job_summary(session, "http://127.0.0.1:8765", self.JOB), "")

    def test_returns_empty_when_no_matching_records(self):
        session = self._records([{"job_id": "other", "status": "done", "inference": {}}])
        self.assertEqual(job_summary(session, "http://127.0.0.1:8765", self.JOB), "")

    def test_returns_empty_on_network_error(self):
        session = _Session(error=TimeoutError("timeout"))
        self.assertEqual(job_summary(session, "http://127.0.0.1:8765", self.JOB), "")


if __name__ == "__main__":
    unittest.main()
