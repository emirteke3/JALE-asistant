"""
JALE v8.3 Çoklu Yapay Zeka Merkezi (AIHub):
- Yerel yapay zeka sunucularını (Ollama, LM Studio, Jan AI, LocalAI / llama.cpp) proxy'siz tarar,
- Bilgisayarda kurulu AI CLI araçlarını (gemini, claude, codex, aider) siyah penceresiz çalıştırır,
- Kurulu masaüstü yapay zeka uygulamalarını (ChatGPT, Claude, LM Studio, Cursor, Perplexity vb.) raporlar,
- İnternet bağlıyken yapılandırılmış çevrimiçi API'leri (Gemini, DeepSeek, OpenAI, Anthropic, OpenRouter, Groq)
  konuya göre etkin şekilde kullanır ve çoklu kaynaklı araştırma yapar.
- Akışlı (streaming) Ollama okuması ve anında iptal (cancel_event) destekler.
"""

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.tools import check_internet, local_urlopen


def _tr_lower(text: str) -> str:
    return (text or "").replace("İ", "i").replace("I", "ı").lower()


def clean_llm_text(text: str) -> str:
    """<think>...</think> düşünme kalıntılarını ve kapanmamış blokları temizler."""
    raw = (text or "").strip()
    if not raw:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
    if cleaned.startswith("<think>"):
        cleaned = re.sub(r"^<think>.*$", "", cleaned, flags=re.DOTALL).strip()
    return cleaned


_clean_llm_text = clean_llm_text


def supports_thinking_flag(model: str) -> bool:
    """Yalnızca düşünme (reasoning/thinking) modunu destekleyen modellerde True döner."""
    m = (model or "").lower()
    return any(tag in m for tag in ("qwen3", "deepseek-r1", "qwq"))


def normalize_keep_alive(value: Any, default: Any = -1) -> Any:
    """Ollama keep_alive değerini güvenli biçime çevirir.
    Ollama 'keep_alive' için sayı (-1, 0, 300) veya birimli metin ('30m', '5m') kabul eder;
    birimsiz metin ('-1' gibi) HTTP 400 Bad Request hatasına yol açar."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else value
    s = str(value).strip()
    if not s:
        return default
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    return s


def model_speed_rank(model: str) -> Tuple[int, str]:
    """Daha küçük ve hızlı (1B-3B) yerel modelleri büyük (7B+) modellerin önüne sıralar."""
    m = (model or "").lower()
    size_match = re.search(r":(\d+(?:\.\d+)?)b\b", m)
    if size_match:
        size_b = float(size_match.group(1))
        if size_b <= 2.0:
            return (0, m)
        if size_b <= 3.5:
            return (1, m)
        if size_b <= 4.5:
            return (2, m)
        if size_b <= 8.0:
            return (3, m)
        return (4, m)
    if any(k in m for k in ("mini", "tiny", "small", "1b", "2b", "3b")):
        return (1, m)
    return (3, m)


class AIHub:
    """Bilgisayardaki yerel ve çevrimiçi yapay zekaları tarayan, konuya göre yönlendiren merkez."""

    DEFAULT_LOCAL_SERVERS = (
        {"name": "lmstudio", "label": "LM Studio", "base_url": "http://127.0.0.1:1234"},
        {"name": "jan", "label": "Jan AI", "base_url": "http://127.0.0.1:1337"},
        {"name": "localai", "label": "LocalAI / llama.cpp", "base_url": "http://127.0.0.1:8080"},
    )

    CLI_SPECS = {
        "gemini": {"label": "Gemini CLI", "needs_online": True, "topics": ("research", "code", "creative", "general")},
        "claude": {"label": "Claude Code CLI", "needs_online": True, "topics": ("code", "research", "creative", "general")},
        "codex": {"label": "OpenAI Codex CLI", "needs_online": True, "topics": ("code", "research")},
        "aider": {"label": "Aider AI CLI", "needs_online": True, "topics": ("code",)},
    }

    DESKTOP_APP_SIGNATURES = {
        "ChatGPT": (
            r"%LOCALAPPDATA%\Programs\ChatGPT\ChatGPT.exe",
            r"%LOCALAPPDATA%\OpenAI\ChatGPT\ChatGPT.exe",
        ),
        "Claude Desktop": (
            r"%LOCALAPPDATA%\AnthropicClaude\claude.exe",
            r"%LOCALAPPDATA%\Programs\Claude\Claude.exe",
        ),
        "LM Studio": (
            r"%LOCALAPPDATA%\LM-Studio\LM Studio.exe",
            r"%LOCALAPPDATA%\Programs\LM Studio\LM Studio.exe",
        ),
        "Ollama": (
            r"%LOCALAPPDATA%\Programs\Ollama\ollama app.exe",
            r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe",
            r"%ProgramFiles%\Ollama\ollama.exe",
        ),
        "Cursor": (
            r"%LOCALAPPDATA%\Programs\cursor\Cursor.exe",
        ),
        "Perplexity": (
            r"%LOCALAPPDATA%\Programs\Perplexity\Perplexity.exe",
        ),
        "Jan AI": (
            r"%LOCALAPPDATA%\Programs\jan\Jan.exe",
        ),
        "GPT4All": (
            r"%LOCALAPPDATA%\nomic.ai\GPT4All\bin\chat.exe",
        ),
    }

    def __init__(self, config: Optional[dict] = None, on_log: Optional[Callable[[str, str], None]] = None):
        self.cfg = config or {}
        self.ollama_cfg = self.cfg.get("ollama", {}) or {}
        self.hub_cfg = self.cfg.get("ai_hub", {}) or {}
        self.on_log = on_log or (lambda role, msg: None)

        self.ollama_url = str(self.ollama_cfg.get("base_url", "http://127.0.0.1:11434")).rstrip("/")
        self.preferred_ollama_model = str(self.ollama_cfg.get("model", "qwen2.5:3b"))
        self.fallback_ollama_models = list(self.ollama_cfg.get(
            "fallback_models",
            ["llama3.2:3b", "gemma2:2b", "qwen2.5:1.5b", "llama3.2:1b", "qwen3:4b", "mistral"],
        ))
        self.disable_thinking = bool(self.ollama_cfg.get("disable_thinking", True))
        self.keep_alive = normalize_keep_alive(self.ollama_cfg.get("keep_alive", -1))
        self.num_ctx = int(self.ollama_cfg.get("num_ctx", 2048))
        self.num_predict = int(self.ollama_cfg.get("num_predict", 256))
        self.temperature = float(self.ollama_cfg.get("temperature", 0.5))

        self.enabled = bool(self.hub_cfg.get("enabled", True))
        self.timeout_sec = float(self.hub_cfg.get("timeout_sec", 22))
        self.ollama_timeout_sec = float(self.ollama_cfg.get("request_timeout", 60))
        self.stream_chunk_timeout = float(self.ollama_cfg.get("stream_chunk_timeout", 30))
        self.prefer_online_for_research = bool(self.hub_cfg.get("prefer_online_for_research", True))
        self.prefer_online_for_code = bool(self.hub_cfg.get("prefer_online_for_code", True))
        self.multi_ai_research = bool(self.hub_cfg.get("multi_ai_research", True))
        self.cache_ttl = float(self.hub_cfg.get("scan_cache_ttl", 60.0))

        self._lock = threading.Lock()
        self._cache_ts = 0.0
        self._inventory: Dict[str, Any] = {}
        self.last_provider = self.preferred_ollama_model

    # ------------------------------------------------------------------ Yardımcılar
    def is_online(self, force: bool = False) -> bool:
        return check_internet(timeout=1.0, cache_ttl=0.0 if force else 10.0)

    def _http_json(
        self,
        url: str,
        payload: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 5.0,
    ) -> Optional[Dict[str, Any]]:
        req_headers = {"Content-Type": "application/json", "User-Agent": "JALE-AIHub/8.3"}
        if headers:
            req_headers.update(headers)
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            headers=req_headers,
            method="POST" if data is not None else "GET",
        )
        try:
            with local_urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
            return None

    def _get_api_key(self, env_names: Tuple[str, ...], config_key: str) -> str:
        val = str(self.hub_cfg.get(config_key, "") or "").strip()
        if val:
            return val
        for env_name in env_names:
            ev = os.environ.get(env_name, "").strip()
            if ev:
                return ev
        return ""

    def _find_cli_binary(self, name: str) -> Optional[str]:
        found = shutil.which(name)
        if found:
            return found
        if os.name == "nt":
            extra_dirs = [
                os.path.join(os.environ.get("APPDATA", ""), "npm"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
                os.path.join(os.path.expanduser("~"), ".local", "bin"),
            ]
            for d in extra_dirs:
                if not d or not os.path.isdir(d):
                    continue
                for ext in (".cmd", ".exe", ".bat"):
                    cand = os.path.join(d, name + ext)
                    if os.path.isfile(cand):
                        return cand
        return None

    def _scan_ollama_models(self) -> List[str]:
        data = self._http_json(f"{self.ollama_url}/api/tags", timeout=1.8)
        if not data or not isinstance(data.get("models"), list):
            return []
        return [str(m["name"]) for m in data["models"] if isinstance(m, dict) and m.get("name")]

    def _scan_local_openai_servers(self) -> List[Dict[str, Any]]:
        configured = self.hub_cfg.get("local_servers") or self.DEFAULT_LOCAL_SERVERS
        found: List[Dict[str, Any]] = []

        def _probe(srv: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            base = str(srv.get("base_url", "")).rstrip("/")
            if not base or base == self.ollama_url:
                return None
            resp = self._http_json(f"{base}/v1/models", timeout=0.6)
            if not resp or not isinstance(resp.get("data"), list):
                return None
            models = [str(m["id"]) for m in resp["data"] if isinstance(m, dict) and m.get("id")]
            if not models:
                return None
            return {
                "name": str(srv.get("name", "local_openai")),
                "label": str(srv.get("label", base)),
                "base_url": base,
                "models": models,
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(4, len(configured)))) as ex:
            for item in ex.map(_probe, configured):
                if item:
                    found.append(item)
        return found

    def _scan_cli_tools(self) -> Dict[str, str]:
        detected: Dict[str, str] = {}
        for name in self.CLI_SPECS:
            binary = self._find_cli_binary(name)
            if binary:
                detected[name] = binary
        return detected

    def _scan_desktop_apps(self) -> List[Dict[str, str]]:
        apps: List[Dict[str, str]] = []
        if os.name != "nt":
            return apps
        for label, patterns in self.DESKTOP_APP_SIGNATURES.items():
            for pat in patterns:
                expanded = os.path.expandvars(pat)
                if expanded and os.path.isfile(expanded):
                    apps.append({"name": label, "path": expanded})
                    break
        return apps

    def _scan_cloud_apis(self) -> List[str]:
        apis: List[str] = []
        checks = (
            ("gemini_api", ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "gemini_api_key"),
            ("deepseek_api", ("DEEPSEEK_API_KEY",), "deepseek_api_key"),
            ("openai_api", ("OPENAI_API_KEY",), "openai_api_key"),
            ("anthropic_api", ("ANTHROPIC_API_KEY",), "anthropic_api_key"),
            ("openrouter_api", ("OPENROUTER_API_KEY",), "openrouter_api_key"),
            ("groq_api", ("GROQ_API_KEY",), "groq_api_key"),
        )
        for provider_id, envs, cfg_key in checks:
            if self._get_api_key(envs, cfg_key):
                apis.append(provider_id)
        return apis

    # ------------------------------------------------------------------ Keşif & Raporlama
    def discover(self, force: bool = False) -> Dict[str, Any]:
        """Bilgisayardaki tüm erişilebilir yapay zekaları hızlıca tarar."""
        now = time.monotonic()
        with self._lock:
            if not force and self._inventory and (now - self._cache_ts) < self.cache_ttl:
                return dict(self._inventory)

        online = self.is_online(force=force)
        ollama_models = self._scan_ollama_models()
        local_servers = self._scan_local_openai_servers()
        cli_tools = self._scan_cli_tools()
        desktop_apps = self._scan_desktop_apps()
        cloud_apis = self._scan_cloud_apis() if online else []

        active_cli = list(cli_tools.keys()) if online else []
        inventory = {
            "ok": True,
            "online": online,
            "ollama_models": ollama_models,
            "local_servers": local_servers,
            "cli_tools": cli_tools,
            "active_cli_tools": active_cli,
            "desktop_apps": desktop_apps,
            "cloud_apis": cloud_apis,
            "total_queryable": (
                len(ollama_models)
                + sum(len(s.get("models", [])) for s in local_servers)
                + len(active_cli)
                + len(cloud_apis)
            ),
            "last_provider": self.last_provider,
            "scanned_at": time.strftime("%H:%M:%S"),
        }
        with self._lock:
            self._inventory = inventory
            self._cache_ts = now
        return dict(inventory)

    def format_inventory_report(self, user_title: str = "Emir Bey", force: bool = True) -> str:
        inv = self.discover(force=force)
        parts = [
            f"{user_title}, yapay zeka taraması tamamlandı. "
            f"İnternet durumu: {'Çevrimiçi' if inv['online'] else 'Çevrimdışı'}."
        ]
        if inv["ollama_models"]:
            parts.append("Yerel Ollama modelleri: " + ", ".join(inv["ollama_models"][:8]) + ".")
        else:
            parts.append("Yerel Ollama servisinde aktif model algılanmadı.")

        if inv["local_servers"]:
            srv_desc = ", ".join(
                f"{s['label']} ({len(s['models'])} model)" for s in inv["local_servers"]
            )
            parts.append("Yerel AI sunucuları: " + srv_desc + ".")

        if inv["cli_tools"]:
            if inv["online"]:
                parts.append("Aktif AI CLI araçları: " + ", ".join(inv["cli_tools"].keys()) + ".")
            else:
                parts.append(
                    "Kurulu AI CLI araçları (internet gelince aktifleşir): "
                    + ", ".join(inv["cli_tools"].keys()) + "."
                )

        if inv["cloud_apis"]:
            parts.append("Yapılandırılmış çevrimiçi API'ler: " + ", ".join(inv["cloud_apis"]) + ".")

        if inv["desktop_apps"]:
            parts.append(
                "Kurulu masaüstü AI uygulamaları: "
                + ", ".join(a["name"] for a in inv["desktop_apps"]) + "."
            )

        if inv["total_queryable"] == 0:
            parts.append(
                "Şu an doğrudan sorgulanabilir bir yapay zeka bulunamadı. "
                "Ollama'yı başlatabilir veya config.json içine API anahtarı ekleyebilirsiniz."
            )
        return " ".join(parts)

    def get_summary_list(self, force: bool = False) -> List[str]:
        """Aktif sorgulanabilir sağlayıcıların kısa etiket listesini döndürür."""
        inv = self.discover(force=force)
        items = [f"ollama:{m}" for m in inv["ollama_models"]]
        for srv in inv["local_servers"]:
            for m in srv.get("models", []):
                items.append(f"{srv['name']}:{m}")
        for tool in inv["active_cli_tools"]:
            items.append(f"cli:{tool}")
        items.extend(inv["cloud_apis"])
        return items

    # ------------------------------------------------------------------ Konu Sınıflandırma & Zincir
    def classify_topic(self, prompt: str) -> str:
        low = _tr_lower(prompt)
        tokens = set(re.findall(r"[a-zçğıöşü0-9_+#.-]+", low))
        code_exact = {
            "python", "flutter", "dart", "javascript", "typescript", "html", "css",
            "sql", "kod", "kodu", "kodunu", "script", "fonksiyon", "traceback",
            "bug", "algoritma", "api", "json", "exe", "pyinstaller", "git",
            "docker", "powershell", "batch", "react",
        }
        code_phrases = ("hata veriyor", "hatasını düzelt", "bat dosyası", "class ", "def ")
        research_kw = (
            "araştır", "arastir", "güncel", "guncel", "son dakika", "haber", "fiyat",
            "kaç tl", "kac tl", "karşılaştır", "karsilastir", "kaynak", "internetten",
            "internette", "nedir", "kimdir", "nasıl çalışır", "nasil calisir",
            "tarihi", "tarihçe", "tarihce", "analiz", "rapor", "özetle", "ozetle",
            "bilimsel", "istatistik", "doğrula", "dogrula", "teyit", "detaylı bilgi",
        )
        creative_kw = (
            "şiir", "siir", "hikaye", "hikâye", "dilekçe", "dilekce", "mektup",
            "e-posta yaz", "mail yaz", "senaryo", "kompozisyon", "çevir", "tercüme",
        )
        if (tokens & code_exact) or any(p in low for p in code_phrases):
            return "code"
        if any(k in low for k in research_kw):
            return "research"
        if any(k in low for k in creative_kw):
            return "creative"
        return "general"

    def _pick_ollama_models_ordered(self, installed: List[str], topic: str) -> List[str]:
        if not installed:
            return []
        fast_defaults = ["qwen2.5:3b", "llama3.2:3b", "gemma2:2b", "qwen2.5:1.5b", "llama3.2:1b"]
        topic_prefs = {
            "code": ["qwen2.5-coder", "deepseek-coder", "codellama", "deepseek-r1", self.preferred_ollama_model] + fast_defaults + self.fallback_ollama_models,
            "research": [self.preferred_ollama_model] + fast_defaults + self.fallback_ollama_models,
            "creative": [self.preferred_ollama_model] + fast_defaults + self.fallback_ollama_models,
            "general": [self.preferred_ollama_model] + fast_defaults + self.fallback_ollama_models,
        }.get(topic, [self.preferred_ollama_model] + fast_defaults + self.fallback_ollama_models)

        ordered: List[str] = []
        for pref in topic_prefs:
            p_low = pref.lower()
            for inst in installed:
                i_low = inst.lower()
                if (i_low == p_low or i_low.startswith(p_low + ":") or p_low in i_low) and inst not in ordered:
                    ordered.append(inst)
        for inst in sorted(installed, key=model_speed_rank):
            if inst not in ordered:
                ordered.append(inst)
        return ordered

    def build_chain(self, topic: str, inv: Optional[Dict[str, Any]] = None, prefer_local_first: bool = False) -> List[Tuple[str, Any]]:
        """Konuya ve internet durumuna göre öncelikli yapay zeka zinciri oluşturur."""
        inv = inv or self.discover()
        online = bool(inv.get("online"))
        cloud_apis = list(inv.get("cloud_apis", []))
        cli_tools = dict(inv.get("cli_tools", {}))
        ollama_models = self._pick_ollama_models_ordered(inv.get("ollama_models", []), topic)
        local_servers = list(inv.get("local_servers", []))

        online_chain: List[Tuple[str, Any]] = []
        if online:
            if topic == "code":
                api_order = ("anthropic_api", "deepseek_api", "gemini_api", "openai_api", "openrouter_api", "groq_api")
                cli_order = ("claude", "codex", "gemini", "aider")
            elif topic == "research":
                api_order = ("gemini_api", "deepseek_api", "openai_api", "anthropic_api", "openrouter_api", "groq_api")
                cli_order = ("gemini", "claude", "codex")
            else:
                api_order = ("gemini_api", "groq_api", "deepseek_api", "openai_api", "anthropic_api", "openrouter_api")
                cli_order = ("gemini", "claude", "codex")

            for api in api_order:
                if api in cloud_apis:
                    online_chain.append(("cloud", api))
            for tool in cli_order:
                if tool in cli_tools:
                    online_chain.append(("cli", (tool, cli_tools[tool])))

        local_chain: List[Tuple[str, Any]] = []
        for m in ollama_models[:3]:
            local_chain.append(("ollama", m))
        for srv in local_servers:
            if srv.get("models"):
                local_chain.append(("local_openai", (srv["name"], srv["base_url"], srv["models"][0])))

        use_online_first = (
            online
            and not prefer_local_first
            and bool(online_chain)
            and (
                (topic == "research" and self.prefer_online_for_research)
                or (topic == "code" and self.prefer_online_for_code)
            )
        )
        return (online_chain + local_chain) if use_online_first else (local_chain + online_chain)

    # ------------------------------------------------------------------ Sağlayıcı Çağrıları
    def _ask_ollama(
        self,
        model: str,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        timeout: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[str]:
        """Akışlı (stream=True) ve proxy'siz Ollama çağrısı; iptal ve toplam süre sınırını gözetir."""
        msgs = list(messages)
        if self.disable_thinking and "qwen3" in model.lower():
            if msgs and msgs[-1].get("role") == "user" and not str(msgs[-1].get("content", "")).endswith("/no_think"):
                msgs[-1] = {"role": "user", "content": str(msgs[-1]["content"]) + " /no_think"}

        payload: Dict[str, Any] = {
            "model": model,
            "messages": msgs,
            "stream": True,
            "keep_alive": self.keep_alive,
            "options": {
                "num_ctx": self.num_ctx,
                "num_predict": self.num_predict,
                "temperature": self.temperature if temperature is None else temperature,
            },
        }
        if self.disable_thinking and supports_thinking_flag(model):
            payload["think"] = False

        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.ollama_url}/api/chat",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        total_budget = float(timeout or self.ollama_timeout_sec)
        socket_timeout = min(max(total_budget, self.stream_chunk_timeout), 65.0)
        deadline = time.monotonic() + total_budget
        chunks: List[str] = []
        try:
            with local_urlopen(req, timeout=socket_timeout) as resp:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        return None
                    if time.monotonic() > deadline:
                        break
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
            content = clean_llm_text("".join(chunks))
            return content or None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            partial = clean_llm_text("".join(chunks))
            return partial or None

    def _ask_local_openai(self, base_url: str, model: str, messages: List[Dict[str, str]],
                          temperature: Optional[float] = None) -> Optional[str]:
        payload = {
            "model": model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": self.num_predict,
            "stream": False,
        }
        resp = self._http_json(
            f"{base_url.rstrip('/')}/v1/chat/completions",
            payload=payload,
            timeout=self.timeout_sec,
        )
        try:
            content = resp["choices"][0]["message"]["content"]
            return clean_llm_text(str(content))
        except (TypeError, KeyError, IndexError):
            return None

    def _ask_cloud_api(self, provider: str, messages: List[Dict[str, str]],
                       temperature: Optional[float] = None) -> Optional[str]:
        temp = self.temperature if temperature is None else temperature
        sys_text = "\n".join(m["content"] for m in messages if m.get("role") == "system").strip()
        convo = [m for m in messages if m.get("role") != "system"]

        if provider == "gemini_api":
            key = self._get_api_key(("GEMINI_API_KEY", "GOOGLE_API_KEY"), "gemini_api_key")
            if not key:
                return None
            model = str(self.hub_cfg.get("gemini_model", "gemini-2.5-flash"))
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
            contents = [
                {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": str(m["content"])}]}
                for m in convo
            ]
            payload: Dict[str, Any] = {
                "contents": contents,
                "generationConfig": {"temperature": temp, "maxOutputTokens": max(512, self.num_predict)},
            }
            if sys_text:
                payload["system_instruction"] = {"parts": [{"text": sys_text}]}
            resp = self._http_json(url, payload=payload, timeout=self.timeout_sec)
            try:
                parts = resp["candidates"][0]["content"]["parts"]
                return clean_llm_text("".join(p.get("text", "") for p in parts if isinstance(p, dict)))
            except (TypeError, KeyError, IndexError):
                return None

        if provider == "anthropic_api":
            key = self._get_api_key(("ANTHROPIC_API_KEY",), "anthropic_api_key")
            if not key:
                return None
            model = str(self.hub_cfg.get("anthropic_model", "claude-3-5-haiku-latest"))
            payload = {
                "model": model,
                "max_tokens": max(512, self.num_predict),
                "temperature": temp,
                "messages": [{"role": m["role"], "content": str(m["content"])} for m in convo],
            }
            if sys_text:
                payload["system"] = sys_text
            resp = self._http_json(
                "https://api.anthropic.com/v1/messages",
                payload=payload,
                headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                timeout=self.timeout_sec,
            )
            try:
                blocks = resp["content"]
                return clean_llm_text("".join(b.get("text", "") for b in blocks if b.get("type") == "text"))
            except (TypeError, KeyError, IndexError):
                return None

        openai_compat = {
            "deepseek_api": (
                "https://api.deepseek.com/chat/completions",
                ("DEEPSEEK_API_KEY",),
                "deepseek_api_key",
                str(self.hub_cfg.get("deepseek_model", "deepseek-chat")),
            ),
            "openai_api": (
                "https://api.openai.com/v1/chat/completions",
                ("OPENAI_API_KEY",),
                "openai_api_key",
                str(self.hub_cfg.get("openai_model", "gpt-4o-mini")),
            ),
            "openrouter_api": (
                "https://openrouter.ai/api/v1/chat/completions",
                ("OPENROUTER_API_KEY",),
                "openrouter_api_key",
                str(self.hub_cfg.get("openrouter_model", "google/gemini-2.0-flash-001")),
            ),
            "groq_api": (
                "https://api.groq.com/openai/v1/chat/completions",
                ("GROQ_API_KEY",),
                "groq_api_key",
                str(self.hub_cfg.get("groq_model", "llama-3.3-70b-versatile")),
            ),
        }
        spec = openai_compat.get(provider)
        if not spec:
            return None
        url, env_names, cfg_key, model = spec
        key = self._get_api_key(env_names, cfg_key)
        if not key:
            return None
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temp,
            "max_tokens": max(512, self.num_predict),
            "stream": False,
        }
        resp = self._http_json(
            url,
            payload=payload,
            headers={"Authorization": f"Bearer {key}"},
            timeout=self.timeout_sec,
        )
        try:
            return clean_llm_text(str(resp["choices"][0]["message"]["content"]))
        except (TypeError, KeyError, IndexError):
            return None

    def _ask_cli(
        self,
        tool: str,
        binary: str,
        prompt: str,
        system_prompt: str = "",
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[str]:
        """Bilgisayarda kurulu AI CLI araçlarını siyah pencere açmadan ve iptal edilebilir şekilde çağırır."""
        full_prompt = f"{system_prompt}\n\nKullanıcı sorusu: {prompt}".strip() if system_prompt else prompt
        cmd_map = {
            "gemini": [binary, "-p", full_prompt],
            "claude": [binary, "-p", full_prompt],
            "codex": [binary, "exec", full_prompt],
            "aider": [binary, "--message", full_prompt, "--no-auto-commits", "--yes-always"],
        }
        cmd = cmd_map.get(tool)
        if not cmd:
            return None
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
                shell=False,
            )
            deadline = time.monotonic() + self.timeout_sec
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.terminate()
                    return None
                if time.monotonic() > deadline:
                    proc.kill()
                    return None
                time.sleep(0.1)
            out, _ = proc.communicate(timeout=2.0)
            if proc.returncode == 0:
                cleaned = clean_llm_text(out)
                if cleaned:
                    return cleaned
        except (subprocess.TimeoutExpired, OSError):
            return None
        return None

    # ------------------------------------------------------------------ Ana Sorgu & Çoklu Araştırma
    def _run_provider(
        self,
        kind: str,
        target: Any,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[str, Optional[str]]:
        if cancel_event is not None and cancel_event.is_set():
            return f"{kind}:{target}", None

        user_msg = ""
        sys_msg = ""
        for m in messages:
            if m.get("role") == "system":
                sys_msg = str(m.get("content", ""))
            elif m.get("role") == "user":
                user_msg = str(m.get("content", ""))

        if kind == "ollama":
            label = f"ollama:{target}"
            return label, self._ask_ollama(str(target), messages, temperature=temperature, cancel_event=cancel_event)
        if kind == "local_openai":
            srv_name, base_url, model = target
            label = f"{srv_name}:{model}"
            return label, self._ask_local_openai(base_url, model, messages, temperature=temperature)
        if kind == "cloud":
            label = str(target)
            return label, self._ask_cloud_api(str(target), messages, temperature=temperature)
        if kind == "cli":
            tool_name, binary = target
            label = f"cli:{tool_name}"
            return label, self._ask_cli(tool_name, binary, user_msg, system_prompt=sys_msg, cancel_event=cancel_event)
        return f"{kind}:{target}", None

    def ask(
        self,
        messages: List[Dict[str, str]],
        topic: Optional[str] = None,
        temperature: Optional[float] = None,
        prefer_local_first: bool = False,
        skip_ollama: bool = False,
        exclude_models: Optional[List[str]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Konuya uygun AI zincirini sırayla dener; ilk başarılı yanıtı döndürür."""
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                user_text = str(m.get("content", ""))
                break

        inv = self.discover()
        detected_topic = topic or self.classify_topic(user_text)
        chain = self.build_chain(detected_topic, inv=inv, prefer_local_first=prefer_local_first)
        excluded = {m.lower() for m in (exclude_models or [])}
        if skip_ollama:
            chain = [(k, t) for k, t in chain if k != "ollama"]
        elif excluded:
            chain = [(k, t) for k, t in chain if not (k == "ollama" and str(t).lower() in excluded)]

        attempts: List[str] = []
        for kind, target in chain:
            if cancel_event is not None and cancel_event.is_set():
                return {
                    "ok": False, "answer": "", "provider": None, "topic": detected_topic,
                    "online": inv["online"], "attempts": attempts, "cancelled": True,
                }
            label, answer = self._run_provider(kind, target, messages, temperature=temperature, cancel_event=cancel_event)
            attempts.append(label)
            if answer:
                self.last_provider = label
                return {
                    "ok": True,
                    "answer": answer,
                    "provider": label,
                    "topic": detected_topic,
                    "online": inv["online"],
                    "attempts": attempts,
                    "cancelled": False,
                }

        return {
            "ok": False,
            "answer": "",
            "provider": None,
            "topic": detected_topic,
            "online": inv["online"],
            "attempts": attempts,
            "cancelled": bool(cancel_event is not None and cancel_event.is_set()),
        }

    def research(
        self,
        query: str,
        web_summary: str = "",
        system_prompt: str = "Sen JALE'sin. Güvenilir, net, akıcı Türkçe araştırma özeti hazırla.",
        multi_source: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """
        Konuya uygun yapay zekaları (internet varsa çevrimiçi/CLI + yerel) kullanarak
        araştırma yapar. multi_source=True ise 2 farklı sağlayıcıyı paralel tarar.
        """
        inv = self.discover()
        topic = self.classify_topic(query)
        if topic == "general":
            topic = "research"
        chain = self.build_chain(topic, inv=inv, prefer_local_first=False)

        prompt_body = f"Araştırma sorusu: {query}\n"
        if web_summary:
            prompt_body += f"\nİnternet arama bulguları:\n{web_summary}\n"
        prompt_body += "\nBu bilgiler ve kendi uzmanlığın ışığında kısa, güvenilir ve düzenli bir Türkçe yanıt hazırla."
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt_body},
        ]

        if multi_source and self.multi_ai_research and len(chain) >= 2:
            picked: List[Tuple[str, Any]] = [chain[0]]
            for cand in chain[1:]:
                if cand[0] != picked[0][0]:
                    picked.append(cand)
                    break
            if len(picked) == 1:
                picked.append(chain[1])

            results: List[Tuple[str, str]] = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                futs = [ex.submit(self._run_provider, k, t, messages, 0.4, cancel_event) for k, t in picked]
                try:
                    for fut in concurrent.futures.as_completed(futs, timeout=self.timeout_sec + 5):
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        try:
                            lbl, ans = fut.result()
                            if ans:
                                results.append((lbl, ans))
                        except Exception:
                            continue
                except concurrent.futures.TimeoutError:
                    pass

            if len(results) == 1:
                self.last_provider = results[0][0]
                return {
                    "ok": True,
                    "answer": results[0][1],
                    "providers": [results[0][0]],
                    "topic": topic,
                    "online": inv["online"],
                }
            if len(results) >= 2:
                self.last_provider = " + ".join(r[0] for r in results)
                combined = "\n\n".join(f"[{lbl}]\n{ans}" for lbl, ans in results)
                return {
                    "ok": True,
                    "answer": combined,
                    "providers": [r[0] for r in results],
                    "topic": topic,
                    "online": inv["online"],
                }

        res = self.ask(messages, topic=topic, temperature=0.4, prefer_local_first=False, cancel_event=cancel_event)
        return {
            "ok": res["ok"],
            "answer": res["answer"],
            "providers": [res["provider"]] if res.get("provider") else [],
            "topic": topic,
            "online": inv["online"],
            "cancelled": res.get("cancelled", False),
        }
