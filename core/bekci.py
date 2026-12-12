# -*- coding: utf-8 -*-
"""
JALE v8.0 - Bekçi Güvenlik Analiz Modülü (core/bekci.py)
Şüpheli link, SMS ve e-posta metinlerini analiz edip risk puanı, bulgular ve
kalıcı güvenlik kaydı üretir.
"""

import ipaddress
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse


class BekciAnalyzer:
    SUSPICIOUS_TLDS = {
        ".xyz", ".top", ".click", ".tk", ".ml", ".ga", ".cf", ".gq",
        ".buzz", ".monster", ".icu", ".vip", ".work", ".loan", ".cam",
        ".shop", ".cfd", ".sbs",
    }

    URL_SHORTENERS = {
        "bit.ly", "tinyurl.com", "t.co", "cutt.ly", "shorturl.at",
        "rb.gy", "is.gd", "goo.gl", "ow.ly", "tiny.cc", "l24.im",
    }

    OFFICIAL_BRANDS = {
        "e-devlet": "turkiye.gov.tr",
        "edevlet": "turkiye.gov.tr",
        "ptt": "ptt.gov.tr",
        "ziraat": "ziraatbank.com.tr",
        "garanti": "garantibbva.com.tr",
        "akbank": "akbank.com",
        "vakifbank": "vakifbank.com.tr",
        "halkbank": "halkbank.com.tr",
        "isbank": "isbank.com.tr",
        "gib": "gib.gov.tr",
        "hgs": "hgsmusteri.ptt.gov.tr",
        "mng": "mngkargo.com.tr",
        "yurtici": "yurticikargo.com",
        "aras": "araskargo.com.tr",
        "turkcell": "turkcell.com.tr",
        "vodafone": "vodafone.com.tr",
        "turktelekom": "turktelekom.com.tr",
    }

    SCAM_PATTERNS = [
        (r"icra|haciz|hakk[ıi]n[ıi]zda\s+dava|uzla[şs]ma\s+dosya", 35, "Yasal/icra baskısı kuruyor"),
        (r"hesab[ıi]n[ıi]z\s+(ask[ıi]ya|k[ıi]s[ıi]tland[ıi]|bloke)|[şs]ifrenizi\s+g[üu]ncelle", 30, "Hesap engelleme veya şifre tuzağı"),
        (r"kargonuz\s+(teslim\s+edilemedi|adres\s+hatas[ıi]|bekliyor)|adres\s+hatas[ıi]", 25, "Sahte kargo bildirimi kalıbı"),
        (r"kart\s+aidat[ıi]\s+iade|puan[ıi]n[ıi]z\s+silinecek|hediye\s+kazand[ıi]n[ıi]z", 30, "Sahte iade veya ödül vaadi"),
        (r"hemen\s+t[ıi]kla|son\s+g[üu]n|24\s+saat\s+i[çc]inde|acil\s+onay", 15, "Yapay aciliyet baskısı"),
        (r"iban|kart\s+numara|cvv|sms\s+kodu|onay\s+kodu", 25, "Hassas finansal bilgi talebi"),
    ]

    URL_REGEX = re.compile(r"""(https?://[^\s<>"']+|www\.[^\s<>"']+)""", re.IGNORECASE)

    def __init__(self, data_dir: Optional[str] = None, user_title: str = "Emir Bey"):
        self.user_title = user_title
        base = Path(data_dir) if data_dir else Path(os.path.dirname(os.path.abspath(__file__))).parent / "data"
        self.log_path = base / "bekci_kayitlar.json"

    def _extract_urls(self, text: str) -> List[str]:
        urls = self.URL_REGEX.findall(text or "")
        normalized = []
        for u in urls:
            u = u.rstrip('.,;:!?)"\'')
            if not u.lower().startswith(("http://", "https://")):
                u = "http://" + u
            normalized.append(u)
        return normalized

    def analyze_url(self, url: str) -> Dict[str, Any]:
        score = 0
        findings: List[str] = []

        raw_url = (url or "").strip()
        if not raw_url.lower().startswith(("http://", "https://")):
            raw_url = "http://" + raw_url

        parsed = urlparse(raw_url)
        host = (parsed.hostname or "").lower()

        if not host:
            return {"url": raw_url, "host": "", "puan": 50, "bulgular": ["Geçersiz veya bozuk bağlantı yapısı"]}

        if parsed.scheme != "https":
            score += 15
            findings.append("Güvenli bağlantı (HTTPS) kullanmıyor")

        try:
            ipaddress.ip_address(host)
            score += 40
            findings.append("Alan adı yerine doğrudan IP adresi kullanıyor")
        except ValueError:
            pass

        if "xn--" in host:
            score += 35
            findings.append("Benzer karakterli sahte alan adı (Punycode) tespit edildi")

        if host in self.URL_SHORTENERS:
            score += 25
            findings.append(f"Hedefi gizleyen link kısaltıcı kullanılmış ({host})")

        for tld in self.SUSPICIOUS_TLDS:
            if host.endswith(tld):
                score += 30
                findings.append(f"Oltalama saldırılarında sık kullanılan uzantı ({tld})")
                break

        if host.count(".") >= 4 or host.count("-") >= 3:
            score += 20
            findings.append("Karmaşık ve şüpheli alt alan adı yapısı")

        full_lower = raw_url.lower()
        for brand, official_domain in self.OFFICIAL_BRANDS.items():
            if brand in full_lower and not (host == official_domain or host.endswith("." + official_domain)):
                score += 45
                findings.append(f"Resmi olmayan adreste '{brand}' markası geçiyor (Resmi: {official_domain})")
                break

        return {"url": raw_url, "host": host, "puan": min(score, 100), "bulgular": findings}

    def analyze_text(self, text: str, save_log: bool = True) -> Dict[str, Any]:
        text = (text or "").strip()
        if not text:
            return {
                "ok": False,
                "puan": 0,
                "seviye": "BOŞ GİRDİ",
                "tavsiye": "Analiz edilecek bir metin veya bağlantı verin.",
                "bulgular": [],
                "linkler": [],
                "sesli_metin": f"{self.user_title}, Bekçi analizi için bir link veya mesaj metni vermeniz gerekiyor.",
            }

        total_score = 0
        findings: List[str] = []

        for pattern, weight, reason in self.SCAM_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                total_score += weight
                findings.append(reason)

        urls = self._extract_urls(text)
        url_reports = []
        max_url_score = 0
        for u in urls:
            rep = self.analyze_url(u)
            url_reports.append(rep)
            if rep["puan"] > max_url_score:
                max_url_score = rep["puan"]
            for b in rep["bulgular"]:
                findings.append(f"Link ({rep.get('host', u)}): {b}")

        total_score = min(100, total_score + max_url_score)

        if total_score >= 65:
            seviye = "YÜKSEK RİSK / TEHLİKELİ"
            tavsiye = "Kesinlikle tıklamayın, bilgi paylaşmayın ve mesajı silin."
        elif total_score >= 35:
            seviye = "ŞÜPHELİ"
            tavsiye = "Tıklamadan önce ilgili kurumun resmi uygulamasından veya web sitesinden doğrulayın."
        elif total_score >= 15:
            seviye = "DİKKAT"
            tavsiye = "Küçük risk işaretleri var, göndericiyi teyit etmenizde fayda var."
        else:
            seviye = "GÜVENLİ GÖRÜNÜYOR"
            tavsiye = "Belirgin bir oltalama veya dolandırıcılık izi bulunamadı."

        sesli_ozet = (
            f"{self.user_title}, Bekçi analizi tamamlandı. Risk puanı yüz üzerinden {total_score}. "
            f"Durum: {seviye}. {tavsiye}"
        )

        report = {
            "ok": True,
            "tarih": datetime.now().isoformat(timespec="seconds"),
            "ornek": text[:160],
            "puan": total_score,
            "seviye": seviye,
            "tavsiye": tavsiye,
            "bulgular": findings,
            "linkler": url_reports,
            "sesli_metin": sesli_ozet,
        }

        if save_log:
            self._append_log(report)
        return report

    def _append_log(self, report: Dict[str, Any]) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            records = self.get_history(limit=100)
            records.append({
                "tarih": report["tarih"],
                "puan": report["puan"],
                "seviye": report["seviye"],
                "ornek": report["ornek"],
                "bulgu_sayisi": len(report["bulgular"]),
            })
            self.log_path.write_text(json.dumps(records[-100:], ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def get_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        try:
            if self.log_path.exists():
                data = json.loads(self.log_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data[-limit:]
        except Exception:
            pass
        return []
