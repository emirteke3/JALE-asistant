import os
import sys
import json
import math
import time
import queue
import struct
import shutil
import zipfile
import difflib
import threading
import traceback
import urllib.request
import concurrent.futures
from collections import deque
from pathlib import Path
from typing import Callable, Optional

from core.tools import check_internet

IMPORT_ERRORS = {}

try:
    import sounddevice as sd
except (ImportError, OSError) as _e:
    sd = None
    IMPORT_ERRORS["sounddevice"] = repr(_e)

try:
    from vosk import Model, KaldiRecognizer, SetLogLevel
    SetLogLevel(-1)
except ImportError as _e:
    Model = None
    KaldiRecognizer = None
    IMPORT_ERRORS["vosk"] = repr(_e)

try:
    import speech_recognition as sr
except ImportError as _e:
    sr = None
    IMPORT_ERRORS["speech_recognition"] = repr(_e)


def _log_file(msg: str):
    """pythonw ile gizli çalışırken hatalar görünmez; bu yüzden dosyaya da yazar."""
    try:
        base = os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home())), "JALE")
        os.makedirs(base, exist_ok=True)
        with open(os.path.join(base, "jale.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def _normalize_tr(text: str) -> str:
    text = text.replace("İ", "i").replace("I", "ı").lower().strip()
    repl = str.maketrans("çğıöşüâîû", "cgiosuaiu")
    return text.translate(repl)


def _downsample_int16(raw_bytes: bytes, src_rate: int, dst_rate: int = 16000) -> bytes:
    """Mikrofon 16 kHz desteklemiyorsa (44100/48000 Hz) ortalama alarak 16 kHz'e düşürür
    (basit atlamaya göre çok daha az bozulma -> tanıma doğruluğu artar)."""
    if src_rate == dst_rate or not raw_bytes:
        return raw_bytes
    count = len(raw_bytes) // 2
    if count == 0:
        return raw_bytes
    samples = struct.unpack(f"<{count}h", raw_bytes[:count * 2])
    ratio = src_rate / float(dst_rate)
    out_len = max(1, int(count / ratio))
    out = []
    for i in range(out_len):
        a = int(i * ratio)
        b = min(count, max(a + 1, int((i + 1) * ratio)))
        seg = samples[a:b] or (samples[-1],)
        out.append(sum(seg) // len(seg))
    return struct.pack(f"<{out_len}h", *out)


def _to_mono(raw: bytes, channels: int) -> bytes:
    if channels <= 1 or not raw:
        return raw
    count = len(raw) // 2
    samples = struct.unpack(f"<{count}h", raw[:count * 2])
    mono = samples[0::channels]
    return struct.pack(f"<{len(mono)}h", *mono)


class BackgroundVoiceListener:
    """
    Sürekli 'JALE' dinleyen ses girişi.

    Çalışma şekli (v7.0):
    - Mikrofon sürekli açık; enerji tabanlı (otomatik gürültü seviyesine uyumlu) konuşma algılama
      bir cümle yakalar.
    - Cümle önce Vosk (çevrimdışı) ile, bulamazsa internet varsa Google Türkçe STT ile çözülür.
    - İçinde 'Jale' (veya benzeri: cale/hale/yale...) geçerse uyanır, komutu dinler.
    - Duyulan her cümle HUD günlüğüne 'Duyulan: ...' olarak yazılır, böylece ne algıladığı görülür.
    """

    def __init__(self, config: dict,
                 on_wake: Callable[[str], None],
                 on_command: Callable[[str], None],
                 on_level: Callable[[float], None],
                 on_state: Callable[[str], None],
                 on_partial: Callable[[str], None],
                 on_status_msg: Optional[Callable[[str], None]] = None):
        self.cfg = config.get("voice_in", {})
        self.wake_words = [_normalize_tr(w) for w in config.get(
            "wake_words",
            ["jale", "hey jale", "alo jale", "cale", "yale", "hale", "lale", "şale", "çale"]
        )]
        # Tek kelimelik uyanma kelimeleri ("hey jale" -> "jale")
        self._wake_tokens = {w.split()[-1] for w in self.wake_words if w.split()}
        self._wake_main = _normalize_tr(config.get("assistant_name", "jale")) or "jale"
        self.target_rate = int(self.cfg.get("sample_rate", 16000))
        self.stream_rate = self.target_rate
        self.channels = 1
        self.model_path = self.cfg.get("vosk_model_path", "model")
        self.use_google_online = bool(self.cfg.get("use_google_stt_when_online", True))
        self.google_stt_timeout = float(self.cfg.get("google_stt_timeout", 5.0))
        # Üst sınır: eşik gürültüye göre otomatik ayarlanır ama bunu geçmez
        self.silence_threshold = float(self.cfg.get("silence_threshold", 0.015))
        self.silence_duration = float(self.cfg.get("silence_duration", 1.05))
        self.max_command_seconds = float(self.cfg.get("max_command_seconds", 12))
        self.input_device = self.cfg.get("input_device", None)
        self.debug_heard = bool(self.cfg.get("debug_heard", True))

        self.on_wake = on_wake
        self.on_command = on_command
        self.on_level = on_level
        self.on_state = on_state
        self.on_partial = on_partial
        self.on_status_msg = on_status_msg or (lambda m: None)

        self._running = threading.Event()
        self._paused = threading.Event()
        self._force_listen = threading.Event()
        self._audio_q = queue.Queue(maxsize=160)
        self._model = None
        self._model_lock = threading.Lock()
        self._thread = None
        self._ignore_until = 0.0
        self._noise = 0.004
        self._max_rms_seen = 0.0
        self.engine_mode = "HAZIRLANIYOR"

    # ------------------------------------------------------------------ yardımcılar
    def _say(self, msg: str):
        _log_file(msg)
        try:
            self.on_status_msg(msg)
        except Exception:
            pass

    def _threshold(self) -> float:
        """Ortam gürültüsüne göre konuşma eşiği (RMS, 0-1)."""
        return min(self.silence_threshold, max(0.006, self._noise * 3.0))

    def _is_valid_vosk_dir(self, path: str) -> Optional[str]:
        if not path or not os.path.isdir(path):
            return None
        if os.path.isdir(os.path.join(path, "am")) or os.path.isdir(os.path.join(path, "conf")):
            return path
        try:
            for entry in os.listdir(path):
                sub = os.path.join(path, entry)
                if os.path.isdir(sub) and (os.path.isdir(os.path.join(sub, "am")) or os.path.isdir(os.path.join(sub, "conf"))):
                    return sub
        except Exception:
            pass
        return None

    def _resolve_model_path(self) -> Optional[str]:
        appdata_model = os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home())), "JALE", "model")
        desktop_asistan = os.path.join(str(Path.home()), "Desktop", "Asistan", "model")
        exe_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
        meipass = getattr(sys, "_MEIPASS", "")

        candidates = [
            self.model_path,
            os.path.join(os.getcwd(), self.model_path),
            os.path.join(exe_dir, self.model_path),
            os.path.join(exe_dir, "_internal", self.model_path),
            os.path.join(meipass, self.model_path) if meipass else "",
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), self.model_path),
            r"C:\JALE\model",
            appdata_model,
            desktop_asistan,
            os.path.join(os.getcwd(), "vosk-model-small-tr-0.3"),
        ]
        for p in candidates:
            valid = self._is_valid_vosk_dir(p)
            if valid:
                return valid
        return None

    def _background_download_vosk(self):
        if Model is None or not check_internet(timeout=3.0):
            return
        url = "https://alphacephei.com/vosk/models/vosk-model-small-tr-0.3.zip"
        base_dir = os.path.join(os.environ.get("LOCALAPPDATA", str(Path.home())), "JALE")
        os.makedirs(base_dir, exist_ok=True)
        target_dir = os.path.join(base_dir, "model")
        zip_tmp = os.path.join(base_dir, "vosk_tr_tmp.zip")
        try:
            self._say("Arka planda çevrimdışı Türkçe Vosk ses modeli indiriliyor (~35 MB)...")
            with urllib.request.urlopen(url, timeout=30) as resp, open(zip_tmp, "wb") as out:
                shutil.copyfileobj(resp, out)
            with zipfile.ZipFile(zip_tmp, "r") as zf:
                zf.extractall(base_dir)
            extracted = os.path.join(base_dir, "vosk-model-small-tr-0.3")
            if os.path.isdir(extracted):
                if os.path.isdir(target_dir):
                    shutil.rmtree(target_dir, ignore_errors=True)
                os.rename(extracted, target_dir)
            if os.path.exists(zip_tmp):
                os.remove(zip_tmp)
            valid = self._is_valid_vosk_dir(target_dir)
            if valid:
                loaded = Model(valid)
                with self._model_lock:
                    self._model = loaded
                    self.engine_mode = "VOSK + ONLINE"
                self._say("Çevrimdışı Türkçe Vosk ses modeli hazır! Artık internetsiz de 'JALE' diyebilirsiniz.")
        except Exception as e:
            _log_file(f"[MODEL İNDİRME HATASI] {e}")
            try:
                if os.path.exists(zip_tmp):
                    os.remove(zip_tmp)
            except Exception:
                pass

    # ------------------------------------------------------------------ yaşam döngüsü
    def start(self) -> bool:
        if sd is None:
            self.engine_mode = "MİKROFON KÜTÜPHANESİ YOK"
            _log_file("sounddevice yüklenemedi: " + IMPORT_ERRORS.get("sounddevice", "?") + f" | python={sys.executable}")
            return False

        if Model is not None and KaldiRecognizer is not None:
            resolved = self._resolve_model_path()
            if resolved:
                try:
                    self._model = Model(resolved)
                    self.engine_mode = "VOSK + ONLINE"
                except Exception as e:
                    _log_file(f"[VOSK HATA] {e}")

        if self._model is None:
            if sr is not None:
                self.engine_mode = "ONLINE MİKROFON"
                threading.Thread(target=self._background_download_vosk, daemon=True).start()
            else:
                self.engine_mode = "METİN MODU"
                return False

        self._running.set()
        self._thread = threading.Thread(target=self._supervisor, daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._running.clear()

    def pause(self):
        self._paused.set()

    def resume(self):
        """Dinlemeyi sürdürür. JALE'nin kendi sesinin yankısını duymamak için 0.5 sn yok sayar."""
        self._ignore_until = time.perf_counter() + 0.5
        while not self._audio_q.empty():
            try:
                self._audio_q.get_nowait()
            except queue.Empty:
                break
        self._paused.clear()

    def trigger_listen_now(self):
        self.resume()
        self._force_listen.set()

    # ------------------------------------------------------------------ ses işleme
    @staticmethod
    def _rms(raw_bytes: bytes) -> float:
        count = len(raw_bytes) // 2
        if count == 0:
            return 0.0
        samples = struct.unpack(f"<{count}h", raw_bytes[:count * 2])
        return math.sqrt(sum(s * s for s in samples) / count) / 32768.0

    def _match_wake(self, text: str) -> Optional[str]:
        """Metinde 'Jale' (ve benzerleri) geçiyorsa, sonrasındaki komutu döndürür; geçmiyorsa None."""
        tokens = text.split()
        norm = [_normalize_tr(t.strip(" ,.!?:;'\"-").split("'")[0].split("\u2019")[0]) for t in tokens]

        def is_wake(w: str) -> bool:
            if not w:
                return False
            if w in self._wake_tokens:
                return True
            # "Jale'ye", "Jalem", "Jalee" gibi yazımlar
            return len(w) >= 3 and difflib.SequenceMatcher(None, w, self._wake_main).ratio() >= 0.8

        for i, w in enumerate(norm):
            if w in ("hey", "alo", "ey"):
                continue
            if is_wake(w):
                return " ".join(tokens[i + 1:]).strip(" ,.!?:;")
            # "ja le" gibi bölünmüş yazım
            if i + 1 < len(norm) and (w + norm[i + 1]) in self._wake_tokens | {self._wake_main}:
                return " ".join(tokens[i + 2:]).strip(" ,.!?:;")
        return None

    # eski ad ile uyumluluk
    def _extract_after_wake(self, text: str) -> Optional[str]:
        return self._match_wake(text)

    def _open_input_stream(self, callback):
        """Mikrofonu açar: seçili/varsayılan aygıt, 16k/44.1k/48k ve mono/stereo dener."""
        device = self.input_device
        if isinstance(device, str) and device.strip().isdigit():
            device = int(device.strip())
        if device in ("", None):
            device = None

        try:
            info = sd.query_devices(device if device is not None else None, kind="input")
        except Exception as e:
            raise RuntimeError(f"Giriş aygıtı bulunamadı: {e}")
        dev_name = info.get("name", "?")
        rates = [self.target_rate]
        def_rate = int(info.get("default_samplerate", 44100))
        for r in (def_rate, 48000, 44100):
            if r not in rates:
                rates.append(r)

        last_err = None
        for rate in rates:
            for ch in (1, 2):
                try:
                    stream = sd.RawInputStream(
                        samplerate=rate,
                        blocksize=max(1000, int(rate * 0.125)),
                        dtype="int16",
                        channels=ch,
                        device=device,
                        callback=callback,
                    )
                    self.stream_rate = rate
                    self.channels = ch
                    self._say(f"Mikrofon: {dev_name} ({rate} Hz, {ch} kanal)")
                    return stream
                except Exception as e:
                    last_err = e
        raise RuntimeError(f"Mikrofon açılamadı ({dev_name}): {last_err}")

    # --- STT motorları
    def _stt_vosk(self, pcm_16k: bytes) -> str:
        with self._model_lock:
            model = self._model
        if model is None or KaldiRecognizer is None or not pcm_16k:
            return ""
        try:
            rec = KaldiRecognizer(model, self.target_rate)
            step = 8000
            parts = []
            for i in range(0, len(pcm_16k), step):
                if rec.AcceptWaveform(pcm_16k[i:i + step]):
                    parts.append(json.loads(rec.Result()).get("text", ""))
            parts.append(json.loads(rec.FinalResult()).get("text", ""))
            return " ".join(p for p in parts if p).strip()
        except Exception as e:
            _log_file(f"[VOSK STT HATA] {e}")
            return ""

    def _stt_google(self, pcm_16k: bytes) -> str:
        """Google Türkçe STT: sert zaman aşımı (operation_timeout + thread guard) ile dinlemeyi asla kilitlemez."""
        if sr is None or not pcm_16k or not self.use_google_online:
            return ""
        if not check_internet(timeout=1.0, cache_ttl=10.0):
            return ""
        timeout_sec = max(1.0, float(self.google_stt_timeout))

        def _call() -> str:
            recognizer = sr.Recognizer()
            recognizer.operation_timeout = timeout_sec
            audio_data = sr.AudioData(pcm_16k, self.target_rate, 2)
            return (recognizer.recognize_google(audio_data, language="tr-TR") or "").strip()

        ex = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="JALE-GSTT")
        fut = ex.submit(_call)
        try:
            return fut.result(timeout=timeout_sec + 0.5)
        except concurrent.futures.TimeoutError:
            _log_file(f"[GOOGLE STT ZAMAN AŞIMI] {timeout_sec:.1f} sn aşıldı, Vosk yedeğine geçildi.")
            return ""
        except Exception as e:
            if e.__class__.__name__ != "UnknownValueError":
                _log_file(f"[GOOGLE STT HATA] {e.__class__.__name__}: {e}")
            return ""
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

    def _stt_best(self, pcm_16k: bytes) -> str:
        """Önce Google (daha doğru), olmazsa Vosk."""
        text = self._stt_google(pcm_16k)
        if text:
            return text
        return self._stt_vosk(pcm_16k)

    # --- ana döngü
    def _supervisor(self):
        """Dinleme iş parçacığı hata verirse sessizce ölmesin: hatayı yaz ve yeniden başlat."""
        delay = 3.0
        failures = 0
        while self._running.is_set():
            started = time.monotonic()
            try:
                self._listen_loop()
            except Exception:
                err = traceback.format_exc()
                _log_file("[DİNLEME DÖNGÜSÜ ÇÖKTÜ]\n" + err)
                self.engine_mode = "MİKROFON HATASI"
                failures += 1
                # HUD günlüğünü doldurmamak için yalnızca ilk iki hatayı ve sonra her 10. hatayı göster.
                if failures <= 2 or failures % 10 == 0:
                    self._say(f"Ses dinleme hatası ({failures}). {int(delay)} sn sonra yeniden denenecek. Ayrıntı: " + err.strip().splitlines()[-1])
            if time.monotonic() - started > 60:
                failures, delay = 0, 3.0   # uzun süre çalıştıysa sayaç sıfırlanır
            if self._running.is_set():
                time.sleep(delay)
                delay = min(30.0, delay * 1.7)

    def _listen_loop(self):
        def audio_callback(indata, frames, time_info, status):
            if not self._running.is_set() or self._paused.is_set():
                return
            if time.perf_counter() < self._ignore_until:
                return
            try:
                self._audio_q.put_nowait(bytes(indata))
            except queue.Full:
                pass

        try:
            stream = self._open_input_stream(audio_callback)
        except Exception as e:
            self.engine_mode = "MİKROFON HATASI"
            self._say(f"Mikrofon başlatılamadı: {e}. Windows Ayarlar > Gizlilik > Mikrofon izinlerini ve varsayılan giriş aygıtını kontrol edin.")
            raise

        pre = deque(maxlen=3)
        frames = []
        speaking = False
        last_voice = 0.0
        started_at = time.perf_counter()
        warned_silent = False
        self._max_rms_seen = 0.0

        with stream:
            if self.engine_mode == "MİKROFON HATASI":
                self.engine_mode = "VOSK + ONLINE" if self._model is not None else "ONLINE MİKROFON"
            self.on_state("IDLE")
            while self._running.is_set():
                if self._force_listen.is_set():
                    self._force_listen.clear()
                    speaking, frames = False, []
                    cmd = self._record_command()
                    if cmd:
                        self._dispatch_command(cmd)
                    else:
                        self.on_state("IDLE")
                    continue

                if self._paused.is_set():
                    speaking, frames = False, []
                    time.sleep(0.08)
                    continue

                try:
                    raw = self._audio_q.get(timeout=0.2)
                except queue.Empty:
                    continue

                data = _downsample_int16(_to_mono(raw, self.channels), self.stream_rate, self.target_rate)
                rms = self._rms(data)
                self._max_rms_seen = max(self._max_rms_seen, rms)
                self.on_level(min(1.0, rms * 5.0) * 0.55)

                if not warned_silent and (time.perf_counter() - started_at) > 8 and self._max_rms_seen < 0.0004:
                    warned_silent = True
                    self._say("Mikrofondan hiç ses sinyali gelmiyor! Mikrofon izni / sessize alınmış mı / doğru giriş aygıtı mı kontrol edin "
                              "(config.json > voice_in > input_device).")

                now = time.perf_counter()
                thr = self._threshold()
                if rms > thr:
                    if not speaking:
                        speaking = True
                        frames = list(pre)
                    last_voice = now
                    frames.append(data)
                elif speaking:
                    frames.append(data)
                    if (now - last_voice) >= 0.7:
                        speaking = False
                        pcm, frames = b"".join(frames), []
                        pre.clear()
                        if len(pcm) >= 9600:  # en az ~0.3 sn
                            self._handle_utterance(pcm)
                        continue
                else:
                    pre.append(data)
                    self._noise = 0.97 * self._noise + 0.03 * min(rms, 0.05)

                if speaking and len(frames) >= 64:  # ~8 sn tavan
                    speaking = False
                    pcm, frames = b"".join(frames), []
                    self._handle_utterance(pcm)

    def _heard(self, source: str, text: str):
        if self.debug_heard and text:
            self._say(f"Duyulan ({source}): {text}")

    def _dispatch_command(self, cmd_text: str):
        """Komutu dinleme döngüsünü kilitlemeden ayrı iş parçacığında iletir."""
        self.pause()
        threading.Thread(
            target=self.on_command,
            args=(cmd_text,),
            name="JALE-VOICE-CMD",
            daemon=True,
        ).start()

    def _handle_utterance(self, pcm: bytes):
        """Yakalanan cümlede 'Jale' var mı bak; varsa uyan."""
        v_text = self._stt_vosk(pcm)
        after = self._match_wake(v_text) if v_text else None

        if after == "":
            if v_text:
                self._heard("Vosk", v_text)
            self._handle_wake_trigger("")
            return

        g_text = ""
        if after is None or (after and self.use_google_online):
            g_text = self._stt_google(pcm)
            g_after = self._match_wake(g_text) if g_text else None
            if g_text:
                self._heard("Google", g_text)
            elif v_text:
                self._heard("Vosk", v_text)
            if g_after is not None:
                after = g_after
        elif v_text:
            self._heard("Vosk", v_text)

        if after is None:
            return
        self._handle_wake_trigger(after)

    def _handle_wake_trigger(self, inline_command: str):
        if inline_command and len(inline_command) >= 3:
            self.on_wake(inline_command)
            self._dispatch_command(inline_command)
            return

        self.on_wake("")
        time.sleep(0.12)
        cmd_text = self._record_command()
        if cmd_text:
            self._dispatch_command(cmd_text)
        else:
            self.on_state("IDLE")

    def _record_command(self) -> str:
        """Uyanma sonrası veya 'KONUŞ' butonuyla kullanıcının komutunu kaydeder."""
        self.on_state("LISTENING")
        self.on_partial("Dinliyorum, konuşabilirsiniz...")
        frames = []
        with self._model_lock:
            cur_model = self._model
        rec_cmd = KaldiRecognizer(cur_model, self.target_rate) if (cur_model and KaldiRecognizer) else None

        started_speaking = False
        last_voice_time = time.perf_counter()
        t_start = time.perf_counter()

        while self._running.is_set() and (time.perf_counter() - t_start) < self.max_command_seconds:
            if self._paused.is_set():
                time.sleep(0.05)
                continue
            # 6 sn içinde hiç konuşulmadıysa vazgeç
            if not started_speaking and (time.perf_counter() - t_start) > 6.0:
                break
            try:
                raw = self._audio_q.get(timeout=0.2)
            except queue.Empty:
                continue

            data = _downsample_int16(_to_mono(raw, self.channels), self.stream_rate, self.target_rate)
            rms = self._rms(data)
            self.on_level(min(1.0, rms * 5.0 * 1.45))
            frames.append(data)

            if rec_cmd is not None:
                try:
                    if not rec_cmd.AcceptWaveform(data):
                        p = json.loads(rec_cmd.PartialResult()).get("partial", "")
                        if p:
                            self.on_partial(p)
                except Exception:
                    rec_cmd = None

            now = time.perf_counter()
            if rms > self._threshold() * 1.2:
                started_speaking = True
                last_voice_time = now
            elif started_speaking and (now - last_voice_time) >= self.silence_duration:
                break

        self.on_level(0.0)
        self.on_partial("")

        if not frames or not started_speaking:
            return ""

        pcm = b"".join(frames)
        text = self._stt_best(pcm)
        self._heard("komut", text)
        return text
