import os
import sys
import json
import time
import threading

# PyInstaller veya farklı çalışma dizini desteği
BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(sys.argv[0])) if getattr(sys, "frozen", False) else BASE_DIR)

VERSION = "v8.8"


def _check_packages():
    """Eksik bağımlılıkları bildirir; çalışma anında izinsiz pip kurulumu yapmaz."""
    if getattr(sys, "frozen", False):
        return
    import importlib.util
    required = {
        "sounddevice": "sounddevice", "speech_recognition": "SpeechRecognition", "vosk": "vosk",
        "edge_tts": "edge-tts", "pygame": "pygame-ce", "pyttsx3": "pyttsx3", "psutil": "psutil",
        "PIL": "Pillow", "pystray": "pystray", "webview": "pywebview",
    }
    missing = [package for module, package in required.items() if importlib.util.find_spec(module) is None]
    if missing:
        print("[JALE] Eksik Python paketleri: " + ", ".join(missing))
        print("[JALE] Kurulum için scripts\\kurulum.bat dosyasını yönetici olmayan normal kullanıcı olarak çalıştırın.")


_check_packages()


def _log_dir() -> str:
    base = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "JALE")
    try:
        os.makedirs(base, exist_ok=True)
    except OSError:
        pass
    return base


def _install_crash_logger():
    """Pencereli EXE'de hatalar görünmez; yakalanmayan tüm hataları jale.log'a yazar."""
    import traceback

    def _write(text: str):
        try:
            with open(os.path.join(_log_dir(), "jale.log"), "a", encoding="utf-8") as fh:
                fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
        except Exception:
            pass

    def _hook(exc_type, exc, tb):
        _write("[YAKALANMAYAN HATA]\n" + "".join(traceback.format_exception(exc_type, exc, tb)))

    def _thread_hook(args):
        _write(f"[THREAD HATASI: {getattr(args.thread, 'name', '?')}]\n" +
               "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

    sys.excepthook = _hook
    threading.excepthook = _thread_hook


_install_crash_logger()


_LOCK_SOCKET = None


def _acquire_single_instance(port: int = 48765) -> bool:
    """Aynı anda iki JALE açılmasını engeller (iki mikrofon dinleyicisi/çift ses sorunu)."""
    global _LOCK_SOCKET
    import socket
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen(1)
        _LOCK_SOCKET = sock
        return True
    except OSError:
        return False

from core.tools import get_live_telemetry
from core.voice_out import FemaleVoiceEngine
from core.voice_in import BackgroundVoiceListener, IMPORT_ERRORS
from core.brain import JaleBrain
from ui.hud_server import HUDStateStore, HUDServer

try:
    import webview
except ImportError:
    webview = None

try:
    import pystray
    from PIL import Image, ImageDraw
except ImportError:
    pystray = None
    Image = None
    ImageDraw = None


def _config_path() -> str:
    cfg_path = os.path.join(os.getcwd(), "config.json")
    if os.path.exists(cfg_path):
        return cfg_path
    return os.path.join(BASE_DIR, "config.json")


def load_config() -> dict:
    defaults = {
        "assistant_name": "JALE",
        "user_title": "Emir Bey",
        "wake_reply": "Efendim, Emir Bey?",
        "welcome_text": "Merhaba Emir Bey. Sistemler aktif, emrinizdeyim.",
        "ollama": {"base_url": "http://127.0.0.1:11434", "model": "qwen2.5:3b"},
        "voice_out": {},
        "voice_in": {},
        "hud": {"host": "127.0.0.1", "port": 8765, "auto_show_on_wake": True},
        "documents_dir": "JALE_Dokumanlar",
    }
    cfg_path = os.path.join(os.getcwd(), "config.json")
    if not os.path.exists(cfg_path):
        cfg_path = os.path.join(BASE_DIR, "config.json")
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            merged = dict(defaults)
            merged.update(loaded)
            return merged
    except (OSError, json.JSONDecodeError) as exc:
        try:
            with open(os.path.join(_log_dir(), "jale.log"), "a", encoding="utf-8") as fh:
                fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"[CONFIG HATASI] {cfg_path}: {exc}\n")
        except Exception:
            pass
    return defaults


class JaleApplication:
    def __init__(self, start_hidden: bool = False):
        self.config = load_config()
        self.start_hidden = start_hidden or self.config.get("hud", {}).get("start_minimized_to_tray", False)
        self.user_title = self.config.get("user_title", "Efendim")
        self._cmd_lock = threading.Lock()
        self._speech_seq = 0
        self._speech_seq_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._webview_window = None
        self._tray_icon = None
        hud_init_cfg = self.config.get("hud", {})
        self._window_maximized = bool(hud_init_cfg.get("maximized", False))
        self._window_minimized = False
        self._window_hidden = bool(self.start_hidden)
        self._config_write_lock = threading.Lock()

        self.store = HUDStateStore()

        # 1) Kadın sesi motoru
        self.voice_out = FemaleVoiceEngine(
            config=self.config,
            on_level=self.store.set_audio_level,
            on_state=self.store.set_state
        )

        # 2) Yapay zeka beyni (Ollama + Araçlar)
        self.brain = JaleBrain(
            config=self.config,
            on_state=self.store.set_state,
            on_log=self.store.add_log
        )
        self.store.model = self.brain.active_model

        # 3) Arka plan ses dinleyici ("JALE" uyanma kelimesi)
        self.voice_in = BackgroundVoiceListener(
            config=self.config,
            on_wake=self._on_wake,
            on_command=self._on_command,
            on_level=self._on_mic_level,
            on_state=self.store.set_state,
            on_partial=self.store.set_partial,
            on_status_msg=self._on_voice_status
        )

        # 4) 3D HUD Sunucusu
        self.hud_server = HUDServer(
            store=self.store,
            config=self.config,
            on_text_command=self._on_command,
            on_toggle_mic=self.toggle_mic,
            on_listen_now=self.listen_now,
            on_toggle_analysis=self.toggle_analysis,
            ai_hub=self.brain.ai_hub,
            on_cancel=self.cancel_active_task
        )

    def _on_voice_status(self, msg: str):
        self.store.voice_mode = self.voice_in.engine_mode
        self.store.add_log("SYSTEM", msg)

    def listen_now(self):
        self.store.mic_muted = False
        self.voice_in.trigger_listen_now()

    def _on_mic_level(self, lvl: float):
        # JALE konuşurken kendi ses dalgası önceliklidir
        if self.store.state != "SPEAKING":
            self.store.set_audio_level(lvl)

    def _on_wake(self, inline_cmd: str):
        if self.config.get("hud", {}).get("auto_show_on_wake", True):
            self.show_hud()
        if not inline_cmd:
            self.voice_in.pause()
            try:
                self.store.add_log("SYSTEM", "Uyanma kelimesi algılandı: JALE")
                self.voice_out.speak(self.config.get("wake_reply") or f"Efendim, {self.user_title}?", blocking=True)
            finally:
                if not self.store.mic_muted:
                    self.voice_in.resume()

    def cancel_active_task(self):
        """Devam eden yapay zeka isteğini ve sesli okumayı anında iptal eder."""
        with self._speech_seq_lock:
            self._speech_seq += 1
        try:
            self.brain.cancel_current()
        except Exception:
            pass
        try:
            self.voice_out.stop()
        except Exception:
            pass
        self.store.set_state("IDLE")
        self.store.add_log("SYSTEM", "Devam eden yanıt/konuşma durduruldu.")
        if not self.store.mic_muted:
            self.voice_in.resume()

    def _on_command(self, text: str):
        # Yeni komut geldiğinde devam eden AI isteğini ve konuşmayı anında kes (barge-in)
        with self._speech_seq_lock:
            self._speech_seq += 1
            my_seq = self._speech_seq
        try:
            self.brain.cancel_current()
        except Exception:
            pass
        try:
            self.voice_out.stop()
        except Exception:
            pass

        with self._cmd_lock:
            with self._speech_seq_lock:
                if my_seq != self._speech_seq:
                    return
            self.store.add_log("USER", text)
            if self.store.analysis_paused:
                msg = f"{self.user_title}, analiz şu an durduruldu. Devam etmek için 'Analizi Devam Ettir' düğmesine basın."
                self.store.add_log("SYSTEM", msg)
                return
            self.voice_in.pause()
            reply = ""
            try:
                try:
                    reply = self.brain.process(text)
                except Exception as exc:
                    import traceback
                    self.store.add_log("SYSTEM", f"Komut işlenirken hata: {exc}")
                    try:
                        with open(os.path.join(_log_dir(), "jale.log"), "a", encoding="utf-8") as fh:
                            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + "[KOMUT HATASI]\n" + traceback.format_exc() + "\n")
                    except Exception:
                        pass
                    reply = f"{self.user_title}, bu komutu işlerken bir hata oluştu. Ayrıntı günlüğe yazıldı."

                with self._speech_seq_lock:
                    still_latest = (my_seq == self._speech_seq)
                if not still_latest:
                    return

                if not (reply or "").strip():
                    reply = f"{self.user_title}, sorunuzu aldım ancak yanıt oluşturulamadı. Lütfen tekrar dener misiniz?"

                self.store.model = getattr(self.brain, "last_provider", None) or self.brain.active_model
                self.store.add_log("JALE", reply)
            except Exception:
                self.store.set_state("IDLE")
                if not self.store.mic_muted:
                    self.voice_in.resume()
                raise

        try:
            with self._speech_seq_lock:
                still_latest = (my_seq == self._speech_seq)
            if still_latest and reply:
                spoken = reply if len(reply) <= 550 else (reply[:520].rsplit(".", 1)[0] + ". Detayları ekrandaki panelde görebilirsiniz.")
                self.voice_out.speak(spoken, blocking=True)
        finally:
            with self._speech_seq_lock:
                still_latest = (my_seq == self._speech_seq)
            if still_latest:
                self.store.set_state("IDLE")
                if not self.store.mic_muted:
                    self.voice_in.resume()

    def toggle_mic(self):
        if self.store.mic_muted:
            self.store.mic_muted = False
            self.voice_in.resume()
            self.store.add_log("SYSTEM", "Mikrofon açıldı. 'JALE' komutu bekleniyor.")
        else:
            self.store.mic_muted = True
            self.voice_in.pause()
            self.store.set_audio_level(0.0)
            self.store.add_log("SYSTEM", "Mikrofon sessize alındı (Dinleme durduruldu).")

    def toggle_analysis(self):
        if self.store.analysis_paused:
            self.store.analysis_paused = False
            self.store.add_log("SYSTEM", "Analiz devam ettiriliyor. Sistem telemetrisi ve komut analizi aktif.")
        else:
            self.store.analysis_paused = True
            self.store.set_state("PAUSED")
            self.store.add_log("SYSTEM", "Analiz durduruldu. Sistem telemetrisi ve komut analizi duraklatıldı.")

    def _save_hud_window_bounds(self, width=None, height=None, x=None, y=None, maximized=None):
        """Pencere boyut/konum ve ekran kaplama durumunu config.json dosyasına kaydeder."""
        hud_cfg = self.config.setdefault("hud", {})
        if not hud_cfg.get("remember_window_bounds", True):
            return
        changed = False
        if width is not None and hud_cfg.get("window_width") != int(width):
            hud_cfg["window_width"] = int(width)
            changed = True
        if height is not None and hud_cfg.get("window_height") != int(height):
            hud_cfg["window_height"] = int(height)
            changed = True
        if x is not None and hud_cfg.get("window_x") != int(x):
            hud_cfg["window_x"] = int(x)
            changed = True
        if y is not None and hud_cfg.get("window_y") != int(y):
            hud_cfg["window_y"] = int(y)
            changed = True
        if maximized is not None and bool(hud_cfg.get("maximized", False)) != bool(maximized):
            hud_cfg["maximized"] = bool(maximized)
            changed = True
        if not changed:
            return
        cfg_path = _config_path()
        lock = getattr(self, "_config_write_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._config_write_lock = lock
        with lock:
            try:
                disk_cfg = {}
                if os.path.exists(cfg_path):
                    with open(cfg_path, "r", encoding="utf-8") as fh:
                        loaded = json.load(fh)
                    if isinstance(loaded, dict):
                        disk_cfg = loaded
                disk_hud = disk_cfg.setdefault("hud", {})
                for key in ("window_width", "window_height", "window_x", "window_y", "maximized"):
                    if key in hud_cfg:
                        disk_hud[key] = hud_cfg[key]
                with open(cfg_path, "w", encoding="utf-8") as fh:
                    json.dump(disk_cfg, fh, ensure_ascii=False, indent=4)
                    fh.write("\n")
            except Exception:
                pass

    def _on_window_resized(self, width, height):
        hud_cfg = self.config.get("hud", {})
        if getattr(self, "_window_maximized", False) or getattr(self, "_window_minimized", False):
            return
        if hud_cfg.get("fullscreen", False):
            return
        try:
            w, h = int(width), int(height)
        except (TypeError, ValueError):
            return
        if w >= 400 and h >= 300:
            self._save_hud_window_bounds(width=w, height=h)

    def _on_window_moved(self, x, y):
        hud_cfg = self.config.get("hud", {})
        if getattr(self, "_window_maximized", False) or getattr(self, "_window_minimized", False):
            return
        if hud_cfg.get("fullscreen", False):
            return
        try:
            px, py = int(x), int(y)
        except (TypeError, ValueError):
            return
        # Windows'ta simge durumuna küçültülen pencere -32000 koordinatını üretir; bunu yoksay.
        if px > -10000 and py > -10000:
            self._save_hud_window_bounds(x=px, y=py)

    def _on_window_maximized(self):
        self._window_maximized = True
        self._window_minimized = False
        self._save_hud_window_bounds(maximized=True)

    def _on_window_minimized(self):
        self._window_minimized = True

    def _on_window_restored(self):
        if getattr(self, "_window_minimized", False):
            self._window_minimized = False
        else:
            self._window_maximized = False
            self._save_hud_window_bounds(maximized=False)

    def show_hud(self):
        """HUD penceresini gösterir; ekran kaplamasını veya ayarlı boyutu bozmaz."""
        if self._webview_window is not None:
            try:
                was_minimized = getattr(self, "_window_minimized", False)
                was_maximized = getattr(self, "_window_maximized", False)
                self._webview_window.show()
                self._window_hidden = False
                # ÖNEMLİ: pywebview'da restore() çağrısı ekran kaplamasını (maximized) küçültür!
                # Yalnızca pencere gerçekten simge durumuna küçültülmüşse restore() çağır.
                if was_minimized:
                    self._webview_window.restore()
                    self._window_minimized = False
                    if was_maximized and hasattr(self._webview_window, "maximize"):
                        self._webview_window.maximize()
                return
            except Exception:
                pass
        try:
            self.hud_server.open_browser_app_window()
        except Exception:
            pass

    def hide_hud(self):
        if self._webview_window is not None:
            try:
                self._window_hidden = True
                self._webview_window.hide()
            except Exception:
                pass

    def _telemetry_loop(self):
        while not self._stop_event.is_set():
            if not self.store.analysis_paused:
                try:
                    self.store.set_telemetry(get_live_telemetry())
                except Exception:
                    pass
            try:
                # Ollama arka planda açılıp model değişebilir; HUD'daki model adı güncel kalsın.
                self.store.model = getattr(self.brain, "last_provider", None) or self.brain.active_model
            except Exception:
                pass
            time.sleep(2.0)

    def _create_tray_image(self):
        img = Image.new("RGBA", (64, 64), (3, 7, 18, 255))
        draw = ImageDraw.Draw(img)
        draw.ellipse((6, 6, 58, 58), outline=(0, 240, 255, 255), width=4)
        draw.ellipse((18, 18, 46, 46), fill=(244, 114, 182, 230))
        return img

    def _start_tray(self):
        if pystray is None or Image is None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("JALE 3D HUD Göster", lambda icon, item: self.show_hud(), default=True),
            pystray.MenuItem("HUD Gizle (Arka Plan)", lambda icon, item: self.hide_hud()),
            pystray.MenuItem("Dinlemeyi Durdur / Devam Ettir", lambda icon, item: self.toggle_mic()),
            pystray.MenuItem("Analizi Durdur / Devam Ettir", lambda icon, item: self.toggle_analysis()),
            pystray.MenuItem("Çıkış", lambda icon, item: self.shutdown())
        )
        self._tray_icon = pystray.Icon("JALE", self._create_tray_image(), "JALE Yapay Zeka Asistanı", menu)
        threading.Thread(target=self._tray_icon.run, daemon=True).start()

    def shutdown(self):
        self._stop_event.set()
        try:
            self.brain.cancel_current()
        except Exception:
            pass
        self.voice_in.stop()
        self.voice_out.stop()
        self.hud_server.stop()
        if self._tray_icon:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        if self._webview_window:
            try:
                self._webview_window.destroy()
            except Exception:
                pass
        os._exit(0)

    def run(self):
        self.hud_server.start()
        threading.Thread(target=self._telemetry_loop, daemon=True).start()
        mic_ok = self.voice_in.start()
        self.store.voice_mode = self.voice_in.engine_mode
        self._start_tray()

        if mic_ok:
            status_text = ("Sesli asistan aktif (" + self.voice_in.engine_mode + "). "
                           "Arka planda JALE komutunuzu dinliyorum veya KONUŞ butonuna basabilirsiniz.")
        else:
            missing = ", ".join(k + " -> " + v for k, v in IMPORT_ERRORS.items()) or "bilinmiyor"
            status_text = ("Ses girişi başlatılamadı (" + self.voice_in.engine_mode + "). Eksik: " + missing +
                           ". Kullanılan Python: " + sys.executable +
                           ". scripts\\kutuphane_duzelt.bat dosyasını çalıştırın.")
        self.store.add_log(
            "JALE",
            f"Merhaba {self.user_title}, sistemlerim aktif (JALE {VERSION}). " + status_text
        )

        # İlk açılışta kısa hoş geldiniz sesi (gizli/otomatik başlatmada rahatsız etmesin diye sadece görünür açılışta)
        if not self.start_hidden:
            # Konuşurken mikrofonu duraklat: JALE kendi "Jale" sesini duyup kendini tetiklemesin
            def _welcome():
                self.voice_in.pause()
                try:
                    self.voice_out.speak(self.config.get("welcome_text") or f"Merhaba {self.user_title}. Sistemler aktif, emrinizdeyim.", blocking=True)
                finally:
                    with self._speech_seq_lock:
                        no_cmd_yet = (self._speech_seq == 0)
                    if no_cmd_yet and not self.store.mic_muted:
                        self.voice_in.resume()
            threading.Thread(target=_welcome, daemon=True).start()

        hud_cfg = self.config.get("hud", {})
        w = int(hud_cfg.get("window_width", 1280))
        h = int(hud_cfg.get("window_height", 760))
        raw_x = hud_cfg.get("window_x", None)
        raw_y = hud_cfg.get("window_y", None)
        fullscreen = bool(hud_cfg.get("fullscreen", False))
        maximized = bool(hud_cfg.get("maximized", False))
        resizable = bool(hud_cfg.get("resizable", True))

        try:
            if webview is None:
                raise RuntimeError("pywebview/WebView2 arayüz motoru bulunamadı.")
            import inspect
            create_kwargs = {
                "title": "JALE // Premium Komuta Merkezi",
                "url": self.hud_server.url,
                "width": w,
                "height": h,
                "min_size": (800, 500),
                "background_color": "#030712",
                "hidden": self.start_hidden,
                "fullscreen": fullscreen,
                "resizable": resizable,
            }
            if raw_x is not None:
                create_kwargs["x"] = int(raw_x)
            if raw_y is not None:
                create_kwargs["y"] = int(raw_y)
            try:
                sig_params = inspect.signature(webview.create_window).parameters
                if maximized and not fullscreen and "maximized" in sig_params:
                    create_kwargs["maximized"] = True
            except (TypeError, ValueError):
                pass

            self._webview_window = webview.create_window(**create_kwargs)

            # Pencere kapatılınca uygulamayı kapatma, arka planda sistem tepsisine gizle.
            def on_closing():
                if not self._stop_event.is_set() and self._tray_icon is not None:
                    self.hide_hud()
                    return False
                return True

            events = getattr(self._webview_window, "events", None)
            if events is not None:
                events.closing += on_closing
                if hasattr(events, "resized"):
                    events.resized += self._on_window_resized
                if hasattr(events, "moved"):
                    events.moved += self._on_window_moved
                if hasattr(events, "maximized"):
                    events.maximized += self._on_window_maximized
                if hasattr(events, "minimized"):
                    events.minimized += self._on_window_minimized
                if hasattr(events, "restored"):
                    events.restored += self._on_window_restored
                if maximized and not fullscreen and "maximized" not in create_kwargs and hasattr(events, "shown"):
                    def _apply_initial_maximize():
                        try:
                            self._webview_window.maximize()
                            self._window_maximized = True
                        except Exception:
                            pass
                    events.shown += _apply_initial_maximize

            webview.start(debug=False)
            # Pencere kapandı ve tepsi yoksa uygulamayı tamamen kapat.
            self.shutdown()
        except Exception as exc:
            # WebView2 yoksa ya da pywebview motoru başlatılamazsa uygulama çökmemeli.
            self._webview_window = None
            self.store.add_log(
                "SYSTEM",
                f"Yerleşik pencere açılamadı: {exc}. JALE yerel paneli varsayılan tarayıcıda açıyor."
            )
            if not self.start_hidden:
                try:
                    self.hud_server.open_browser_app_window()
                except Exception as browser_exc:
                    self.store.add_log("SYSTEM", f"Tarayıcı penceresi de açılamadı: {browser_exc}")
            try:
                while not self._stop_event.is_set():
                    time.sleep(0.5)
            except KeyboardInterrupt:
                self.shutdown()


if __name__ == "__main__":
    if not _acquire_single_instance():
        print("[JALE] Zaten çalışıyor. İkinci kopya başlatılmadı.")
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, "JALE zaten çalışıyor. Sistem tepsisindeki (saatin yanı) JALE simgesine tıklayın.", "JALE", 0x40)
        except Exception:
            pass
        sys.exit(0)
    hidden_arg = "--background" in sys.argv or "--gizli" in sys.argv
    app = JaleApplication(start_hidden=hidden_arg)
    app.run()
