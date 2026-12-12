"""JALE local Windows desktop/file manager.

All destructive file operations use the Windows recycle bin (send2trash) and
are expected to be confirmed by the UI. Process close is graceful first; force
termination is a separate explicit action.
"""
from __future__ import annotations

import os
import shutil
import string
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover - exercised by dependency-missing installs
    psutil = None


_KNOWN_FOLDER_GUIDS = {
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "music": "4BD8D571-6D19-48D3-BE97-422220080E43",
}
_KNOWN_FOLDER_FALLBACK = {
    "desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
    "pictures": "Pictures", "videos": "Videos", "music": "Music",
}


def _windows_known_folder(name: str):
    """Windows'un gerçek kullanıcı klasörünü döndürür (OneDrive yönlendirmesi, taşınmış klasörler dahil)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        u = uuid.UUID(_KNOWN_FOLDER_GUIDS[name])
        guid = _GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        raw_path = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(raw_path)) != 0:
            return None
        value = raw_path.value
        ctypes.windll.ole32.CoTaskMemFree(raw_path)
        if value and Path(value).is_dir():
            return Path(value)
    except Exception:
        pass
    return None


def user_folder(name: str) -> Path:
    """'desktop', 'documents', 'downloads', 'pictures', 'videos', 'music' için gerçek klasör yolu."""
    found = _windows_known_folder(name)
    if found:
        return found
    path = Path.home() / _KNOWN_FOLDER_FALLBACK.get(name, name)
    if name == "desktop" and not path.exists() and os.name == "nt":
        # Eski yöntem: OneDrive Masaüstü
        for env_key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            base = os.environ.get(env_key)
            for sub in ("Desktop", "Masaüstü"):
                if base and (Path(base) / sub).is_dir():
                    return Path(base) / sub
    return path


def tr_lower(text: str) -> str:
    """Türkçe harflere duyarlı küçük harfe çevirme (İ->i, I->ı)."""
    return (text or "").replace("İ", "i").replace("I", "ı").lower()


APP_ALIASES = {
    "not defteri": "notepad.exe", "not defterini": "notepad.exe", "notepad": "notepad.exe",
    "hesap makinesi": "calc.exe", "hesap makinesini": "calc.exe", "hesap makinesi uygulaması": "calc.exe", "calc": "calc.exe",
    "chrome": "chrome.exe", "google chrome": "chrome.exe",
    "edge": "msedge.exe", "microsoft edge": "msedge.exe",
    "dosya gezgini": "explorer.exe", "gezgin": "explorer.exe", "explorer": "explorer.exe",
    "komut istemi": "cmd.exe", "cmd": "cmd.exe",
    "powershell": "powershell.exe", "terminal": "wt.exe",
    "görev yöneticisi": "taskmgr.exe", "task manager": "taskmgr.exe", "taskmgr": "taskmgr.exe",
    "ayarlar": "ms-settings:", "paint": "mspaint.exe",
    "word": "winword.exe", "excel": "excel.exe", "powerpoint": "powerpnt.exe",
    "vscode": "code.exe", "vs code": "code.exe", "visual studio code": "code.exe",
    "spotify": "spotify.exe", "discord": "discord.exe", "steam": "steam.exe",
    "outlook": "outlook.exe", "teams": "ms-teams.exe",
    "whatsapp": "whatsapp.exe", "telegram": "telegram.exe", "zoom": "zoom.exe",
    "firefox": "firefox.exe", "opera": "opera.exe", "vlc": "vlc.exe", "obs": "obs64.exe",
    "kayıt defteri": "regedit.exe", "denetim masası": "control.exe",
}

PROTECTED_PROCESSES = {
    "system", "system idle process", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
    "fontdrvhost.exe", "dwm.exe", "explorer.exe", "spoolsv.exe", "secure system",
}


PROTECTED_WINDOWS_ROOTS = ("WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")

def _is_protected_system_path(path: Path) -> bool:
    """Prevent destructive moves/deletions inside core Windows/application folders."""
    if os.name != "nt":
        return False
    try:
        target = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    for key in PROTECTED_WINDOWS_ROOTS:
        raw = os.environ.get(key)
        if not raw:
            continue
        try:
            root = Path(raw).resolve(strict=False)
            target.relative_to(root)
            return True
        except (ValueError, OSError, RuntimeError):
            continue
    return False


def _windows_only() -> None:
    if os.name != "nt":
        raise OSError("Bu işlem Windows masaüstü uygulamasında kullanılabilir.")


def _home_locations() -> list[dict[str, str]]:
    candidates = [
        ("Masaüstü", user_folder("desktop"), "desktop"),
        ("Belgeler", user_folder("documents"), "documents"),
        ("İndirilenler", user_folder("downloads"), "downloads"),
        ("Resimler", user_folder("pictures"), "pictures"),
        ("Videolar", user_folder("videos"), "videos"),
        ("Müzik", user_folder("music"), "music"),
    ]
    result = []
    for label, path, kind in candidates:
        if path.exists() and path.is_dir():
            result.append({"name": label, "path": str(path), "kind": kind})
    return result


def list_drives() -> list[dict[str, str]]:
    """Return accessible drive roots on Windows, or filesystem roots elsewhere."""
    drives: list[dict[str, str]] = []
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                drives.append({"name": f"{letter}: ", "path": root, "kind": "drive"})
    else:
        drives.append({"name": "Dosya Sistemi", "path": str(Path("/").resolve()), "kind": "drive"})
    return drives


def list_directory(path: str | None = None) -> dict[str, Any]:
    """List directory items with metadata; never follows a symlink outside the selected entry."""
    target = Path(path).expanduser() if path else Path.home()
    try:
        target = target.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        return {"ok": False, "error": f"Klasör bulunamadı veya erişilemiyor: {exc}"}
    if not target.is_dir():
        return {"ok": False, "error": "Seçilen yol bir klasör değil."}

    entries: list[dict[str, Any]] = []
    try:
        with os.scandir(target) as iterator:
            for entry in iterator:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    stat = entry.stat(follow_symlinks=False)
                    entries.append({
                        "name": entry.name,
                        "path": entry.path,
                        "kind": "folder" if is_dir else "file",
                        "size": 0 if is_dir else stat.st_size,
                        "modified": time.strftime("%d.%m.%Y %H:%M", time.localtime(stat.st_mtime)),
                        "hidden": entry.name.startswith("."),
                    })
                except (OSError, PermissionError):
                    continue
    except (OSError, PermissionError) as exc:
        return {"ok": False, "error": f"Klasör okunamadı: {exc}"}

    entries.sort(key=lambda item: (item["kind"] != "folder", item["name"].casefold()))
    parent = str(target.parent) if target.parent != target else None
    return {
        "ok": True,
        "path": str(target),
        "parent": parent,
        "items": entries[:1500],
        "truncated": len(entries) > 1500,
        "drives": list_drives(),
        "favorites": _home_locations(),
    }


def list_running_apps(limit: int = 60) -> dict[str, Any]:
    """Return running processes grouped by executable; the UI can close a selected PID."""
    if psutil is None:
        return {"ok": False, "error": "Uygulama listesini almak için psutil gerekli.", "items": []}
    grouped: dict[str, dict[str, Any]] = {}
    try:
        for proc in psutil.process_iter(["pid", "name", "exe", "memory_info", "username"]):
            try:
                info = proc.info
                name = str(info.get("name") or "Bilinmeyen")
                key = name.casefold()
                memory = getattr(info.get("memory_info"), "rss", 0) or 0
                exe_path = info.get("exe") or ""
                windows_root = os.environ.get("WINDIR", r"C:\Windows")
                try:
                    is_system_path = bool(exe_path) and os.path.commonpath([os.path.normcase(exe_path), os.path.normcase(windows_root)]) == os.path.normcase(windows_root)
                except (ValueError, OSError):
                    is_system_path = False
                item = grouped.setdefault(key, {
                    "name": name,
                    "exe": exe_path,
                    "pids": [],
                    "count": 0,
                    "memory_bytes": 0,
                    "username": info.get("username") or "",
                    "protected": key in PROTECTED_PROCESSES or is_system_path,
                })
                item["pids"].append(int(info["pid"]))
                item["count"] += 1
                item["memory_bytes"] += int(memory)
                if not item["exe"] and info.get("exe"):
                    item["exe"] = info["exe"]
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, KeyError, TypeError):
                continue
    except Exception as exc:
        return {"ok": False, "error": f"İşlem listesi alınamadı: {exc}", "items": []}

    items = sorted(grouped.values(), key=lambda item: item["memory_bytes"], reverse=True)
    for item in items:
        item["memory_mb"] = round(item.pop("memory_bytes") / (1024 * 1024), 1)
        item["pids"].sort()
    return {"ok": True, "items": items[:max(1, min(int(limit), 120))], "total": len(items)}


def _find_registered_app_path(executable: str) -> str | None:
    if os.name != "nt":
        return None
    try:
        import winreg
        key_path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{executable}"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, key_path, 0, winreg.KEY_READ | view) as key:
                        value, _ = winreg.QueryValueEx(key, None)
                        if value and Path(value).is_file():
                            return str(Path(value))
                except OSError:
                    continue
    except Exception:
        return None
    return None


def _common_app_candidates(executable: str) -> list[Path]:
    env = os.environ
    local = Path(env.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    pf = Path(env.get("ProgramFiles", r"C:\Program Files"))
    pf86 = Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    windir = Path(env.get("WINDIR", r"C:\Windows"))
    appdata = Path(env.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    paths = {
        "chrome.exe": [pf / "Google/Chrome/Application/chrome.exe", pf86 / "Google/Chrome/Application/chrome.exe", local / "Google/Chrome/Application/chrome.exe"],
        "msedge.exe": [pf / "Microsoft/Edge/Application/msedge.exe", pf86 / "Microsoft/Edge/Application/msedge.exe"],
        "code.exe": [local / "Programs/Microsoft VS Code/Code.exe", pf / "Microsoft VS Code/Code.exe"],
        "spotify.exe": [appdata / "Spotify/Spotify.exe", local / "Microsoft/WindowsApps/Spotify.exe"],
        "discord.exe": [local / "Discord/Update.exe", local / "Discord/app-1.0.0/Discord.exe"],
        "steam.exe": [pf86 / "Steam/steam.exe", pf / "Steam/steam.exe"],
        "winword.exe": [pf / "Microsoft Office/root/Office16/WINWORD.EXE", pf86 / "Microsoft Office/root/Office16/WINWORD.EXE"],
        "excel.exe": [pf / "Microsoft Office/root/Office16/EXCEL.EXE", pf86 / "Microsoft Office/root/Office16/EXCEL.EXE"],
        "powerpnt.exe": [pf / "Microsoft Office/root/Office16/POWERPNT.EXE", pf86 / "Microsoft Office/root/Office16/POWERPNT.EXE"],
    }
    system_exes = {"notepad.exe", "calc.exe", "explorer.exe", "cmd.exe", "powershell.exe", "taskmgr.exe", "mspaint.exe", "wt.exe"}
    if executable.casefold() in system_exes:
        paths.setdefault(executable.casefold(), []).append(windir / "System32" / executable)
    return paths.get(executable.casefold(), [])


def resolve_app_target(target: str) -> str:
    target = str(target or "").strip().strip('"')
    if not target or len(target) > 500:
        raise ValueError("Uygulama adı veya yolu geçersiz.")
    alias = APP_ALIASES.get(tr_lower(target))
    if alias:
        target = alias
    if target.lower().startswith("ms-"):
        return target
    candidate = Path(os.path.expandvars(target)).expanduser()
    if candidate.exists() and candidate.is_file():
        return str(candidate.resolve())
    located = shutil.which(target)
    if located:
        return located
    # Resolve common Windows applications and registered App Paths before falling back to ShellExecute search.
    exe_name = target if target.lower().endswith((".exe", ".lnk", ".bat", ".cmd")) else f"{target}.exe"
    for known in _common_app_candidates(exe_name):
        if known.is_file():
            return str(known)
    registered = _find_registered_app_path(exe_name)
    if registered:
        return registered
    if not all(ch.isalnum() or ch in " _-.()\\/:" or ch in "çğıöşüÇĞİÖŞÜ" for ch in target):
        raise ValueError("Uygulama adında desteklenmeyen karakter var.")
    return exe_name


def open_app(target: str) -> dict[str, Any]:
    try:
        resolved = resolve_app_target(target)
        if os.name == "nt":
            if resolved.startswith("ms-") or resolved.lower().endswith(".lnk"):
                os.startfile(resolved)  # type: ignore[attr-defined]
            else:
                try:
                    subprocess.Popen([resolved], shell=False, close_fds=True)
                except FileNotFoundError:
                    # ShellExecute, App Paths ve Başlat menüsü kısayollarını da çözer.
                    os.startfile(resolved)  # type: ignore[attr-defined]
        else:
            executable = shutil.which(resolved)
            if not executable:
                return {"ok": False, "error": "Uygulama yalnızca Windows'ta veya bu sistemde kurulu değil."}
            subprocess.Popen([executable], shell=False, close_fds=True)
        return {"ok": True, "message": f"{target} açılması için başlatıldı.", "target": resolved}
    except Exception as exc:
        return {"ok": False, "error": f"{target} açılamadı: {exc}"}


def open_path(path: str) -> dict[str, Any]:
    try:
        target = Path(os.path.expandvars(str(path or ""))).expanduser().resolve(strict=True)
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)], shell=False)
        else:
            subprocess.Popen(["xdg-open", str(target)], shell=False)
        return {"ok": True, "message": f"Açılıyor: {target.name or target}", "path": str(target)}
    except Exception as exc:
        return {"ok": False, "error": f"Dosya veya klasör açılamadı: {exc}"}


def close_process(pid: int, force: bool = False) -> dict[str, Any]:
    if psutil is None:
        return {"ok": False, "error": "İşlem yönetimi için psutil gerekli."}
    try:
        pid = int(pid)
        if pid <= 4:
            return {"ok": False, "error": "Kritik Windows işlemleri kapatılamaz."}
        proc = psutil.Process(pid)
        name = (proc.name() or "").casefold()
        try:
            exe_path = proc.exe()
            windows_root = os.environ.get("WINDIR", r"C:\Windows")
            is_system_path = bool(exe_path) and os.path.commonpath([os.path.normcase(exe_path), os.path.normcase(windows_root)]) == os.path.normcase(windows_root)
        except (psutil.AccessDenied, psutil.NoSuchProcess, ValueError, OSError):
            is_system_path = False
        if name in PROTECTED_PROCESSES or name in {"explorer.exe", "dwm.exe"} or is_system_path:
            return {"ok": False, "error": "Bu kritik sistem işlemi güvenlik nedeniyle kapatılamaz."}
        if force:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except psutil.TimeoutExpired:
                return {"ok": False, "error": "İşlem zorla kapatılamadı."}
            return {"ok": True, "message": f"{name} işlemi zorla kapatıldı.", "pid": pid}
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            sent = []
            enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def visit(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                window_pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
                if window_pid.value == pid:
                    user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                    sent.append(hwnd)
                return True
            user32.EnumWindows(enum_callback(visit), 0)
            if not sent:
                return {"ok": False, "needs_force": True, "pid": pid,
                        "error": "Görünür pencere bulunamadı; zorla kapatma gerekebilir."}
            try:
                proc.wait(timeout=2.5)
                return {"ok": True, "message": f"{name} normal şekilde kapatıldı.", "pid": pid}
            except psutil.TimeoutExpired:
                return {"ok": False, "needs_force": True, "pid": pid,
                        "error": "Kapatma isteği gönderildi ancak işlem hâlâ açık. Kaydedilmemiş veriyi kontrol edin."}
        proc.terminate()
        return {"ok": True, "message": f"{name} uygulaması kapatılıyor.", "pid": pid}
    except Exception as exc:
        return {"ok": False, "error": f"İşlem kapatılamadı: {exc}"}


def close_file_window(path: str) -> dict[str, Any]:
    """Send WM_CLOSE to visible Windows windows whose title contains the file name."""
    if os.name != "nt":
        return {"ok": False, "error": "Açık dosya penceresini kapatma Windows üzerinde kullanılabilir."}
    try:
        target = Path(path).expanduser()
        if not target.name:
            return {"ok": False, "error": "Dosya adı geçersiz."}
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        matches: list[str] = []
        enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            title = buffer.value
            if tr_lower(target.name) in tr_lower(title):
                user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE; lets the app prompt for unsaved changes.
                matches.append(title)
            return True

        user32.EnumWindows(enum_callback(visit), 0)
        if not matches:
            return {"ok": False, "error": f"{target.name} adına sahip açık bir pencere bulunamadı."}
        return {"ok": True, "message": f"{target.name} için {len(matches)} pencereye normal kapatma isteği gönderildi."}
    except Exception as exc:
        return {"ok": False, "error": f"Dosya penceresi kapatılamadı: {exc}"}

def create_folder(parent: str, name: str) -> dict[str, Any]:
    if not name or name in {".", ".."} or len(name) > 120 or any(ch in name for ch in '<>:"/\\|?*'):
        return {"ok": False, "error": "Klasör adı geçersiz."}
    try:
        base = Path(parent).expanduser().resolve(strict=True)
        if not base.is_dir():
            return {"ok": False, "error": "Hedef bir klasör değil."}
        out = base / name
        out.mkdir(exist_ok=False)
        return {"ok": True, "message": f"{name} klasörü oluşturuldu.", "path": str(out)}
    except FileExistsError:
        return {"ok": False, "error": "Bu isimde bir dosya veya klasör zaten var."}
    except Exception as exc:
        return {"ok": False, "error": f"Klasör oluşturulamadı: {exc}"}


def rename_path(path: str, new_name: str) -> dict[str, Any]:
    if not new_name or new_name in {".", ".."} or len(new_name) > 240 or any(ch in new_name for ch in '<>:"/\\|?*'):
        return {"ok": False, "error": "Yeni ad geçersiz."}
    try:
        source = Path(path).expanduser().resolve(strict=True)
        target = source.with_name(new_name)
        if target.exists():
            return {"ok": False, "error": "Bu isimde başka bir öğe zaten var."}
        source.rename(target)
        return {"ok": True, "message": f"{source.name} yeniden adlandırıldı.", "path": str(target)}
    except Exception as exc:
        return {"ok": False, "error": f"Yeniden adlandırma başarısız: {exc}"}


def transfer_path(path: str, destination: str, move: bool = False) -> dict[str, Any]:
    try:
        source = Path(path).expanduser().resolve(strict=True)
        dest_dir = Path(destination).expanduser().resolve(strict=True)
        if not dest_dir.is_dir():
            return {"ok": False, "error": "Hedef klasör bulunamadı."}
        target = dest_dir / source.name
        if target.exists():
            return {"ok": False, "error": "Hedefte aynı isimde bir öğe zaten var."}
        if move:
            if _is_protected_system_path(source) or _is_protected_system_path(dest_dir):
                return {"ok": False, "error": "Windows ve program kurulum klasörleri taşımaya karşı korunuyor."}
            shutil.move(str(source), str(target))
        elif source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
        return {"ok": True, "message": f"{source.name} {'taşındı' if move else 'kopyalandı'}.", "path": str(target)}
    except Exception as exc:
        return {"ok": False, "error": f"Dosya işlemi başarısız: {exc}"}


def recycle_path(path: str) -> dict[str, Any]:
    """Move to Recycle Bin/Trash; never permanently delete through this API."""
    try:
        source = Path(path).expanduser().resolve(strict=True)
        if source == Path(source.anchor):
            return {"ok": False, "error": "Disk kökü Geri Dönüşüm Kutusu'na taşınamaz."}
        if _is_protected_system_path(source):
            return {"ok": False, "error": "Windows ve program kurulum klasörleri Geri Dönüşüm Kutusu'na gönderilemez."}
        from send2trash import send2trash
        send2trash(str(source))
        return {"ok": True, "message": f"{source.name} Geri Dönüşüm Kutusu'na taşındı."}
    except ImportError:
        return {"ok": False, "error": "Güvenli silme için send2trash paketi eksik. Kurulumu onarın."}
    except Exception as exc:
        return {"ok": False, "error": f"Geri Dönüşüm Kutusu'na taşınamadı: {exc}"}


def desktop_action(payload: dict[str, Any]) -> dict[str, Any]:
    """Dispatch allow-listed desktop operations for the loopback HUD API."""
    action = str(payload.get("action") or "").strip().lower()
    if action == "open_app":
        return open_app(str(payload.get("target") or ""))
    if action == "open_path":
        return open_path(str(payload.get("path") or ""))
    if action == "close_file":
        return close_file_window(str(payload.get("path") or ""))
    if action == "close_process":
        return close_process(payload.get("pid", 0), payload.get("force") is True)
    if action == "create_folder":
        return create_folder(str(payload.get("parent") or ""), str(payload.get("name") or ""))
    if action == "rename_path":
        return rename_path(str(payload.get("path") or ""), str(payload.get("new_name") or ""))
    if action == "copy_path":
        source = Path(str(payload.get("path") or "")).expanduser().resolve(strict=True)
        destination = Path(str(payload.get("destination") or "")).expanduser().resolve(strict=True)
        if source.is_dir():
            try:
                destination.relative_to(source)
                return {"ok": False, "error": "Bir klasör kendi alt klasörüne kopyalanamaz."}
            except ValueError:
                pass
        return transfer_path(str(source), str(destination), False)
    if action == "move_path":
        return transfer_path(str(payload.get("path") or ""), str(payload.get("destination") or ""), True)
    if action == "recycle_path":
        return recycle_path(str(payload.get("path") or ""))
    return {"ok": False, "error": "Bilinmeyen masaüstü işlemi."}
