"""JALE v8.5 Zaman Aşımı Kesin Çözüm ve Kurtarma Testleri."""
import io
import json
import unittest
from pathlib import Path
from unittest import mock

from core import brain as brain_mod
from core.brain import JaleBrain

ROOT = Path(__file__).resolve().parents[1]


def _make_brain(extra_cfg=None):
    cfg = {"user_title": "Emir Bey", "ollama": {"base_url": "http://127.0.0.1:11434"}}
    if extra_cfg:
        cfg.update(extra_cfg)
    with mock.patch.object(JaleBrain, "_warm_up", return_value=None), \
         mock.patch.object(JaleBrain, "_ollama_alive", return_value=False):
        return JaleBrain(cfg)


class TimeoutFixV85Tests(unittest.TestCase):
    def test_config_v85_keep_alive_and_timeouts(self):
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        ol = cfg["ollama"]
        self.assertEqual(str(ol["keep_alive"]), "-1")
        self.assertGreaterEqual(ol["request_timeout"], 55)
        self.assertLessEqual(ol["request_timeout"], 65)
        self.assertGreaterEqual(ol["stream_chunk_timeout"], 25)
        self.assertTrue(ol.get("retry_on_timeout", True))

    def test_warm_model_does_not_use_aggressive_15s_socket_timeout(self):
        brain = _make_brain({"ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen2.5:3b"}})
        brain._model_warm = True
        captured = {}
        ndjson = (json.dumps({"message": {"content": "Hazırım Emir Bey"}, "done": True}) + "\n").encode("utf-8")

        class FakeResp:
            def __init__(self, data):
                self._buf = io.BytesIO(data)
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def readline(self): return self._buf.readline()

        def fake_open(req, timeout=0):
            captured["timeout"] = timeout
            return FakeResp(ndjson)

        with mock.patch.object(brain_mod, "local_urlopen", side_effect=fake_open):
            text, err = brain._call_ollama_stream([{"role": "user", "content": "Merhaba"}])

        self.assertIsNone(err)
        self.assertEqual(text, "Hazırım Emir Bey")
        self.assertGreaterEqual(captured["timeout"], 55.0)
        self.assertLessEqual(captured["timeout"], 65.0)

    def test_timeout_triggers_lightweight_recovery_retry_when_no_fallback(self):
        brain = _make_brain({"ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen2.5:3b"}})
        calls = []

        def fake_stream(messages, temperature=None, model_override=None, cancel_event=None,
                        num_ctx_override=None, num_predict_override=None, timeout_override=None):
            calls.append({
                "num_ctx_override": num_ctx_override,
                "num_predict_override": num_predict_override,
                "msg_count": len(messages),
            })
            if len(calls) == 1:
                return None, "timed out"
            return "Kurtarma yanıtı Emir Bey", None

        with mock.patch.object(brain, "_call_ollama_stream", side_effect=fake_stream), \
             mock.patch.object(brain, "_ollama_alive", return_value=True), \
             mock.patch.object(brain.ai_hub, "ask", return_value={"ok": False, "cancelled": False}):
            reply = brain._call_ollama([
                {"role": "system", "content": "Uzun sistem istemi"},
                {"role": "user", "content": "Bugün plan yapalım mı?"},
            ])

        self.assertEqual(reply, "Kurtarma yanıtı Emir Bey")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["num_ctx_override"], 1024)
        self.assertEqual(calls[1]["num_predict_override"], 160)
        self.assertEqual(calls[1]["msg_count"], 2)

    def test_partial_stream_chunks_recovered_on_socket_timeout(self):
        brain = _make_brain({"ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen2.5:3b"}})

        class PartialTimeoutResp:
            def __init__(self):
                self._step = 0
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def readline(self):
                self._step += 1
                if self._step == 1:
                    return (json.dumps({"message": {"content": "Kısmi yanıt kurtarıldı"}, "done": False}) + "\n").encode("utf-8")
                raise TimeoutError("timed out")

        with mock.patch.object(brain_mod, "local_urlopen", return_value=PartialTimeoutResp()):
            text, err = brain._call_ollama_stream([{"role": "user", "content": "Test"}])

        self.assertIsNone(err)
        self.assertEqual(text, "Kısmi yanıt kurtarıldı")

    def test_voice_check_fast_route_answers_instantly(self):
        brain = _make_brain()
        reply = brain.process("sesimi net duyuyor musun")
        self.assertIn("Emir Bey", reply)
        self.assertIn("net", reply.lower())


if __name__ == "__main__":
    unittest.main()
