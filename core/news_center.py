# -*- coding: utf-8 -*-
"""
JALE v8.0 - Haber Merkezi Modülü (core/news_center.py)
Jarvis haber mimarisinin Python uyarlaması: RSS kaynaklarından haber çeker,
benzer başlıkları kümeler/eler, arama yapar, sesli bülten ve yerel doğrulama üretir.
"""

import html
import json
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from difflib import SequenceMatcher
from typing import Dict, List, Tuple

from core.tools import local_urlopen


class NewsCenter:
    RSS_SOURCES: Dict[str, List[Tuple[str, str]]] = {
        "gundem": [
            ("TRT Haber", "https://www.trthaber.com/sondakika.rss"),
            ("Anadolu Ajansı", "https://www.aa.com.tr/tr/rss/default?cat=guncel"),
            ("NTV", "https://www.ntv.com.tr/gundem.rss"),
        ],
        "ekonomi": [
            ("TRT Ekonomi", "https://www.trthaber.com/ekonomi_articles.rss"),
            ("NTV Ekonomi", "https://www.ntv.com.tr/ekonomi.rss"),
            ("Anadolu Ajansı Ekonomi", "https://www.aa.com.tr/tr/rss/default?cat=ekonomi"),
        ],
        "teknoloji": [
            ("TRT Bilim/Teknoloji", "https://www.trthaber.com/bilim_teknoloji_articles.rss"),
            ("Webtekno", "https://www.webtekno.com/rss.xml"),
            ("NTV Teknoloji", "https://www.ntv.com.tr/teknoloji.rss"),
        ],
        "spor": [
            ("TRT Spor", "https://www.trthaber.com/spor_articles.rss"),
            ("NTV Spor", "https://www.ntv.com.tr/spor.rss"),
        ],
        "dunya": [
            ("TRT Dünya", "https://www.trthaber.com/dunya_articles.rss"),
            ("BBC Türkçe", "https://feeds.bbci.co.uk/turkce/rss.xml"),
            ("NTV Dünya", "https://www.ntv.com.tr/dunya.rss"),
        ],
        "bilim": [
            ("TRT Bilim", "https://www.trthaber.com/bilim_teknoloji_articles.rss"),
            ("BBC Türkçe Bilim", "https://feeds.bbci.co.uk/turkce/rss.xml"),
        ],
    }

    CATEGORY_LABELS = {
        "gundem": "gündem",
        "ekonomi": "ekonomi",
        "teknoloji": "teknoloji",
        "spor": "spor",
        "dunya": "dünya",
        "bilim": "bilim",
    }

    def __init__(
        self,
        timeout: int = 6,
        ollama_url: str = "http://127.0.0.1:11434",
        user_title: str = "Emir Bey",
        cache_ttl: int = 600,
    ):
        self.timeout = timeout
        self.ollama_url = ollama_url.rstrip("/")
        self.user_title = user_title
        self.cache_ttl = cache_ttl
        self._cache: Dict[str, Tuple[float, List[Dict[str, str]]]] = {}

    @staticmethod
    def _clean_html(text: str) -> str:
        if not text:
            return ""
        text = html.unescape(text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text

    @staticmethod
    def _is_similar(title_a: str, title_b: str, threshold: float = 0.65) -> bool:
        return SequenceMatcher(None, title_a.lower(), title_b.lower()).ratio() >= threshold

    def _fetch_rss(self, source_name: str, url: str) -> List[Dict[str, str]]:
        items: List[Dict[str, str]] = []
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JALE/8.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                xml_data = resp.read()
            root = ET.fromstring(xml_data)
            for item in root.findall(".//item"):
                title = self._clean_html(item.findtext("title", ""))
                desc = self._clean_html(item.findtext("description", ""))
                link = (item.findtext("link") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()
                if title:
                    items.append({
                        "kaynak": source_name,
                        "baslik": title,
                        "ozet": desc[:240],
                        "link": link,
                        "tarih": pub_date,
                    })
        except Exception:
            pass
        return items

    @classmethod
    def _normalize_category(cls, category: str) -> str:
        low = (category or "gundem").replace("İ", "i").replace("I", "ı").lower().strip()
        mapping = {
            "gündem": "gundem",
            "son dakika": "gundem",
            "ekonomi": "ekonomi",
            "piyasa": "ekonomi",
            "teknoloji": "teknoloji",
            "bilim": "bilim",
            "spor": "spor",
            "dünya": "dunya",
            "dunya": "dunya",
        }
        return mapping.get(low, low if low in cls.RSS_SOURCES else "gundem")

    def fetch_news(self, category: str = "gundem", limit: int = 5, force: bool = False) -> List[Dict[str, str]]:
        cat = self._normalize_category(category)
        now = time.time()
        if not force and cat in self._cache:
            ts, cached_items = self._cache[cat]
            if now - ts < self.cache_ttl and cached_items:
                return cached_items[:limit]

        sources = self.RSS_SOURCES.get(cat, self.RSS_SOURCES["gundem"])
        raw_items: List[Dict[str, str]] = []
        for name, url in sources:
            raw_items.extend(self._fetch_rss(name, url))

        unique_items: List[Dict[str, str]] = []
        for item in raw_items:
            if not any(self._is_similar(item["baslik"], u["baslik"]) for u in unique_items):
                unique_items.append(item)

        if unique_items:
            self._cache[cat] = (now, unique_items)
        return unique_items[:limit]

    def search_news(self, query: str, limit: int = 5) -> List[Dict[str, str]]:
        q = (query or "").lower().strip()
        if not q:
            return []
        results: List[Dict[str, str]] = []
        for cat in ("gundem", "ekonomi", "teknoloji", "dunya", "spor"):
            for item in self.fetch_news(cat, limit=12):
                if q in item["baslik"].lower() or q in item["ozet"].lower():
                    if not any(self._is_similar(item["baslik"], r["baslik"]) for r in results):
                        results.append(item)
                if len(results) >= limit:
                    return results
        return results

    def get_voice_briefing(self, category: str = "gundem", limit: int = 5) -> Dict[str, object]:
        cat = self._normalize_category(category)
        label = self.CATEGORY_LABELS.get(cat, cat)
        news = self.fetch_news(category=cat, limit=limit)
        saat = datetime.now().strftime("%H:%M")

        if not news:
            msg = (
                f"{self.user_title}, şu an {label} haber kaynaklarına ulaşılamıyor. "
                "İnternet bağlantınızı kontrol edebilir misiniz?"
            )
            return {"ok": False, "kategori": cat, "saat": saat, "sesli_metin": msg, "haberler": []}

        satirlar = [f"{self.user_title}, saat {saat} itibarıyla {label} bülteniniz hazır."]
        for idx, item in enumerate(news, 1):
            satirlar.append(f"{idx}. haber, {item['kaynak']}: {item['baslik']}.")

        return {
            "ok": True,
            "kategori": cat,
            "saat": saat,
            "sesli_metin": " ".join(satirlar),
            "haberler": news,
        }

    def fact_check_local(self, claim: str, model: str = "qwen2.5:3b") -> str:
        claim = (claim or "").strip()
        if not claim:
            return f"{self.user_title}, doğrulamamı istediğiniz iddiayı belirtmediniz."

        req_obj = {
            "model": model,
            "prompt": (
                "Aşağıdaki iddiayı kısa, tarafsız ve Türkçe olarak değerlendir. "
                "Kesin bilgin yoksa doğrulanması gerektiğini açıkça belirt, uydurma bilgi verme:\n\n"
                f"İddia: {claim}"
            ),
            "stream": False,
            "options": {"num_ctx": 2048, "num_predict": 260, "temperature": 0.3},
        }
        if any(tag in (model or "").lower() for tag in ("qwen3", "deepseek-r1", "qwq")):
            req_obj["think"] = False
        payload = json.dumps(req_obj).encode("utf-8")

        req = urllib.request.Request(
            f"{self.ollama_url}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with local_urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                ans = data.get("response", "").strip()
                ans = re.sub(r"<think>.*?</think>", "", ans, flags=re.DOTALL).strip()
                if ans.startswith("<think>"):
                    ans = re.sub(r"^<think>.*$", "", ans, flags=re.DOTALL).strip()
                return ans or f"{self.user_title}, bu iddia için net bir değerlendirme üretilemedi."
        except Exception:
            return f"{self.user_title}, yerel doğrulama motoruna (Ollama) şu an ulaşılamıyor."
