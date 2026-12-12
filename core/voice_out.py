import os
import re
import math
import time
import wave
import struct
import asyncio
import tempfile
import threading
from typing import Callable, Optional

from core.tools import check_internet

try:
    import edge_tts
except ImportError:
    edge_tts = None

try:
    import pygame
except ImportError:
    pygame = None

try:
    import pyttsx3
except ImportError:
    pyttsx3 = None


class FemaleVoiceEngine:
    """
    JALE Kadın Sesi Motoru:
    1) İnternet varsa Microsoft Edge-TTS (tr-TR-EmelNeural) ile son derece doğal Türkçe kadın sesi.
       Edge-TTS WordBoundary zamanlamalarını kullanarak 3D HUD ses dalgalarını konuşma ritmine birebir senkronize eder.
    2) İnternet yoksa Windows SAPI5 / pyttsx3 üzerinden otomatik seçilen Türkçe kadın sesiyle çevrimdışı konuşur.
    """

    def __init__(self, config: dict, on_level: Optional[Callable[[float], None]] = None,
                 on_state: Optional[Callable[[str], None]] = None):
        self.cfg = config.get("voice_out", {})
        self.on_level = on_level or (lambda x: None)
        self.on_state = on_state or (lambda s: None)
        self._lock = threading.Lock()
        self._stop_flag = threading.Event()
        self._mixer_ready = False
        self._active_sapi_engine = None
        self._edge_fail_count = 0
        self._edge_cooldown_until = 0.0
        self.edge_timeout = float(self.cfg.get("edge_timeout", 8.0))

        if pygame is not None:
            try:
                pygame.mixer.init(frequency=24000)
                self._mixer_ready = True
            except Exception:
                self._mixer_ready = False

    def stop(self):
        self._stop_flag.set()
        if self._mixer_ready and pygame is not None:
            try:
                pygame.mixer.music.stop()
            except Exception:
                pass
        eng = self._active_sapi_engine
        if eng is not None:
            try:
                eng.stop()
            except Exception:
                pass
        self.on_level(0.0)

    def _clean_text_for_speech(self, text: str) -> str:
        text = re.sub(r"[*#`_~]", "", text)
        text = re.sub(r"https?://\S+", "internet bağlantısı", text)
        text = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", text)  # emoji sesli okunmasın
        text = re.sub(r"\s+", " ", text).strip()
        return text

    def speak(self, text: str, blocking: bool = True):
        cleaned = self._clean_text_for_speech(text)
        if not cleaned:
            return
        if blocking:
            self._speak_worker(cleaned)
        else:
            t = threading.Thread(target=self._speak_worker, args=(cleaned,), daemon=True)
            t.start()

    def _speak_worker(self, text: str):
        with self._lock:
            self._stop_flag.clear()
            self.on_state("SPEAKING")
            try:
                prefer_online = self.cfg.get("prefer_online_edge_tts", True)
                edge_allowed = time.monotonic() >= self._edge_cooldown_until
                if (
                    prefer_online
                    and edge_allowed
                    and edge_tts is not None
                    and self._mixer_ready
                    and check_internet(timeout=1.0, cache_ttl=10.0)
                ):
                    ok = self._speak_edge_tts(text)
                    if ok:
                        self._edge_fail_count = 0
                        return
                    self._edge_fail_count += 1
                    if self._edge_fail_count >= 2:
                        self._edge_cooldown_until = time.monotonic() + 120.0
                if not self._stop_flag.is_set():
                    self._speak_offline_sapi5(text)
            finally:
                self.on_level(0.0)
                self.on_state("IDLE")

    def _speak_edge_tts(self, text: str) -> bool:
        voice = self.cfg.get("edge_voice", "tr-TR-EmelNeural")
        rate = self.cfg.get("edge_rate", "+5%")
        pitch = self.cfg.get("edge_pitch", "+0Hz")
        tmp_path = os.path.join(tempfile.gettempdir(), f"jale_tts_{int(time.time()*1000)}.mp3")
        boundaries = []

        async def _generate():
            try:
                # edge-tts 7+ varsayılanı cümle sınırıdır; kelime sınırı için açıkça istenir.
                comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch, boundary="WordBoundary")
            except TypeError:
                comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch)
            with open(tmp_path, "wb") as f:
                async for chunk in comm.stream():
                    if chunk["type"] == "audio":
                        f.write(chunk["data"])
                    elif chunk["type"] == "WordBoundary":  # SentenceBoundary kasıtlı olarak yok sayılır
                        # Offset ve duration 100ns birimindedir -> saniyeye çevir
                        start_s = chunk.get("offset", 0) / 1e7
                        dur_s = chunk.get("duration", 0) / 1e7
                        boundaries.append((start_s, start_s + max(dur_s, 0.08)))

        try:
            asyncio.run(asyncio.wait_for(_generate(), timeout=self.edge_timeout))
            if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) < 200:
                return False

            pygame.mixer.music.load(tmp_path)
            pygame.mixer.music.play()
            t0 = time.perf_counter()

            while pygame.mixer.music.get_busy() and not self._stop_flag.is_set():
                elapsed = time.perf_counter() - t0
                # Gerçek kelime sınırlarına göre konuşma ritmi dalga genliği
                in_word = False
                word_phase = 0.0
                for s, e in boundaries:
                    if s <= elapsed <= e:
                        in_word = True
                        word_phase = (elapsed - s) / max(e - s, 0.05)
                        break

                if not boundaries:
                    # Zamanlama bilgisi gelmediyse doğal görünen sentetik ritim
                    ripple = 0.45 + 0.30 * abs(math.sin(elapsed * 9.0)) * abs(math.cos(elapsed * 2.9))
                    self.on_level(min(1.0, ripple))
                elif in_word:
                    # Kelime içinde doğal hece vurgusu sinüsü
                    env = math.sin(word_phase * math.pi)
                    ripple = 0.55 + 0.35 * env + 0.10 * math.sin(elapsed * 32.0)
                    self.on_level(min(1.0, max(0.25, ripple)))
                else:
                    # Kelimeler arası kısa nefes/duraklama
                    self.on_level(0.08 + 0.04 * abs(math.sin(elapsed * 8.0)))
                time.sleep(0.03)

            pygame.mixer.music.unload()
            return True
        except Exception:
            try:
                pygame.mixer.music.unload()
            except Exception:
                pass
            return False
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass

    def _select_female_voice(self, engine):
        keywords = [k.lower() for k in self.cfg.get(
            "preferred_female_keywords",
            ["emel", "yelda", "seda", "filiz", "ayse", "zira", "female", "kadın"]
        )]
        voices = engine.getProperty("voices") or []
        # Önce Türkçe kadın sesi ara
        for v in voices:
            meta = f"{v.name} {v.id}".lower()
            if ("tr" in meta or "turkish" in meta or "türk" in meta) and any(k in meta for k in keywords):
                engine.setProperty("voice", v.id)
                return
        # Ardından herhangi bir Türkçe ses veya kadın sesi ara
        for v in voices:
            meta = f"{v.name} {v.id}".lower()
            if "tr" in meta or "turkish" in meta:
                engine.setProperty("voice", v.id)
                return
        for v in voices:
            meta = f"{v.name} {v.id}".lower()
            if any(k in meta for k in keywords):
                engine.setProperty("voice", v.id)
                return

    def _speak_offline_sapi5(self, text: str):
        if pyttsx3 is None:
            print(f"[JALE SES]: {text}")
            return

        # Mümkünse önce WAV dosyasına kaydedip gerçek PCM genliğiyle (birebir ritim) oynat
        tmp_wav = os.path.join(tempfile.gettempdir(), f"jale_sapi_{int(time.time()*1000)}.wav")
        try:
            engine = pyttsx3.init()
            self._active_sapi_engine = engine
            self._select_female_voice(engine)
            engine.setProperty("rate", self.cfg.get("offline_rate", 175))
            engine.setProperty("volume", self.cfg.get("offline_volume", 1.0))

            if self._mixer_ready and pygame is not None:
                engine.save_to_file(text, tmp_wav)
                engine.runAndWait()
                engine.stop()
                if os.path.exists(tmp_wav) and os.path.getsize(tmp_wav) > 512:
                    self._play_wav_with_exact_rms(tmp_wav)
                    return

            # Doğrudan pyttsx3 ile konuşurken ritmik dalga yayını
            stop_anim = threading.Event()
            def _anim():
                t0 = time.perf_counter()
                while not stop_anim.is_set() and not self._stop_flag.is_set():
                    dt = time.perf_counter() - t0
                    lvl = 0.40 + 0.35 * abs(math.sin(dt * 11.0)) * abs(math.cos(dt * 3.7))
                    self.on_level(min(1.0, lvl))
                    time.sleep(0.035)
            anim_t = threading.Thread(target=_anim, daemon=True)
            anim_t.start()
            engine.say(text)
            engine.runAndWait()
            stop_anim.set()
            engine.stop()
        except Exception as e:
            print(f"[JALE TTS HATA]: {e}")
        finally:
            self._active_sapi_engine = None
            try:
                if os.path.exists(tmp_wav):
                    os.remove(tmp_wav)
            except Exception:
                pass

    def _play_wav_with_exact_rms(self, wav_path: str):
        """WAV dosyasının gerçek PCM ses dalgası genliklerini çıkararak oynatır."""
        envelopes = []
        frame_step_sec = 0.03
        try:
            with wave.open(wav_path, "rb") as wf:
                sr = wf.getframerate()
                nch = wf.getnchannels()
                sw = wf.getsampwidth()
                chunk_frames = max(1, int(sr * frame_step_sec))
                while True:
                    raw = wf.readframes(chunk_frames)
                    if not raw:
                        break
                    if sw == 2:
                        count = len(raw) // 2
                        samples = struct.unpack(f"<{count}h", raw)
                        rms = math.sqrt(sum(s * s for s in samples) / max(1, count)) / 12000.0
                        envelopes.append(min(1.0, rms))
                    else:
                        envelopes.append(0.45)
        except Exception:
            envelopes = [0.5]

        pygame.mixer.music.load(wav_path)
        pygame.mixer.music.play()
        t0 = time.perf_counter()
        while pygame.mixer.music.get_busy() and not self._stop_flag.is_set():
            elapsed = time.perf_counter() - t0
            idx = int(elapsed / frame_step_sec)
            if 0 <= idx < len(envelopes):
                self.on_level(envelopes[idx])
            else:
                self.on_level(0.1)
            time.sleep(0.025)
        pygame.mixer.music.unload()
