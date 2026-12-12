import re
import json
import datetime
import time
import os
import sys
import shutil
import threading
import subprocess
import urllib.error
import urllib.request
from typing import Callable, Optional, Tuple

from core.tools import (
    analyze_pc,
    create_document,
    windows_control,
    web_search,
    check_internet,
    local_urlopen,
)
from core.desktop_manager import APP_ALIASES, list_running_apps
from core.news_center import NewsCenter
from core.bekci import BekciAnalyzer
from core.briefing import BriefingEngine
from core.live_radar import LiveRadar
from core.meeting import MeetingManager
from core.media_library import MediaLibraryManager
from core.ai_hub import AIHub, clean_llm_text, model_speed_rank, normalize_keep_alive, supports_thinking_flag


def tr_lower(text: str) -> str:
    """Türkçe harflere duyarlı küçük harfe çevirme (İ->i, I->ı)."""
    return (text or "").replace("İ", "i").replace("I", "ı").lower()


class JaleBrain:
    """
    JALE Yapay Zeka Beyni:
    - Yerel Ollama (qwen3:4b / mistral / otomatik model seçimi) ile çalışır.
    - Bilgisayar analizi, döküman oluşturma, Windows kontrolü ve internet araştırması araçlarını
      hem hızlı yerel yönlendiriciyle hem de LLM JSON araç çağrısıyla (Tool Calling) çalıştırır.
    """

    _YES_WORDS = ("evet", "onayla", "onaylıyorum", "tamam", "doğru", "kabul", "onay", "evet onaylıyorum")
    _NO_WORDS = ("hayır", "hayir", "iptal", "vazgeç", "vazgec", "istemiyorum")

    _NON_APP_WORDS = {
        "bu", "şu", "su", "o", "konuyu", "konu", "bunu", "şunu", "sunu", "onu",
        "biraz", "detaylı", "detayli", "kapıyı", "kapiyi", "pencereyi",
        "ışığı", "isigi", "gözünü", "gozunu", "kalbini", "zihnini",
        "araştırma", "arastirma", "sohbet", "konuşma", "konusma",
    }

    @classmethod
    def _plausible_target(cls, target: str) -> bool:
        """'X aç / X kapat' kalıbı yalnızca kısa bir uygulama adı ya da yol gibi görünüyorsa uygulanır;
        uzun cümleler ('hava nasıl olur pencereyi aç' gibi) sohbet olarak yapay zekaya gider."""
        if re.search(r"[\\/]|\.(?:exe|lnk|bat|cmd)$|^[a-zA-Z]:", target):
            return True
        words = tr_lower(target).split()
        if not words or len(words) > 4 or re.search(r"[,;?!]", target):
            return False
        if any(w in cls._NON_APP_WORDS for w in words):
            return False
        return True

    def __init__(self, config: dict, on_state: Optional[Callable[[str], None]] = None,
                 on_log: Optional[Callable[[str, str], None]] = None):
        self.cfg = config
        self.ollama_cfg = config.get("ollama", {})
        self.base_url = self.ollama_cfg.get("base_url", "http://127.0.0.1:11434").rstrip("/")
        self.model = self.ollama_cfg.get("model", "qwen2.5:3b")
        self.fallback_models = self.ollama_cfg.get(
            "fallback_models",
            ["llama3.2:3b", "gemma2:2b", "qwen2.5:1.5b", "llama3.2:1b", "qwen3:4b", "mistral"],
        )
        self.num_ctx = int(self.ollama_cfg.get("num_ctx", 2048))
        self.temperature = float(self.ollama_cfg.get("temperature", 0.5))
        self.disable_thinking = bool(self.ollama_cfg.get("disable_thinking", True))
        self.auto_switch_fast_model = bool(self.ollama_cfg.get("auto_switch_fast_model", True))
        self.user_title = config.get("user_title", "Efendim")
        self.docs_dir = config.get("documents_dir", "JALE_Dokumanlar")

        self.on_state = on_state or (lambda s: None)
        self.on_log = on_log or (lambda role, msg: None)
        self.history = []
        self.pending_action = None
        self.pending_action_at = 0.0
        self.keep_alive = normalize_keep_alive(self.ollama_cfg.get("keep_alive", -1))
        self.num_predict = int(self.ollama_cfg.get("num_predict", 256))
        self.request_timeout = float(self.ollama_cfg.get("request_timeout", 60))
        self.stream_chunk_timeout = float(self.ollama_cfg.get("stream_chunk_timeout", 30))
        self.retry_on_timeout = bool(self.ollama_cfg.get("retry_on_timeout", True))
        self._model_warm = False
        self._warmup_done = threading.Event()
        self._ollama_start_tried = False
        self._ollama_lock = threading.Lock()
        self._cancel_event = threading.Event()
        v8_cfg = config.get("v8_modules", {}) or {}
        http_timeout = int(v8_cfg.get("http_timeout", 6))
        self.news_center = NewsCenter(
            timeout=http_timeout,
            ollama_url=self.base_url,
            user_title=self.user_title,
            cache_ttl=int(v8_cfg.get("news_cache_ttl", 600)),
        )
        self.bekci = BekciAnalyzer(user_title=self.user_title)
        self.briefing = BriefingEngine(config=config, news_center=self.news_center)
        self.live_radar = LiveRadar(timeout=min(http_timeout, 5), user_title=self.user_title, bekci=self.bekci)
        self.meeting = MeetingManager(docs_dir=self.docs_dir, user_title=self.user_title)
        self.media_library = MediaLibraryManager(user_title=self.user_title)
        self.ai_hub = AIHub(config=config, on_log=self.on_log)
        self.auto_web_search = bool(config.get("ai_hub", {}).get("auto_web_search", True))
        self.default_city = str(config.get("v8_modules", {}).get("city", "Balıkesir"))
        self.last_provider = self.model
        # Pencere Ollama'yı beklemeden açılsın: sunucuyu başlatma ve model ön yükleme arka plan iş parçacığında yapılır.
        self.active_model = self._detect_available_model() if self._ollama_alive(0.5) else self.model
        threading.Thread(target=self._warm_up, name="JALE-OLLAMA-WARMUP", daemon=True).start()

    def cancel_current(self):
        """Devam eden akışlı yapay zeka isteğini anında iptal eder."""
        self._cancel_event.set()

    def _ollama_alive(self, timeout: float = 2.0) -> bool:
        try:
            with local_urlopen(f"{self.base_url}/api/tags", timeout=timeout):
                return True
        except Exception:
            return False

    def ensure_ollama_running(self, wait_seconds: float = 25.0) -> bool:
        """Ollama kapalıysa kendisi başlatır (ollama serve) ve hazır olmasını bekler."""
        if self._ollama_alive():
            return True
        with self._ollama_lock:
            if self._ollama_alive():
                return True
            if self._ollama_start_tried:
                return False
            self._ollama_start_tried = True
            return self._start_ollama_server(wait_seconds)

    def _start_ollama_server(self, wait_seconds: float) -> bool:
        exe = shutil.which("ollama")
        if not exe and os.name == "nt":
            for cand in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe"),
                         os.path.join(os.environ.get("ProgramFiles", ""), "Ollama", "ollama.exe")):
                if cand and os.path.isfile(cand):
                    exe = cand
                    break
        if not exe:
            self.on_log("SYSTEM", "Ollama bulunamadı. https://ollama.com/download adresinden kurun.")
            return False
        try:
            env = dict(os.environ)
            env.setdefault("OLLAMA_KEEP_ALIVE", "-1")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            subprocess.Popen([exe, "serve"], env=env, creationflags=flags, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.on_log("SYSTEM", "Ollama kapalıydı, otomatik başlatılıyor...")
        except Exception as exc:
            self.on_log("SYSTEM", f"Ollama başlatılamadı: {exc}")
            return False
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if self._ollama_alive():
                return True
            time.sleep(0.7)
        return False

    def _warm_up(self):
        """Modeli arka planda belleğe yükler; ilk komuttaki 'timed out' gecikmesini ortadan kaldırır."""
        try:
            if not self.ensure_ollama_running():
                return
            self.active_model = self._detect_available_model()
            self.on_log("SYSTEM", f"Yapay zeka modeli ({self.active_model}) belleğe yükleniyor...")
            body = json.dumps({
                "model": self.active_model,
                "prompt": "",
                "stream": False,
                "keep_alive": self.keep_alive,
                "options": {"num_ctx": self.num_ctx},
            }).encode("utf-8")
            req = urllib.request.Request(f"{self.base_url}/api/generate", data=body,
                                         headers={"Content-Type": "application/json"}, method="POST")
            with local_urlopen(req, timeout=90):
                pass
            self._model_warm = True
            self.on_log("SYSTEM", f"Yapay zeka modeli ({self.active_model}) hazır.")
            if self.ai_hub.enabled:
                inv = self.ai_hub.discover(force=True)
                self.on_log(
                    "SYSTEM",
                    f"AI Merkezi tarandı: {inv['total_queryable']} sorgulanabilir kaynak "
                    f"({'Çevrimiçi' if inv['online'] else 'Çevrimdışı'})."
                )
        except Exception as exc:
            self.on_log("SYSTEM", f"Model ön yükleme başarısız: {exc}")
        finally:
            self._warmup_done.set()

    def _detect_available_model(self) -> str:
        try:
            req = urllib.request.Request(f"{self.base_url}/api/tags")
            with local_urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            installed = [m.get("name", "") for m in data.get("models", [])]
            if not installed:
                return self.model
            # Tercih edilen model tam veya önek eşleşmesi
            for pref in [self.model] + self.fallback_models:
                p_low = pref.lower()
                for inst in installed:
                    i_low = inst.lower()
                    if i_low == p_low or i_low.startswith(p_low + ":"):
                        return inst
            # Eşleşme yoksa kurulu modeller arasından en küçük/hızlı olanı seç
            return sorted(installed, key=model_speed_rank)[0]
        except Exception:
            return self.model

    def _system_prompt(self) -> str:
        """Sabit sistem istemi: her dakika değişen saat/tarih eklenmez, böylece Ollama KV önbelleği bozulmaz."""
        return f"""Sen JALE'sin; {self.user_title}'in kişisel, zeki, kibar, doğal konuşan Türkçe yapay zeka masaüstü asistanısın.

GÖREV KURALLARI:
1. Kullanıcıya her zaman nazikçe '{self.user_title}' diye hitap et.
2. Sesli okunacağın için yanıtların akıcı, net, gereksiz yıldız/markdown işaretlerinden arındırılmış ve kısa-öz olsun (istenen detaylı raporlar hariç).
3. Aşağıdaki araçlardan biri gerekiyorsa SADECE tek bir geçerli JSON objesi döndür, başka hiçbir açıklama ekleme:
   - Bilgisayar analizi: {{"tool": "analyze_pc", "args": {{"save_report": false}}}}
   - Döküman oluşturma: {{"tool": "create_document", "args": {{"title": "Başlık", "doc_type": "docx", "topic_or_content": "İçerik veya konu"}}}}
     (doc_type seçenekleri: "docx", "pdf", "xlsx", "txt", "md")
   - Windows kontrolü: {{"tool": "windows_control", "args": {{"action": "open_app|close_app|open_url|open_folder|open_file|volume_up|volume_down|volume_mute|screenshot|lock|sleep|shutdown|restart|cancel_shutdown", "target": "hedef"}}}}
   - Uygulama yönetimi: program başlatma/kapatma ve dosya/klasör açma komutlarında windows_control aracını kullan.
   - Dosya/klasör işlemlerinde tam yolu target alanına koy; kalıcı silme yapma, yalnızca kullanıcının açık talebiyle Geri Dönüşüm Kutusu'na taşı.
   - İnternet araştırması: {{"tool": "web_search", "args": {{"query": "aranacak konu", "save_doc": false, "doc_type": "docx"}}}}
   - Tam Brifing (hava, döviz, sistem, gündem): {{"tool": "briefing", "args": {{"mode": "full|weather|markets"}}}}
   - Haber Merkezi: {{"tool": "news_center", "args": {{"category": "gundem|ekonomi|teknoloji|spor|dunya|bilim", "limit": 5}}}}
   - Bekçi Güvenlik Analizi (link/SMS/mail): {{"tool": "bekci_analyze", "args": {{"text": "şüpheli metin veya link"}}}}
   - Ultron Gözü Canlı Radar (deprem/uçuş): {{"tool": "live_radar", "args": {{"focus": "all|deprem|ucus"}}}}
   - Toplantı ve Tutanak: {{"tool": "meeting", "args": {{"action": "start|note|status|end", "text": "başlık veya not"}}}}
   - Kitaplık ve Medya: {{"tool": "media_library", "args": {{"action": "list|add|recommend|youtube", "text": "kitap adı veya konu"}}}}
4. Araç gerekmiyorsa normal Türkçe konuşma metniyle doğrudan yanıt ver."""

    def _call_ollama_stream(
        self,
        messages: list,
        temperature: Optional[float] = None,
        model_override: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        num_ctx_override: Optional[int] = None,
        num_predict_override: Optional[int] = None,
        timeout_override: Optional[float] = None,
        _compat_retry: bool = False,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Proxy'siz, akışlı (stream=True), ilk-token korumalı ve anında iptal edilebilir Ollama /api/chat çağrısı."""
        ev = cancel_event or self._cancel_event
        if ev.is_set():
            return None, "cancelled"

        model = model_override or self.active_model or self.model
        req_messages = list(messages)
        if self.disable_thinking and "qwen3" in model.lower():
            if req_messages and req_messages[-1].get("role") == "user" and not str(req_messages[-1].get("content", "")).endswith("/no_think"):
                req_messages[-1] = {
                    "role": "user",
                    "content": str(req_messages[-1]["content"]) + " /no_think",
                }

        payload = {
            "model": model,
            "messages": req_messages,
            "stream": True,
            "options": {
                "num_ctx": int(num_ctx_override) if num_ctx_override else self.num_ctx,
                "num_predict": int(num_predict_override) if num_predict_override else self.num_predict,
                "temperature": self.temperature if temperature is None else temperature,
            },
        }
        if not _compat_retry:
            payload["keep_alive"] = normalize_keep_alive(self.keep_alive)
            if self.disable_thinking and supports_thinking_flag(model):
                payload["think"] = False

        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        if timeout_override is not None:
            total_budget = float(timeout_override)
        else:
            total_budget = min(max(self.request_timeout, 55.0), 65.0)
        socket_timeout = min(max(total_budget, self.stream_chunk_timeout), 65.0)
        deadline = time.monotonic() + total_budget
        chunks = []

        try:
            with local_urlopen(req, timeout=socket_timeout) as resp:
                if hasattr(resp, "readline"):
                    while True:
                        if ev.is_set():
                            return None, "cancelled"
                        if time.monotonic() > deadline:
                            partial = clean_llm_text("".join(chunks))
                            if partial:
                                self._model_warm = True
                                self.last_provider = f"ollama:{model}"
                                return partial, None
                            return None, "timed out"
                        raw_line = resp.readline()
                        if not raw_line:
                            break
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        piece = str((obj.get("message") or {}).get("content", ""))
                        if piece:
                            chunks.append(piece)
                        if obj.get("done"):
                            break
                else:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    piece = str((data.get("message") or {}).get("content", ""))
                    if piece:
                        chunks.append(piece)

            if ev.is_set():
                return None, "cancelled"

            self._model_warm = True
            text = clean_llm_text("".join(chunks))
            if not text:
                return None, "boş yanıt"
            self.last_provider = f"ollama:{model}"
            return text, None
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None, f"404:'{model}' modeli kurulu değil"
            detail = ""
            try:
                raw_err = e.read().decode("utf-8", errors="replace").strip()
                if raw_err:
                    try:
                        detail = str(json.loads(raw_err).get("error", raw_err)).strip()
                    except json.JSONDecodeError:
                        detail = raw_err[:160]
            except Exception:
                pass
            if e.code == 400 and not _compat_retry and not ev.is_set():
                return self._call_ollama_stream(
                    messages,
                    temperature=temperature,
                    model_override=model,
                    cancel_event=ev,
                    num_ctx_override=num_ctx_override,
                    num_predict_override=num_predict_override,
                    timeout_override=timeout_override,
                    _compat_retry=True,
                )
            return None, f"HTTP {e.code}: {detail}" if detail else f"HTTP {e.code}"
        except Exception as e:
            partial = clean_llm_text("".join(chunks))
            if partial and not ev.is_set():
                self._model_warm = True
                self.last_provider = f"ollama:{model}"
                return partial, None
            return None, str(e)

    def _call_ollama(self, messages: list, temperature: Optional[float] = None,
                     topic: Optional[str] = None) -> str:
        """Akışlı Ollama çağrısı; iptal edilirse durur, hata/zaman aşımında yedek model ve hafif kurtarma dener."""
        primary_model = self.active_model or self.model
        text, err = self._call_ollama_stream(messages, temperature=temperature, model_override=primary_model)
        if text:
            return text
        if err == "cancelled" or self._cancel_event.is_set():
            return ""

        is_timeout = bool(err and ("timed out" in err.lower() or "timeout" in err.lower()))
        if is_timeout:
            self._model_warm = False

        if not self._ollama_alive(1.0):
            self.ensure_ollama_running(wait_seconds=4.0)
            self.active_model = self._detect_available_model()

        is_slow_or_missing = bool(is_timeout or (err and err.startswith("404:")))

        if self.ai_hub.enabled and not self._cancel_event.is_set():
            hub_res = self.ai_hub.ask(
                messages,
                topic=topic,
                temperature=temperature,
                prefer_local_first=is_slow_or_missing,
                exclude_models=[primary_model],
                cancel_event=self._cancel_event,
            )
            if hub_res.get("cancelled"):
                return ""
            if hub_res.get("ok") and hub_res.get("answer"):
                provider = str(hub_res.get("provider") or self.active_model)
                self.last_provider = provider
                if self.auto_switch_fast_model and is_slow_or_missing and provider.startswith("ollama:"):
                    new_model = provider.split(":", 1)[1]
                    if new_model and new_model != self.active_model:
                        self.active_model = new_model
                        self._model_warm = True
                        self.on_log("SYSTEM", f"Daha hızlı modele geçildi: {new_model}")
                else:
                    self.on_log("SYSTEM", f"Yedek yapay zeka yanıt verdi: {self.last_provider}")
                return str(hub_res["answer"])

        if is_timeout and self.retry_on_timeout and not self._cancel_event.is_set():
            last_user = ""
            for m in reversed(messages):
                if m.get("role") == "user":
                    last_user = str(m.get("content", "")).strip()
                    break
            if last_user:
                self.on_log("SYSTEM", f"Model ({primary_model}) yoğunluk nedeniyle gecikti, hızlı kurtarma deneniyor...")
                lite_messages = [
                    {
                        "role": "system",
                        "content": f"Sen JALE'sin. {self.user_title}'e kısa, net, nazik ve akıcı Türkçe yanıt ver.",
                    },
                    {"role": "user", "content": last_user},
                ]
                retry_text, retry_err = self._call_ollama_stream(
                    lite_messages,
                    temperature=temperature,
                    model_override=primary_model,
                    num_ctx_override=1024,
                    num_predict_override=160,
                    timeout_override=60.0,
                )
                if retry_text:
                    return retry_text
                if retry_err == "cancelled" or self._cancel_event.is_set():
                    return ""

        if err and err.startswith("404:"):
            return (
                f"{self.user_title}, '{primary_model}' modeli Ollama'da kurulu değil ve yedek yapay zeka bulunamadı. "
                f"Komut satırında 'ollama pull {primary_model}' yazarak indirebilirsiniz."
            )
        if is_timeout:
            return (
                f"{self.user_title}, yerel yapay zeka modeli yanıt süresini aştı. "
                f"Birkaç saniye sonra tekrar deneyebilir veya daha hızlı bir model seçebilirsiniz."
            )
        return (
            f"{self.user_title}, şu an erişilebilir yerel veya çevrimiçi yapay zekalardan yanıt alınamadı. "
            f"Ollama'nın açık olduğundan veya internet bağlantınızdan emin olun. (Ayrıntı: {err or 'bilinmiyor'})"
        )

    def _fast_route(self, text: str) -> Optional[Tuple[str, str]]:
        """Çok sık kullanılan komutları sıfır gecikmeyle anında çalıştırır."""
        low = tr_lower(text).strip()

        # Kapatma/yeniden başlatma/uyku gibi işlemler ikinci bir açık onay ister.
        if self.pending_action:
            answer = re.sub(r"[^\wçğıöşü ]", "", low).strip()
            if time.time() - self.pending_action_at > 60:
                self.pending_action = None
                self.pending_action_at = 0.0
                if answer in self._YES_WORDS or answer in self._NO_WORDS:
                    return ("system", f"{self.user_title}, güvenlik nedeniyle bekleyen sistem işleminin onayı zaman aşımına uğradı.")
                # Alakasız yeni bir komutsa, süresi dolmuş onay onu engellemesin; normal akışa devam et.
        if self.pending_action:
            if answer in self._YES_WORDS:
                action = self.pending_action
                self.pending_action = None
                self.pending_action_at = 0.0
                result = windows_control(action)
                return ("tool", f"{self.user_title}, onayınız alındı. {result}")
            if answer in self._NO_WORDS or "iptal" in answer or "vazgeç" in answer:
                self.pending_action = None
                self.pending_action_at = 0.0
                return ("system", f"{self.user_title}, bekleyen sistem işlemini iptal ettim.")
            return ("system", f"{self.user_title}, bekleyen işlem: {self.pending_action}. Yürütmek için EVET, iptal etmek için HAYIR deyin.")

        # Sistem/ses komutları uygulama aç-kapat kalıplarından ÖNCE eşleşmeli ('sesi kapat' bir uygulama değildir).
        if any(k in low for k in ["ekran görüntüsü al", "screenshot al"]):
            msg = windows_control("screenshot")
            return ("tool", f"{self.user_title}, {msg}")

        if any(k in low for k in ["ekranı kilitle", "bilgisayarı kilitle"]):
            msg = windows_control("lock")
            return ("tool", f"{self.user_title}, {msg}")

        if any(k in low for k in ["sesi aç", "sesi artır", "sesi yükselt", "sesi büyüt"]):
            msg = windows_control("volume_up")
            return ("tool", f"{self.user_title}, {msg}")

        if any(k in low for k in ["sesi kıs", "sesi azalt"]):
            msg = windows_control("volume_down")
            return ("tool", f"{self.user_title}, {msg}")

        if any(k in low for k in ["sessize al", "sesi kapat"]):
            msg = windows_control("volume_mute")
            return ("tool", f"{self.user_title}, {msg}")

        if "kapatmayı iptal" in low or ("iptal et" in low and "kapat" in low):
            msg = windows_control("cancel_shutdown")
            return ("tool", f"{self.user_title}, {msg}")

        if "uyku moduna al" in low or "bilgisayarı uyut" in low:
            self.pending_action = "sleep"
            self.pending_action_at = time.time()
            return ("system", f"{self.user_title}, bilgisayar uyku moduna alınacak. Devam etmek için EVET, iptal etmek için HAYIR deyin.")

        if "bilgisayarı kapat" in low:
            self.pending_action = "shutdown"
            self.pending_action_at = time.time()
            return ("system", f"{self.user_title}, bilgisayar 30 saniyelik geri sayımla kapatılacak. Devam etmek için EVET, iptal etmek için HAYIR deyin.")

        if "bilgisayarı yeniden başlat" in low:
            self.pending_action = "restart"
            self.pending_action_at = time.time()
            return ("system", f"{self.user_title}, bilgisayar yeniden başlatılacak. Devam etmek için EVET, iptal etmek için HAYIR deyin.")

        if any(k in low for k in ["müziği duraklat", "müziği durdur", "müziği devam ettir", "oynat duraklat", "medyayı duraklat"]):
            return ("tool", f"{self.user_title}, {windows_control('media_play_pause')}")

        if any(k in low for k in ["sonraki şarkı", "sonraki parça", "şarkıyı geç", "sıradaki şarkı"]):
            return ("tool", f"{self.user_title}, {windows_control('media_next')}")

        if any(k in low for k in ["önceki şarkı", "önceki parça", "şarkıyı geri al"]):
            return ("tool", f"{self.user_title}, {windows_control('media_prev')}")


        # Uygulama aç/kapat komutlarını LLM beklemeden doğrudan uygula.
        clean = re.sub(r"[.!?]+$", "", text.strip()).strip()
        folder_aliases = {
            "dökümanlar klasörünü aç": "jale", "belgelerimi aç": "belgeler",
            "masaüstünü aç": "masaüstü", "masaüstü klasörünü aç": "masaüstü",
            "masaüstü aç": "masaüstü", "indirilenleri aç": "indirilenler",
            "indirilenler klasörünü aç": "indirilenler", "indirilenler aç": "indirilenler",
            "resimleri aç": "resimler", "resimler klasörünü aç": "resimler",
            "videoları aç": "videolar", "müzikleri aç": "müzik",
        }
        normalized_folder_command = re.sub(r"[.!?]+$", "", low).strip()
        if normalized_folder_command in folder_aliases:
            msg = windows_control("open_folder", folder_aliases[normalized_folder_command])
            return ("tool", f"{self.user_title}, {msg}")

        app_open = re.match(r"^(?:uygulamayı aç|programı aç|uygulama aç|program aç)\s+(.+)$", clean, flags=re.IGNORECASE)
        app_open_simple = re.match(r"^(.+?)\s+(?:aç|başlat|çalıştır)$", clean, flags=re.IGNORECASE)
        if app_open or app_open_simple:
            target = (app_open or app_open_simple).group(1).strip().strip('"“”')
            target = re.sub(r"(?:'n[ıiuü]|’n[ıiuü]|n[ıiuü]|'ı|'i|'u|'ü|’ı|’i|’u|’ü)$", "", target, flags=re.IGNORECASE).strip()
            # Avoid treating system power commands, sentences, or URLs as app names.
            if (target and len(target) <= 500 and "bilgisayar" not in target.casefold()
                    and not target.startswith(("http://", "https://")) and (app_open or self._plausible_target(target))):
                msg = windows_control("open_app", target)
                return ("tool", f"{self.user_title}, {msg}")

        app_close = re.match(r"^(?:uygulamayı kapat|programı kapat|uygulama kapat|program kapat|kapat)\s+(.+)$", clean, flags=re.IGNORECASE)
        app_close_simple = re.match(r"^(.+?)\s+(?:kapat|sonlandır)$", clean, flags=re.IGNORECASE)
        if app_close or app_close_simple:
            target = (app_close or app_close_simple).group(1).strip().strip('"“”')
            target = re.sub(r"(?:'n[ıiuü]|’n[ıiuü]|n[ıiuü]|'ı|'i|'u|'ü|’ı|’i|’u|’ü)$", "", target, flags=re.IGNORECASE).strip()
            if (target and len(target) <= 120 and "bilgisayar" not in target.casefold()
                    and target.casefold() not in {"pc", "sistemi", "windowsu", "windows"}
                    and (app_close or self._plausible_target(target))):
                msg = windows_control("close_app", target)
                return ("tool", f"{self.user_title}, {msg}")

        file_open = re.match(r"^(?:dosyayı aç|dosya aç|belgeyi aç|dosya yolunu aç)\s+(.+)$", clean, flags=re.IGNORECASE)
        folder_open = re.match(r"^(?:klasörü aç|klasör aç|klasörünü aç|dizini aç)\s+(.+)$", clean, flags=re.IGNORECASE)
        if file_open or folder_open:
            target = (file_open or folder_open).group(1).strip().strip('"“”')
            msg = windows_control("open_file" if file_open else "open_folder", target)
            return ("tool", f"{self.user_title}, {msg}")

        file_close = re.match(r"^(?:dosyayı kapat|belgeyi kapat|dosya penceresini kapat)\s+(.+)$", clean, flags=re.IGNORECASE)
        if file_close:
            target = file_close.group(1).strip().strip('"“”')
            msg = windows_control("close_file", target)
            return ("tool", f"{self.user_title}, {msg}")

        if any(phrase in low for phrase in ["çalışan uygulamaları listele", "açık uygulamaları göster", "uygulamaları listele"]):
            result = list_running_apps(limit=35)
            if not result.get("ok"):
                return ("tool", f"{self.user_title}, {result.get('error', 'Uygulama listesi alınamadı.')}")
            names = [item.get("name", "Bilinmeyen") for item in result.get("items", [])[:20]]
            return ("tool", f"{self.user_title}, çalışan uygulamalar: " + (", ".join(names) if names else "aktif uygulama bulunamadı."))

        if any(k in low for k in [
            "sesimi net duyuyor musun", "sesimi duyuyor musun", "beni duyuyor musun",
            "sesim geliyor mu", "sesim net geliyor mu", "orada mısın", "oradasın değil mi",
        ]):
            return ("system", f"Evet {self.user_title}, sesinizi net bir şekilde duyuyorum. Buyurun, nasıl yardımcı olabilirim?")

        if any(k in low for k in ["saat kaç", "saati söyle", "saat kaçtı"]):
            now = datetime.datetime.now().strftime("%H:%M")
            return ("system", f"{self.user_title}, şu an saat {now}.")

        if any(k in low for k in ["bugün günlerden ne", "tarih ne", "bugünün tarihi"]):
            gunler = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]
            now = datetime.datetime.now()
            return ("system", f"{self.user_title}, bugün {now.strftime('%d.%m.%Y')} {gunler[now.weekday()]}.")

        if any(k in low for k in ["bilgisayarı analiz et", "sistemi analiz et", "pc analizi", "sistem durumu", "donanım raporu"]):
            self.on_state("THINKING")
            report = analyze_pc(detailed=True)
            if "rapor" in low or "kaydet" in low or "belge" in low:
                res = create_document("Bilgisayar Sistem Analiz Raporu", report, "docx", self.docs_dir)
                return ("tool", f"{self.user_title}, bilgisayarınızı analiz ettim ve Word raporu olarak kaydettim.\n{report}\n{res['message']}")
            return ("tool", f"{self.user_title}, güncel sistem analiziniz şöyle:\n{report}")

        # --- JALE v8.0 Jarvis Entegrasyon Hızlı Rotaları ---
        if any(k in low for k in ["aydınlat beni", "aydinlat beni", "brifing ver", "sabah brifingi", "günlük brifing", "gündem brifingi"]):
            self.on_state("SEARCHING")
            res = self.briefing.get_voice_briefing(news_limit=3)
            return ("tool", str(res.get("sesli_metin", "")))

        if any(k in low for k in ["hava durumu", "hava nasıl", "hava kac derece", "hava kaç derece"]):
            self.on_state("SEARCHING")
            w = self.briefing.get_weather()
            if w:
                return ("tool", f"{self.user_title}, {w['city']} için hava {w['description'].lower()}, sıcaklık {w['temp']} derece, gün içinde en yüksek {w['max']}, en düşük {w['min']} derece.")
            return ("tool", f"{self.user_title}, hava durumu servisine şu an ulaşılamıyor.")

        if any(k in low for k in ["döviz kuru", "döviz kurları", "dolar ne kadar", "euro ne kadar", "piyasa özeti"]):
            self.on_state("SEARCHING")
            m = self.briefing.get_markets()
            if m and m.get("items"):
                metin = ", ".join(f"{it['name']} {it['value']:.2f} lira" for it in m["items"])
                return ("tool", f"{self.user_title}, Merkez Bankası ({m['date']}) kurlarına göre {metin}.")
            return ("tool", f"{self.user_title}, döviz kurlarına şu an ulaşılamıyor.")

        agenda_add = re.match(r"^(?:ajandama ekle|ajandaya ekle|hatırlatma ekle)\s+(.+)$", clean, flags=re.IGNORECASE)
        if agenda_add:
            res = self.briefing.add_agenda_item(agenda_add.group(1))
            return ("tool", f"{self.user_title}, {res['message']}")

        if any(k in low for k in ["ajandamı oku", "ajandamı göster", "ajandada ne var"]):
            items = self.briefing.list_agenda()
            if not items:
                return ("tool", f"{self.user_title}, ajandanızda şu an kayıtlı not bulunmuyor.")
            ozet = "; ".join(f"{i.get('saat', '')} {i.get('not', '')}".strip() for i in items[-5:])
            return ("tool", f"{self.user_title}, ajandanızda {len(items)} kayıt var: {ozet}.")

        if any(k in low for k in ["haber bülteni", "haberleri oku", "son dakika haber", "ekonomi haberleri", "teknoloji haberleri", "spor haberleri", "dünya haberleri", "bilim haberleri"]):
            self.on_state("SEARCHING")
            cat = "gundem"
            for c_key in ("ekonomi", "teknoloji", "spor", "dünya", "dunya", "bilim"):
                if c_key in low:
                    cat = c_key
                    break
            res = self.news_center.get_voice_briefing(category=cat, limit=5)
            return ("tool", str(res.get("sesli_metin", "")))

        fact_match = re.match(r"^(?:iddia doğrula|doğrula|teyit et)\s+(.+)$", clean, flags=re.IGNORECASE)
        if fact_match:
            self.on_state("THINKING")
            ans = self.news_center.fact_check_local(fact_match.group(1), model=self.active_model or self.model)
            return ("tool", ans)

        bekci_match = re.match(r"^(?:bekçi analiz et|bekci analiz et|bu linki kontrol et|linki kontrol et|bu mesajı kontrol et|mesajı kontrol et|güvenlik analizi)\s+(.+)$", clean, flags=re.IGNORECASE)
        if bekci_match:
            rep = self.bekci.analyze_text(bekci_match.group(1))
            return ("tool", str(rep.get("sesli_metin", "")))

        if any(k in low for k in ["son depremler", "deprem var mı", "deprem raporu", "kandilli"]):
            self.on_state("SEARCHING")
            rep = self.live_radar.get_voice_summary(focus="deprem")
            return ("tool", str(rep.get("sesli_metin", "")))

        if any(k in low for k in ["ultron gözü", "ultron gozu", "canlı radar", "canli radar"]):
            self.on_state("SEARCHING")
            rep = self.live_radar.get_voice_summary(focus="all")
            return ("tool", str(rep.get("sesli_metin", "")))

        if any(k in low for k in ["türkiye uçuş durumu", "canlı uçuşlar", "hava sahası durumu"]):
            self.on_state("SEARCHING")
            rep = self.live_radar.get_voice_summary(focus="ucus")
            return ("tool", str(rep.get("sesli_metin", "")))

        mt_start = re.match(r"^(?:toplantı başlat|toplantıyı başlat)(?:\s+(.+))?$", clean, flags=re.IGNORECASE)
        if mt_start:
            title = (mt_start.group(1) or "Genel Toplantı").strip()
            return ("tool", self.meeting.start_meeting(title)["sesli_metin"])

        mt_note = re.match(r"^(?:toplantıya not ekle|toplantı notu ekle|toplantı notu)\s+(.+)$", clean, flags=re.IGNORECASE)
        if mt_note:
            return ("tool", self.meeting.add_note(mt_note.group(1))["sesli_metin"])

        if any(k in low for k in ["toplantıyı bitir", "toplantıyı sonlandır", "tutanak oluştur", "toplantı tutanağı oluştur"]):
            res = self.meeting.end_and_generate_minutes()
            return ("tool", res["sesli_metin"])

        if any(k in low for k in ["toplantı durumu", "aktif toplantı"]):
            return ("tool", self.meeting.get_status()["sesli_metin"])

        book_add = re.match(r"^(?:kitaplığa ekle|kitaplığıma ekle|kitap ekle)\s+(.+)$", clean, flags=re.IGNORECASE)
        if book_add:
            return ("tool", self.media_library.add_book(book_add.group(1))["sesli_metin"])

        if any(k in low for k in ["kitaplığım", "kitaplığımı listele", "kitaplarımı listele"]):
            return ("tool", self.media_library.list_books()["sesli_metin"])

        book_rec = re.match(r"^(?:kitap öner|bana kitap öner|okuma önerisi)(?:\s+(.+))?$", clean, flags=re.IGNORECASE)
        if book_rec:
            topic = (book_rec.group(1) or "").strip()
            return ("tool", self.media_library.recommend_books(topic=topic)["sesli_metin"])

        yt_match = re.match(r"^(?:youtube'da ara|youtubeda ara|youtube ara)\s+(.+)$", clean, flags=re.IGNORECASE)
        if yt_match:
            return ("tool", self.media_library.open_youtube_search(yt_match.group(1))["sesli_metin"])

        # --- JALE v8.3 Çoklu Yapay Zeka Merkezi Hızlı Rotaları ---
        if any(k in low for k in [
            "yapay zekaları tara", "yapay zekalari tara", "yüklü yapay zekalar",
            "yuklu yapay zekalar", "hangi yapay zekalar var", "ai taraması",
            "ai taramasi", "yapay zeka taraması", "yapay zeka taramasi",
        ]):
            self.on_state("SEARCHING")
            return ("tool", self.ai_hub.format_inventory_report(user_title=self.user_title, force=True))

        ai_research = re.match(
            r"^(?:yapay zekalarla araştır|yapay zekalarla arastir|yapay zekalara sor|ai ile araştır|ai ile arastir)\s+(.+)$",
            clean,
            flags=re.IGNORECASE,
        )
        if ai_research:
            q = ai_research.group(1).strip()
            self.on_state("SEARCHING")
            sr = web_search(q, max_results=5)
            web_summary = sr["summary_text"] if sr.get("online") and sr.get("results") else ""
            res = self.ai_hub.research(
                q,
                web_summary=web_summary,
                system_prompt=f"Sen JALE'sin. {self.user_title}'e akıcı, doğru ve net Türkçe araştırma özeti ver.",
                multi_source=True,
                cancel_event=self._cancel_event,
            )
            if res.get("cancelled") or self._cancel_event.is_set():
                return ("system", "")
            if res.get("ok") and res.get("answer"):
                provs = ", ".join(res.get("providers") or [])
                if provs:
                    self.last_provider = provs
                    self.on_log("SYSTEM", f"Araştırma kaynakları: {provs}")
                return ("tool", res["answer"])
            if web_summary:
                return ("tool", f"{self.user_title}, internet aramasından şu bulgulara ulaştım:\n{web_summary}")
            return ("tool", f"{self.user_title}, şu an aktif yapay zekalardan araştırma yanıtı alınamadı.")

        return None

    def _try_parse_tool_json(self, raw: str) -> Optional[dict]:
        """LLM çıktısından JSON araç çağrısını güvenli şekilde ayıklar."""
        raw = raw.strip()
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not match:
            return None
        try:
            obj = json.loads(match.group(0))
            if isinstance(obj, dict) and "tool" in obj:
                return obj
        except Exception:
            return None
        return None

    def _execute_tool(self, tool_call: dict, user_text: str) -> str:
        tool_name = tool_call.get("tool", "")
        args = tool_call.get("args", {}) or {}

        if tool_name == "analyze_pc":
            report = analyze_pc(detailed=True)
            if args.get("save_report"):
                res = create_document("Bilgisayar Sistem Analizi", report, "docx", self.docs_dir)
                return f"{self.user_title}, sistem analizi tamamlandı ve {res['message']}\n{report}"
            return f"{self.user_title}, bilgisayar analiziniz hazır:\n{report}"

        elif tool_name == "windows_control":
            action = str(args.get("action", "")).lower().strip()
            if action in ("sleep", "uyku", "shutdown", "kapat", "restart", "yeniden_baslat"):
                self.pending_action = action
                self.pending_action_at = time.time()
                return f"{self.user_title}, {action} işlemi için açık onay gerekiyor. Yürütmek için EVET, iptal etmek için HAYIR deyin."
            res = windows_control(action, args.get("target", ""))
            return f"{self.user_title}, {res}"

        elif tool_name == "create_document":
            title = args.get("title") or "JALE Belgesi"
            doc_type = args.get("doc_type") or "docx"
            topic = args.get("topic_or_content") or user_text
            # Eğer içerik kısaysa Ollama ile zengin profesyonel içerik üret
            if len(topic) < 180:
                self.on_state("THINKING")
                gen_prompt = (
                    f"'{title}' başlıklı, Türkçe, düzenli alt başlıkları ve maddeleri olan kapsamlı, "
                    f"profesyonel bir döküman içeriği yaz. Konu/istek: {topic}"
                )
                content = self._call_ollama([
                    {"role": "system", "content": "Sen uzman bir Türkçe içerik ve döküman yazarısın."},
                    {"role": "user", "content": gen_prompt}
                ], temperature=0.5)
            else:
                content = topic
            res = create_document(title, content, doc_type, self.docs_dir)
            return f"{self.user_title}, {res['message']}. Masaüstündeki {self.docs_dir} klasörüne kaydedildi."

        elif tool_name == "web_search":
            query = args.get("query") or user_text
            self.on_state("SEARCHING")
            self.on_log("SYSTEM", f"İnternette araştırılıyor: {query}")
            sr = web_search(query, max_results=5, default_city=self.default_city)
            if not sr["online"]:
                local_ans = self._call_ollama([
                    {"role": "system", "content": self._system_prompt()},
                    {"role": "user", "content": f"İnternet yok. Kendi bilgilerinle kısaca yanıtla: {query}"}
                ], topic="research")
                if not local_ans:
                    return ""
                return f"{self.user_title}, şu an internet bağlantısı yok ama yerel bilgime göre şöyle söyleyebilirim: {local_ans}"

            # Nöbetçi eczane sorgularında canlı veriyi bozmadan doğrudan ve eksiksiz sun
            if sr.get("source") == "nobetci_eczane" and sr.get("results"):
                loc = sr.get("location") or self.default_city
                today_str = datetime.datetime.now().strftime("%d.%m.%Y")
                answer = f"{self.user_title}, {today_str} itibarıyla {loc} nöbetçi eczaneleri:\n{sr['summary_text']}"
                if args.get("save_doc"):
                    doc_type = args.get("doc_type") or "docx"
                    res = create_document(f"Nobetci_Eczane_{loc[:20]}", answer, doc_type, self.docs_dir)
                    return f"{answer}\n\nAyrıca belge olarak kaydettim: {res['message']}"
                return answer

            today_str = datetime.datetime.now().strftime("%d.%m.%Y")
            web_summary = f"Bugünün tarihi: {today_str}\n" + (sr["summary_text"] if sr.get("results") else "")
            answer = ""
            if self.ai_hub.enabled:
                res = self.ai_hub.research(
                    user_text,
                    web_summary=web_summary,
                    system_prompt=f"Sen JALE'sin. {self.user_title}'e net, güvenilir ve akıcı Türkçe bilgi ver.",
                    multi_source=bool(args.get("multi_ai", False)),
                    cancel_event=self._cancel_event,
                )
                if res.get("cancelled") or self._cancel_event.is_set():
                    return ""
                if res.get("ok") and res.get("answer"):
                    answer = str(res["answer"])
                    provs = ", ".join(res.get("providers") or [])
                    if provs:
                        self.last_provider = provs
                        self.on_log("SYSTEM", f"Araştırma sentezleyici: {provs}")

            if not answer:
                synth_prompt = (
                    f"Kullanıcının sorusu: {user_text}\n\n"
                    f"İnternet araştırma sonuçları:\n{sr['summary_text']}\n\n"
                    f"Bu sonuçlara dayanarak {self.user_title}'e akıcı, doğru ve net bir Türkçe özet yanıt ver."
                )
                answer = self._call_ollama([
                    {"role": "system", "content": f"Sen JALE'sin. {self.user_title}'e net, güvenilir Türkçe bilgi ver."},
                    {"role": "user", "content": synth_prompt}
                ], temperature=0.4, topic="research")

            if self._cancel_event.is_set():
                return ""
            if (not answer or "yanıt alınamadı" in answer.lower()) and sr.get("results"):
                answer = f"{self.user_title}, internetten bulduğum özet sonuçlar:\n{sr['summary_text']}"

            if args.get("save_doc"):
                doc_type = args.get("doc_type") or "docx"
                doc_content = f"Araştırma Konusu: {query}\n\n## Özet\n{answer}\n\n## Kaynak Özeti\n{sr['summary_text']}"
                res = create_document(f"Arastirma_{query[:30]}", doc_content, doc_type, self.docs_dir)
                return f"{answer}\n\nAyrıca araştırmayı belge olarak kaydettim: {res['message']}"
            return answer

        elif tool_name == "briefing":
            mode = str(args.get("mode", "full")).lower()
            if mode == "weather":
                w = self.briefing.get_weather()
                return f"{self.user_title}, {w['city']} hava durumu: {w['description']}, {w['temp']} derece." if w else f"{self.user_title}, hava durumu alınamadı."
            if mode == "markets":
                m = self.briefing.get_markets()
                return f"{self.user_title}, kurlar: " + ", ".join(f"{i['name']} {i['value']:.2f}" for i in m["items"]) if m else f"{self.user_title}, kurlar alınamadı."
            return str(self.briefing.get_voice_briefing().get("sesli_metin", ""))

        elif tool_name == "news_center":
            cat = str(args.get("category", "gundem"))
            limit = int(args.get("limit", 5))
            return str(self.news_center.get_voice_briefing(category=cat, limit=limit).get("sesli_metin", ""))

        elif tool_name == "bekci_analyze":
            return str(self.bekci.analyze_text(str(args.get("text", ""))).get("sesli_metin", ""))

        elif tool_name == "live_radar":
            focus = str(args.get("focus", "all"))
            return str(self.live_radar.get_voice_summary(focus=focus).get("sesli_metin", ""))

        elif tool_name == "meeting":
            act = str(args.get("action", "status")).lower()
            txt = str(args.get("text", ""))
            if act == "start":
                return self.meeting.start_meeting(txt or "Genel Toplantı")["sesli_metin"]
            if act == "note":
                return self.meeting.add_note(txt)["sesli_metin"]
            if act == "end":
                return self.meeting.end_and_generate_minutes()["sesli_metin"]
            return self.meeting.get_status()["sesli_metin"]

        elif tool_name == "media_library":
            act = str(args.get("action", "list")).lower()
            txt = str(args.get("text", ""))
            if act == "add":
                return self.media_library.add_book(txt)["sesli_metin"]
            if act == "recommend":
                return self.media_library.recommend_books(topic=txt)["sesli_metin"]
            if act == "youtube":
                return self.media_library.open_youtube_search(txt)["sesli_metin"]
            return self.media_library.list_books()["sesli_metin"]

        return f"{self.user_title}, istenen araç ({tool_name}) çalıştırılamadı."

    def _should_auto_web_search(self, user_text: str) -> bool:
        """Sorunun internet araştırması gerektirip gerektirmediğini akıllıca belirler."""
        low = tr_lower(user_text or "").strip()
        if not low:
            return False

        # Açık internet arama komutları her zaman çalışır
        explicit_triggers = (
            "internette ara", "internetten ara", "araştır", "arastir",
            "güncel haber", "guncel haber", "google'da ara", "googleda ara",
            "webde ara", "web'de ara",
        )
        if any(k in low for k in explicit_triggers):
            return True

        if not self.auto_web_search:
            return False

        # Kısa sohbet, selamlama ve asistan kimlik sorularını internette aratma
        small_talk = (
            "merhaba", "selam", "günaydın", "gunaydin", "iyi akşamlar", "iyi aksamlar",
            "iyi geceler", "nasılsın", "nasilsin", "naber", "ne haber",
            "teşekkür", "tesekkur", "sağ ol", "sag ol", "eyvallah", "tamam", "anladım",
            "kimsin", "sen kimsin", "adın ne", "adin ne", "ismin ne",
            "saat kaç", "saat kac", "bugün günlerden ne", "tarih ne",
        )
        if any(low == s or low.startswith(s + " ") for s in small_talk) and len(low.split()) <= 5:
            return False

        # Canlı, yerel, güncel veya bilgi gerektiren soru kalıpları
        live_and_fact_triggers = (
            "nöbetçi eczane", "nobetci eczane", "eczane",
            "bugün", "bugun", "yarın", "yarin", "dün", "dun", "şu an", "su an",
            "güncel", "guncel", "son dakika", "kaç tl", "kac tl", "fiyatı", "fiyati",
            "ne kadar", "kim kazandı", "kim kazandi", "maçı", "maci", "puan durumu",
            "sınav", "sinav", "namaz vakit", "iftar", "sahur", "sefer saat", "otobüs saat",
            "deprem", "altın", "altin", "dolar", "euro", "bitcoin", "borsa",
            "nerede", "hangisi", "ne zaman", "kimdir", "nedir", "kaç yaşında", "kac yasinda",
            "nüfusu", "nufusu", "başkenti", "baskenti", "telefon numarası", "adresi",
        )
        if any(k in low for k in live_and_fact_triggers):
            return True

        # Soru işareti ile biten genel bilgi soruları
        if low.endswith("?") and len(low.split()) >= 2:
            return True

        return False

    def process(self, user_text: str) -> str:
        user_text = (user_text or "").strip()
        if not user_text:
            return ""

        self._cancel_event.clear()
        self.on_state("THINKING")

        # 1) Hızlı yerel yönlendirme
        fast = self._fast_route(user_text)
        if fast is not None:
            _, reply = fast
            self.history.append({"role": "user", "content": user_text})
            self.history.append({"role": "assistant", "content": reply})
            self.history = self.history[-12:]
            return reply

        # 2) İnternet araştırması (açık istek veya güncel/bilgi/nöbetçi eczane sorusu)
        low = tr_lower(user_text)
        if self._should_auto_web_search(user_text):
            save_doc = any(d in low for d in ["belge", "word", "pdf", "rapor", "döküman", "dosya"])
            doc_type = "pdf" if "pdf" in low else ("xlsx" if "excel" in low else "docx")
            reply = self._execute_tool(
                {"tool": "web_search", "args": {"query": user_text, "save_doc": save_doc, "doc_type": doc_type}},
                user_text
            )
            self.history.append({"role": "user", "content": user_text})
            self.history.append({"role": "assistant", "content": reply})
            self.history = self.history[-12:]
            return reply

        # 3) Konuya göre çoklu yapay zeka (AIHub + akışlı yerel Ollama) ile akıllı karar ve sohbet
        messages = [{"role": "system", "content": self._system_prompt()}]
        messages.extend(self.history[-6:])
        messages.append({"role": "user", "content": user_text})

        topic = self.ai_hub.classify_topic(user_text)
        raw_reply = ""

        if self.ai_hub.enabled and topic in ("research", "code"):
            inv = self.ai_hub.discover()
            has_external_online = inv.get("online") and (inv.get("cloud_apis") or inv.get("active_cli_tools"))
            if has_external_online:
                hub_res = self.ai_hub.ask(
                    messages,
                    topic=topic,
                    prefer_local_first=False,
                    cancel_event=self._cancel_event,
                )
                if hub_res.get("cancelled") or self._cancel_event.is_set():
                    return ""
                if hub_res.get("ok") and hub_res.get("answer"):
                    raw_reply = str(hub_res["answer"])
                    self.last_provider = str(hub_res.get("provider") or self.active_model)
                    self.on_log("SYSTEM", f"Konu ({topic}) için seçilen yapay zeka: {self.last_provider}")

        if not raw_reply and not self._cancel_event.is_set():
            raw_reply = self._call_ollama(messages, topic=topic)

        if self._cancel_event.is_set():
            return ""

        tool_call = self._try_parse_tool_json(raw_reply)
        if tool_call:
            reply = self._execute_tool(tool_call, user_text)
        else:
            reply = raw_reply

        if self._cancel_event.is_set():
            return ""

        if not (reply or "").strip():
            reply = f"{self.user_title}, sorunuzu aldım ancak yapay zeka motorundan boş yanıt döndü. Lütfen tekrar dener misiniz?"

        self.history.append({"role": "user", "content": user_text})
        self.history.append({"role": "assistant", "content": reply})
        self.history = self.history[-12:]
        return reply
