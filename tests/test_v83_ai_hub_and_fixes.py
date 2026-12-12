"""JALE v8.3 Kapsamlı Regresyon ve Yeni Özellik Testleri."""
import io
import json
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from core import brain as brain_mod
from core import tools
from core.ai_hub import AIHub, clean_llm_text
from core.brain import JaleBrain
from core.voice_in import BackgroundVoiceListener
from core.voice_out import FemaleVoiceEngine
from ui.hud_server import HUDServer, HUDStateStore

ROOT = Path(__file__).resolve().parents[1]


def _make_brain(extra_cfg=None):
    cfg = {"user_title": "Emir Bey", "ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen3:4b"}}
    if extra_cfg:
        cfg.update(extra_cfg)
    with mock.patch.object(JaleBrain, "_warm_up", return_value=None), \
         mock.patch.object(JaleBrain, "_ollama_alive", return_value=False):
        return JaleBrain(cfg)


class ProxyAndCacheTests(unittest.TestCase):
    def test_is_loopback_and_local_urlopen_bypasses_system_proxy(self):
        self.assertTrue(tools.is_loopback_url("http://127.0.0.1:11434/api/chat"))
        self.assertTrue(tools.is_loopback_url("http://localhost:1234/v1/models"))
        self.assertFalse(tools.is_loopback_url("https://api.openai.com/v1/chat/completions"))

        with mock.patch.object(tools._NO_PROXY_OPENER, "open", return_value="LOCAL_OK") as no_proxy_open, \
             mock.patch.object(tools.urllib.request, "urlopen", return_value="GLOBAL_OK") as global_open:
            r1 = tools.local_urlopen("http://127.0.0.1:11434/api/tags", timeout=2.0)
            r2 = tools.local_urlopen("https://example.com/test", timeout=2.0)
        self.assertEqual(r1, "LOCAL_OK")
        self.assertEqual(r2, "GLOBAL_OK")
        no_proxy_open.assert_called_once()
        global_open.assert_called_once()

    def test_clean_llm_text_strips_closed_and_unclosed_think_blocks(self):
        self.assertEqual(clean_llm_text("<think>uzun düşünce</think>Merhaba Emir Bey"), "Merhaba Emir Bey")
        self.assertEqual(clean_llm_text("<think>kapanmamış düşünce bloğu"), "")

    def test_check_internet_cache_ttl_avoids_repeated_socket_probes(self):
        tools.reset_internet_cache()
        with mock.patch.object(tools.socket, "socket") as sock_factory:
            fake_sock = sock_factory.return_value.__enter__.return_value
            fake_sock.connect.return_value = None
            self.assertTrue(tools.check_internet(timeout=0.1, cache_ttl=10.0))
            self.assertTrue(tools.check_internet(timeout=0.1, cache_ttl=10.0))
            self.assertEqual(sock_factory.call_count, 1)
        tools.reset_internet_cache()


class BrainStreamingCancelAndKVCacheTests(unittest.TestCase):
    def test_system_prompt_is_static_for_kv_cache_stability(self):
        brain = _make_brain()
        p1 = brain._system_prompt()
        p2 = brain._system_prompt()
        self.assertEqual(p1, p2)
        self.assertNotIn("Şu anki tarih/saat", p1)

    def test_streaming_ollama_sends_stream_true_and_think_false(self):
        brain = _make_brain()
        captured = {}
        ndjson = (
            json.dumps({"message": {"content": "Merhaba "}, "done": False}) + "\n"
            + json.dumps({"message": {"content": "Emir Bey!"}, "done": True}) + "\n"
        ).encode("utf-8")

        class FakeStreamResp:
            def __init__(self, data):
                self._buf = io.BytesIO(data)
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def readline(self): return self._buf.readline()

        def fake_local_urlopen(req, timeout=0):
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeStreamResp(ndjson)

        with mock.patch.object(brain_mod, "local_urlopen", side_effect=fake_local_urlopen):
            text, err = brain._call_ollama_stream([{"role": "user", "content": "Selam"}])

        self.assertIsNone(err)
        self.assertEqual(text, "Merhaba Emir Bey!")
        self.assertTrue(captured["body"]["stream"])
        self.assertFalse(captured["body"]["think"])
        self.assertLessEqual(captured["timeout"], 65.0)

    def test_cancel_current_aborts_streaming_immediately(self):
        brain = _make_brain()

        class SlowStreamResp:
            def __init__(self):
                self.calls = 0
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def readline(self):
                self.calls += 1
                if self.calls == 1:
                    brain.cancel_current()
                    return (json.dumps({"message": {"content": "parça1"}, "done": False}) + "\n").encode("utf-8")
                return (json.dumps({"message": {"content": "parça2"}, "done": True}) + "\n").encode("utf-8")

        with mock.patch.object(brain_mod, "local_urlopen", return_value=SlowStreamResp()):
            text, err = brain._call_ollama_stream([{"role": "user", "content": "Uzun anlat"}])

        self.assertIsNone(text)
        self.assertEqual(err, "cancelled")

    def test_empty_think_only_response_falls_back_to_ai_hub(self):
        brain = _make_brain()
        ndjson = (json.dumps({"message": {"content": "<think>sadece düşünce</think>"}, "done": True}) + "\n").encode("utf-8")

        class FakeStreamResp:
            def __init__(self, data):
                self._buf = io.BytesIO(data)
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def readline(self): return self._buf.readline()

        with mock.patch.object(brain_mod, "local_urlopen", return_value=FakeStreamResp(ndjson)), \
             mock.patch.object(brain, "_ollama_alive", return_value=True), \
             mock.patch.object(brain.ai_hub, "ask", return_value={"ok": True, "answer": "Yedek AI cevabı", "provider": "cli:gemini", "cancelled": False}):
            ans = brain._call_ollama([{"role": "user", "content": "Merhaba"}])

        self.assertEqual(ans, "Yedek AI cevabı")
        self.assertEqual(brain.last_provider, "cli:gemini")

    def test_conversational_ac_not_treated_as_app_and_turkish_case_fixed(self):
        brain = _make_brain()
        with mock.patch.object(brain_mod, "windows_control") as wc:
            self.assertIsNone(brain._fast_route("konuyu biraz aç"))
            self.assertIsNone(brain._fast_route("bunu aç"))
        wc.assert_not_called()

        with mock.patch.object(brain_mod, "list_running_apps", return_value={"ok": True, "items": [{"name": "chrome.exe"}]}):
            routed = brain._fast_route("ÇALIŞAN UYGULAMALARI LİSTELE")
        self.assertIsNotNone(routed)
        self.assertIn("chrome.exe", routed[1])


class AIHubTests(unittest.TestCase):
    def test_topic_classification_and_chain_routing(self):
        hub = AIHub({})
        self.assertEqual(hub.classify_topic("Python script içindeki traceback hatasını düzelt"), "code")
        self.assertEqual(hub.classify_topic("Osmanlı tarihini detaylı araştır ve karşılaştır"), "research")
        self.assertEqual(hub.classify_topic("Bana kısa bir şiir yaz"), "creative")
        self.assertEqual(hub.classify_topic("Nasılsın bugün"), "general")

        fake_inv = {
            "online": True,
            "ollama_models": ["qwen3:4b", "qwen2.5-coder:7b"],
            "local_servers": [{"name": "lmstudio", "label": "LM Studio", "base_url": "http://127.0.0.1:1234", "models": ["local-m"]}],
            "cli_tools": {"claude": "/usr/bin/claude", "gemini": "/usr/bin/gemini"},
            "active_cli_tools": ["claude", "gemini"],
            "desktop_apps": [],
            "cloud_apis": ["gemini_api", "deepseek_api"],
        }
        code_chain = hub.build_chain("code", inv=fake_inv)
        self.assertEqual(code_chain[0], ("cloud", "deepseek_api"))
        self.assertIn(("cli", ("claude", "/usr/bin/claude")), code_chain)
        ollama_in_code = [t for k, t in code_chain if k == "ollama"]
        self.assertEqual(ollama_in_code[0], "qwen2.5-coder:7b")

        res_chain = hub.build_chain("research", inv=fake_inv)
        self.assertEqual(res_chain[0], ("cloud", "gemini_api"))

        gen_chain = hub.build_chain("general", inv=fake_inv)
        self.assertEqual(gen_chain[0], ("ollama", "qwen3:4b"))

    def test_offline_uses_only_local_providers(self):
        hub = AIHub({})
        fake_inv = {
            "online": False,
            "ollama_models": ["qwen3:4b", "mistral"],
            "local_servers": [],
            "cli_tools": {"gemini": "/usr/bin/gemini"},
            "active_cli_tools": [],
            "desktop_apps": [],
            "cloud_apis": [],
        }
        chain = hub.build_chain("research", inv=fake_inv)
        self.assertTrue(all(k == "ollama" for k, _ in chain))

    def test_multi_ai_research_combines_two_providers(self):
        hub = AIHub({"ai_hub": {"multi_ai_research": True}})
        fake_inv = {
            "online": True,
            "ollama_models": ["qwen3:4b"],
            "local_servers": [],
            "cli_tools": {"gemini": "/usr/bin/gemini"},
            "active_cli_tools": ["gemini"],
            "desktop_apps": [],
            "cloud_apis": [],
        }
        with mock.patch.object(hub, "discover", return_value=fake_inv), \
             mock.patch.object(hub, "_ask_cli", return_value="Çevrimiçi özet"), \
             mock.patch.object(hub, "_ask_ollama", return_value="Yerel özet"):
            res = hub.research("Kuantum bilgisayar nedir", multi_source=True)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["providers"]), 2)
        self.assertIn("Çevrimiçi özet", res["answer"])
        self.assertIn("Yerel özet", res["answer"])

    def test_scan_installed_ais_fast_route_and_summary_list(self):
        brain = _make_brain()
        fake_inv = {
            "ok": True, "online": True, "ollama_models": ["qwen3:4b", "mistral"],
            "local_servers": [], "cli_tools": {"claude": "claude.cmd"},
            "active_cli_tools": ["claude"], "desktop_apps": [], "cloud_apis": ["gemini_api"],
            "total_queryable": 4, "last_provider": "qwen3:4b", "scanned_at": "12:00:00",
        }
        with mock.patch.object(brain.ai_hub, "discover", return_value=fake_inv):
            reply = brain.process("Yüklü yapay zekaları tara")
            summary_list = brain.ai_hub.get_summary_list()
        self.assertIn("qwen3:4b", reply)
        self.assertIn("claude", reply)
        self.assertIn("gemini_api", reply)
        self.assertIn("cli:claude", summary_list)


class VoiceAndHUDV83Tests(unittest.TestCase):
    def test_google_stt_enforces_hard_timeout_without_hanging(self):
        from core import voice_in as vi_mod

        class HangingRecognizer:
            def __init__(self):
                self.operation_timeout = None
            def recognize_google(self, audio_data, language="tr-TR"):
                time.sleep(5.0)
                return "asla dönmemeli"

        fake_sr = types.SimpleNamespace(
            Recognizer=HangingRecognizer,
            AudioData=lambda pcm, rate, sw: (pcm, rate, sw),
        )
        listener = BackgroundVoiceListener(
            {"voice_in": {"use_google_stt_when_online": True, "google_stt_timeout": 1.0}},
            lambda c: None, lambda c: None, lambda l: None, lambda s: None, lambda p: None,
        )
        started = time.perf_counter()
        with mock.patch.object(vi_mod, "sr", fake_sr), \
             mock.patch.object(vi_mod, "check_internet", return_value=True):
            result = listener._stt_google(b"\x00\x00" * 4000)
        elapsed = time.perf_counter() - started
        self.assertEqual(result, "")
        self.assertLess(elapsed, 2.5)

    def test_voice_in_skips_google_stt_for_standalone_vosk_wake(self):
        woke = []
        listener = BackgroundVoiceListener(
            {"voice_in": {"use_google_stt_when_online": True}},
            on_wake=lambda c: woke.append(c),
            on_command=lambda c: None,
            on_level=lambda l: None,
            on_state=lambda s: None,
            on_partial=lambda p: None,
        )
        with mock.patch.object(listener, "_stt_vosk", return_value="jale"), \
             mock.patch.object(listener, "_stt_google") as g_stt, \
             mock.patch.object(listener, "_record_command", return_value=""):
            listener._handle_utterance(b"\x00\x00" * 8000)
        g_stt.assert_not_called()
        self.assertEqual(woke, [""])

    def test_voice_out_edge_circuit_breaker_falls_back_to_sapi5(self):
        vo = FemaleVoiceEngine({"voice_out": {"prefer_online_edge_tts": True, "edge_timeout": 5}})
        vo._mixer_ready = True
        with mock.patch("core.voice_out.edge_tts", object()), \
             mock.patch("core.voice_out.check_internet", return_value=True), \
             mock.patch.object(vo, "_speak_edge_tts", return_value=False) as edge_mock, \
             mock.patch.object(vo, "_speak_offline_sapi5") as sapi_mock:
            vo.speak("Birinci test", blocking=True)
            vo.speak("İkinci test", blocking=True)
            vo.speak("Üçüncü test", blocking=True)
        self.assertEqual(edge_mock.call_count, 2)
        self.assertEqual(sapi_mock.call_count, 3)

    def test_hud_413_drains_body_cleanly_without_connection_reset(self):
        store = HUDStateStore()
        srv = HUDServer(store, {"hud": {"host": "127.0.0.1", "port": 0}}, lambda t: None, lambda: None)
        srv.start()
        try:
            big_body = json.dumps({"text": "x" * 25000}).encode("utf-8")
            for _ in range(5):
                req = urllib.request.Request(
                    srv.url + "/api/command",
                    data=big_body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=3)
                self.assertEqual(ctx.exception.code, 413)
                payload = json.loads(ctx.exception.read().decode("utf-8"))
                self.assertFalse(payload["ok"])
        finally:
            srv.stop()

    def test_hud_v83_ai_hub_cancel_endpoints_and_telemetry_fix(self):
        store = HUDStateStore()
        hub = AIHub({})
        cancelled = threading.Event()
        srv = HUDServer(
            store,
            {"hud": {"host": "127.0.0.1", "port": 0}},
            lambda t: None,
            lambda: None,
            lambda: None,
            ai_hub=hub,
            on_cancel=lambda: cancelled.set(),
        )
        srv.start()
        try:
            with mock.patch.object(hub, "discover", return_value={
                "ok": True, "online": True, "ollama_models": ["qwen3:4b"],
                "local_servers": [], "cli_tools": {}, "active_cli_tools": [],
                "desktop_apps": [], "cloud_apis": [], "total_queryable": 1,
                "last_provider": "qwen3:4b", "scanned_at": "12:00:00",
            }):
                with urllib.request.urlopen(srv.url + "/api/v8/ai-hub", timeout=3) as resp:
                    data = json.loads(resp.read())
                self.assertTrue(data["ok"])
                self.assertEqual(data["ollama_models"], ["qwen3:4b"])

                req_scan = urllib.request.Request(
                    srv.url + "/api/v8/ai-hub/scan",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_scan, timeout=3) as resp:
                    scan_data = json.loads(resp.read())
                self.assertIn("summary", scan_data)

                req_cancel = urllib.request.Request(
                    srv.url + "/api/action",
                    data=json.dumps({"action": "cancel"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_cancel, timeout=3) as resp:
                    self.assertEqual(resp.status, 202)
                self.assertTrue(cancelled.wait(timeout=2.0))
        finally:
            srv.stop()

        html = (ROOT / "ui" / "hud.html").read_text(encoding="utf-8")
        self.assertIn("tel.cpu ?? tel.cpu_percent", html)
        self.assertIn("btn-ai-scan", html)
        self.assertIn("btn-cancel-cmd", html)

    def test_jale_main_on_command_cancels_previous_and_never_silent(self):
        import jale_main
        app = object.__new__(jale_main.JaleApplication)
        app.user_title = "Emir Bey"
        app._cmd_lock = threading.Lock()
        app._speech_seq = 0
        app._speech_seq_lock = threading.Lock()
        app.store = HUDStateStore()
        app.voice_in = mock.MagicMock()
        app.voice_out = mock.MagicMock()
        app.brain = mock.MagicMock()
        app.brain.active_model = "qwen3:4b"
        app.brain.last_provider = "ollama:qwen3:4b"
        app.brain.process.return_value = ""

        app._on_command("test sorusu")
        app.brain.cancel_current.assert_called_once()
        app.voice_out.stop.assert_called_once()
        app.voice_out.speak.assert_called_once()
        jale_logs = [l["text"] for l in app.store.logs if l["role"] == "JALE"]
        self.assertTrue(jale_logs and "yanıt oluşturulamadı" in jale_logs[-1])


if __name__ == "__main__":
    unittest.main()
