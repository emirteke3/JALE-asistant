"""JALE v8.7 Ollama HTTP 400 Kesin Çözüm ve keep_alive Normalizasyon Testleri."""
import io
import json
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from core import brain as brain_mod
from core.ai_hub import AIHub, normalize_keep_alive
from core.brain import JaleBrain

ROOT = Path(__file__).resolve().parents[1]


def _make_brain(extra_cfg=None):
    cfg = {"user_title": "Emir Bey", "ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen2.5:3b"}}
    if extra_cfg:
        cfg.update(extra_cfg)
    with mock.patch.object(JaleBrain, "_warm_up", return_value=None), \
         mock.patch.object(JaleBrain, "_ollama_alive", return_value=False):
        return JaleBrain(cfg)


class Http400FixV87Tests(unittest.TestCase):
    def test_config_json_uses_numeric_keep_alive(self):
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        ka = cfg["ollama"]["keep_alive"]
        self.assertIsInstance(ka, int)
        self.assertEqual(ka, -1)

    def test_normalize_keep_alive_converts_numeric_strings_and_preserves_units(self):
        self.assertEqual(normalize_keep_alive("-1"), -1)
        self.assertIsInstance(normalize_keep_alive("-1"), int)
        self.assertEqual(normalize_keep_alive("0"), 0)
        self.assertEqual(normalize_keep_alive("300"), 300)
        self.assertEqual(normalize_keep_alive(-1), -1)
        self.assertEqual(normalize_keep_alive("30m"), "30m")
        self.assertEqual(normalize_keep_alive(None), -1)

    def test_brain_and_ai_hub_normalize_legacy_string_keep_alive(self):
        brain = _make_brain({"ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen2.5:3b", "keep_alive": "-1"}})
        hub = AIHub({"ollama": {"keep_alive": "-1"}})
        self.assertIsInstance(brain.keep_alive, int)
        self.assertEqual(brain.keep_alive, -1)
        self.assertIsInstance(hub.keep_alive, int)
        self.assertEqual(hub.keep_alive, -1)

    def test_http_400_triggers_automatic_compat_retry_without_keep_alive_or_think(self):
        brain = _make_brain({"ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen3:4b", "keep_alive": "-1"}})
        payloads = []
        ndjson = (json.dumps({"message": {"content": "Uyumlu yanıt Emir Bey"}, "done": True}) + "\n").encode("utf-8")

        class FakeResp:
            def __init__(self, data):
                self._buf = io.BytesIO(data)
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def readline(self): return self._buf.readline()

        def fake_open(req, timeout=0):
            body = json.loads(req.data.decode("utf-8"))
            payloads.append(body)
            if len(payloads) == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", hdrs=None,
                    fp=io.BytesIO(b'{"error":"invalid keep_alive"}'),
                )
            return FakeResp(ndjson)

        with mock.patch.object(brain_mod, "local_urlopen", side_effect=fake_open):
            text, err = brain._call_ollama_stream([{"role": "user", "content": "Merhaba"}])

        self.assertIsNone(err)
        self.assertEqual(text, "Uyumlu yanıt Emir Bey")
        self.assertEqual(len(payloads), 2)
        self.assertIn("keep_alive", payloads[0])
        self.assertEqual(payloads[0]["keep_alive"], -1)
        self.assertNotIn("keep_alive", payloads[1])
        self.assertNotIn("think", payloads[1])


if __name__ == "__main__":
    unittest.main()
