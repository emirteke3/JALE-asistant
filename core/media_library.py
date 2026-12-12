# -*- coding: utf-8 -*-
"""
JALE v8.0 - Kitaplık, Kitap Danışmanı ve Medya Modülü (core/media_library.py)
Jarvis library.ts, bookAdvisor.ts ve youtube.ts mimarisinin Python uyarlaması.
"""

import json
import os
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.tools import windows_control


CURATED_BOOKS = [
    {"baslik": "Beyaz Zambaklar Ülkesinde", "yazar": "Grigori Petrov", "tur": "tarih", "ozet": "Finlandiya'nın eğitim ve dayanışma ile kalkınma öyküsü."},
    {"baslik": "Devlet-i Aliyye", "yazar": "Halil İnalcık", "tur": "tarih", "ozet": "Osmanlı İmparatorluğu üzerine temel akademik tarih incelemesi."},
    {"baslik": "Ütopya", "yazar": "Thomas More", "tur": "felsefe", "ozet": "İdeal toplum düzeni üzerine klasik siyaset felsefesi eseri."},
    {"baslik": "Oğuz Kağan Destanı", "yazar": "Tufan Gündüz", "tur": "tarih", "ozet": "Türk destan geleneğinin temel metinlerinden biri."},
    {"baslik": "Safahat", "yazar": "Mehmet Akif Ersoy", "tur": "edebiyat", "ozet": "Dönemin toplumsal ve tarihî panoramasını sunan şiir külliyatı."},
    {"baslik": "Suç ve Ceza", "yazar": "Fyodor Dostoyevski", "tur": "klasik", "ozet": "Vicdan, adalet ve insan psikolojisi üzerine başyapıt."},
    {"baslik": "1984", "yazar": "George Orwell", "tur": "klasik", "ozet": "Gözetim ve otoriter rejim eleştirisi sunan distopya klasiği."},
    {"baslik": "Nutuk", "yazar": "Mustafa Kemal Atatürk", "tur": "tarih", "ozet": "Millî Mücadele ve Cumhuriyet'in kuruluş sürecinin birinci elden anlatımı."},
]


class MediaLibraryManager:
    VALID_STATUSES = {"okunacak", "okunuyor", "okundu"}

    def __init__(self, data_dir: Optional[str] = None, user_title: str = "Emir Bey"):
        self.user_title = user_title
        base = Path(data_dir) if data_dir else Path(os.path.dirname(os.path.abspath(__file__))).parent / "data"
        self.library_path = base / "kitaplik.json"

    def _load(self) -> List[Dict[str, Any]]:
        try:
            if self.library_path.exists():
                data = json.loads(self.library_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
        except Exception:
            pass
        return []

    def _save(self, books: List[Dict[str, Any]]) -> None:
        self.library_path.parent.mkdir(parents=True, exist_ok=True)
        self.library_path.write_text(json.dumps(books, ensure_ascii=False, indent=2), encoding="utf-8")

    def list_books(self, status: Optional[str] = None) -> Dict[str, Any]:
        books = self._load()
        if status and status.lower() in self.VALID_STATUSES:
            books = [b for b in books if b.get("durum") == status.lower()]
        if not books:
            msg = f"{self.user_title}, kitaplığınızda şu an kayıtlı kitap bulunmuyor."
        else:
            isimler = ", ".join(f"{b['baslik']} ({b.get('durum', 'okunacak')})" for b in books[:8])
            msg = f"{self.user_title}, kitaplığınızda {len(books)} kitap var: {isimler}."
        return {"ok": True, "books": books, "count": len(books), "sesli_metin": msg}

    def add_book(self, title: str, author: str = "", status: str = "okunacak", note: str = "") -> Dict[str, Any]:
        title = (title or "").strip()
        if not title:
            return {"ok": False, "sesli_metin": f"{self.user_title}, eklemek istediğiniz kitabın adını belirtmelisiniz."}
        st = status.lower().strip() if status else "okunacak"
        if st not in self.VALID_STATUSES:
            st = "okunacak"
        books = self._load()
        for b in books:
            if b.get("baslik", "").lower() == title.lower():
                b["durum"] = st
                if author:
                    b["yazar"] = author.strip()
                if note:
                    b["not"] = note.strip()
                self._save(books)
                return {
                    "ok": True,
                    "book": b,
                    "sesli_metin": f"{self.user_title}, '{title}' kitaplığınızda güncellendi ({st}).",
                }
        book = {
            "id": int(datetime.now().timestamp()),
            "baslik": title,
            "yazar": author.strip() or "Belirtilmedi",
            "durum": st,
            "not": note.strip(),
            "eklenme_tarihi": datetime.now().strftime("%d.%m.%Y"),
        }
        books.append(book)
        self._save(books)
        return {
            "ok": True,
            "book": book,
            "sesli_metin": f"{self.user_title}, '{title}' kitabını kitaplığınıza ekledim.",
        }

    def update_status(self, title: str, status: str) -> Dict[str, Any]:
        st = (status or "").lower().strip()
        if st not in self.VALID_STATUSES:
            return {"ok": False, "sesli_metin": f"{self.user_title}, geçerli durumlar: okunacak, okunuyor, okundu."}
        books = self._load()
        for b in books:
            if title.lower() in b.get("baslik", "").lower():
                b["durum"] = st
                self._save(books)
                return {"ok": True, "book": b, "sesli_metin": f"{self.user_title}, '{b['baslik']}' durumu '{st}' olarak güncellendi."}
        return {"ok": False, "sesli_metin": f"{self.user_title}, '{title}' adlı kitap kitaplığınızda bulunamadı."}

    def recommend_books(self, topic: str = "", llm_fn: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
        existing = {b.get("baslik", "").lower() for b in self._load()}
        topic_low = (topic or "").lower().strip()

        candidates = [
            b for b in CURATED_BOOKS
            if b["baslik"].lower() not in existing
            and (not topic_low or topic_low in b["tur"] or topic_low in b["ozet"].lower() or topic_low in b["baslik"].lower())
        ]
        if not candidates:
            candidates = [b for b in CURATED_BOOKS if b["baslik"].lower() not in existing] or CURATED_BOOKS[:3]

        picks = candidates[:3]
        if llm_fn and topic_low:
            try:
                ans = llm_fn(
                    f"'{topic}' konusunda Türkçe 3 kaliteli kitap öner. Her biri için yazar adı ve tek cümlelik özet yaz. Kısa ve akıcı olsun."
                )
                if ans and len(ans) > 20 and "bağlanamıyorum" not in ans.lower():
                    return {"ok": True, "recommendations": picks, "sesli_metin": f"{self.user_title}, işte önerilerim: {ans}"}
            except Exception:
                pass

        metin = " ".join(f"{i}. {b['baslik']} ({b['yazar']}): {b['ozet']}" for i, b in enumerate(picks, 1))
        return {
            "ok": True,
            "recommendations": picks,
            "sesli_metin": f"{self.user_title}, size şu kitapları önerebilirim: {metin}",
        }

    def open_youtube_search(self, query: str) -> Dict[str, Any]:
        query = (query or "").strip()
        if not query:
            return {"ok": False, "sesli_metin": f"{self.user_title}, YouTube'da ne aramamı istersiniz?"}
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(query)
        res = windows_control("open_url", url)
        return {
            "ok": True,
            "url": url,
            "sesli_metin": f"{self.user_title}, YouTube'da '{query}' aramasını açtım. {res}",
        }
