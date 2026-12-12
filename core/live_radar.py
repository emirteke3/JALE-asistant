# -*- coding: utf-8 -*-
"""
JALE v8.0 - Ultron Gözü / Canlı Radar Modülü (core/live_radar.py)
Jarvis ultron/goz/katmanlar.ts mimarisinin Python uyarlaması:
- deprem_tr: Kandilli Rasathanesi (lst0.asp) son depremler
- deprem_dunya: USGS son saatlik/günlük depremler
- ucus: OpenSky Network Türkiye hava sahası anlık uçuş sayısı
- siber: Bekçi yüksek riskli tespit özeti
"""

import json
import re
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional

from core.bekci import BekciAnalyzer


class LiveRadar:
    def __init__(self, timeout: int = 5, user_title: str = "Emir Bey", bekci: Optional[BekciAnalyzer] = None):
        self.timeout = timeout
        self.user_title = user_title
        self.bekci = bekci or BekciAnalyzer(user_title=user_title)
        self._cache: Dict[str, Dict[str, Any]] = {}

    def _wrap_layer(self, name: str, source: str, fetcher) -> Dict[str, Any]:
        try:
            items, summary = fetcher()
            layer = {
                "ad": name,
                "kaynak": source,
                "updatedAt": datetime.now().isoformat(timespec="seconds"),
                "durum": "ok",
                "items": items,
                "summary": summary,
            }
            self._cache[name] = layer
            return layer
        except Exception as exc:
            if name in self._cache:
                old = dict(self._cache[name])
                old["durum"] = "eski"
                old["hata"] = str(exc)
                return old
            return {
                "ad": name,
                "kaynak": source,
                "updatedAt": None,
                "durum": "yok",
                "hata": str(exc),
                "items": [],
                "summary": {},
            }

    def fetch_turkey_earthquakes(self, limit: int = 10) -> Dict[str, Any]:
        def _run():
            url = "http://www.koeri.boun.edu.tr/scripts/lst0.asp"
            req = urllib.request.Request(url, headers={"User-Agent": "JALE/8.0"})
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("windows-1254", errors="replace")

            items: List[Dict[str, Any]] = []
            line_re = re.compile(
                r"^(\d{4}\.\d{2}\.\d{2})\s+(\d{2}:\d{2}:\d{2})\s+"
                r"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+\S+\s+([\d.]+)\s+\S+\s+(.+?)\s+(?:İlksel|REVIZE)",
                re.IGNORECASE,
            )
            for line in raw.splitlines():
                m = line_re.match(line.strip())
                if m:
                    mag = float(m.group(6))
                    items.append({
                        "tarih": f"{m.group(1)} {m.group(2)}",
                        "enlem": float(m.group(3)),
                        "boylam": float(m.group(4)),
                        "derinlik_km": float(m.group(5)),
                        "buyukluk": mag,
                        "yer": m.group(7).strip(),
                    })
                    if len(items) >= limit:
                        break
            max_mag = max((it["buyukluk"] for it in items), default=0.0)
            return items, {"toplam": len(items), "en_buyuk": max_mag}

        return self._wrap_layer("deprem_tr", "Kandilli Rasathanesi", _run)

    def fetch_world_earthquakes(self, limit: int = 8) -> Dict[str, Any]:
        def _run():
            url = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson"
            req = urllib.request.Request(url, headers={"User-Agent": "JALE/8.0"})
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            items = []
            for feat in (data.get("features") or [])[:limit]:
                props = feat.get("properties") or {}
                mag = props.get("mag")
                if mag is None:
                    continue
                items.append({
                    "buyukluk": round(float(mag), 1),
                    "yer": props.get("place", "Bilinmiyor"),
                    "ts": props.get("time"),
                })
            max_mag = max((it["buyukluk"] for it in items), default=0.0)
            return items, {"toplam": len(items), "en_buyuk": max_mag}

        return self._wrap_layer("deprem_dunya", "USGS", _run)

    def fetch_turkey_flights(self) -> Dict[str, Any]:
        def _run():
            url = "https://opensky-network.org/api/states/all?lamin=35.8&lamax=42.2&lomin=25.6&lomax=44.9"
            req = urllib.request.Request(url, headers={"User-Agent": "JALE/8.0"})
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            states = data.get("states") or []
            sample = []
            for st in states[:10]:
                sample.append({
                    "cagri": (st[1] or "").strip(),
                    "ulke": st[2] or "",
                    "irtifa_m": st[7],
                })
            return sample, {"aktif_ucus": len(states)}

        return self._wrap_layer("ucus", "OpenSky Network", _run)

    def fetch_cyber_layer(self) -> Dict[str, Any]:
        history = self.bekci.get_history(limit=50)
        high_risk = [r for r in history if r.get("puan", 0) >= 65]
        return {
            "ad": "siber",
            "kaynak": "JALE Bekçi",
            "updatedAt": datetime.now().isoformat(timespec="seconds"),
            "durum": "ok",
            "items": history[-5:],
            "summary": {"toplam_tarama": len(history), "yuksek_risk": len(high_risk)},
        }

    def get_snapshot(self) -> Dict[str, Any]:
        tr_eq = self.fetch_turkey_earthquakes(limit=5)
        world_eq = self.fetch_world_earthquakes(limit=5)
        flights = self.fetch_turkey_flights()
        cyber = self.fetch_cyber_layer()
        return {
            "ok": True,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "layers": {
                "deprem_tr": tr_eq,
                "deprem_dunya": world_eq,
                "ucus": flights,
                "siber": cyber,
            },
        }

    def get_voice_summary(self, focus: str = "all") -> Dict[str, Any]:
        parts = [f"{self.user_title}, Ultron Gözü canlı radar özeti hazır."]
        data: Dict[str, Any] = {}

        if focus in ("all", "deprem"):
            tr_eq = self.fetch_turkey_earthquakes(limit=5)
            data["deprem_tr"] = tr_eq
            if tr_eq["durum"] != "yok" and tr_eq["items"]:
                top = tr_eq["items"][0]
                biggest = max(tr_eq["items"], key=lambda x: x["buyukluk"])
                parts.append(
                    f"Kandilli verilerine göre Türkiye'de son kaydedilen deprem {top['yer']} bölgesinde "
                    f"{top['buyukluk']} büyüklüğünde. Son kayıtlardaki en büyük sarsıntı ise "
                    f"{biggest['yer']} bölgesinde {biggest['buyukluk']} büyüklüğünde."
                )
            else:
                parts.append("Türkiye deprem verisine şu an ulaşılamıyor.")

        if focus in ("all", "ucus"):
            fl = self.fetch_turkey_flights()
            data["ucus"] = fl
            if fl["durum"] != "yok":
                parts.append(f"Türkiye hava sahasında şu an {fl['summary'].get('aktif_ucus', 0)} aktif uçuş tespit edildi.")
            else:
                parts.append("Canlı uçuş verisine şu an ulaşılamıyor.")

        if focus == "all":
            cyb = self.fetch_cyber_layer()
            data["siber"] = cyb
            parts.append(
                f"Bekçi güvenlik katmanında toplam {cyb['summary']['toplam_tarama']} tarama ve "
                f"{cyb['summary']['yuksek_risk']} yüksek riskli tespit kayıtlı."
            )

        return {"ok": True, "layers": data, "sesli_metin": " ".join(parts)}
