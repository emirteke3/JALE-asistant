# -*- coding: utf-8 -*-
"""
JALE v8.0 - Brifing ve Sabah Panosu Modülü (core/briefing.py)
Jarvis brief.ts ve dashboard.ts mimarisinin Python uyarlaması:
- Hava durumu (Open-Meteo, API anahtarı gerektirmez)
- Döviz kurları (TCMB today.xml: USD, EUR, GBP)
- Günlük ajanda / hatırlatmalar (data/ajanda.json)
- Sistem telemetrisi (core.tools.get_live_telemetry)
- Haber özetleri (core.news_center.NewsCenter)
Kural: Uydurma veri yok; ulaşılamayan kaynak None/veri yok döner.
"""

import json
import os
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.news_center import NewsCenter
from core.tools import get_live_telemetry


WMO_DESCRIPTIONS = {
    0: ("Açık", "acik"),
    1: ("Az bulutlu", "parcali"),
    2: ("Parçalı bulutlu", "parcali"),
    3: ("Kapalı", "bulutlu"),
    45: ("Sisli", "sis"),
    48: ("Kırağılı sis", "sis"),
    51: ("Hafif çisenti", "cisenti"),
    53: ("Çisenti", "cisenti"),
    55: ("Yoğun çisenti", "cisenti"),
    61: ("Hafif yağmur", "yagmur"),
    63: ("Yağmurlu", "yagmur"),
    65: ("Kuvvetli yağmur", "yagmur"),
    71: ("Hafif kar", "kar"),
    73: ("Kar yağışlı", "kar"),
    75: ("Yoğun kar", "kar"),
    80: ("Sağanak yağış", "saganak"),
    81: ("Kuvvetli sağanak", "saganak"),
    82: ("Şiddetli sağanak", "saganak"),
    95: ("Gök gürültülü fırtına", "firtina"),
    96: ("Dolu ihtimalli fırtına", "firtina"),
    99: ("Şiddetli fırtına", "firtina"),
}


class BriefingEngine:
    DEFAULT_OPENING = "Merhaba Emir Bey, nasıl yardımcı olabilirim"

    def __init__(
        self,
        config: Optional[dict] = None,
        news_center: Optional[NewsCenter] = None,
        data_dir: Optional[str] = None,
    ):
        cfg = config or {}
        v8 = cfg.get("v8_modules", {}) or {}
        self.user_title = cfg.get("user_title", "Emir Bey")
        self.city = v8.get("city", "Balıkesir")
        self.lat = float(v8.get("latitude", 39.3917))
        self.lon = float(v8.get("longitude", 28.1317))
        self.opening = v8.get("briefing_opening", self.DEFAULT_OPENING)
        self.timeout = int(v8.get("http_timeout", 6))
        self.news_center = news_center or NewsCenter(user_title=self.user_title, timeout=self.timeout)
        base = Path(data_dir) if data_dir else Path(os.path.dirname(os.path.abspath(__file__))).parent / "data"
        self.agenda_path = base / "ajanda.json"

    def get_weather(self) -> Optional[Dict[str, Any]]:
        url = (
            f"https://api.open-meteo.com/v1/forecast?latitude={self.lat}&longitude={self.lon}"
            "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m"
            "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
            "&timezone=Europe%2FIstanbul&forecast_days=1"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "JALE/8.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            cur = data.get("current", {})
            daily = data.get("daily", {})
            code = int(cur.get("weather_code", 0))
            desc, icon = WMO_DESCRIPTIONS.get(code, ("Değişken", "parcali"))
            return {
                "city": self.city,
                "temp": round(float(cur.get("temperature_2m", 0)), 1),
                "feels_like": round(float(cur.get("apparent_temperature", 0)), 1),
                "wind": round(float(cur.get("wind_speed_10m", 0)), 1),
                "code": code,
                "description": desc,
                "icon": icon,
                "max": round(float((daily.get("temperature_2m_max") or [0])[0]), 1),
                "min": round(float((daily.get("temperature_2m_min") or [0])[0]), 1),
                "rain_prob": (daily.get("precipitation_probability_max") or [None])[0],
                "updated_at": datetime.now().strftime("%H:%M"),
            }
        except Exception:
            return None

    def get_markets(self) -> Optional[Dict[str, Any]]:
        url = "https://www.tcmb.gov.tr/kurlar/today.xml"
        req = urllib.request.Request(url, headers={"User-Agent": "JALE/8.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
            tarih = root.attrib.get("Tarih", datetime.now().strftime("%d.%m.%Y"))
            wanted = {"USD": "Dolar", "EUR": "Euro", "GBP": "Sterlin"}
            items = []
            for cur in root.findall("Currency"):
                code = cur.attrib.get("CurrencyCode", "")
                if code in wanted:
                    val_str = (cur.findtext("ForexSelling") or cur.findtext("ForexBuying") or "").strip()
                    if val_str:
                        items.append({
                            "code": code,
                            "name": wanted[code],
                            "value": round(float(val_str.replace(",", ".")), 4),
                        })
            if not items:
                return None
            return {"source": "TCMB", "date": tarih, "items": items}
        except Exception:
            return None

    def list_agenda(self) -> List[Dict[str, str]]:
        try:
            if self.agenda_path.exists():
                data = json.loads(self.agenda_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
        except Exception:
            pass
        return []

    def add_agenda_item(self, text: str, time_str: str = "") -> Dict[str, Any]:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "message": "Ajanda maddesi boş olamaz."}
        items = self.list_agenda()
        entry = {
            "id": int(datetime.now().timestamp()),
            "tarih": datetime.now().strftime("%d.%m.%Y"),
            "saat": time_str.strip() or datetime.now().strftime("%H:%M"),
            "not": text,
        }
        items.append(entry)
        self.agenda_path.parent.mkdir(parents=True, exist_ok=True)
        self.agenda_path.write_text(json.dumps(items[-50:], ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "item": entry, "message": f"Ajandanıza eklendi: {text}"}

    def clear_agenda(self) -> Dict[str, Any]:
        self.agenda_path.parent.mkdir(parents=True, exist_ok=True)
        self.agenda_path.write_text("[]", encoding="utf-8")
        return {"ok": True, "message": "Ajanda temizlendi."}

    def build_dashboard(self, include_news: bool = True, news_limit: int = 4) -> Dict[str, Any]:
        weather = self.get_weather()
        markets = self.get_markets()
        telemetry = get_live_telemetry()
        agenda = self.list_agenda()
        news = self.news_center.fetch_news("gundem", limit=news_limit) if include_news else []

        return {
            "ok": True,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "weather": weather,
            "markets": markets,
            "telemetry": telemetry,
            "agenda": agenda,
            "news": news,
        }

    def get_voice_briefing(self, news_limit: int = 3) -> Dict[str, Any]:
        dash = self.build_dashboard(include_news=True, news_limit=news_limit)
        now = datetime.now()
        gunler = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]

        opening_text = self.opening.rstrip(".!?") + "."
        parts = [
            opening_text,
            f"Bugün {now.strftime('%d.%m.%Y')} {gunler[now.weekday()]}, saat {now.strftime('%H:%M')}.",
        ]

        w = dash["weather"]
        if w:
            rain_part = f" Yağış ihtimali yüzde {w['rain_prob']}." if w.get("rain_prob") is not None else ""
            parts.append(
                f"{w['city']} için hava {w['description'].lower()}, sıcaklık {w['temp']} derece, "
                f"gün içinde en yüksek {w['max']}, en düşük {w['min']} derece.{rain_part}"
            )
        else:
            parts.append("Hava durumu verisine şu an ulaşılamadı.")

        m = dash["markets"]
        if m and m.get("items"):
            kur_metinleri = [f"{it['name']} {it['value']:.2f} lira" for it in m["items"]]
            parts.append("Merkez Bankası kurlarına göre " + ", ".join(kur_metinleri) + ".")
        else:
            parts.append("Döviz kurları şu an alınamadı.")

        tel = dash["telemetry"]
        if tel:
            parts.append(
                f"Sistem durumu stabil; işlemci kullanımı yüzde {tel.get('cpu_percent', 0):.0f}, "
                f"bellek kullanımı yüzde {tel.get('ram_percent', 0):.0f}."
            )

        agenda = dash["agenda"]
        if agenda:
            son_notlar = "; ".join(it.get("not", "") for it in agenda[-3:])
            parts.append(f"Ajandanızda {len(agenda)} kayıt var. Öne çıkanlar: {son_notlar}.")

        news = dash["news"]
        if news:
            parts.append("Gündemden öne çıkan başlıklar şöyle:")
            for idx, item in enumerate(news, 1):
                parts.append(f"{idx}: {item['baslik']}.")
        else:
            parts.append("Güncel haber akışına şu an ulaşılamadı.")

        dash["sesli_metin"] = " ".join(parts)
        return dash
