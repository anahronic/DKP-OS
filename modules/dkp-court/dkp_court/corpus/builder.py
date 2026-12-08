# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.corpus.builder — Legal Corpus Builder (ТЗ §6).

Pipeline: discover -> fetch -> normalise -> dedup -> verify -> index ->
version -> report.  Automatic update detection, integrity checks,
changelog, recovery and corpus completeness reporting (ТЗ §6.5).

Honesty invariant (ТЗ §6.5): the completeness report states exactly what
is and is not loaded; no claim of "all laws" or "all decisions" is ever
made without an objective completeness check.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

from .models import (DocType, LegalDocument, VerificationStatus,
                     register_entry_to_document)
from .store import CorpusStore

FETCH_DATE = date.today().isoformat()

# DKP OS: extractor used by FullTextLawSource when none is given —
# (path) -> (text, extractor_name).  The DKP OS host and the test suite set a
# sandboxed, cached one (pdf_layout); None — extract_pdf_text in-process.
DEFAULT_PDF_EXTRACTOR = None


# ---------------------------------------------------------------------------
# PDF text extraction
# ---------------------------------------------------------------------------

def extract_pdf_text(pdf_path: str) -> Tuple[str, str]:
    """Extract text: prefer poppler pdftotext, then PyMuPDF with line and
    column reconstruction (DKP OS), fall back to pypdf.

    Returns (text, extractor_name).  Original text is never modified; the
    extractor output is stored alongside the original PDF (ТЗ §6.4).

    DKP OS: in-process extraction is for trusted files only; DKP OS passes
    a sandboxed extractor to ``FullTextLawSource`` (``pdf_layout``).
    """
    import subprocess
    if shutil.which("pdftotext"):
        try:
            out = subprocess.run(["pdftotext", "-raw", pdf_path, "-"],
                                 capture_output=True, timeout=120, check=True)
            return out.stdout.decode("utf-8", errors="replace"), "pdftotext"
        except Exception:
            pass
    try:
        from .pdf_layout import extract_pymupdf
        return extract_pymupdf(pdf_path)
    except ImportError:
        pass
    try:
        from pypdf import PdfReader
        reader = PdfReader(pdf_path)
        pages = []
        for p in reader.pages:
            try:
                pages.append(p.extract_text() or "")
            except Exception:
                pages.append("")
        return "\n".join(pages), "pypdf"
    except Exception as e:  # pragma: no cover
        raise RuntimeError(f"PDF extraction failed for {pdf_path}: {e}")


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Article segmentation for Hebrew legislative texts
# ---------------------------------------------------------------------------

def segment_hebrew_articles(text: str) -> List[dict]:
    """Split a law text into (label, text) articles.

    v0.2.0 (ТЗ-002 §6): handles the ACTUAL layout of pdftotext -raw output
    of RTL Reshumot PDFs, where the article number appears at the END of
    the line in visual order ('... בית (א) .60'), and page-number lines
    contain only a number (pure page footers must NEVER be segmented as
    articles — the v0.1.0 bug that produced 'סעיף 256' page labels).

    Marker rules (conservative, both orders supported):
      * trailing: line ENDS with '.<digits>' (or '. <digits>') and carries
        other content before it;
      * leading: line starts with '<digits>.' followed by content;
      * lines consisting only of digits / page furniture are appended to
        the current article (kept in the text, never labelled).
    Non-matching leading text is kept under 'preamble' so no original
    character is lost.
    """
    import re
    articles: List[dict] = []
    preamble: List[str] = []
    current = None
    trailing = re.compile(r"\S\s*[.\u05c4]\s*(\d{1,3})\s*$")
    leading = re.compile(r"^\s*(\d{1,3})\s*[.\u05c4]\s+\S")
    pure_number = re.compile(r"^\d{1,4}\s*$")
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        m_tr = trailing.search(stripped)
        m_ld = leading.match(stripped)
        if m_tr and not pure_number.match(stripped):
            if current:
                articles.append(current)
            current = {"label": f"סעיף {m_tr.group(1)}",
                       "text": stripped}
        elif m_ld and not pure_number.match(stripped):
            if current:
                articles.append(current)
            current = {"label": f"סעיף {m_ld.group(1)}",
                       "text": stripped}
        elif current:
            current["text"] += "\n" + stripped
        else:
            preamble.append(stripped)
    if current:
        articles.append(current)
    if preamble and any(preamble):
        articles.insert(0, {"label": "preamble",
                            "text": "\n".join(preamble)})
    return articles


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

@dataclass
class IngestResult:
    added: int = 0
    updated: int = 0
    skipped_duplicates: int = 0
    errors: List[str] = field(default_factory=list)
    source: str = ""


class RegisterSource:
    """Official Knesset open-data register (mirror pipeline CSVs).

    Files: kns_israel_law.csv (law register incl. validity), kns_law.csv
    (all legislative documents), kns_israel_law_name.csv (name bindings),
    kns_israel_law_binding.csv (law-to-law bindings), kns_document_law.csv
    (document links).  Snapshot provenance is recorded per document.
    """

    SOURCE_URL = ("https://production.oknesset.org/pipelines/data/laws/"
                  "kns_israel_law/kns_israel_law.csv")

    def __init__(self, register_dir: str):
        self.register_dir = register_dir

    def _rows(self, name: str) -> List[dict]:
        path = os.path.join(self.register_dir, name)
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    def ingest(self, store: CorpusStore) -> IngestResult:
        res = IngestResult(source="knesset_register")
        rows = self._rows("kns_israel_law.csv")
        bindings = self._rows("kns_israel_law_binding.csv")
        replaced_by = {}
        for b in bindings:
            # IsraelLawReplacedID was replaced by IsraelLawID
            replaced_by.setdefault(b["IsraelLawReplacedID"], []).append(b["IsraelLawID"])
        for row in rows:
            row["_fetch_date"] = FETCH_DATE
            doc = register_entry_to_document(row)
            doc.references = [
                {"to_uid": f"IL-LAW-{r}", "ref_type": "replaces"}
                for r in replaced_by.get(row["IsraelLawID"], [])]
            if store.upsert_document(doc):
                res.added += 1
            else:
                res.skipped_duplicates += 1
        return res


class ProtocolSource:
    """DKP canonical protocol corpus with SHA256SUMS edition verification.

    Verifies each protocol file's SHA-256 against the canonical
    SHA256SUMS.txt (edition integrity, cf. DKP-1-JUSTICE-001 §15), records
    the canonical repository commit id, and stores the immutable protocol
    text in the corpus for traceability.
    """

    def __init__(self, protocols_dir: str, sha256sums_path: str,
                 repo_commit: str, repo_url: str,
                 release_tag: str = "2026-10-04"):
        self.dir = protocols_dir
        self.sums_path = sha256sums_path
        self.repo_commit = repo_commit
        self.repo_url = repo_url
        self.release = release_tag

    def _sums(self) -> Dict[str, str]:
        """Index the canonical SHA256SUMS.txt by basename (paths in the file
        are repo-relative like Dikenocracy/Protocols/L1_Core/X.md)."""
        import posixpath
        sums = {}
        if not os.path.exists(self.sums_path):
            return sums
        with open(self.sums_path, encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2:
                    sums[posixpath.basename(parts[1].strip())] = parts[0]
        return sums

    def ingest(self, store: CorpusStore) -> IngestResult:
        res = IngestResult(source="dikenocracy_protocols")
        sums = self._sums()
        if not sums:
            res.errors.append("SHA256SUMS.txt missing — protocols ingested "
                              "with UNVERIFIED status")
        for fn in sorted(os.listdir(self.dir)):
            if not fn.endswith(".md"):
                continue
            path = os.path.join(self.dir, fn)
            digest = file_sha256(path)
            expected = sums.get(fn)
            verified = expected is not None and digest == expected
            text = open(path, encoding="utf-8").read()
            uid = fn[:-3].replace("_", "-")
            # preserve canonical id from frontmatter when present
            for line in text.splitlines():
                if line.startswith("id:"):
                    uid = line.split('"')[1] if '"' in line else uid
                    break
            doc = LegalDocument(
                doc_uid=f"DKP-PROTOCOL-{uid}",
                doc_type=DocType.PROTOCOL,
                jurisdiction="DKP",
                title=fn[:-3],
                source_name="Dikenocracy canonical repository",
                source_url=f"{self.repo_url} (commit {self.repo_commit})",
                fetch_date=FETCH_DATE,
                validity_start="2025-12-10",  # Genesis Block #0
                validity_status="VALID",
                original_text=text,
                verification_status=(VerificationStatus.VERIFIED_OFFICIAL
                                     if verified else VerificationStatus.UNVERIFIED),
                usage_restrictions="published canonical protocol text",
                metadata={"repo_commit": self.repo_commit,
                          "release_tag": self.release,
                          "sha256_expected": expected,
                          "sha256_actual": digest,
                          "edition_verified": verified})
            if not verified:
                res.errors.append(f"edition verification failed for {fn}")
            if store.upsert_document(doc):
                res.added += 1
            else:
                res.skipped_duplicates += 1
        return res


class FullTextLawSource:
    """Full-text law documents (official PDFs) already downloaded into a
    local directory.  Naming convention: <slug>__ilid_<IsraelLawID>.pdf.

    Registers the immutable PDF (hash + stored file), extracts text with a
    recorded extractor, and segments articles.  The extracted text is
    explicitly a derived artefact; the original PDF is the source of truth.
    """
    def __init__(self, texts_dir: str, corpus_root: str, extractor=None):
        self.dir = texts_dir
        self.root = corpus_root
        # DKP OS: (path) -> (text, extractor_name); None — extract_pdf_text
        self.extractor = extractor

    def ingest(self, store: CorpusStore) -> IngestResult:
        res = IngestResult(source="knesset_law_fulltext")
        if not os.path.isdir(self.dir):
            res.errors.append(f"texts dir not found: {self.dir}")
            return res
        for fn in sorted(os.listdir(self.dir)):
            if not fn.endswith(".pdf"):
                continue
            path = os.path.join(self.dir, fn)
            stem = fn[:-4]
            try:
                _, _, ilid_part = stem.partition("__ilid_")
                ilid = ilid_part or stem
                register = store.get(f"IL-LAW-{ilid}")
                title = register.title if register else stem
                text, extractor = (self.extractor or DEFAULT_PDF_EXTRACTOR
                                   or extract_pdf_text)(path)
                stored = os.path.join(self.root, "files", fn)
                os.makedirs(os.path.dirname(stored), exist_ok=True)
                if not os.path.exists(stored):
                    shutil.copy2(path, stored)
                articles = segment_hebrew_articles(text)
                doc = LegalDocument(
                    doc_uid=f"IL-LAWTEXT-{ilid}",
                    doc_type=DocType.LAW,
                    jurisdiction="IL",
                    title=f"{title} (טקסט מלא)",
                    source_name="Knesset fs server (official Reshumot publication)",
                    source_url=f"https://fs.knesset.gov.il/ (see register entry IL-LAW-{ilid})",
                    fetch_date=FETCH_DATE,
                    validity_start=(register.validity_start if register else None),
                    validity_end=(register.validity_end if register else None),
                    validity_status=(register.validity_status if register else "UNKNOWN"),
                    original_text=text,
                    file_path=f"files/{fn}",
                    verification_status=VerificationStatus.VERIFIED_OFFICIAL,
                    usage_restrictions="official publication; public",
                    metadata={"register_uid": f"IL-LAW-{ilid}",
                              "extractor": extractor,
                              "file_sha256": file_sha256(stored)},
                    articles=articles)
                if store.upsert_document(doc):
                    res.added += 1
                else:
                    res.skipped_duplicates += 1
            except Exception as e:
                res.errors.append(f"{fn}: {e}")
        return res


class VerifiedFactsSource:
    """Hand-curated, source-cited legal facts (orders, limits, fees).

    Every fact carries its own sources and a verification status; the
    ingestion refuses facts without sources (accuracy discipline).
    """
    def __init__(self, facts_path: str):
        self.path = facts_path

    def ingest(self, store: CorpusStore) -> IngestResult:
        res = IngestResult(source="verified_facts")
        if not os.path.exists(self.path):
            res.errors.append(f"facts file not found: {self.path}")
            return res
        data = json.load(open(self.path, encoding="utf-8"))
        for fact in data.get("facts", []):
            if not fact.get("sources"):
                res.errors.append(f"fact {fact.get('fact_id')} rejected: no sources")
                continue
            doc = LegalDocument(
                doc_uid=f"FACT-{fact['fact_id']}",
                doc_type=fact.get("doc_type", DocType.GAZETTE_NOTICE),
                jurisdiction="IL",
                title=fact["title"],
                source_name="; ".join(s.get("name", s.get("url", "")) for s in fact["sources"]),
                source_url=fact["sources"][0].get("url", ""),
                fetch_date=FETCH_DATE,
                validity_start=fact.get("effective_from"),
                validity_end=fact.get("effective_to"),
                validity_status="VALID" if not fact.get("effective_to") else "SUPERSEDED",
                original_text=json.dumps(fact, ensure_ascii=False, sort_keys=True),
                verification_status=(
                    VerificationStatus.VERIFIED_OFFICIAL
                    if any(s.get("official") for s in fact["sources"])
                    else VerificationStatus.VERIFIED_SECONDARY),
                usage_restrictions="fact sheet; verify against official source before operational use",
                metadata=fact)
            store.upsert_document(doc)
            res.added += 1
        return res


class OpenConsolidatedTextSource:
    """Open consolidated law texts (e.g., he.wikisource.org exports fetched
    respectfully via scripts/fetch_open_texts.py, or user-supplied files).

    Files: <slug>.txt + <slug>.meta.json per document.  Status is
    OPEN_CONSOLIDATED_UNOFFICIAL: usable for research grounding and
    coverage, NEVER presented as the official edition (ТЗ-002 §3).
    """
    def __init__(self, texts_dir: str):
        self.dir = texts_dir

    def ingest(self, store: CorpusStore) -> IngestResult:
        res = IngestResult(source="open_consolidated_texts")
        if not os.path.isdir(self.dir):
            res.errors.append(f"dir not found: {self.dir}")
            return res
        for fn in sorted(os.listdir(self.dir)):
            if not fn.endswith(".meta.json"):
                continue
            slug = fn[:-len(".meta.json")]
            try:
                meta = json.load(open(os.path.join(self.dir, fn),
                                       encoding="utf-8"))
                text = open(os.path.join(self.dir, f"{slug}.txt"),
                            encoding="utf-8").read()
                import hashlib
                if hashlib.sha256(text.encode("utf-8")).hexdigest() != \
                        meta.get("sha256"):
                    res.errors.append(f"{slug}: hash mismatch — file changed "
                                      "after fetch metadata was written")
                    continue
                sections = [
                    {"label": s["name"], "text": t}
                    for s, t in _iter_sections(text)]
                reg_uid = None
                if meta.get("register_hint"):
                    reg_uid = f"IL-LAW-{meta['register_hint']}"
                references = ([{"to_uid": reg_uid, "ref_type": "open_text_of"}]
                              if reg_uid else [])
                doc = LegalDocument(
                    doc_uid=f"IL-OPENTEXT-{slug}",
                    doc_type=DocType.LAW,
                    jurisdiction="IL",
                    title=meta.get("title", slug),
                    source_name=meta.get("source", "open consolidated text"),
                    source_url=meta.get("source_url", ""),
                    fetch_date=meta.get("fetched_at", ""),
                    validity_status="OPEN_UNOFFICIAL_EDITION",
                    original_text=text,
                    verification_status="OPEN_CONSOLIDATED_UNOFFICIAL",
                    usage_restrictions="open community-maintained text; "
                                       "verify against the official edition "
                                       "before operational use",
                    metadata={"slug": slug,
                              "register_uid": reg_uid,
                              "sections": len(sections),
                              "warning": meta.get("warning", "")},
                    articles=sections,
                    references=references)
                store.upsert_document(doc)
                res.added += 1
            except Exception as e:
                res.errors.append(f"{slug}: {e}")
        return res


def _iter_sections(text: str):
    """Yield (name, body) from the §§§ H{level} name §§§ markers written by
    scripts/fetch_open_texts.py; the preamble is 'preamble'."""
    import re
    sections = []
    current_name = "preamble"
    current: List[str] = []
    for line in (text or "").splitlines():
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


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------

class CorpusBuilder:
    """Orchestrates sources into the store and produces honest reports."""

    def __init__(self, store: CorpusStore, corpus_root: str):
        self.store = store
        self.root = corpus_root
        self.sources: List = []

    def add_source(self, source) -> "CorpusBuilder":
        self.sources.append(source)
        return self

    def build(self) -> Dict:
        results = []
        with self.store.batch():        # DKP OS: one commit per build
            for src in self.sources:
                try:
                    results.append(src.ingest(self.store))
                except Exception as e:
                    results.append(IngestResult(source=type(src).__name__,
                                                errors=[str(e)]))
        report = self.completeness_report(results)
        self._save_report(report)
        return report

    def _save_report(self, report: dict) -> None:
        os.makedirs(self.root, exist_ok=True)
        with open(os.path.join(self.root, "corpus_report.json"), "w",
                  encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)

    def completeness_report(self, results: List[IngestResult]) -> dict:
        """ТЗ §6.5: report what is loaded, what is not, and how it was
        checked.  No completeness claims beyond verified counts."""
        import datetime
        stats = self.store.stats()
        decisions = self.store.db.execute(
            "SELECT COUNT(*) FROM documents WHERE doc_type='court_decision'"
        ).fetchone()[0]
        # DKP OS: the register origin comes from the provenance record of the
        # assembled corpus (acquisition.LegalDataStore.assemble), not from a
        # fixed text; without a record the origin is reported as unknown.
        provenance = self._provenance()
        register = provenance.get("register") or {}
        if register:
            snapshot = (f"{register.get('publisher', '')}; version "
                        f"{register.get('version', '')}, obtained "
                        f"{register.get('obtained_at', '')} "
                        f"({register.get('method', '')})")
            register_gap = ("Register reflects the source on "
                            f"{register.get('obtained_at', '')}; laws enacted "
                            "later are absent until the next update.")
        else:
            snapshot = "unknown: no provenance record for the register"
            register_gap = ("Register origin and date are unknown (no "
                            "provenance record); obtain the register through "
                            "the legal data store before operational use.")
        return {
            "generated_at": datetime.datetime.now(
                datetime.timezone.utc).isoformat(),
            "stats": stats,
            "loaded": [
                {"source": r.source, "added": r.added,
                 "updated": r.updated,
                 "duplicates": r.skipped_duplicates,
                 "errors": r.errors} for r in results],
            "provenance": provenance,
            "coverage_honesty": {
                "law_register_entries": stats.get("laws", 0),
                "register_snapshot": snapshot,
                "full_texts": stats.get("with_full_text", 0),
                "court_decisions": decisions,
                "known_gaps": [
                    "Court decisions corpus is NOT loaded in v0.1.0: the "
                    "Judicial Authority interfaces (gov.il dynamic collector, "
                    "Net HaMishpat) were not programmatically accessible "
                    "from this environment; no completeness claim is made.",
                    register_gap,
                    "Full texts are original publications; consolidated "
                    "versions require the National Legislation Database "
                    "(bot-protected for automated fetch in this environment).",
                ],
            },
        }

    def _provenance(self) -> dict:
        """Provenance of the assembled corpus by kind (register, protocols,
        texts) from ``provenance.json`` in the corpus root, if present."""
        try:
            with open(os.path.join(self.root, "provenance.json"),
                      encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        kinds = data.get("kinds") if isinstance(data, dict) else None
        return kinds if isinstance(kinds, dict) else {}
