import ipaddress
import json
import os
import threading
import datetime
import sys
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional
from urllib.parse import urlparse, urlsplit, parse_qs

from core.desktop_manager import desktop_action, list_directory, list_running_apps
from core.news_center import NewsCenter
from core.bekci import BekciAnalyzer
from core.briefing import BriefingEngine
from core.live_radar import LiveRadar
from core.meeting import MeetingManager
from core.media_library import MediaLibraryManager
from core.ai_hub import AIHub
from core.pharmacy_radar import PharmacyRadar
from core.mobile_sync import MobileSyncServer


class HUDStateStore:
    """HUD arayüzü ile JALE motoru arasındaki paylaşılan durum deposu."""

    def __init__(self):
        self._lock = threading.Lock()
        self.state = "IDLE"
        self.audio_level = 0.0
        self.partial_text = ""
        self.mic_muted = False
        self.analysis_paused = False
        self.model = "qwen2.5:3b"
        self.voice_mode = "HAZIRLANIYOR"
        self.telemetry = {}
        self.logs = []

    def set_state(self, st: str):
        with self._lock:
            self.state = str(st)[:40]

    def set_audio_level(self, lvl: float):
        with self._lock:
            self.audio_level = max(0.0, min(1.0, float(lvl)))

    def set_partial(self, txt: str):
        with self._lock:
            self.partial_text = str(txt)[:500]

    def set_telemetry(self, tel: dict):
        with self._lock:
            self.telemetry = tel if isinstance(tel, dict) else {}

    def add_log(self, role: str, text: str):
        with self._lock:
            self.logs.append({
                "role": str(role)[:20],
                "text": str(text)[:2000],
                "time": datetime.datetime.now().strftime("%H:%M")
            })
            self.logs = self.logs[-40:]

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self.state,
                "audio_level": self.audio_level,
                "partial_text": self.partial_text,
                "mic_muted": self.mic_muted,
                "analysis_paused": self.analysis_paused,
                "model": self.model,
                "voice_mode": self.voice_mode,
                "telemetry": self.telemetry,
                "logs": list(self.logs)
            }


class HUDServer:
    """Loopback-only HUD server with bounded JSON input and explicit CORS origins."""

    MAX_BODY_BYTES = 16384

    def __init__(self, store: HUDStateStore, config: dict,
                 on_text_command: Callable[[str], None],
                 on_toggle_mic: Callable[[], None],
                 on_listen_now: Optional[Callable[[], None]] = None,
                 on_toggle_analysis: Optional[Callable[[], None]] = None,
                 ai_hub: Optional[AIHub] = None,
                 on_cancel: Optional[Callable[[], None]] = None):
        self.store = store
        self.cfg = config.get("hud", {})
        configured_host = str(self.cfg.get("host", "127.0.0.1"))
        # Keep the privileged desktop control API on loopback, regardless of config.
        try:
            ip = ipaddress.ip_address(configured_host)
            self.host = configured_host if ip.is_loopback else "127.0.0.1"
        except ValueError:
            self.host = "127.0.0.1"
        self.port = int(self.cfg.get("port", 8765))
        if not 0 <= self.port <= 65535:
            raise ValueError("HUD port must be between 0 and 65535")
        self.trusted_origins = set(self._normalize_origin(item) for item in self.cfg.get("trusted_origins", []) if item)
        self.trusted_origins.discard(None)
        self.on_text_command = on_text_command
        self.on_toggle_mic = on_toggle_mic
        self.on_listen_now = on_listen_now or (lambda: None)
        self.on_toggle_analysis = on_toggle_analysis or self._default_toggle_analysis
        self.on_cancel = on_cancel or (lambda: None)
        self._server = None
        self._thread = None
        self.news_center = NewsCenter(user_title=config.get("user_title", "Emir Bey"))
        self.bekci = BekciAnalyzer(user_title=config.get("user_title", "Emir Bey"))
        self.briefing = BriefingEngine(config=config, news_center=self.news_center)
        self.live_radar = LiveRadar(user_title=config.get("user_title", "Emir Bey"), bekci=self.bekci)
        self.meeting = MeetingManager(docs_dir=config.get("documents_dir", "JALE_Dokumanlar"), user_title=config.get("user_title", "Emir Bey"))
        self.media_library = MediaLibraryManager(user_title=config.get("user_title", "Emir Bey"))
        self.ai_hub = ai_hub or AIHub(config=config)
        self.pharmacy_radar = PharmacyRadar(config=config)
        self.mobile_sync = MobileSyncServer(
            store=self.store,
            config=config,
            on_text_command=self.on_text_command,
            on_toggle_mic=self.on_toggle_mic,
            on_listen_now=self.on_listen_now,
            on_cancel=self.on_cancel,
            pharmacy_radar=self.pharmacy_radar,
            briefing=self.briefing,
            news_center=self.news_center,
            live_radar=self.live_radar,
        )
        self._user_title = config.get("user_title", "Emir Bey")
        base_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        candidate_a = os.path.join(base_dir, "ui", "hud.html")
        candidate_b = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hud.html")
        self._hud_html_path = candidate_a if os.path.exists(candidate_a) else candidate_b

    def _host_allowed(self, host_header: Optional[str]) -> bool:
        """DNS-rebinding koruması: yalnızca loopback Host başlıklarını kabul eder."""
        if not host_header:
            return False
        host = host_header.strip().lower()
        if host.startswith("["):
            name = host[1:].split("]", 1)[0]
        else:
            name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        return name in ("127.0.0.1", "localhost", "::1", self.host.lower())

    @staticmethod
    def _normalize_origin(origin: str):
        try:
            parsed = urlparse(str(origin).strip())
            if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
                return None
            return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        except Exception:
            return None

    def _origin_allowed(self, origin: Optional[str], host_header: Optional[str] = "127.0.0.1") -> bool:
        if not self._host_allowed(host_header):
            return False
        if not origin:
            # Native clients such as the bundled pywebview app do not send Origin.
            return True
        normalized = self._normalize_origin(origin)
        if not normalized:
            return False
        # HUD sayfası kendi sunucusundan yüklendiğinde WebView2/Chromium, same-origin POST
        # isteklerine de "Origin: http://127.0.0.1:<port>" ekler. Kendi adresimiz güvenilirdir;
        # başka porttaki (başka sitelerin/uygulamaların) kaynakları ise yalnızca listede varsa kabul edilir.
        return normalized in self.trusted_origins or normalized in self._own_origins()

    def _own_origins(self) -> set:
        port = self._server.server_port if self._server else self.port
        return {f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"}

    def _default_toggle_analysis(self):
        self.store.analysis_paused = not self.store.analysis_paused

    @property
    def url(self) -> str:
        port = self._server.server_port if self._server else self.port
        return f"http://[{self.host}]:{port}" if ":" in self.host else f"http://{self.host}:{port}"

    def start(self):
        if self._server:
            return
        store = self.store
        html_path = self._hud_html_path
        on_cmd = self.on_text_command
        on_mic = self.on_toggle_mic
        on_listen = self.on_listen_now
        on_analysis = self.on_toggle_analysis
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args):
                return

            def _cors(self):
                origin = self.headers.get("Origin")
                if not server._origin_allowed(origin, self.headers.get("Host")):
                    return False
                if origin:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    if self.headers.get("Access-Control-Request-Private-Network", "").lower() == "true":
                        self.send_header("Access-Control-Allow-Private-Network", "true")
                return True

            def _json(self, status: int, payload: dict):
                if not server._origin_allowed(self.headers.get("Origin"), self.headers.get("Host")):
                    self.send_error(403, "Origin not allowed")
                    return
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(body)))
                if getattr(self, "close_connection", False):
                    self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def do_OPTIONS(self):
                if not server._origin_allowed(self.headers.get("Origin"), self.headers.get("Host")):
                    self.send_error(403, "Origin not allowed")
                    return
                self.send_response(204)
                self._cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                if not server._origin_allowed(self.headers.get("Origin"), self.headers.get("Host")):
                    self.send_error(403, "Origin not allowed")
                    return
                parsed = urlsplit(self.path)
                route = parsed.path
                if route in ("/", "/index.html"):
                    try:
                        with open(html_path, "rb") as file:
                            body = file.read()
                        self.send_response(200)
                        self._cors()
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    except OSError:
                        self.send_error(500, "HUD interface file unavailable")
                elif route in ("/api/state", "/api/health"):
                    self._json(200, {"ok": True, **store.snapshot()})
                elif route == "/api/apps":
                    result = list_running_apps()
                    self._json(200 if result.get("ok") else 503, result)
                elif route == "/api/files":
                    query = parse_qs(parsed.query)
                    path = query.get("path", [None])[0]
                    if path is not None and len(path) > 4096:
                        self._json(400, {"ok": False, "error": "Path çok uzun."})
                        return
                    result = list_directory(path)
                    self._json(200 if result.get("ok") else 400, result)
                elif route == "/api/v8/briefing":
                    self._json(200, server.briefing.get_voice_briefing(news_limit=3))
                elif route == "/api/v8/news":
                    query = parse_qs(parsed.query)
                    cat = query.get("category", ["gundem"])[0]
                    self._json(200, server.news_center.get_voice_briefing(category=cat, limit=5))
                elif route == "/api/v8/radar":
                    self._json(200, server.live_radar.get_snapshot())
                elif route == "/api/v8/meeting":
                    self._json(200, {"ok": True, **server.meeting.get_status()})
                elif route == "/api/v8/library":
                    self._json(200, server.media_library.list_books())
                elif route == "/api/v8/bekci/history":
                    self._json(200, {"ok": True, "items": server.bekci.get_history(limit=20)})
                elif route == "/api/v8/ai-hub":
                    self._json(200, server.ai_hub.discover(force=False))
                elif route in ("/api/v8/pharmacy", "/api/nobetci-eczane"):
                    query = parse_qs(parsed.query)
                    refresh_val = str(query.get("refresh", ["0"])[0]).lower()
                    force = refresh_val in ("1", "true", "yes", "evet")
                    self._json(200, server.pharmacy_radar.fetch_pharmacies(force_refresh=force))
                elif route == "/api/v9/mobile-sync":
                    self._json(200, server.mobile_sync.get_pairing_info())
                else:
                    self.send_error(404)

            def do_POST(self):
                if not server._origin_allowed(self.headers.get("Origin"), self.headers.get("Host")):
                    self.send_error(403, "Origin not allowed")
                    return
                content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type != "application/json":
                    self._json(415, {"ok": False, "error": "application/json required"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._json(400, {"ok": False, "error": "invalid content length"})
                    return
                if length <= 0 or length > server.MAX_BODY_BYTES:
                    # 413 dönerken soketteki hazır veriyi kısa zaman aşımıyla tüketerek
                    # hem TCP RST (ConnectionResetError) hem de sahte Content-Length bloklanmasını önle.
                    if length > 0:
                        prev_timeout = None
                        try:
                            prev_timeout = self.connection.gettimeout()
                            self.connection.settimeout(0.05)
                            remaining = min(length, 262144)
                            while remaining > 0:
                                reader = getattr(self.rfile, "read1", self.rfile.read)
                                chunk = reader(min(remaining, 8192))
                                if not chunk:
                                    break
                                remaining -= len(chunk)
                        except OSError:
                            pass
                        finally:
                            try:
                                self.connection.settimeout(prev_timeout)
                            except OSError:
                                pass
                    self.close_connection = True
                    self._json(413, {"ok": False, "error": "request body size is invalid"})
                    try:
                        self.wfile.flush()
                    except OSError:
                        pass
                    return
                try:
                    raw = self.rfile.read(length).decode("utf-8")
                    data = json.loads(raw)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._json(400, {"ok": False, "error": "invalid JSON body"})
                    return
                if not isinstance(data, dict):
                    self._json(400, {"ok": False, "error": "JSON object required"})
                    return

                if self.path == "/api/command":
                    text = data.get("text")
                    if not isinstance(text, str) or not text.strip() or len(text) > 1000:
                        self._json(400, {"ok": False, "error": "text must contain 1–1000 characters"})
                        return
                    threading.Thread(target=on_cmd, args=(text.strip(),), daemon=True).start()
                    self._json(202, {"ok": True, "accepted": True})
                elif self.path == "/api/action":
                    action = data.get("action")
                    if action in ("toggle_mic", "toggle_listening"):
                        on_mic()
                    elif action == "toggle_analysis":
                        on_analysis()
                    elif action == "listen_now":
                        if on_listen:
                            threading.Thread(target=on_listen, daemon=True).start()
                    elif action in ("cancel", "stop_reply"):
                        threading.Thread(target=server.on_cancel, daemon=True).start()
                    else:
                        self._json(400, {"ok": False, "error": "unknown action"})
                        return
                    self._json(202, {
                        "ok": True,
                        "accepted": True,
                        "mic_muted": store.mic_muted,
                        "analysis_paused": store.analysis_paused,
                    })
                elif self.path == "/api/desktop":
                    action = str(data.get("action") or "").strip().lower()
                    if action not in {"open_app", "open_path", "close_file", "close_process", "create_folder", "rename_path", "copy_path", "move_path", "recycle_path"}:
                        self._json(400, {"ok": False, "error": "unknown desktop action"})
                        return
                    if action in {"recycle_path", "move_path"} and data.get("confirm") is not True:
                        self._json(409, {"ok": False, "error": "Bu işlem için açık onay gerekiyor."})
                        return
                    if action == "close_process" and data.get("force") is True and data.get("confirm") is not True:
                        self._json(409, {"ok": False, "error": "Zorla kapatma için açık onay gerekiyor."})
                        return
                    try:
                        result = desktop_action(data)
                    except Exception as exc:
                        result = {"ok": False, "error": f"İşlem tamamlanamadı: {exc}"}
                    status = 200 if result.get("ok") else 400
                    self._json(status, result)
                elif self.path == "/api/files/create-folder":
                    payload = {"action": "create_folder", **data}
                    try:
                        result = desktop_action(payload)
                    except Exception as exc:
                        result = {"ok": False, "error": f"İşlem tamamlanamadı: {exc}"}
                    self._json(200 if result.get("ok") else 400, result)
                elif self.path == "/api/v8/bekci":
                    text = data.get("text", "")
                    if not isinstance(text, str) or not text.strip():
                        self._json(400, {"ok": False, "error": "text required"})
                        return
                    self._json(200, server.bekci.analyze_text(text))
                elif self.path == "/api/v8/meeting":
                    act = str(data.get("action", "status")).lower()
                    txt = str(data.get("text", ""))
                    if act == "start":
                        res = server.meeting.start_meeting(txt or "Genel Toplantı")
                    elif act == "note":
                        res = server.meeting.add_note(txt)
                    elif act == "end":
                        res = server.meeting.end_and_generate_minutes()
                    else:
                        res = {"ok": True, **server.meeting.get_status()}
                    self._json(200 if res.get("ok", True) else 400, res)
                elif self.path == "/api/v8/library":
                    act = str(data.get("action", "list")).lower()
                    txt = str(data.get("text", ""))
                    if act == "add":
                        res = server.media_library.add_book(txt, author=str(data.get("author", "")), status=str(data.get("status", "okunacak")))
                    elif act == "recommend":
                        res = server.media_library.recommend_books(topic=txt)
                    else:
                        res = server.media_library.list_books()
                    self._json(200 if res.get("ok", True) else 400, res)
                elif self.path == "/api/v9/mobile-sync/regenerate":
                    new_code = server.mobile_sync.regenerate_pair_code()
                    self._json(200, {"ok": True, "pair_code": new_code, **server.mobile_sync.get_pairing_info()})
                elif self.path == "/api/v9/mobile-sync/clipboard":
                    res = server.mobile_sync.push_clipboard(str(data.get("text") or ""), source="PC")
                    self._json(200 if res.get("ok") else 400, res)
                elif self.path == "/api/v8/ai-hub/scan":
                    inv = server.ai_hub.discover(force=True)
                    summary = server.ai_hub.format_inventory_report(
                        user_title=server._user_title, force=False
                    )
                    store.add_log("SYSTEM", summary)
                    self._json(200, {**inv, "summary": summary})
                else:
                    self.send_error(404)

        last_error = None
        for candidate in [self.port] + list(range(self.port + 1, self.port + 11)):
            try:
                self._server = ThreadingHTTPServer((self.host, candidate), Handler)
                break
            except OSError as exc:  # port başka program tarafından kullanılıyor
                last_error = exc
        if self._server is None:
            raise last_error
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="JALE-HUD-HTTP", daemon=True)
        self._thread.start()

    def stop(self):
        self.mobile_sync.stop()
        if self._server:
            server, self._server = self._server, None
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        self._thread = None

    def open_browser_app_window(self):
        """Open the local HUD in an Edge/Chrome app window, with browser fallback."""
        width = int(self.cfg.get("window_width", 1280))
        height = int(self.cfg.get("window_height", 760))
        raw_x = self.cfg.get("window_x", None)
        raw_y = self.cfg.get("window_y", None)
        if os.name == "nt":
            candidates = [
                os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(os.environ.get("ProgramFiles", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
                os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
                "msedge",
                "chrome",
            ]
            args = [f"--app={self.url}", f"--window-size={width},{height}"]
            if raw_x is not None and raw_y is not None:
                args.append(f"--window-position={int(raw_x)},{int(raw_y)}")
            if self.cfg.get("fullscreen", False):
                args.append("--start-fullscreen")
            elif self.cfg.get("maximized", False):
                args.append("--start-maximized")
            for exe in candidates:
                if not exe or (os.path.sep in exe and not os.path.isfile(exe)):
                    continue
                try:
                    subprocess.Popen([exe, *args], shell=False)
                    return
                except OSError:
                    continue
        import webbrowser
        webbrowser.open(self.url)
