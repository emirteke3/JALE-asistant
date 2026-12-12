"""JALE v8.4 Hızlı Model Uyumu ve Otomatik Yedek Geçiş Testleri."""
import io
import json
import unittest
from pathlib import Path
from unittest import mock

from core import brain as brain_mod
from core.ai_hub import AIHub, model_speed_rank, supports_thinking_flag
from core.brain import JaleBrain

ROOT = Path(__file__).resolve().parents[1]


def _make_brain(extra_cfg=None):
    cfg = {"user_title": "Emir Bey", "ollama": {"base_url": "http://127.0.0.1:11434"}}
    if extra_cfg:
        cfg.update(extra_cfg)
    with mock.patch.object(JaleBrain, "_warm_up", return_value=None), \
         mock.patch.object(JaleBrain, "_ollama_alive", return_value=False):
        return JaleBrain(cfg)


class FastModelConfigTests(unittest.TestCase):
    def test_config_json_uses_fast_defaults(self):
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        ol = cfg["ollama"]
        self.assertEqual(ol["model"], "qwen2.5:3b")
        self.assertLessEqual(ol["num_ctx"], 2048)
        self.assertLessEqual(ol["num_predict"], 400)
        self.assertIn("gemma2:2b", ol["fallback_models"])
        self.assertIn("llama3.2:3b", ol["fallback_models"])
        self.assertTrue(ol.get("auto_switch_fast_model", True))

    def test_batch_scripts_use_qwen25_3b_and_crlf(self):
        for rel in ("scripts/kurulum.bat", "scripts/ollama_hep_acik.bat"):
            raw = (ROOT / rel).read_bytes()
            self.assertIn(b"qwen2.5:3b", raw)
            self.assertIn(b"\r\n", raw)


class FastModelBehaviorTests(unittest.TestCase):
    def test_supports_thinking_flag_only_for_reasoning_models(self):
        self.assertTrue(supports_thinking_flag("qwen3:4b"))
        self.assertTrue(supports_thinking_flag("deepseek-r1:7b"))
        self.assertTrue(supports_thinking_flag("qwq:latest"))
        self.assertFalse(supports_thinking_flag("qwen2.5:3b"))
        self.assertFalse(supports_thinking_flag("llama3.2:3b"))
        self.assertFalse(supports_thinking_flag("gemma2:2b"))

    def test_fast_model_stream_omits_think_flag_and_no_think_suffix(self):
        brain = _make_brain({"ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen2.5:3b"}})
        captured = {}
        ndjson = (json.dumps({"message": {"content": "Hızlı yanıt Emir Bey"}, "done": True}) + "\n").encode("utf-8")

        class FakeResp:
            def __init__(self, data):
                self._buf = io.BytesIO(data)
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def readline(self): return self._buf.readline()

        def fake_open(req, timeout=0):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResp(ndjson)

        with mock.patch.object(brain_mod, "local_urlopen", side_effect=fake_open):
            text, err = brain._call_ollama_stream([{"role": "user", "content": "Merhaba"}])

        self.assertIsNone(err)
        self.assertEqual(text, "Hızlı yanıt Emir Bey")
        self.assertNotIn("think", captured["body"])
        self.assertEqual(captured["body"]["messages"][-1]["content"], "Merhaba")
        self.assertEqual(captured["body"]["options"]["num_ctx"], 2048)

    def test_detect_available_model_prefers_smaller_fast_model_when_unmatched(self):
        brain = _make_brain({"ollama": {"base_url": "http://127.0.0.1:11434", "model": "olmayan:1b", "fallback_models": []}})
        fake_tags = json.dumps({"models": [{"name": "codellama:13b"}, {"name": "phi3:3.8b"}, {"name": "tinyllama:1.1b"}]}).encode("utf-8")

        class FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return fake_tags

        with mock.patch.object(brain_mod, "local_urlopen", return_value=FakeResp()):
            chosen = brain._detect_available_model()
        self.assertEqual(chosen, "tinyllama:1.1b")
        self.assertLess(model_speed_rank("gemma2:2b"), model_speed_rank("mistral:7b"))

    def test_timeout_auto_switches_active_model_to_fast_fallback(self):
        brain = _make_brain({"ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen3:4b"}})
        with mock.patch.object(brain, "_call_ollama_stream", return_value=(None, "timed out")), \
             mock.patch.object(brain, "_ollama_alive", return_value=True), \
             mock.patch.object(brain.ai_hub, "ask", return_value={
                 "ok": True,
                 "answer": "Hızlı modelden yanıt",
                 "provider": "ollama:gemma2:2b",
                 "cancelled": False,
             }):
            reply = brain._call_ollama([{"role": "user", "content": "Nasılsın?"}])

        self.assertEqual(reply, "Hızlı modelden yanıt")
        self.assertEqual(brain.active_model, "gemma2:2b")
        self.assertTrue(brain._model_warm)

    def test_ai_hub_orders_fast_local_models_ahead_of_heavy_models(self):
        hub = AIHub({"ollama": {"model": "qwen2.5:3b"}})
        ordered = hub._pick_ollama_models_ordered(["mistral:7b", "gemma2:2b", "qwen2.5:3b"], "general")
        self.assertEqual(ordered[0], "qwen2.5:3b")
        self.assertEqual(ordered[1], "gemma2:2b")


if __name__ == "__main__":
    unittest.main()
