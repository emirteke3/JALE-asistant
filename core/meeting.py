# -*- coding: utf-8 -*-
"""
JALE v8.0 - Toplantı Odası ve Tutanak Modülü (core/meeting.py)
Jarvis toplanti/tutanak.ts mimarisinin Python uyarlaması.
"""

import json
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from core.tools import get_desktop_docs_dir


class MeetingManager:
    def __init__(self, docs_dir: str = "JALE_Dokumanlar", user_title: str = "Emir Bey"):
        self.docs_dir = docs_dir
        self.user_title = user_title
        self.active_session: Optional[Dict[str, Any]] = None

    def start_meeting(self, title: str = "Genel Toplantı", participants: Optional[List[str]] = None) -> Dict[str, Any]:
        title = (title or "Genel Toplantı").strip()[:80]
        self.active_session = {
            "title": title,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "participants": participants or [self.user_title, "JALE"],
            "notes": [],
        }
        return {
            "ok": True,
            "session": self.active_session,
            "sesli_metin": f"{self.user_title}, '{title}' başlıklı toplantı oturumu başlatıldı. Not eklemek için 'toplantıya not ekle' diyebilirsiniz.",
        }

    def add_note(self, text: str, speaker: Optional[str] = None) -> Dict[str, Any]:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "sesli_metin": f"{self.user_title}, eklenecek toplantı notu boş olamaz."}
        if not self.active_session:
            self.start_meeting("Hızlı Toplantı")
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "speaker": speaker or self.user_title,
            "text": text,
        }
        self.active_session["notes"].append(entry)
        return {
            "ok": True,
            "note": entry,
            "count": len(self.active_session["notes"]),
            "sesli_metin": f"{self.user_title}, toplantı notu kaydedildi. Toplam {len(self.active_session['notes'])} not bulunuyor.",
        }

    def get_status(self) -> Dict[str, Any]:
        if not self.active_session:
            return {
                "active": False,
                "sesli_metin": f"{self.user_title}, şu an aktif bir toplantı oturumu yok.",
            }
        return {
            "active": True,
            "title": self.active_session["title"],
            "started_at": self.active_session["started_at"],
            "note_count": len(self.active_session["notes"]),
            "notes": self.active_session["notes"],
            "sesli_metin": (
                f"{self.user_title}, '{self.active_session['title']}' toplantısı aktif, "
                f"{len(self.active_session['notes'])} not kayıtlı."
            ),
        }

    def _heuristic_extract(self, session: Dict[str, Any]) -> Dict[str, Any]:
        notes = session.get("notes", [])
        decisions = []
        questions = []
        actions = []

        for n in notes:
            txt = n["text"]
            low = txt.lower()
            if any(k in low for k in ["karar", "onaylandı", "kabul edildi", "kesinleşti", "anlaşıldı"]):
                decisions.append(txt)
            elif "?" in txt or any(k in low for k in ["soru", "belirsiz", "araştırılacak", "netleşecek"]):
                questions.append(txt)
            elif any(k in low for k in ["yapılacak", "görev", "hazırlayacak", "teslim", "yarın", "haftaya", "kontrol edilecek"]):
                actions.append({"who": n["speaker"], "what": txt, "when": "Belirlenecek"})

        summary = (
            f"{session['title']} toplantısında toplam {len(notes)} not alındı; "
            f"{len(decisions)} karar, {len(actions)} eylem maddesi ve {len(questions)} açık soru kaydedildi."
        )
        return {
            "title": session["title"],
            "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "participants": session.get("participants", [self.user_title]),
            "decisions": decisions,
            "open_questions": questions,
            "action_items": actions,
            "summary": summary,
        }

    def end_and_generate_minutes(self, llm_fn: Optional[Callable[[str], str]] = None) -> Dict[str, Any]:
        if not self.active_session:
            return {
                "ok": False,
                "sesli_metin": f"{self.user_title}, sonlandırılacak aktif bir toplantı oturumu bulunmuyor.",
            }

        session = self.active_session
        tutanak = self._heuristic_extract(session)

        if llm_fn and session["notes"]:
            transcript = "\n".join(f"[{n['time']}] {n['speaker']}: {n['text']}" for n in session["notes"])
            prompt = (
                "Aşağıdaki toplantı dökümünden yalnızca geçerli bir JSON üret. "
                "Alanlar: title, decisions (liste), open_questions (liste), "
                "action_items ([{who, what, when}]), summary (kısa Türkçe özet).\n\n"
                f"Toplantı: {session['title']}\n{transcript}"
            )
            try:
                raw = llm_fn(prompt)
                m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    if isinstance(parsed, dict) and parsed.get("summary"):
                        tutanak["summary"] = str(parsed["summary"]).strip()
                        if isinstance(parsed.get("decisions"), list):
                            tutanak["decisions"] = [str(x) for x in parsed["decisions"] if x]
                        if isinstance(parsed.get("open_questions"), list):
                            tutanak["open_questions"] = [str(x) for x in parsed["open_questions"] if x]
                        if isinstance(parsed.get("action_items"), list):
                            tutanak["action_items"] = parsed["action_items"]
            except Exception:
                pass

        out_dir = get_desktop_docs_dir(self.docs_dir) / "Toplantilar"
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_title = re.sub(r"[^\w\- ]+", "", session["title"], flags=re.UNICODE).strip().replace(" ", "_")[:40] or "Toplanti"
        filename = f"{datetime.now().strftime('%Y-%m-%d_%H%M')}_{safe_title}.md"
        file_path = out_dir / filename

        md_lines = [
            f"# {tutanak['title']}",
            "",
            f"- **Tarih:** {tutanak['date']}",
            f"- **Katılımcılar:** {', '.join(tutanak['participants'])}",
            "",
            "## Özet",
            tutanak["summary"],
            "",
            "## Alınan Kararlar",
        ]
        md_lines.extend([f"- {d}" for d in tutanak["decisions"]] or ["- Belirtilmedi"])
        md_lines.extend(["", "## Eylem Maddeleri"])
        if tutanak["action_items"]:
            for a in tutanak["action_items"]:
                if isinstance(a, dict):
                    md_lines.append(f"- **{a.get('who', 'Sorumlu')}:** {a.get('what', '')} ({a.get('when', 'Belirlenecek')})")
                else:
                    md_lines.append(f"- {a}")
        else:
            md_lines.append("- Belirtilmedi")
        md_lines.extend(["", "## Açık Sorular"])
        md_lines.extend([f"- {q}" for q in tutanak["open_questions"]] or ["- Yok"])
        md_lines.extend(["", "## Ham Not Dökümü"])
        md_lines.extend([f"- [{n['time']}] **{n['speaker']}:** {n['text']}" for n in session["notes"]] or ["- Not yok"])

        file_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        self.active_session = None

        return {
            "ok": True,
            "tutanak": tutanak,
            "path": str(file_path),
            "sesli_metin": (
                f"{self.user_title}, '{tutanak['title']}' toplantısı sonlandırıldı ve tutanak kaydedildi. "
                f"{tutanak['summary']}"
            ),
        }
