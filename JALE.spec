# JALE Windows one-file distribution. Build this spec on Windows, not Linux/macOS.
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH)
datas = [(str(ROOT / "ui" / "hud.html"), "ui"), (str(ROOT / "config.json"), ".")]
model_dir = ROOT / "model"
if model_dir.exists() and (model_dir / "am").exists():
    datas.append((str(model_dir), "model"))

binaries = []
hiddenimports = [
    "webview", "webview.platforms.edgechromium", "webview.platforms.winforms",
    "webview.platforms.mshtml", "pythonnet", "clr_loader", "pystray._win32", "pyttsx3.drivers",
    "pyttsx3.drivers.sapi5", "comtypes", "comtypes.client",
    "sounddevice", "vosk", "pygame", "speech_recognition",
    "edge_tts", "PIL", "send2trash", "psutil",
    "docx", "openpyxl", "fpdf", "ddgs", "duckduckgo_search",
    "core.briefing", "core.news_center", "core.bekci",
    "core.live_radar", "core.meeting", "core.media_library", "core.ai_hub", "core.pharmacy_radar", "core.mobile_sync",
]
for package in ("webview", "vosk", "pygame", "sounddevice", "pystray", "edge_tts", "speech_recognition", "pyttsx3",
                "docx", "openpyxl", "fpdf", "ddgs"):
    package_datas, package_bins, package_hidden = collect_all(package)
    datas += package_datas
    binaries += package_bins
    hiddenimports += package_hidden

a = Analysis(
    [str(ROOT / "jale_main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "torch", "tensorflow", "transformers", "onnxruntime", "faster_whisper",
        "ctranslate2", "pandas", "numpy.distutils", "matplotlib", "IPython",
        "jupyter", "PyQt5", "PyQt6", "PySide6", "scipy", "tkinter",
    ],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="JALE",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets_jale.ico"),
)
