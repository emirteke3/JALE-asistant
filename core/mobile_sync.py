# -*- coding: utf-8 -*-
"""
JALE v9.0 - Android Mobil Senkronizasyon Sunucusu (Wi-Fi LAN + Token Korumalı)
Ana masaüstü HUD sunucusu (127.0.0.1) güvenlik gereği loopback olarak kalırken,
bu modül aynı Wi-Fi ağındaki Android JALE uygulamasıyla şifreli eşleştirme kodu
(X-JALE-Token) üzerinden güvenli komut, durum, nöbetçi eczane, haber, radar ve
çift yönlü pano senkronizasyonu sağlar.
"""

import hmac
import json
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, List, Optional
from urllib.parse import parse_qs, urlsplit


def detect_lan_ip() -> str:
    """Bilgisayarın yerel Wi-Fi/Ethernet IPv4 adresini paket göndermeden tespit eder."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        host_ip = socket.gethostbyname(socket.gethostname())
        if host_ip and not host_ip.startswith("127."):
            return host_ip
    except OSError:
        pass
    return "127.0.0.1"


def generate_pair_code() -> str:
    """Okunması kolay JALE-XXXX formatında eşleştirme kodu üretir."""
    digits = "".join(str(secrets.randbelow(10)) for _ in range(4))
    return f"JALE-{digits}"


class MobileSyncServer:
    """Android uygulaması ile senkronize çalışan token korumalı yerel ağ köprüsü."""

    MAX_BODY_BYTES = 16384

    def __init__(
        self,
        store,
        config: dict,
        on_text_command: Callable[[str], None],
        on_toggle_mic: Callable[[], None],
        on_listen_now: Optional[Callable[[], None]] = None,
        on_cancel: Optional[Callable[[], None]] = None,
        pharmacy_radar=None,
        briefing=None,
        news_center=None,
        live_radar=None,
    ):
        self.store = store
        self.config = config or {}
        mcfg = self.config.get("mobile_sync", {}) if isinstance(self.config, dict) else {}
        self.enabled = bool(mcfg.get("enabled", False))
        self.bind_host = str(mcfg.get("bind_host", "0.0.0.0"))
        self.port = int(mcfg.get("port", 8766))
        self.allow_clipboard_sync = bool(mcfg.get("allow_clipboard_sync", True))
        self._pair_code = str(mcfg.get("pair_code") or "").strip() or generate_pair_code()
        self._assistant_name = str(self.config.get("assistant_name", "JALE"))
        self._user_title = str(self.config.get("user_title", "Emir Bey"))

        self.on_text_command = on_text_command
        self.on_toggle_mic = on_toggle_mic
        self.on_listen_now = on_listen_now or (lambda: None)
        self.on_cancel = on_cancel or (lambda: None)
        self.pharmacy_radar = pharmacy_radar
        self.briefing = briefing
        self.news_center = news_center
        self.live_radar = live_radar

        self._lock = threading.Lock()
        self._clipboard_items: List[dict] = []
        self._connected_clients: dict = {}
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def pair_code(self) -> str:
        with self._lock:
            return self._pair_code

    def regenerate_pair_code(self) -> str:
        new_code = generate_pair_code()
        with self._lock:
            self._pair_code = new_code
        return new_code

    def verify_token(self, token: Optional[str]) -> bool:
        if not token:
            return False
        expected = self.pair_code
        return hmac.compare_digest(str(token).strip(), expected)

    @property
    def bound_port(self) -> int:
        if self._server:
            return int(self._server.server_address[1])
        return self.port

    @property
    def lan_url(self) -> str:
        return f"http://{detect_lan_ip()}:{self.bound_port}"

    def _record_client(self, client_ip: str):
        with self._lock:
            self._connected_clients[client_ip] = time.time()

    def get_pairing_info(self) -> dict:
        now = time.time()
        with self._lock:
            active_clients = [ip for ip, ts in self._connected_clients.items() if now - ts < 120]
            code = self._pair_code
            clip_count = len(self._clipboard_items)
        return {
            "ok": True,
            "enabled": self.enabled,
            "running": self._server is not None,
            "lan_ip": detect_lan_ip(),
            "port": self.bound_port,
            "lan_url": self.lan_url,
            "pair_code": code,
            "active_clients": len(active_clients),
            "clipboard_count": clip_count,
            "version": "9.0",
        }

    def _set_windows_clipboard(self, text: str):
        if sys.platform != "win32" or not self.allow_clipboard_sync:
            return
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $input"],
                input=text,
                text=True,
                timeout=3,
                creationflags=creationflags,
                capture_output=True,
            )
        except Exception:
            pass

    def push_clipboard(self, text: str, source: str = "Android") -> dict:
        clean = (text or "").strip()
        if not clean:
            return {"ok": False, "error": "Metin boş olamaz."}
        if len(clean) > 4000:
            clean = clean[:4000]
        entry = {
            "text": clean,
            "source": source,
            "time": time.strftime("%H:%M:%S"),
        }
        with self._lock:
            self._clipboard_items.insert(0, entry)
            self._clipboard_items = self._clipboard_items[:20]
        if source.lower() == "android":
            self._set_windows_clipboard(clean)
        return {"ok": True, "item": entry, "items": self.get_clipboard_items()}

    def get_clipboard_items(self) -> List[dict]:
        with self._lock:
            return list(self._clipboard_items)

    def start(self):
        if self._server is not None:
            return
        sync_srv = self

        class MobileHandler(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args):
                pass

            def _cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-JALE-Token")

            def _json(self, status: int, payload: dict):
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _extract_token(self, query: dict) -> Optional[str]:
                hdr = self.headers.get("X-JALE-Token")
                if hdr:
                    return hdr
                toks = query.get("token")
                return toks[0] if toks else None

            def _require_auth(self, query: dict) -> bool:
                token = self._extract_token(query)
                if not sync_srv.verify_token(token):
                    self._json(401, {"ok": False, "error": "Geçersiz veya eksik eşleştirme kodu (X-JALE-Token)."})
                    return False
                sync_srv._record_client(self.client_address[0])
                return True

            def _read_json_body(self) -> Optional[dict]:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._json(400, {"ok": False, "error": "Geçersiz Content-Length."})
                    return None
                if length < 0 or length > sync_srv.MAX_BODY_BYTES:
                    self._json(413, {"ok": False, "error": "İstek boyutu sınırı aşıldı."})
                    return None
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                    return data if isinstance(data, dict) else {}
                except Exception:
                    self._json(400, {"ok": False, "error": "Geçersiz JSON gövdesi."})
                    return None

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self):
                parsed = urlsplit(self.path)
                route = parsed.path
                query = parse_qs(parsed.query)

                if route == "/api/mobile/ping":
                    self._json(200, {
                        "ok": True,
                        "assistant": sync_srv._assistant_name,
                        "user_title": sync_srv._user_title,
                        "version": "9.0",
                        "requires_token": True,
                    })
                    return

                if not self._require_auth(query):
                    return

                if route in ("/api/mobile/state", "/api/mobile/info"):
                    snap = sync_srv.store.snapshot()
                    self._json(200, {
                        "ok": True,
                        "assistant": sync_srv._assistant_name,
                        "user_title": sync_srv._user_title,
                        "version": "9.0",
                        **snap,
                    })
                elif route == "/api/mobile/pharmacy":
                    if not sync_srv.pharmacy_radar:
                        self._json(503, {"ok": False, "error": "Eczane modülü hazır değil."})
                        return
                    ref = str(query.get("refresh", ["0"])[0]).lower() in ("1", "true", "yes", "evet")
                    self._json(200, sync_srv.pharmacy_radar.fetch_pharmacies(force_refresh=ref))
                elif route == "/api/mobile/briefing":
                    if not sync_srv.briefing:
                        self._json(503, {"ok": False, "error": "Brifing modülü hazır değil."})
                        return
                    self._json(200, sync_srv.briefing.get_voice_briefing(news_limit=3))
                elif route == "/api/mobile/news":
                    if not sync_srv.news_center:
                        self._json(503, {"ok": False, "error": "Haber modülü hazır değil."})
                        return
                    cat = query.get("category", ["gundem"])[0]
                    self._json(200, sync_srv.news_center.get_voice_briefing(category=cat, limit=5))
                elif route == "/api/mobile/radar":
                    if not sync_srv.live_radar:
                        self._json(503, {"ok": False, "error": "Radar modülü hazır değil."})
                        return
                    self._json(200, sync_srv.live_radar.get_snapshot())
                elif route == "/api/mobile/clipboard":
                    self._json(200, {"ok": True, "items": sync_srv.get_clipboard_items()})
                else:
                    self._json(404, {"ok": False, "error": "Uç nokta bulunamadı."})

            def do_POST(self):
                parsed = urlsplit(self.path)
                route = parsed.path
                query = parse_qs(parsed.query)

                if not self._require_auth(query):
                    return

                body = self._read_json_body()
                if body is None:
                    return

                if route == "/api/mobile/command":
                    text = str(body.get("text") or "").strip()
                    if not text:
                        self._json(400, {"ok": False, "error": "Komut metni boş olamaz."})
                        return
                    threading.Thread(target=sync_srv.on_text_command, args=(text,), daemon=True).start()
                    self._json(202, {"ok": True, "accepted": True, "text": text})
                elif route == "/api/mobile/action":
                    act = str(body.get("action") or "").strip()
                    if act == "toggle_listening":
                        threading.Thread(target=sync_srv.on_toggle_mic, daemon=True).start()
                        self._json(200, {"ok": True, "action": act})
                    elif act == "listen_now":
                        threading.Thread(target=sync_srv.on_listen_now, daemon=True).start()
                        self._json(200, {"ok": True, "action": act})
                    elif act == "cancel":
                        threading.Thread(target=sync_srv.on_cancel, daemon=True).start()
                        self._json(200, {"ok": True, "action": act})
                    else:
                        self._json(400, {"ok": False, "error": f"İzin verilmeyen eylem: {act}"})
                elif route == "/api/mobile/clipboard":
                    text = str(body.get("text") or "")
                    source = str(body.get("source") or "Android")
                    res = sync_srv.push_clipboard(text, source=source)
                    self._json(200 if res.get("ok") else 400, res)
                else:
                    self._json(404, {"ok": False, "error": "Uç nokta bulunamadı."})

        self._server = ThreadingHTTPServer((self.bind_host, self.port), MobileHandler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self):
        if self._server:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
