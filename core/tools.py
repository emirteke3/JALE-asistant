import os
import html
import re
import sys
import time
import json
import ctypes
import socket
import shutil
import platform
import datetime
import subprocess
import webbrowser
import urllib.request
import urllib.parse
from pathlib import Path

from core.desktop_manager import (
    close_process as desktop_close_process,
    close_file_window as desktop_close_file_window,
    list_directory as desktop_list_directory,
    list_drives as desktop_list_drives,
    list_running_apps as desktop_list_running_apps,
    open_app as desktop_open_app,
    open_path as desktop_open_path,
    tr_lower,
    user_folder,
)

try:
    import psutil
except ImportError:
    psutil = None

try:
    from PIL import ImageGrab
except ImportError:
    ImageGrab = None


_INTERNET_CACHE = {"checked_at": 0.0, "online": None}
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def reset_internet_cache():
    """İnternet bağlantı önbelleğini sıfırlar (testler ve anlık kontrol için)."""
    _INTERNET_CACHE["checked_at"] = 0.0
    _INTERNET_CACHE["online"] = None


def is_loopback_url(url: str) -> bool:
    """Verilen URL yerel loopback adresine (127.0.0.1 / localhost / ::1) mi işaret ediyor?"""
    try:
        host = (urllib.parse.urlparse(str(url)).hostname or "").strip().lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def local_urlopen(url_or_req, timeout: float = 10.0):
    """Loopback (Ollama, LM Studio vb.) isteklerini Windows sistem proxy'sine takılmadan açar."""
    raw_url = url_or_req.full_url if isinstance(url_or_req, urllib.request.Request) else str(url_or_req)
    if is_loopback_url(raw_url):
        return _NO_PROXY_OPENER.open(url_or_req, timeout=timeout)
    return urllib.request.urlopen(url_or_req, timeout=timeout)


def check_internet(timeout=2.5, cache_ttl: float = 0.0) -> bool:
    """Check outbound connectivity without changing Python's process-wide socket timeout.
    cache_ttl > 0 verildiğinde son sonucu önbellekten döndürerek tekrarlayan ağ gecikmelerini önler.
    """
    now = time.monotonic()
    if cache_ttl > 0 and _INTERNET_CACHE["online"] is not None:
        if (now - _INTERNET_CACHE["checked_at"]) < float(cache_ttl):
            return bool(_INTERNET_CACHE["online"])

    online = False
    for host in (("1.1.1.1", 443), ("8.8.8.8", 443)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(max(0.1, float(timeout)))
                sock.connect(host)
            online = True
            break
        except (OSError, ValueError, TypeError):
            continue
    _INTERNET_CACHE["checked_at"] = now
    _INTERNET_CACHE["online"] = online
    return online


_GPU_CACHE = {"checked_at": 0.0, "value": None}


def get_desktop_docs_dir(folder_name="JALE_Dokumanlar") -> Path:
    desktop = user_folder("desktop")
    if not desktop.exists():
        desktop = Path.home()
    out_dir = desktop / folder_name
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def _unique_path(out_dir: Path, stem: str, ext: str) -> Path:
    """Aynı adlı belge varsa üzerine yazmaz; _2, _3 ... ekler."""
    candidate = out_dir / f"{stem}.{ext}"
    n = 2
    while candidate.exists():
        candidate = out_dir / f"{stem}_{n}.{ext}"
        n += 1
    return candidate


_TR_ASCII = str.maketrans("çğıöşüÇĞİÖŞÜâîû", "cgiosuCGIOSUaiu")


def _latin1_safe(text: str) -> str:
    """Unicode yazı tipi bulunamazsa PDF için Türkçe harfleri ASCII karşılıklarına çevirir."""
    return (text or "").translate(_TR_ASCII).encode("latin-1", "replace").decode("latin-1")


def get_gpu_info() -> dict:
    """Detect a GPU without inventing readings; cache expensive hardware probes briefly."""
    now = time.monotonic()
    cached = _GPU_CACHE.get("value")
    if cached is not None and now - _GPU_CACHE.get("checked_at", 0.0) < 15.0:
        return dict(cached)
    info = {"available": False, "name": "Algılanamadı", "load": None, "temp": None,
            "mem_used": None, "mem_total": None, "sensor": None}
    try:
        cmd = [
            "nvidia-smi",
            "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total",
            "--format=csv,noheader,nounits"
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.check_output(cmd, text=True, timeout=2.5, creationflags=creationflags).strip()
        if out:
            parts = [p.strip() for p in out.splitlines()[0].split(",")]
            if len(parts) >= 5:
                info.update({
                    "available": True,
                    "name": parts[0],
                    "load": int(float(parts[1])),
                    "temp": int(float(parts[2])),
                    "mem_used": int(float(parts[3])),
                    "mem_total": int(float(parts[4])),
                    "sensor": "nvidia-smi",
                })
                _GPU_CACHE.update({"checked_at": now, "value": dict(info)})
                return info
    except Exception:
        pass

    # Windows can at least identify Intel/AMD adapters even when live sensors are unavailable.
    if os.name == "nt":
        try:
            ps_command = (
                "Get-CimInstance Win32_VideoController | "
                "Select-Object -ExpandProperty Name | ConvertTo-Json -Compress"
            )
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            raw = subprocess.check_output(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_command],
                text=True, timeout=3.5, creationflags=creationflags,
            ).strip()
            if raw:
                names = json.loads(raw)
                if isinstance(names, str):
                    names = [names]
                names = [str(name).strip() for name in names if str(name).strip()]
                if names:
                    info["available"] = True
                    info["name"] = " / ".join(names[:2])
                    info["sensor"] = "Windows CIM (yük sensörü yok)"
        except Exception:
            pass
    _GPU_CACHE.update({"checked_at": now, "value": dict(info)})
    return info


def get_live_telemetry() -> dict:
    """Return real sensor values and explicit availability flags for the premium HUD."""
    now = datetime.datetime.now()
    data = {
        "cpu": None, "cpu_available": False,
        "ram": None, "ram_available": False,
        "ram_used_gb": None, "ram_total_gb": None,
        "disk": None, "disk_available": False, "disk_mount": None,
        "drives": [],
        "gpu_load": None, "gpu_temp": None, "gpu_name": "Algılanamadı",
        "gpu_mem_used": None, "gpu_mem_total": None,
        "gpu_available": False, "gpu_sensor": None,
        "battery": None, "online": check_internet(timeout=0.8, cache_ttl=10.0),
        "time": now.strftime("%H:%M:%S"), "date": now.strftime("%d.%m.%Y"),
        "process_count": None, "telemetry_error": None,
    }
    errors = []
    if psutil:
        try:
            data["cpu"] = round(float(psutil.cpu_percent(interval=0.15)), 1)
            data["cpu_available"] = True
        except Exception as exc:
            errors.append(f"CPU: {exc}")
        try:
            mem = psutil.virtual_memory()
            data["ram"] = round(float(mem.percent), 1)
            data["ram_used_gb"] = round(mem.used / (1024 ** 3), 1)
            data["ram_total_gb"] = round(mem.total / (1024 ** 3), 1)
            data["ram_available"] = True
        except Exception as exc:
            errors.append(f"RAM: {exc}")
        try:
            if os.name == "nt":
                mount = os.environ.get("SystemDrive", "C:") + "\\"
            else:
                mount = "/"
            if not os.path.exists(mount):
                parts = psutil.disk_partitions(all=False)
                mount = parts[0].mountpoint if parts else "/"
            usage = psutil.disk_usage(mount)
            data["disk"] = round(float(usage.percent), 1)
            data["disk_available"] = True
            data["disk_mount"] = mount
            for part in psutil.disk_partitions(all=False):
                try:
                    drive_usage = psutil.disk_usage(part.mountpoint)
                    data["drives"].append({
                        "mount": part.mountpoint,
                        "total_gb": round(drive_usage.total / (1024 ** 3), 1),
                        "free_gb": round(drive_usage.free / (1024 ** 3), 1),
                        "percent": round(float(drive_usage.percent), 1),
                    })
                except Exception:
                    continue
        except Exception as exc:
            errors.append(f"Disk: {exc}")
        try:
            bat = psutil.sensors_battery()
            if bat:
                data["battery"] = {"percent": round(bat.percent), "plugged": bool(bat.power_plugged)}
        except Exception:
            pass
        try:
            data["process_count"] = len(psutil.pids())
        except Exception:
            pass
    else:
        errors.append("psutil paketi kurulu değil")
    gpu = get_gpu_info()
    data["gpu_available"] = bool(gpu.get("available"))
    data["gpu_load"] = gpu.get("load")
    data["gpu_temp"] = gpu.get("temp")
    data["gpu_mem_used"] = gpu.get("mem_used")
    data["gpu_mem_total"] = gpu.get("mem_total")
    data["gpu_name"] = gpu.get("name") or "Algılanamadı"
    data["gpu_sensor"] = gpu.get("sensor")
    if errors:
        data["telemetry_error"] = "; ".join(errors)
    return data


def analyze_pc(detailed: bool = True) -> str:
    """Bilgisayarı kapsamlı analiz eder ve Türkçe rapor metni döndürür."""
    lines = []
    lines.append(f"Sistem: {platform.system()} {platform.release()} ({platform.machine()})")
    lines.append(f"İşlemci: {platform.processor() or 'Bilinmiyor'}")

    if psutil:
        cpu_pct = psutil.cpu_percent(interval=0.5)
        cores = psutil.cpu_count(logical=False)
        threads = psutil.cpu_count(logical=True)
        try:
            freq = psutil.cpu_freq()
        except Exception:
            freq = None
        freq_str = f", {freq.current:.0f} MHz" if freq else ""
        lines.append(f"CPU Kullanımı: %{cpu_pct} ({cores} fiziksel / {threads} mantıksal çekirdek{freq_str})")

        mem = psutil.virtual_memory()
        lines.append(
            f"RAM: %{mem.percent} kullanımda "
            f"({mem.used / (1024**3):.1f} GB / {mem.total / (1024**3):.1f} GB)"
        )

        for part in psutil.disk_partitions(all=False):
            try:
                usage = psutil.disk_usage(part.mountpoint)
                free_gb = usage.free / (1024 ** 3)
                total_gb = usage.total / (1024 ** 3)
                lines.append(
                    f"Disk ({part.device}): %{usage.percent} dolu "
                    f"({free_gb:.1f} GB boş / {total_gb:.1f} GB toplam)"
                )
            except Exception:
                continue

        try:
            bat = psutil.sensors_battery()
        except Exception:
            bat = None
        if bat:
            durum = "Şarjda" if bat.power_plugged else "Pilde"
            lines.append(f"Pil: %{bat.percent:.0f} ({durum})")

        boot_time = datetime.datetime.fromtimestamp(psutil.boot_time())
        uptime = datetime.datetime.now() - boot_time
        hours, rem = divmod(int(uptime.total_seconds()), 3600)
        mins = rem // 60
        lines.append(f"Çalışma Süresi: {hours} saat {mins} dakika")

        if detailed:
            procs = []
            for p in psutil.process_iter(["name", "memory_percent"]):
                try:
                    mp = p.info["memory_percent"] or 0.0
                    procs.append((mp, p.info["name"]))
                except Exception:
                    continue
            procs.sort(reverse=True)
            top5 = ", ".join(f"{name} (%{mp:.1f})" for mp, name in procs[:5])
            lines.append(f"En Çok RAM Kullananlar: {top5}")
    else:
        lines.append("Detaylı sistem ölçümü için psutil kütüphanesi gerekli.")

    gpu = get_gpu_info()
    if gpu.get("available") and gpu.get("mem_total"):
        lines.append(
            f"Ekran Kartı: {gpu['name']} | Yük: %{gpu['load']} | "
            f"Sıcaklık: {gpu['temp']}°C | VRAM: {gpu['mem_used']}/{gpu['mem_total']} MB"
        )
    elif gpu.get("available"):
        lines.append(f"Ekran Kartı: {gpu['name']}")

    online = check_internet()
    lines.append(f"İnternet Bağlantısı: {'Aktif (Çevrimiçi)' if online else 'Yok (Çevrimdışı)'}")
    return "\n".join(lines)


def create_document(title: str, content: str, doc_type: str = "docx", folder_name: str = "JALE_Dokumanlar") -> dict:
    """DOCX, PDF, XLSX, MD veya TXT formatında döküman oluşturur."""
    out_dir = get_desktop_docs_dir(folder_name)
    safe_title = "".join(c if c.isalnum() or c in " _-çğıöşüÇĞİÖŞÜ" else "_" for c in (title or "")).strip(" ._")[:80]
    if not safe_title:
        safe_title = f"JALE_Belge_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
    doc_type = doc_type.lower().lstrip(".")
    fallback_note = ""

    if doc_type in ("word", "doc", "docx"):
        filepath = _unique_path(out_dir, safe_title, "docx")
        try:
            from docx import Document
            from docx.shared import Pt, RGBColor
            doc = Document()
            h = doc.add_heading(title, level=1)
            for run in h.runs:
                run.font.color.rgb = RGBColor(0x0E, 0x4D, 0x92)
            p_meta = doc.add_paragraph(f"Oluşturan: JALE Yapay Zeka Asistanı | Tarih: {datetime.datetime.now().strftime('%d.%m.%Y %H:%M')}")
            p_meta.runs[0].italic = True
            p_meta.runs[0].font.size = Pt(9)
            for block in content.split("\n"):
                stripped = block.strip()
                if stripped.startswith("## "):
                    doc.add_heading(stripped[3:], level=2)
                elif stripped.startswith("# "):
                    doc.add_heading(stripped[2:], level=1)
                elif stripped.startswith("- ") or stripped.startswith("* "):
                    doc.add_paragraph(stripped[2:], style="List Bullet")
                elif stripped:
                    doc.add_paragraph(stripped)
            doc.save(str(filepath))
            return {"ok": True, "path": str(filepath), "message": f"Word belgesi oluşturuldu: {filepath.name}"}
        except ImportError:
            doc_type = "txt"

    if doc_type == "pdf":
        filepath = _unique_path(out_dir, safe_title, "pdf")
        try:
            from fpdf import FPDF
            pdf = FPDF()
            pdf.add_page()
            font_name = None
            for fpath in [
                r"C:\Windows\Fonts\segoeui.ttf",
                r"C:\Windows\Fonts\arial.ttf",
                r"C:\Windows\Fonts\calibri.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            ]:
                if os.path.exists(fpath):
                    try:
                        pdf.add_font("TRFont", "", fpath)
                        font_name = "TRFont"
                        break
                    except Exception:
                        try:
                            pdf.add_font("TRFont", "", fpath, uni=True)
                            font_name = "TRFont"
                            break
                        except Exception:
                            continue
            conv = (lambda t: t) if font_name else _latin1_safe
            if not font_name:
                font_name = "Helvetica"

            def _pdf_cell(height: int, text_val: str):
                try:
                    pdf.multi_cell(0, height, conv(text_val), new_x="LMARGIN", new_y="NEXT")
                except TypeError:
                    pdf.multi_cell(0, height, conv(text_val))

            pdf.set_font(font_name, size=14)
            _pdf_cell(10, title)
            pdf.set_font(font_name, size=10)
            _pdf_cell(8, f"Tarih: {datetime.datetime.now().strftime('%d.%m.%Y %H:%M')}")
            pdf.ln(4)
            _pdf_cell(7, content)
            pdf.output(str(filepath))
            return {"ok": True, "path": str(filepath), "message": f"PDF belgesi oluşturuldu: {filepath.name}"}
        except ImportError:
            doc_type = "txt"
            fallback_note = " (fpdf2 paketi kurulu olmadığı için metin belgesi olarak kaydedildi)"
        except Exception as exc:
            doc_type = "txt"
            fallback_note = f" (PDF oluşturulamadı: {exc}; metin belgesi olarak kaydedildi)"

    if doc_type in ("excel", "xlsx", "xls"):
        filepath = _unique_path(out_dir, safe_title, "xlsx")
        try:
            import openpyxl
            from openpyxl.styles import Font, PatternFill
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "JALE Rapor"
            ws["A1"] = title
            ws["A1"].font = Font(bold=True, size=14, color="FFFFFF")
            ws["A1"].fill = PatternFill("solid", fgColor="1F4E78")
            row_idx = 3
            for line in content.splitlines():
                if not line.strip():
                    continue
                if ":" in line:
                    k, v = line.split(":", 1)
                    ws.cell(row=row_idx, column=1, value=k.strip()).font = Font(bold=True)
                    ws.cell(row=row_idx, column=2, value=v.strip())
                else:
                    ws.cell(row=row_idx, column=1, value=line.strip())
                row_idx += 1
            ws.column_dimensions["A"].width = 32
            ws.column_dimensions["B"].width = 65
            wb.save(str(filepath))
            return {"ok": True, "path": str(filepath), "message": f"Excel tablosu oluşturuldu: {filepath.name}"}
        except ImportError:
            doc_type = "txt"

    ext = "md" if doc_type in ("md", "markdown") else "txt"
    filepath = _unique_path(out_dir, safe_title, ext)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(f"{title}\n{'=' * len(title)}\n")
        f.write(f"Tarih: {datetime.datetime.now().strftime('%d.%m.%Y %H:%M')}\n\n")
        f.write(content)
    return {"ok": True, "path": str(filepath), "message": f"Metin belgesi oluşturuldu: {filepath.name}{fallback_note}"}


def _press_vk(vk_code: int, times: int = 1):
    """Windows sanal tuş basımı (ses kontrolü vb. için ek kütüphane gerektirmez)."""
    if os.name != "nt":
        return
    KEYEVENTF_KEYUP = 0x0002
    for _ in range(times):
        ctypes.windll.user32.keybd_event(vk_code, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.03)


def windows_control(action: str, target: str = "") -> str:
    """Windows sistem işlemlerini doğrulanmış girdilerle yürütür."""
    action = (action or "").lower().strip()
    target = (target or "").strip()
    windows_only = {
        "open_app", "uygulama_ac", "close_app", "uygulama_kapat", "open_folder", "klasor_ac",
        "open_file", "dosya_ac", "open_path", "yol_ac", "close_file", "dosya_kapat",
        "volume_up", "ses_artir", "volume_down", "ses_kis", "volume_mute", "sessiz",
        "media_play_pause", "medya_duraklat", "media_next", "sonraki_sarki", "media_prev", "onceki_sarki", "screenshot", "ekran_goruntusu", "lock", "kilitle",
        "sleep", "uyku", "shutdown", "kapat", "restart", "yeniden_baslat",
        "cancel_shutdown", "kapatma_iptal",
    }
    if action in windows_only and os.name != "nt":
        return "Bu işlem yalnızca Windows masaüstü uygulamasında kullanılabilir."

    if action in ("open_app", "uygulama_ac"):
        result = desktop_open_app(target)
        return result.get("message") or result.get("error", "Uygulama açılamadı.")

    elif action in ("close_app", "uygulama_kapat"):
        from core.desktop_manager import APP_ALIASES
        close_aliases = {"ayarlar": "SystemSettings.exe", "windows ayarları": "SystemSettings.exe", "settings": "SystemSettings.exe"}
        low_target = tr_lower(target)
        exe_name = close_aliases.get(low_target, APP_ALIASES.get(low_target, target))
        exe_name = exe_name if exe_name.lower().endswith(".exe") else f"{exe_name}.exe"
        if not re.fullmatch(r"[\w .()\-]+\.exe", exe_name, flags=re.IGNORECASE):
            return "İşlem adı geçersiz; güvenlik nedeniyle kapatılmadı."
        protected = {"csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "smss.exe", "system.exe", "explorer.exe"}
        if exe_name.casefold() in protected:
            return "Kritik Windows işlemleri kapatılamaz."
        if psutil:
            matches = []
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    if (proc.info.get("name") or "").casefold() == exe_name.casefold():
                        matches.append(int(proc.info["pid"]))
                except Exception:
                    continue
            if not matches:
                return f"{exe_name} şu anda çalışmıyor."
            outcomes = [desktop_close_process(pid, force=False) for pid in matches]
            closed = sum(1 for item in outcomes if item.get("ok"))
            return f"{exe_name} için {closed}/{len(matches)} normal kapatma isteği gönderildi."
        return "İşlem yönetimi için psutil paketi gerekli."

    elif action in ("open_url", "site_ac"):
        lowered_target = target.casefold()
        if lowered_target.startswith(("javascript:", "data:", "file:", "vbscript:")) or (":" in target.split("/", 1)[0] and not lowered_target.startswith(("http://", "https://"))):
            return "Adres güvenli değil. Yalnızca kullanıcı adı/parola içermeyen HTTP veya HTTPS adresleri açılabilir."
        raw_url = target if lowered_target.startswith(("http://", "https://")) else "https://" + target
        parsed = urllib.parse.urlparse(raw_url)
        try:
            _ = parsed.port
        except ValueError:
            return "Adres güvenli değil. Sunucu adresi veya port biçimi geçersiz."
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            return "Adres güvenli değil. Yalnızca kullanıcı adı/parola içermeyen HTTP veya HTTPS adresleri açılabilir."
        try:
            webbrowser.open(raw_url, new=2)
            return f"{raw_url} tarayıcıda açılması için gönderildi."
        except Exception as e:
            return f"Web adresi açılamadı: {e}"

    elif action in ("close_file", "dosya_kapat"):
        result = desktop_close_file_window(target)
        return result.get("message") or result.get("error", "Dosya penceresi kapatılamadı.")

    elif action in ("open_folder", "klasor_ac", "open_file", "dosya_ac", "open_path", "yol_ac"):
        folder_keys = {
            "masaüstü": "desktop", "desktop": "desktop", "belgeler": "documents", "documents": "documents",
            "indirilenler": "downloads", "downloads": "downloads", "resimler": "pictures",
            "videolar": "videos", "müzik": "music",
        }
        key = tr_lower(target)
        if key in folder_keys:
            resolved_folder = str(user_folder(folder_keys[key]))
        elif key in ("dökümanlar", "jale"):
            resolved_folder = str(get_desktop_docs_dir())
        else:
            resolved_folder = target
        result = desktop_open_path(resolved_folder)
        return result.get("message") or result.get("error", "Dosya veya klasör açılamadı.")

    elif action in ("volume_up", "ses_artir"):
        _press_vk(0xAF, times=5)
        return "Sistem sesi artırıldı."
    elif action in ("volume_down", "ses_kis"):
        _press_vk(0xAE, times=5)
        return "Sistem sesi kısıldı."
    elif action in ("volume_mute", "sessiz"):
        _press_vk(0xAD, times=1)
        return "Sistem sesi değiştirildi."
    elif action in ("media_play_pause", "medya_duraklat"):
        _press_vk(0xB3, times=1)
        return "Medya oynatma durumu değiştirildi."
    elif action in ("media_next", "sonraki_sarki"):
        _press_vk(0xB0, times=1)
        return "Sonraki parçaya geçildi."
    elif action in ("media_prev", "onceki_sarki"):
        _press_vk(0xB1, times=1)
        return "Önceki parçaya dönüldü."
    elif action in ("screenshot", "ekran_goruntusu"):
        if ImageGrab is None:
            return "Ekran görüntüsü için Pillow (PIL) kütüphanesi gerekli."
        try:
            out_dir = get_desktop_docs_dir()
            fname = out_dir / f"Ekran_Goruntusu_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            try:
                img = ImageGrab.grab(all_screens=True)
            except TypeError:
                img = ImageGrab.grab()
            img.save(str(fname))
            return f"Ekran görüntüsü kaydedildi: {fname.name}"
        except Exception as e:
            return f"Ekran görüntüsü alınamadı: {e}"
    elif action in ("lock", "kilitle"):
        try:
            success = bool(ctypes.windll.user32.LockWorkStation())
            return "Bilgisayar ekranı kilitlendi." if success else "Windows ekran kilidi isteğini kabul etmedi."
        except Exception as e:
            return f"Ekran kilitlenemedi: {e}"
    elif action in ("sleep", "uyku"):
        try:
            subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], shell=False)
            return "Bilgisayar uyku moduna alınıyor."
        except Exception as e:
            return f"Uyku modu başlatılamadı: {e}"
    elif action in ("shutdown", "kapat"):
        try:
            subprocess.Popen(["shutdown.exe", "/s", "/t", "30"], shell=False)
            return "Bilgisayar 30 saniye içinde kapatılacak. İptal için 'kapatmayı iptal et' komutunu kullanın."
        except Exception as e:
            return f"Kapatma zamanlanamadı: {e}"
    elif action in ("restart", "yeniden_baslat"):
        try:
            subprocess.Popen(["shutdown.exe", "/r", "/t", "30"], shell=False)
            return "Bilgisayar 30 saniye içinde yeniden başlatılacak."
        except Exception as e:
            return f"Yeniden başlatma zamanlanamadı: {e}"
    elif action in ("cancel_shutdown", "kapatma_iptal"):
        try:
            subprocess.Popen(["shutdown.exe", "/a"], shell=False)
            return "Planlanan kapatma veya yeniden başlatma işlemi iptal edildi."
        except Exception as e:
            return f"Planlanan işlem iptal edilemedi: {e}"

    return f"Bilinmeyen Windows kontrol komutu: {action}"


_TR_SLUG_MAP = str.maketrans({
    "ç": "c", "Ç": "c",
    "ğ": "g", "Ğ": "g",
    "ı": "i", "İ": "i", "I": "i",
    "ö": "o", "Ö": "o",
    "ş": "s", "Ş": "s",
    "ü": "u", "Ü": "u",
})

_TR_CITIES = {
    "adana", "adiyaman", "afyonkarahisar", "afyon", "agri", "aksaray", "amasya", "ankara",
    "antalya", "ardahan", "artvin", "aydin", "balikesir", "bartin", "batman", "bayburt",
    "bilecik", "bingol", "bitlis", "bolu", "burdur", "bursa", "canakkale", "cankiri",
    "corum", "denizli", "diyarbakir", "duzce", "edirne", "elazig", "erzincan", "erzurum",
    "eskisehir", "gaziantep", "giresun", "gumushane", "hakkari", "hatay", "igdir", "isparta",
    "istanbul", "izmir", "kahramanmaras", "karabuk", "karaman", "kars", "kastamonu", "kayseri",
    "kilis", "kirikkale", "kirklareli", "kirsehir", "kocaeli", "konya", "kutahya", "malatya",
    "manisa", "mardin", "mersin", "mugla", "mus", "nevsehir", "nigde", "ordu", "osmaniye",
    "rize", "sakarya", "samsun", "sanliurfa", "siirt", "sinop", "sirnak", "sivas", "tekirdag",
    "tokat", "trabzon", "tunceli", "usak", "van", "yalova", "yozgat", "zonguldak",
}

_TR_DISTRICT_TO_CITY = {
    # Balıkesir ilçeleri
    "bigadic": "balikesir", "altieylul": "balikesir", "karesi": "balikesir",
    "ayvalik": "balikesir", "balya": "balikesir", "bandirma": "balikesir",
    "burhaniye": "balikesir", "dursunbey": "balikesir", "edremit": "balikesir",
    "erdek": "balikesir", "gomec": "balikesir", "gonen": "balikesir",
    "havran": "balikesir", "ivrindi": "balikesir", "kepsut": "balikesir",
    "manyas": "balikesir", "marmara": "balikesir", "savastepe": "balikesir",
    "sindirgi": "balikesir", "susurluk": "balikesir",
    # Büyük illerin sık sorulan ilçeleri
    "kadikoy": "istanbul", "besiktas": "istanbul", "uskudar": "istanbul",
    "sisli": "istanbul", "bakirkoy": "istanbul", "fatih": "istanbul",
    "beyoglu": "istanbul", "maltepe": "istanbul", "kartal": "istanbul",
    "pendik": "istanbul", "umraniye": "istanbul", "atasehir": "istanbul",
    "cankaya": "ankara", "kecioren": "ankara", "yenimahalle": "ankara",
    "mamak": "ankara", "etimesgut": "ankara", "sincan": "ankara",
    "konak": "izmir", "bornova": "izmir", "karsiyaka": "izmir",
    "buca": "izmir", "cigli": "izmir", "cesme": "izmir",
    "nilufer": "bursa", "osmangazi": "bursa", "yildirim": "bursa",
    "inegol": "bursa", "mudanya": "bursa", "gemlik": "bursa",
    "akhisar": "manisa", "turgutlu": "manisa", "salihli": "manisa",
    "soma": "manisa", "alasehir": "manisa", "yunusemre": "manisa",
    "selcuklu": "konya", "meram": "konya", "karatay": "konya",
    "alanya": "antalya", "manavgat": "antalya", "muratpasa": "antalya",
    "kepez": "antalya", "konyaalti": "antalya", "bodrum": "mugla",
    "fethiye": "mugla", "marmaris": "mugla", "datca": "mugla",
}


def _slugify_tr(text: str) -> str:
    s = (text or "").translate(_TR_SLUG_MAP).lower()
    s = re.sub(r"[^a-z0-9\s-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _strip_tr_locative(word: str) -> str:
    """'bigadicte', 'balikesirde', 'bigadicdeki' gibi ekleri temizler."""
    w = _slugify_tr(word)
    for suf in ("deki", "daki", "teki", "taki", "nde", "nda", "de", "da", "te", "ta", "nin", "in", "un"):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            cand = w[:-len(suf)]
            if cand in _TR_DISTRICT_TO_CITY or cand in _TR_CITIES:
                return cand
    return w


def _extract_pharmacy_location(query: str, default_city: str = "Balıkesir") -> tuple:
    """Sorgudan (il_slug, ilce_slug) çiftini çıkarır."""
    tokens = _slugify_tr(query).split()
    city = ""
    district = ""
    for tok in tokens:
        base = _strip_tr_locative(tok)
        if base in _TR_DISTRICT_TO_CITY and not district:
            district = base
            if not city:
                city = _TR_DISTRICT_TO_CITY[base]
        elif base in _TR_CITIES and not city:
            city = "afyonkarahisar" if base == "afyon" else base
    if not city:
        city = _slugify_tr(default_city) or "balikesir"
    return city, district


def _parse_eczaneler_html(raw_html: str) -> list:
    """eczaneler.gen.tr HTML içeriğinden nöbetçi eczane ad, adres ve telefonlarını çıkarır."""
    pharmacies = []
    today_block = raw_html
    m_today = re.search(
        r"""id=["']nav-bugun["'][^>]*>(.*?)(?:id=["']nav-yarin["']|</section>|$)""",
        raw_html,
        flags=re.S | re.I,
    )
    if m_today:
        today_block = m_today.group(1)

    blocks = re.split(r"""(?=<span[^>]*class=["'][^"']*isim[^"']*["'])""", today_block, flags=re.I)
    for blk in blocks[1:]:
        m_name = re.search(
            r"""<span[^>]*class=["'][^"']*isim[^"']*["'][^>]*>(.*?)</span>""",
            blk,
            flags=re.S | re.I,
        )
        if not m_name:
            continue
        name = html.unescape(re.sub(r"<[^>]+>", "", m_name.group(1))).strip()
        if not name:
            continue

        m_phone = re.search(
            r"""(?:tel:|href=["']tel:)?\s*(0\s*\(?\d{3}\)?[\s\-]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2})""",
            blk,
        )
        phone = re.sub(r"\s+", " ", m_phone.group(1)).strip() if m_phone else ""

        clean_blk = html.unescape(re.sub(r"<script.*?</script>|<style.*?</style>", " ", blk, flags=re.S | re.I))
        clean_blk = re.sub(r"<[^>]+>", " | ", clean_blk)
        clean_blk = re.sub(r"\s+", " ", clean_blk).strip()
        parts = [p.strip() for p in clean_blk.split("|") if p.strip()]
        addr_candidates = []
        for p in parts[1:8]:
            pl = p.lower()
            if any(skip in pl for skip in ("harita", "yol tarifi", "nöbetçi", "nobetci", "güncel", "yorum")):
                continue
            if phone and phone.replace(" ", "") in p.replace(" ", ""):
                continue
            if len(p) >= 8:
                addr_candidates.append(p)
        address = ", ".join(addr_candidates[:2])

        if not any(x["name"].lower() == name.lower() for x in pharmacies):
            pharmacies.append({"name": name, "address": address, "phone": phone})
        if len(pharmacies) >= 6:
            break

    return pharmacies


def search_nobetci_eczane(query: str, default_city: str = "Balıkesir") -> dict:
    """Türkiye'deki il/ilçe için güncel nöbetçi eczaneleri canlı olarak sorgular."""
    city, district = _extract_pharmacy_location(query, default_city=default_city)
    slug = f"nobetci-{city}-{district}" if district else f"nobetci-{city}"
    url = f"https://www.eczaneler.gen.tr/{slug}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept-Language": "tr-TR,tr;q=0.9",
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=8) as resp:
            raw_html = resp.read().decode("utf-8", errors="ignore")
        pharmacies = _parse_eczaneler_html(raw_html)
        if pharmacies:
            results = []
            lines = []
            loc_label = f"{district.title()} / {city.title()}" if district else city.title()
            for idx, p in enumerate(pharmacies, 1):
                detail = p["address"]
                if p["phone"]:
                    detail = f"{detail} | Tel: {p['phone']}" if detail else f"Tel: {p['phone']}"
                results.append({
                    "title": p["name"],
                    "body": detail,
                    "href": url,
                    "phone": p["phone"],
                    "address": p["address"],
                })
                lines.append(f"{idx}. {p['name']}" + (f" — {detail}" if detail else ""))
            return {
                "online": True,
                "source": "nobetci_eczane",
                "location": loc_label,
                "results": results,
                "summary_text": "\n".join(lines),
            }
    except Exception:
        pass
    return {"online": True, "source": "nobetci_eczane", "results": [], "summary_text": ""}


def _ddg_html_search(query: str, max_results: int = 5) -> list:
    """Ek kütüphane gerektirmeden DuckDuckGo HTML arama sonuçlarını çeker."""
    results = []
    try:
        data = urllib.parse.urlencode({"q": query, "kl": "tr-tr"}).encode("utf-8")
        req = urllib.request.Request(
            "https://html.duckduckgo.com/html/",
            data=data,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept-Language": "tr-TR,tr;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            page = resp.read().decode("utf-8", errors="ignore")

        blocks = re.split(r"""class=["']result\s+results_links""", page)
        for blk in blocks[1:]:
            m_title = re.search(
                r"""<a[^>]*class=["']result__a["'][^>]*href=["']([^"']+)["'][^>]*>(.*?)</a>""",
                blk,
                flags=re.S | re.I,
            )
            if not m_title:
                continue
            href = html.unescape(m_title.group(1)).strip()
            title = html.unescape(re.sub(r"<[^>]+>", "", m_title.group(2))).strip()
            m_snip = re.search(
                r"""class=["']result__snippet["'][^>]*>(.*?)</(?:a|div|span)>""",
                blk,
                flags=re.S | re.I,
            )
            body = html.unescape(re.sub(r"<[^>]+>", "", m_snip.group(1))).strip() if m_snip else ""
            if title:
                results.append({"title": title, "body": body, "href": href})
            if len(results) >= max_results:
                break
    except Exception:
        pass
    return results


def _google_news_rss_search(query: str, max_results: int = 5) -> list:
    """Güncel olaylar için Google News TR RSS sonuçlarını çeker (ek kütüphane gerektirmez)."""
    results = []
    try:
        import xml.etree.ElementTree as ET
        q_enc = urllib.parse.quote(query)
        url = f"https://news.google.com/rss/search?q={q_enc}&hl=tr&gl=TR&ceid=TR:tr"
        req = urllib.request.Request(url, headers={"User-Agent": "JALE-Assistant/8.8"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            xml_data = resp.read()
        root = ET.fromstring(xml_data)
        for item in root.findall(".//item")[:max_results]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            if title:
                results.append({"title": title, "body": pub, "href": link})
    except Exception:
        pass
    return results


def web_search(query: str, max_results: int = 5, default_city: str = "Balıkesir") -> dict:
    """İnternet bağlantısı varsa nöbetçi eczane, DuckDuckGo, Google News ve Wikipedia üzerinden Türkçe araştırma yapar."""
    if not check_internet():
        return {
            "online": False,
            "results": [],
            "summary_text": "Şu an aktif internet bağlantısı yok. Çevrimdışı yerel bilgi tabanımla yanıt veriyorum."
        }

    q_slug = _slugify_tr(query)
    if "nobetci" in q_slug and "eczane" in q_slug:
        ecz = search_nobetci_eczane(query, default_city=default_city)
        if ecz.get("results"):
            return ecz

    results = []
    # 1) duckduckgo_search / ddgs
    try:
        try:
            from ddgs import DDGS
        except ImportError:
            from duckduckgo_search import DDGS
        with DDGS() as ddgs:
            for r in ddgs.text(query, region="tr-tr", max_results=max_results):
                results.append({
                    "title": r.get("title", ""),
                    "body": r.get("body", ""),
                    "href": r.get("href", "")
                })
    except Exception:
        pass

    # 2) Yedek: DuckDuckGo HTML (ek kütüphane gerektirmez)
    if not results:
        results = _ddg_html_search(query, max_results=max_results)

    # 3) Yedek: Google News TR RSS (güncel sorular için)
    if not results:
        results = _google_news_rss_search(query, max_results=max_results)

    # 4) Yedek: Türkçe Wikipedia REST API (ek kütüphane gerektirmez)
    if not results:
        try:
            q_enc = urllib.parse.quote(query)
            url = f"https://tr.wikipedia.org/w/api.php?action=query&list=search&srsearch={q_enc}&format=json&srlimit=3"
            req = urllib.request.Request(url, headers={"User-Agent": "JALE-Assistant/8.8"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for item in data.get("query", {}).get("search", []):
                snippet = html.unescape(re.sub(r"<[^>]+>", "", item.get("snippet", ""))).strip()
                results.append({
                    "title": item.get("title", ""),
                    "body": snippet,
                    "href": f"https://tr.wikipedia.org/wiki/{urllib.parse.quote(item.get('title', ''))}"
                })
        except Exception:
            pass

    if not results:
        return {
            "online": True,
            "results": [],
            "summary_text": "İnternet bağlantısı var ancak arama sonuçlarına şu an ulaşılamadı."
        }

    formatted = []
    for idx, r in enumerate(results, 1):
        formatted.append(f"{idx}. {r['title']}: {r['body']}")
    return {
        "online": True,
        "results": results,
        "summary_text": "\n".join(formatted)
    }
