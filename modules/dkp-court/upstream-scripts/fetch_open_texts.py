#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Fetch open consolidated texts of priority Israeli laws from he.wikisource.org
(DKP-COURT-002 §4).  Rate-limited; polite User-Agent; per-document metadata.

Status policy (§3, §5): wikisource texts are OPEN_CONSOLIDATED_UNOFFICIAL —
usable for research grounding and completeness, NEVER presented as the
official edition.  Official editions remain the register + Reshumot PDFs.
"""
import html
import json
import os
import re
import time
import urllib.request
import urllib.parse

OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "data", "corpus", "open_texts")
UA = {"User-Agent": "DKP-Court-Corpus-Research/0.2 (legal dispute resolution research; contact: local)"}

# spec §4 priority list — wikisource page titles (verified against the site)
PRIORITY_LAWS = [
    # (page title, slug, register IsraelLawID hint or None)
    ("חוק בתי המשפט", "courts_law", "2000140"),
    ("תקנות שיפוט בתביעות קטנות (סדרי דין)", "small_claims_procedure_regs", None),
    ("חוק החוזים (חלק כללי)", "contracts_general", "2000292"),
    ("חוק החוזים (תרופות בשל הפרת חוזה)", "contracts_remedies", "2000293"),
    ("חוק הגנת הצרכן", "consumer_protection", None),
    ("חוק המכר", "sale_law", "2000390"),
    ("חוק השכירות והשאילה", "lease_law", None),
    ("חוק עשיית עושר ולא במשפט", "unjust_enrichment", "2001155"),
    ("חוק ההתיישנות", "limitation_law", None),
    ("פקודת הנזיקין", "civil_wrongs_ordinance", None),
    ("פקודת הראיות", "evidence_ordinance", "2000920"),
    ("חוק השליחות", "agency_law", None),
    ("חוק השומרים", "custodians_law", None),
    ("חוק חתימה אלקטרונית", "electronic_signature_law", None),
    ("חוק הגנת הפרטיות", "privacy_law", None),
    ("חוק ליישוב סכסוכים בדרך של פשרה (נוסח חדש), התשע\"ט-2018", "mediation_law", None),
    ("חוק הבוררות, התשכ\"ח-1968", "arbitration_law", None),
]


def fetch(url: str, retries: int = 3, backoff: float = 60.0):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=45) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            code = getattr(e, "code", None)
            if code == 404:
                return None
            if attempt == retries - 1:
                raise
            time.sleep(backoff * (attempt + 1))  # 429/5xx backoff
    return None


def extract_text(raw_html: str):
    m = re.search(r'<div class="mw-parser-output"(.*?)<div class="printfooter"',
                  raw_html, re.S)
    body = m.group(1) if m else raw_html
    body = re.sub(r'<(script|style)[^>]*>.*?</\1>', '', body, flags=re.S)
    body = re.sub(r'<!--.*?-->', '', body, flags=re.S)
    # section headings become markers; capture heading text first
    def repl_heading(mh):
        level = int(mh.group(1))
        inner = re.sub(r'<[^>]+>', '', mh.group(2)).strip()
        return f"\n\n§§§ H{level} {inner} §§§\n"
    body = re.sub(r'<h([234])[^>]*>(.*?)</h\1>', repl_heading, body, flags=re.S)
    text = re.sub(r'<[^>]+>', ' ', body)
    text = html.unescape(text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n\s*\n+', '\n\n', text)
    lines = [l.strip() for l in text.splitlines()]
    return "\n".join(l for l in lines if l)


def segment_sections(text: str):
    """Split into sections by the heading markers; sections keep their names."""
    sections = []
    current_name = "preamble"
    current = []
    for line in text.splitlines():
        m = re.match(r"§§§ H(\d) (.+?) §§§$", line.strip())
        if m:
            if any(current):
                sections.append((current_name, "\n".join(current).strip()))
            current_name = m.group(2).strip()
            current = []
        else:
            current.append(line)
    if any(current):
        sections.append((current_name, "\n".join(current).strip()))
    return sections


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    results = []
    for i, (title, slug, reg_hint) in enumerate(PRIORITY_LAWS):
        api_title = title.replace(" ", "_")
        url = ("https://he.wikisource.org/w/api.php?action=parse&format=json"
               "&prop=text&redirects=1&page=" + urllib.parse.quote(api_title, safe=""))
        txt_path = os.path.join(OUT_DIR, f"{slug}.txt")
        meta_path = os.path.join(OUT_DIR, f"{slug}.meta.json")
        if os.path.exists(txt_path) and os.path.exists(meta_path):
            results.append({"slug": slug, "status": "cached"})
            continue
        try:
            raw = fetch(url)
            if raw is None:
                results.append({"slug": slug, "status": "NOT_FOUND_404",
                                "url": url})
                continue
            import json as _json
            payload = _json.loads(raw)
            if "error" in payload:
                results.append({"slug": slug, "status": "API_ERROR",
                                "detail": payload["error"].get("info", "")})
                continue
            html_text = payload["parse"]["text"]["*"]
            text = extract_text(html_text)
            sections = segment_sections(text)
            import hashlib
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write(text)
            meta = {
                "slug": slug,
                "title": title,
                "register_hint": reg_hint,
                "source": "he.wikisource.org (open consolidated text)",
                "source_url": url,
                "verification": "OPEN_CONSOLIDATED_UNOFFICIAL",
                "fetched_at": time.strftime("%Y-%m-%d"),
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "chars": len(text),
                "sections": [{"name": n, "chars": len(t)} for n, t in sections],
                "warning": ("open community-maintained consolidated text; "
                             "NOT the official edition; verify every norm "
                             "against the official National Legislation "
                             "Database edition before operational use"),
            }
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
            results.append({"slug": slug, "status": "ok",
                            "chars": len(text), "sections": len(sections)})
            print(f"[{i+1}/{len(PRIORITY_LAWS)}] {slug}: {len(text)} chars, "
                  f"{len(sections)} sections")
        except Exception as e:
            results.append({"slug": slug, "status": f"ERROR {e}"})
            print(f"[{i+1}/{len(PRIORITY_LAWS)}] {slug}: ERROR {e}")
        time.sleep(25.0)  # rate limiting (403 Too Many Reqs observed on rapid requests)
    with open(os.path.join(OUT_DIR, "_fetch_report.json"), "w",
              encoding="utf-8") as f:
        json.dump({"fetched_at": time.strftime("%Y-%m-%d"), "results": results},
                  f, ensure_ascii=False, indent=2)
    print("\nSUMMARY:")
    for r in results:
        print(" ", r.get("status"), r["slug"],
              r.get("chars", ""))


if __name__ == "__main__":
    main()
