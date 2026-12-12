"""JALE mikrofon tanılama: aygıtları listeler, 5 sn kayıt alır, seviyeyi gösterir ve Google ile çözer."""
import math, struct, sys, time
try:
    import sounddevice as sd
except Exception as e:
    print("sounddevice yuklenemedi:", e); sys.exit(1)

print("=== GIRIS AYGITLARI (config.json > voice_in > input_device'e numara veya ad yazabilirsiniz) ===")
for i, d in enumerate(sd.query_devices()):
    if d["max_input_channels"] > 0:
        mark = "  <-- VARSAYILAN" if i == sd.default.device[0] else ""
        print(f"[{i}] {d['name']} ({int(d['default_samplerate'])} Hz){mark}")

dev = int(sys.argv[1]) if len(sys.argv) > 1 else None
info = sd.query_devices(dev, kind="input")
rate = int(info["default_samplerate"])
print(f"\nKullanilan: {info['name']} @ {rate} Hz\n5 saniye boyunca 'Jale merhaba nasilsin' deyin...\n")
rec = sd.rec(int(rate * 5), samplerate=rate, channels=1, dtype="int16", device=dev)
t0 = time.time()
while time.time() - t0 < 5:
    time.sleep(0.5)
sd.wait()
raw = rec.tobytes()
n = len(raw) // 2
s = struct.unpack(f"<{n}h", raw)
rms = math.sqrt(sum(x * x for x in s) / n) / 32768
peak = max(abs(x) for x in s) / 32768
print(f"RMS={rms:.4f}  Tepe={peak:.3f}")
if peak < 0.01:
    print("!! Neredeyse hic ses yok: mikrofon izni, sessize alma veya yanlis aygit.")
elif peak > 0.98:
    print("!! Ses patliyor (clipping): Windows'ta mikrofon seviyesini dusurun.")
else:
    print("Ses seviyesi uygun.")
try:
    import speech_recognition as sr
    a = sr.AudioData(raw, rate, 2)
    print("Google duydu:", sr.Recognizer().recognize_google(a, language="tr-TR"))
except Exception as e:
    print("Google STT:", e.__class__.__name__, e)
