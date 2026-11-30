import hashlib
import contextvars
import json
import os
import queue
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List
from urllib.parse import quote, urlparse

import fitz
from argon2 import PasswordHasher   # pip install argon2-cffi
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response

BASE = Path(os.environ.get("PDF_LIBRARY_BASE", "/pdf-library")).resolve()
ORIGINALS = BASE / "originals"
INBOX = BASE / "inbox"
TEXT_DIR = BASE / "extracted-text"
META = BASE / "metadata"
DB = META / "library.db"

# Backups: the app only schedules/monitors; docuvault_backup.py (same folder) does the work.
BACKUP_DIR = Path(os.environ.get("PDF_LIBRARY_BACKUP_DIR", str(BASE / "backups"))).resolve()
BACKUP_STATUS_FILE = BACKUP_DIR / "backup-status.json"
BACKUP_SCRIPT = Path(__file__).resolve().parent / "docuvault_backup.py"
BACKUP_INTERVAL_HOURS = float(os.environ.get("PDF_LIBRARY_BACKUP_INTERVAL_HOURS", "96") or 0)
OFFSITE_DIR = os.environ.get("PDF_LIBRARY_OFFSITE_DIR", "").strip()

# OCR (needs the Tesseract engine and language data installed in the container).
OCR_LANG = os.environ.get("PDF_LIBRARY_OCR_LANG", "eng")
OCR_DPI = int(os.environ.get("PDF_LIBRARY_OCR_DPI", "200"))
AUTO_OCR = os.environ.get("PDF_LIBRARY_AUTO_OCR", "0") == "1"
MIN_PAGE_CHARS = 25  # a page with fewer characters than this counts as "no extractable text"

MAX_UPLOAD_SIZE = 150 * 1024 * 1024
MAX_FILENAME_LENGTH = 255
MAX_TITLE_LENGTH = 500
MAX_CATEGORY_LENGTH = 100
MAX_TAGS_LENGTH = 1000
MAX_SEARCH_LENGTH = 500
PAGE_SIZE_MAX = 200
MAX_BATCH_FILES = 200        # files accepted by one /documents/batch-upload request
MAX_BATCH_IDS = 5000         # documents accepted by one /documents/batch action
MAX_SELECT_IDS = 5000        # ids returned by /documents?ids_only=1
DOC_TYPES = ["Book", "Paper", "Article", "Report", "Manual", "Notes", "Slides", "Other"]

for directory in (ORIGINALS, INBOX, TEXT_DIR, META):
    directory.mkdir(parents=True, exist_ok=True)

IMPORT_LOCK = threading.Lock()


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect():
    db = sqlite3.connect(DB, timeout=30.0, check_same_thread=False, factory=ClosingConnection)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout = 30000")
    db.execute("PRAGMA foreign_keys = ON")
    return db


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def guess_doc_type(pages: int) -> str:
    return "Book" if pages >= 150 else "Report" if pages >= 30 else "Article"


def initialize():
    with connect() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                title TEXT,
                pages INTEGER NOT NULL,
                size_bytes INTEGER DEFAULT 0,
                sha256 TEXT NOT NULL,
                text_path TEXT NOT NULL,
                category TEXT DEFAULT 'Uncategorized',
                tags TEXT DEFAULT '',
                favorite INTEGER DEFAULT 0,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(documents)").fetchall()}
        migrations = {
            "category": "ALTER TABLE documents ADD COLUMN category TEXT DEFAULT 'Uncategorized'",
            "tags": "ALTER TABLE documents ADD COLUMN tags TEXT DEFAULT ''",
            "favorite": "ALTER TABLE documents ADD COLUMN favorite INTEGER DEFAULT 0",
            "size_bytes": "ALTER TABLE documents ADD COLUMN size_bytes INTEGER DEFAULT 0",
            "added_at": "ALTER TABLE documents ADD COLUMN added_at TIMESTAMP",
            "author": "ALTER TABLE documents ADD COLUMN author TEXT",
            "doc_type": "ALTER TABLE documents ADD COLUMN doc_type TEXT DEFAULT ''",
            "text_chars": "ALTER TABLE documents ADD COLUMN text_chars INTEGER",
            "ocr_status": "ALTER TABLE documents ADD COLUMN ocr_status TEXT DEFAULT ''",
            "ocr_message": "ALTER TABLE documents ADD COLUMN ocr_message TEXT DEFAULT ''",
        }
        for column, statement in migrations.items():
            if column not in columns:
                db.execute(statement)

        for row in db.execute("SELECT id, stored_path FROM documents WHERE size_bytes = 0 OR size_bytes IS NULL").fetchall():
            p = Path(row["stored_path"])
            if p.is_file():
                db.execute("UPDATE documents SET size_bytes = ? WHERE id = ?", (p.stat().st_size, row["id"]))

        db.execute("UPDATE documents SET added_at = CURRENT_TIMESTAMP WHERE added_at IS NULL OR TRIM(added_at) = ''")
        db.execute("UPDATE documents SET category = 'Uncategorized' WHERE category IS NULL OR TRIM(category) = ''")
        db.execute("UPDATE documents SET tags = '' WHERE tags IS NULL")
        db.execute("UPDATE documents SET favorite = 0 WHERE favorite IS NULL")
        db.execute("UPDATE documents SET ocr_status = '' WHERE ocr_status IS NULL")
        db.execute("""UPDATE documents SET doc_type = CASE WHEN pages >= 150 THEN 'Book' WHEN pages >= 30 THEN 'Report' ELSE 'Article' END
                      WHERE doc_type IS NULL OR TRIM(doc_type) = ''""")

        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS page_search USING fts5(doc_id UNINDEXED, page_number UNINDEXED, content)")
        db.execute("""CREATE TABLE IF NOT EXISTS search_index_state (
                doc_id TEXT PRIMARY KEY, indexed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("""INSERT OR IGNORE INTO search_index_state (doc_id)
                      SELECT DISTINCT d.id FROM documents d WHERE EXISTS (SELECT 1 FROM page_search p WHERE p.doc_id = d.id)""")
        # Highlights, notes and bookmarks are searchable too.
        if "user_id" not in {r["name"] for r in db.execute("PRAGMA table_info(note_search)").fetchall()} and \
                db.execute("SELECT 1 FROM sqlite_master WHERE name = 'note_search'").fetchone():
            db.execute("DROP TABLE note_search")    # older layout without owners; maintain_annotations() rebuilds it per user
        db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS note_search
                      USING fts5(doc_id UNINDEXED, page_number UNINDEXED, kind UNINDEXED, ann_id UNINDEXED, user_id UNINDEXED, content)""")

        db.execute("CREATE INDEX IF NOT EXISTS idx_documents_added_at ON documents(added_at DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_documents_category ON documents(category)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_documents_sha256 ON documents(sha256)")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'annotations'").fetchone() and \
                "user_id" not in {r["name"] for r in db.execute("PRAGMA table_info(annotations)").fetchall()}:
            db.execute("ALTER TABLE annotations RENAME TO annotations_v1")      # one shared copy per document -> one per user
        db.execute("""
            CREATE TABLE IF NOT EXISTS annotations (
                doc_id TEXT NOT NULL,
                user_id TEXT NOT NULL DEFAULT '',
                data TEXT NOT NULL DEFAULT '[]',
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (doc_id, user_id),
                FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE
            )
        """)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'annotations_v1'").fetchone():
            db.execute("INSERT OR IGNORE INTO annotations (doc_id, user_id, data, updated_at) SELECT doc_id, '', data, updated_at FROM annotations_v1")
            db.execute("DROP TABLE annotations_v1")                              # '' = unowned; adopted by the first admin below
        db.execute("""CREATE TABLE IF NOT EXISTS saved_searches (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, query TEXT NOT NULL DEFAULT '',
                filters TEXT NOT NULL DEFAULT '{}', created_at INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS collections (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'collection', created_at INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS collection_items (
                collection_id TEXT NOT NULL, doc_id TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0,
                is_read INTEGER NOT NULL DEFAULT 0, added_at INTEGER NOT NULL,
                PRIMARY KEY (collection_id, doc_id),
                FOREIGN KEY(collection_id) REFERENCES collections(id) ON DELETE CASCADE,
                FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE)""")
        db.execute("""CREATE TABLE IF NOT EXISTS doc_links (
                id TEXT PRIMARY KEY, src_doc TEXT NOT NULL, src_page INTEGER NOT NULL DEFAULT 0,
                dst_doc TEXT NOT NULL, dst_page INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                FOREIGN KEY(src_doc) REFERENCES documents(id) ON DELETE CASCADE,
                FOREIGN KEY(dst_doc) REFERENCES documents(id) ON DELETE CASCADE)""")
        db.execute("""CREATE TABLE IF NOT EXISTS research_notes (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
                sources TEXT NOT NULL DEFAULT '[]', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, doc_id TEXT NOT NULL, status TEXT NOT NULL,
                done INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL, started_at INTEGER, finished_at INTEGER)""")
        db.execute("CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT)")
        # A restart interrupts any running OCR; queued jobs are re-queued by start_job_worker().
        db.execute("UPDATE jobs SET status='failed', message='Interrupted by a restart', finished_at=? WHERE status='running'", (now_ms(),))
        db.execute("UPDATE documents SET ocr_status='failed', ocr_message='Interrupted by a restart' WHERE ocr_status='running'")
        init_auth_tables(db)


# --------------------------------------------------------------------------- text, index and OCR helpers
def clean_filename(filename: str) -> str:
    name = Path(filename or "document.pdf").name
    name = "".join(c for c in name if c.isprintable() and c not in "\r\n")
    name = name.strip(" .")
    return (name or "document.pdf")[:MAX_FILENAME_LENGTH]


def clean_category(category: str) -> str:
    category = " ".join((category or "").split())
    category = "".join(c for c in category if c.isprintable())
    return (category or "Uncategorized")[:MAX_CATEGORY_LENGTH]


def clean_tags(tags: str) -> str:
    parts, seen = [], set()
    for tag in (tags or "").split(","):
        tag = "".join(c for c in " ".join(tag.split()) if c.isprintable())[:100]
        if tag and tag.casefold() not in seen:
            seen.add(tag.casefold())
            parts.append(tag)
    return ", ".join(parts)[:MAX_TAGS_LENGTH]


def clean_line(value, limit: int) -> str:
    return "".join(c for c in " ".join(str(value or "").split()) if c.isprintable())[:limit]


def clean_tag_list(value) -> list:
    """Annotation tags: lowercase, unique, no leading '#'."""
    raw = value.split(",") if isinstance(value, str) else (value if isinstance(value, list) else [])
    out = []
    for tag in raw:
        tag = clean_line(tag, 40).lstrip("#").strip().lower()
        if tag and tag not in out:
            out.append(tag)
    return out[:20]


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_text_file(path: Path, page_texts) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as output:
        for number, page_text in enumerate(page_texts, start=1):
            output.write(f"--- Page {number} ---\n{page_text}\n\n")
    os.replace(tmp, path)


def read_text_file_pages(path: Path) -> list:
    parts = re.split(r"^--- Page \d+ ---\n", path.read_text(encoding="utf-8", errors="replace"), flags=re.M)
    return [p[:-2] if p.endswith("\n\n") else p for p in parts[1:]]


def replace_page_index(db, doc_id: str, page_texts) -> None:
    db.execute("DELETE FROM page_search WHERE doc_id = ?", (doc_id,))
    for number, page_text in enumerate(page_texts, start=1):
        if page_text.strip():
            db.execute("INSERT INTO page_search (doc_id, page_number, content) VALUES (?, ?, ?)", (doc_id, number, page_text))
    db.execute("INSERT OR REPLACE INTO search_index_state (doc_id) VALUES (?)", (doc_id,))


def text_stats(page_texts) -> tuple:
    chars = sum(len(t.strip()) for t in page_texts)
    low = sum(1 for t in page_texts if len(t.strip()) < MIN_PAGE_CHARS)
    status = "needed" if page_texts and low / len(page_texts) >= 0.5 else "not_needed"
    return chars, status


def ocr_engine_available() -> bool:
    try:
        return bool(fitz.get_tessdata())
    except Exception:
        return False


class JobCancelled(Exception):
    pass


def extract_pdf_pages(path: Path, use_ocr: bool = False, progress=None):
    texts, ocr_pages = [], 0
    with fitz.open(path, filetype="pdf") as pdf:
        if pdf.is_encrypted:
            raise ValueError("Password-protected PDFs are not supported.")
        total = len(pdf)
        for index, page in enumerate(pdf):
            text = page.get_text("text") or ""
            if use_ocr and len(text.strip()) < MIN_PAGE_CHARS:
                textpage = page.get_textpage_ocr(language=OCR_LANG, dpi=OCR_DPI, full=True)
                ocr_text = page.get_text("text", textpage=textpage) or ""
                if len(ocr_text.strip()) > len(text.strip()):
                    text, ocr_pages = ocr_text, ocr_pages + 1
            texts.append(text)
            if progress:
                progress(index + 1, total)
    return texts, ocr_pages


# --------------------------------------------------------------------------- annotations: normalisation and search index
def normalize_annotations(items) -> list:
    out, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        item = dict(item)
        if not item.get("id") or item["id"] in seen:
            item["id"] = new_id()
        seen.add(item["id"])
        for key, limit in (("quote", 5000), ("before", 300), ("after", 300), ("text", 20000), ("title", 300)):
            if isinstance(item.get(key), str):
                item[key] = item[key][:limit]
        if "tags" in item:
            item["tags"] = clean_tag_list(item.get("tags"))
        item.setdefault("created", now_ms())
        out.append(item)
    return out


def annotation_index_rows(doc_id: str, items) -> list:
    rows = []
    for item in items:
        kind = {"note": "note", "textmark": "highlight", "bookmark": "bookmark"}.get(item.get("type"))
        if not kind:
            continue
        parts = [item.get("title"), item.get("quote"), item.get("text"), " ".join(item.get("tags") or [])]
        content = "\n".join(str(p) for p in parts if p)
        if content.strip():
            rows.append((doc_id, int(item.get("page") or 1), kind, item.get("id") or "", content))
    return rows


def reindex_annotations(db, doc_id: str, items, user_id: str) -> None:
    db.execute("DELETE FROM note_search WHERE doc_id = ? AND user_id = ?", (doc_id, user_id))
    db.executemany("INSERT INTO note_search (doc_id, page_number, kind, ann_id, user_id, content) VALUES (?, ?, ?, ?, ?, ?)",
                   [(d, p, k, a, user_id, c) for (d, p, k, a, c) in annotation_index_rows(doc_id, items)])


def maintain_annotations():
    """Give legacy annotations ids and (re)build the annotation search index once."""
    with connect() as db:
        for row in db.execute("SELECT doc_id, user_id, data FROM annotations").fetchall():
            try:
                items = json.loads(row["data"])
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(items, list) and any(isinstance(i, dict) and not i.get("id") for i in items):
                db.execute("UPDATE annotations SET data = ? WHERE doc_id = ? AND user_id = ?",
                           (json.dumps(normalize_annotations(items), ensure_ascii=False, separators=(",", ":")), row["doc_id"], row["user_id"]))
        flag = db.execute("SELECT value FROM app_meta WHERE key = 'note_index_v2'").fetchone()
        if not flag:
            db.execute("DELETE FROM note_search")
            for row in db.execute("SELECT doc_id, user_id, data FROM annotations").fetchall():
                try:
                    reindex_annotations(db, row["doc_id"], normalize_annotations(json.loads(row["data"])), row["user_id"])
                except (TypeError, json.JSONDecodeError):
                    continue
            db.execute("INSERT OR REPLACE INTO app_meta (key, value) VALUES ('note_index_v2', '1')")


def backfill_metadata():
    """Fill author / text statistics for documents created by older versions."""
    with connect() as db:
        stats = {r["doc_id"]: r for r in db.execute("""
            SELECT doc_id, SUM(LENGTH(TRIM(content))) AS chars,
                   SUM(CASE WHEN LENGTH(TRIM(content)) >= ? THEN 1 ELSE 0 END) AS good_pages
            FROM page_search GROUP BY doc_id""", (MIN_PAGE_CHARS,))}
        rows = db.execute("SELECT id, stored_path, pages, author, text_chars, ocr_status FROM documents "
                          "WHERE author IS NULL OR text_chars IS NULL").fetchall()
    for row in rows:
        author = row["author"]
        if author is None:
            author = ""
            try:
                if Path(row["stored_path"]).is_file():
                    with fitz.open(row["stored_path"], filetype="pdf") as pdf:
                        author = clean_line((pdf.metadata or {}).get("author"), 200)
            except Exception:
                pass
        chars, status = row["text_chars"], row["ocr_status"]
        if chars is None:
            s = stats.get(row["id"])
            chars = int(s["chars"] or 0) if s else 0
            good = int(s["good_pages"] or 0) if s else 0
            if status in ("", None):
                status = "needed" if row["pages"] and (row["pages"] - good) / row["pages"] >= 0.5 else "not_needed"
        with connect() as db:
            db.execute("UPDATE documents SET author = ?, text_chars = ?, ocr_status = ? WHERE id = ?", (author, chars, status, row["id"]))


def backfill_missing_search_index():
    """Index legacy PDFs in the background after startup; never block the web UI."""
    with connect() as db:
        pending = db.execute("""SELECT d.id, d.stored_path FROM documents d
                                LEFT JOIN search_index_state s ON s.doc_id = d.id
                                WHERE s.doc_id IS NULL ORDER BY d.added_at ASC""").fetchall()
    for row in pending:
        pdf_path = Path(row["stored_path"])
        try:
            if not pdf_path.is_file():
                continue
            texts, _ = extract_pdf_pages(pdf_path)
            chars, status = text_stats(texts)
            with connect() as db:
                replace_page_index(db, row["id"], texts)
                db.execute("UPDATE documents SET text_chars = ?, ocr_status = CASE WHEN ocr_status IN ('', 'not_needed', 'needed') "
                           "THEN ? ELSE ocr_status END WHERE id = ?", (chars, status, row["id"]))
        except Exception as exc:  # one damaged PDF must not stop the rest
            print(f"[search-index] Could not index document {row['id']}: {exc}")


# --------------------------------------------------------------------------- background jobs (OCR and re-indexing)
JOB_QUEUE: "queue.Queue[str]" = queue.Queue()


def enqueue_job(kind: str, doc_id: str) -> str:
    with connect() as db:
        existing = db.execute("SELECT id FROM jobs WHERE kind = ? AND doc_id = ? AND status IN ('queued', 'running')", (kind, doc_id)).fetchone()
        if existing:
            return existing["id"]
        job_id = new_id()
        db.execute("INSERT INTO jobs (id, kind, doc_id, status, message, created_at) VALUES (?, ?, ?, 'queued', 'Waiting in queue', ?)",
                   (job_id, kind, doc_id, now_ms()))
        if kind == "ocr":
            db.execute("UPDATE documents SET ocr_status = 'queued', ocr_message = '' WHERE id = ?", (doc_id,))
    JOB_QUEUE.put(job_id)
    return job_id


def update_job(job_id: str, **fields) -> None:
    keys = ", ".join(f"{k} = ?" for k in fields)
    with connect() as db:
        db.execute(f"UPDATE jobs SET {keys} WHERE id = ?", [*fields.values(), job_id])


def run_job(job_id: str) -> None:
    with connect() as db:
        job = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not job or job["status"] != "queued":
            return
        doc = db.execute("SELECT * FROM documents WHERE id = ?", (job["doc_id"],)).fetchone()
        db.execute("UPDATE jobs SET status = 'running', started_at = ?, message = 'Starting' WHERE id = ?", (now_ms(), job_id))
    kind = job["kind"]

    def fail(message: str):
        update_job(job_id, status="failed", message=message[:500], finished_at=now_ms())
        if kind == "ocr":
            with connect() as db:
                db.execute("UPDATE documents SET ocr_status = 'failed', ocr_message = ? WHERE id = ?", (message[:500], job["doc_id"]))

    if not doc:
        return fail("Document no longer exists")
    pdf_path, text_path = Path(doc["stored_path"]), Path(doc["text_path"])
    if not pdf_path.is_file():
        return fail("The PDF file is missing")
    if kind == "ocr":
        if not ocr_engine_available():
            return fail("OCR engine not installed. Install Tesseract (e.g. apt-get install tesseract-ocr) in the container.")
        with connect() as db:
            db.execute("UPDATE documents SET ocr_status = 'running' WHERE id = ?", (doc["id"],))

    def progress(done: int, total: int):
        with connect() as db:
            row = db.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row and row["status"] == "cancelled":
                raise JobCancelled()
            db.execute("UPDATE jobs SET done = ?, total = ?, message = ? WHERE id = ?",
                       (done, total, f"{'Recognising text on' if kind == 'ocr' else 'Reading'} page {done} of {total}", job_id))

    try:
        # Re-indexing an OCR'd document reuses the stored OCR text instead of throwing it away.
        if kind == "reindex" and doc["ocr_status"] == "done" and text_path.is_file():
            texts, ocr_pages = read_text_file_pages(text_path), 0
        else:
            texts, ocr_pages = extract_pdf_pages(pdf_path, use_ocr=(kind == "ocr"), progress=progress)
        chars, status = text_stats(texts)
        write_text_file(text_path, texts)  # the original PDF is never modified; text lives in extracted-text/
        with connect() as db:
            replace_page_index(db, doc["id"], texts)  # rebuild the full-text index for this document
            if kind == "ocr":
                if ocr_pages:
                    db.execute("UPDATE documents SET text_chars = ?, ocr_status = 'done', ocr_message = ? WHERE id = ?",
                               (chars, f"OCR added text to {ocr_pages} page(s)", doc["id"]))
                else:
                    db.execute("UPDATE documents SET text_chars = ?, ocr_status = 'failed', ocr_message = ? WHERE id = ?",
                               (chars, "OCR did not find any readable text", doc["id"]))
            else:
                db.execute("UPDATE documents SET text_chars = ?, ocr_status = CASE WHEN ocr_status = 'done' THEN 'done' ELSE ? END WHERE id = ?",
                           (chars, status, doc["id"]))
        message = f"OCR added text to {ocr_pages} page(s)" if kind == "ocr" else f"Re-indexed {len(texts)} page(s)"
        update_job(job_id, status="done" if (kind != "ocr" or ocr_pages) else "failed",
                   message=message if (kind != "ocr" or ocr_pages) else "OCR did not find any readable text", finished_at=now_ms())
    except JobCancelled:
        update_job(job_id, finished_at=now_ms(), message="Cancelled")
        if kind == "ocr":
            with connect() as db:
                db.execute("UPDATE documents SET ocr_status = 'needed', ocr_message = '' WHERE id = ?", (doc["id"],))
    except Exception as exc:
        fail(f"{type(exc).__name__}: {exc}")


def job_worker():
    while True:
        job_id = JOB_QUEUE.get()
        try:
            run_job(job_id)
        except Exception as exc:  # never let the worker die
            print(f"[jobs] {job_id} crashed: {exc}")


def start_job_worker():
    with connect() as db:
        queued = [r["id"] for r in db.execute("SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at")]
    for job_id in queued:
        JOB_QUEUE.put(job_id)
    threading.Thread(target=job_worker, name="docuvault-jobs", daemon=True).start()


# --------------------------------------------------------------------------- scheduled backups
BACKUP_LOCK = threading.Lock()
BACKUP_JOB = {"running": False, "kind": None, "started": None, "exit_code": None, "output": ""}


def read_backup_status() -> dict:
    try:
        return json.loads(BACKUP_STATUS_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _age_hours(entry):
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(entry["time_utc"])).total_seconds() / 3600
    except (KeyError, TypeError, ValueError):
        return None


def run_backup_script(kind: str, extra=None) -> None:
    if not BACKUP_LOCK.acquire(blocking=False):
        return
    try:
        BACKUP_JOB.update(running=True, kind=kind, started=now_ms(), exit_code=None, output="")
        if not BACKUP_SCRIPT.is_file():
            BACKUP_JOB.update(exit_code=127, output=f"{BACKUP_SCRIPT.name} was not found next to app.py")
            return
        proc = subprocess.run([sys.executable, str(BACKUP_SCRIPT), kind, *(extra or [])], capture_output=True, text=True,
                              timeout=12 * 3600, env=os.environ.copy())
        BACKUP_JOB.update(exit_code=proc.returncode, output=(proc.stdout + proc.stderr)[-4000:])
    except Exception as exc:
        BACKUP_JOB.update(exit_code=1, output=f"{type(exc).__name__}: {exc}")
    finally:
        BACKUP_JOB["running"] = False
        BACKUP_LOCK.release()


def start_backup_thread(kind: str, extra=None) -> bool:
    if BACKUP_LOCK.locked():
        return False
    threading.Thread(target=run_backup_script, args=(kind, extra), name=f"docuvault-{kind}", daemon=True).start()
    time.sleep(0.05)
    return True


def backup_scheduler():
    time.sleep(120)
    while True:
        try:
            if BACKUP_INTERVAL_HOURS > 0 and not BACKUP_LOCK.locked():
                status = read_backup_status()
                last, last_ok = status.get("last_backup"), status.get("last_successful_backup")
                age_ok, age_last = _age_hours(last_ok), _age_hours(last)
                failed_recently = last and not last.get("ok") and age_last is not None and age_last < 1  # retry failures hourly
                if (age_ok is None or age_ok >= BACKUP_INTERVAL_HOURS) and not failed_recently:
                    run_backup_script("backup")
        except Exception as exc:
            print(f"[backup-scheduler] {exc}")
        time.sleep(600)


def maintenance():
    try:
        maintain_annotations()
        backfill_metadata()
        backfill_missing_search_index()
    except Exception as exc:
        print(f"[maintenance] {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize()
    bootstrap_admin()
    start_job_worker()
    threading.Thread(target=maintenance, name="docuvault-maintenance", daemon=True).start()
    threading.Thread(target=backup_scheduler, name="docuvault-backup-scheduler", daemon=True).start()
    yield


# The interactive API docs would show readers the whole admin API surface, so they are switched off.
app = FastAPI(title="PDF Research Library", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


# --------------------------------------------------------------------------- authentication and access control
#
# Two roles:  admin  = everything.   reader = cannot change the shared library (browse, search, view, download), but keeps
# their own private highlights, notes, bookmarks, favourites, collections, research notes and saved searches.
# Enforcement is server-side and DEFAULT-DENY: the middleware below decides before any route runs, so a route
# added in future is admin-only until it is deliberately added to READER_GET.
SESSION_COOKIE = "docuvault_session"
SESSION_IDLE_DAYS = 14          # a session expires after this long without use
SESSION_MAX_DAYS = 60           # ...and can never live longer than this, however often it is used
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128       # Argon2 is deliberately slow; don't let anyone submit megabytes
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")
ROLES = ("admin", "reader")
COOKIE_SECURE_MODE = os.environ.get("DOCUVAULT_COOKIE_SECURE", "auto").strip().lower()   # auto | always | never
TRUSTED_ORIGINS = {o.strip().rstrip("/").lower() for o in os.environ.get("DOCUVAULT_TRUSTED_ORIGINS", "").split(",") if o.strip()}

_hasher = PasswordHasher()                                   # Argon2id with the library's recommended parameters
_DUMMY_HASH = _hasher.hash("docuvault-timing-dummy")         # verified when a username doesn't exist (no timing leak)

_ID = r"[A-Za-z0-9_-]+"
# The ONLY non-admin access: read-only GETs. Everything else (every POST/PUT/PATCH/DELETE, backups, health,
# OCR, jobs, user management, exports of the whole library...) requires the admin role.
READER_GET = [re.compile(p) for p in (
    r"/documents", r"/documents/titles", rf"/documents/{_ID}/(annotations|text|download|related|collections)",
    r"/facets", r"/search", r"/saved-searches", r"/notes", r"/notes/export", r"/research-notes",
    r"/collections", rf"/collections/{_ID}",
)]
# Personal data: every account (reader or admin) may create/change/delete ITS OWN. Handlers filter every query by me(),
# so another account's rows simply don't exist for the caller. (POST /documents/batch is here only for starring and
# collections; the handler itself refuses the library-changing actions unless the caller is an administrator.)
PERSONAL_WRITE = [(m, re.compile(p)) for m, p in (
    ("POST", rf"/documents/{_ID}/annotations"), ("PATCH", rf"/documents/{_ID}/annotations/{_ID}"), ("DELETE", rf"/documents/{_ID}/annotations/{_ID}"),
    ("POST", rf"/documents/{_ID}/favorite"), ("POST", r"/documents/batch"),
    ("POST", r"/saved-searches"), ("DELETE", r"/saved-searches/\d+"),
    ("POST", r"/research-notes"), ("PUT", rf"/research-notes/{_ID}"), ("DELETE", rf"/research-notes/{_ID}"),
    ("POST", r"/collections"), ("PATCH", rf"/collections/{_ID}"), ("DELETE", rf"/collections/{_ID}"), ("POST", rf"/collections/{_ID}/items"),
    ("PATCH", rf"/collections/{_ID}/items/{_ID}"), ("DELETE", rf"/collections/{_ID}/items/{_ID}"),
    ("POST", r"/links"), ("DELETE", rf"/links/{_ID}"),
)]
PUBLIC = {("GET", "/"), ("GET", "/health"), ("GET", "/auth/me"), ("POST", "/auth/login"), ("POST", "/auth/logout")}


def _set_aside_mismatched(db, table: str, needed: set) -> None:
    """If a table with this name exists but was made by something else (different columns), rename it out of
    the way instead of deleting or editing it, so nothing is lost and the correct table can be created."""
    cols = {r["name"] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}
    if cols and not needed <= cols:
        aside = f"{table}_legacy_{int(time.time())}"
        db.execute(f"ALTER TABLE {table} RENAME TO {aside}")
        print(f"[auth] An existing '{table}' table had a different layout (columns: {', '.join(sorted(cols))}). "
              f"It was renamed to '{aside}' and left untouched; a fresh '{table}' table was created.")


_uid_var: contextvars.ContextVar = contextvars.ContextVar("docuvault_uid", default="")
_role_var: contextvars.ContextVar = contextvars.ContextVar("docuvault_role", default="")
_UID_OK = re.compile(r"[0-9a-f]{32}")


def me() -> str:
    """The signed-in account for the request being handled. All personal data is read and written through this."""
    uid = _uid_var.get()
    if not _UID_OK.fullmatch(uid):
        raise HTTPException(401, "Please sign in.")
    return uid


def require_admin() -> None:
    if _role_var.get() != "admin":
        raise HTTPException(403, "This action needs an administrator account.")


def fav_expr(prefix: str = "") -> str:
    """SQL that is true when the signed-in account has starred the document (prefix is e.g. 'd.' or '')."""
    return f"EXISTS (SELECT 1 FROM user_favorites uf WHERE uf.doc_id = {prefix}id AND uf.user_id = '{me()}')"


def claim_legacy_data(db) -> None:
    """Data created before accounts existed has no owner. The oldest active administrator adopts it (once)."""
    admin = db.execute("SELECT id FROM users WHERE role = 'admin' AND disabled = 0 ORDER BY created_at, id LIMIT 1").fetchone()
    if not admin:
        return
    a = admin["id"]
    for table in ("saved_searches", "collections", "doc_links", "research_notes"):
        db.execute(f"UPDATE {table} SET user_id = ? WHERE user_id = ''", (a,))
    for row in db.execute("SELECT doc_id, data FROM annotations WHERE user_id = ''").fetchall():
        db.execute("UPDATE OR IGNORE annotations SET user_id = ? WHERE doc_id = ? AND user_id = ''", (a, row["doc_id"]))
        try:
            reindex_annotations(db, row["doc_id"], normalize_annotations(json.loads(row["data"])), a)
        except (TypeError, json.JSONDecodeError):
            pass
    db.execute("INSERT OR IGNORE INTO user_favorites (user_id, doc_id, created_at) SELECT ?, id, ? FROM documents WHERE favorite = 1", (a, now_ms()))
    db.execute("UPDATE documents SET favorite = 0 WHERE favorite = 1")


def init_auth_tables(db) -> None:
    db.execute("DROP INDEX IF EXISTS idx_sessions_user")
    _set_aside_mismatched(db, "sessions", {"token_hash", "user_id", "created_at", "last_seen_at", "expires_at", "ip", "user_agent"})
    _set_aside_mismatched(db, "users", {"id", "username", "password_hash", "role", "disabled", "created_at", "last_login_at", "password_changed_at"})
    db.execute("""CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('admin', 'reader')),
            disabled INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            last_login_at INTEGER,
            password_changed_at INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            last_seen_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL,
            ip TEXT NOT NULL DEFAULT '',
            user_agent TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE)""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS user_favorites (
            user_id TEXT NOT NULL, doc_id TEXT NOT NULL, created_at INTEGER NOT NULL,
            PRIMARY KEY (user_id, doc_id),
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(doc_id) REFERENCES documents(id) ON DELETE CASCADE)""")
    # Personal data carries an owner. '' = created before accounts existed (adopted by the first admin).
    for table in ("saved_searches", "collections", "doc_links", "research_notes"):
        if "user_id" not in {r["name"] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN user_id TEXT NOT NULL DEFAULT ''")
        db.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_user ON {table}(user_id)")
    claim_legacy_data(db)


# ----- users (plain functions: used by the web API and by docuvault_users.py) -----
def check_username(username: str) -> str:
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise ValueError("Usernames are 3–32 characters: letters, numbers, dot, dash or underscore.")
    return username


def check_password_rules(password: str, username: str = "") -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Passwords must be at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Passwords can be at most {MAX_PASSWORD_LENGTH} characters.")
    if username and password.casefold() == username.casefold():
        raise ValueError("The password must not be the same as the username.")


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def add_user(db, username: str, password: str, role: str) -> str:
    username = check_username(username)
    check_password_rules(password, username)
    if role not in ROLES:
        raise ValueError("Role must be admin or reader.")
    if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        raise ValueError("That username is already taken.")
    uid = uuid.uuid4().hex
    db.execute("INSERT INTO users (id, username, password_hash, role, created_at, password_changed_at) VALUES (?,?,?,?,?,?)",
               (uid, username, _hasher.hash(password), role, now_ms(), now_ms()))
    if role == "admin":
        claim_legacy_data(db)
    return uid


def set_user_password(db, uid: str, password: str, keep_session: str = "") -> None:
    row = db.execute("SELECT username FROM users WHERE id = ?", (uid,)).fetchone()
    if not row:
        raise ValueError("User not found.")
    check_password_rules(password, row["username"])
    db.execute("UPDATE users SET password_hash = ?, password_changed_at = ? WHERE id = ?", (_hasher.hash(password), now_ms(), uid))
    # A new password signs the account out everywhere (except, for a self-service change, this browser).
    db.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash <> ?", (uid, keep_session))


def other_active_admins(db, uid: str) -> int:
    return db.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND disabled=0 AND id <> ?", (uid,)).fetchone()[0]


def bootstrap_admin() -> None:
    """First start only: create the initial admin from DOCUVAULT_ADMIN_USER / DOCUVAULT_ADMIN_PASSWORD."""
    with connect() as db:
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return
        name, password = os.environ.get("DOCUVAULT_ADMIN_USER", "").strip(), os.environ.get("DOCUVAULT_ADMIN_PASSWORD", "")
        if name and password:
            try:
                add_user(db, name, password, "admin")
                print(f"[auth] Created the first administrator '{name}'. You can now remove DOCUVAULT_ADMIN_PASSWORD from the environment.")
            except ValueError as exc:
                print(f"[auth] Could not create the administrator from the environment: {exc}")
        else:
            print("[auth] WARNING: no user accounts exist, so nobody can sign in. Create the administrator with:\n"
                  "       python docuvault_users.py add admin --role admin")


# ----- sessions -----
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db, uid: str, ip: str, agent: str) -> str:
    token = secrets.token_urlsafe(32)
    now = now_ms()
    db.execute("INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at, ip, user_agent) VALUES (?,?,?,?,?,?,?)",
               (_token_hash(token), uid, now, now, now + SESSION_IDLE_DAYS * 86400000, ip[:64], agent[:200]))
    db.execute("DELETE FROM sessions WHERE expires_at < ? OR created_at < ?", (now, now - SESSION_MAX_DAYS * 86400000))
    return token


def load_session(token: str):
    """Return the signed-in user for a session cookie, or None. Extends the idle timeout (at most hourly)."""
    th, now = _token_hash(token), now_ms()
    with connect() as db:
        row = db.execute("""SELECT s.created_at, s.last_seen_at, s.expires_at, u.id, u.username, u.role, u.disabled
                            FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?""", (th,)).fetchone()
        if not row:
            return None
        if row["disabled"] or now > row["expires_at"] or now - row["created_at"] > SESSION_MAX_DAYS * 86400000:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (th,))
            return None
        if now - row["last_seen_at"] > 3600000:
            db.execute("UPDATE sessions SET last_seen_at = ?, expires_at = ? WHERE token_hash = ?",
                       (now, now + SESSION_IDLE_DAYS * 86400000, th))
    return {"id": row["id"], "username": row["username"], "role": row["role"], "token_hash": th}


def _cookie_secure(request: Request) -> bool:
    if COOKIE_SECURE_MODE == "always":
        return True
    if COOKIE_SECURE_MODE == "never":
        return False
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https"


def _set_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_IDLE_DAYS * 86400, httponly=True, samesite="strict",
                        secure=_cookie_secure(request), path="/")


# ----- login throttling (in memory; resets on restart) -----
_FAILS: dict = {}
_FAIL_LOCK = threading.Lock()
FAIL_WINDOW = 600  # seconds


def _fail_count(key) -> int:
    cutoff = time.time() - FAIL_WINDOW
    with _FAIL_LOCK:
        recent = [t for t in _FAILS.get(key, []) if t > cutoff]
        if recent:
            _FAILS[key] = recent
        else:
            _FAILS.pop(key, None)
        return len(recent)


def _login_blocked(ip: str, username: str) -> bool:
    # 5 wrong passwords from one address for one account, or 30 for one account from anywhere.
    return _fail_count((ip, username)) >= 5 or _fail_count(("*", username)) >= 30


def _record_failure(ip: str, username: str) -> None:
    now = time.time()
    with _FAIL_LOCK:
        for key in ((ip, username), ("*", username)):
            _FAILS.setdefault(key, []).append(now)
        if len(_FAILS) > 5000:   # never let junk usernames grow memory without bound
            _FAILS.clear()


def _clear_failures(ip: str, username: str) -> None:
    with _FAIL_LOCK:
        _FAILS.pop((ip, username), None)


# ----- the gate -----
def _origin_ok(request: Request) -> bool:
    """CSRF defence for state-changing requests (on top of SameSite=Strict cookies)."""
    origin = request.headers.get("origin")
    if origin:
        origin = origin.rstrip("/").lower()
        return origin in TRUSTED_ORIGINS or urlparse(origin).netloc == request.headers.get("host", "").lower()
    return request.headers.get("sec-fetch-site", "").lower() != "cross-site"


def _deny(status: int, detail: str, **extra) -> JSONResponse:
    return JSONResponse({"detail": detail, **extra}, status_code=status, headers={"Cache-Control": "no-store"})


@app.middleware("http")
async def access_control(request: Request, call_next):
    method, path = request.method.upper(), request.url.path
    if method not in ("GET", "HEAD") and not _origin_ok(request):
        return _deny(403, "Cross-site request blocked.")

    user = None
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        user = await run_in_threadpool(load_session, token)
    request.state.user = user
    _uid_var.set(user["id"] if user else "")
    _role_var.set(user["role"] if user else "")

    lookup = ("GET" if method == "HEAD" else method, path)
    if lookup in PUBLIC:
        pass
    elif user is None:
        return _deny(401, "Please sign in.")
    elif path == "/auth/password" and method == "POST":
        pass                                   # any signed-in user may change their own password
    elif user["role"] == "admin":
        pass
    elif method in ("GET", "HEAD") and any(p.fullmatch(path) for p in READER_GET):
        pass
    elif any(m == method and p.fullmatch(path) for m, p in PERSONAL_WRITE):
        pass
    else:
        return _deny(403, "This action needs an administrator account.")

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if path.startswith(("/auth/", "/users")):
        response.headers["Cache-Control"] = "no-store"
    return response


def public_user(row) -> dict:
    return {"id": row["id"], "username": row["username"], "role": row["role"]}


@app.post("/auth/login")
def auth_login(request: Request, response: Response, payload: dict = Body(...)):
    username, password = str(payload.get("username") or "").strip(), str(payload.get("password") or "")
    ip = request.client.host if request.client else ""
    if _login_blocked(ip, username.lower()):
        raise HTTPException(429, "Too many failed attempts. Wait a few minutes and try again.", headers={"Retry-After": "300"})
    with connect() as db:
        row = db.execute("SELECT id, username, role, password_hash, disabled FROM users WHERE username = ?", (username,)).fetchone() if len(password) <= MAX_PASSWORD_LENGTH else None
        ok = verify_password(row["password_hash"] if row else _DUMMY_HASH, password) and row is not None
        if not ok:
            _record_failure(ip, username.lower())
            raise HTTPException(401, "Incorrect username or password.")
        if row["disabled"]:
            raise HTTPException(403, "This account is disabled. Ask the administrator.")
        _clear_failures(ip, username.lower())
        if _hasher.check_needs_rehash(row["password_hash"]):
            db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (_hasher.hash(password), row["id"]))
        db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_ms(), row["id"]))
        token = create_session(db, row["id"], ip, request.headers.get("user-agent", ""))
    _set_cookie(request, response, token)
    return {"user": public_user(row)}


@app.post("/auth/logout")
def auth_logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"status": "signed out"}


@app.get("/auth/me")
def auth_me(request: Request):
    user = request.state.user
    if not user:
        with connect() as db:
            empty = db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None
        return _deny(401, "Not signed in.", setup_needed=empty)
    return {"user": {"id": user["id"], "username": user["username"], "role": user["role"]}}


@app.post("/auth/password")
def auth_change_password(request: Request, payload: dict = Body(...)):
    user = request.state.user
    current, new = str(payload.get("current_password") or ""), str(payload.get("new_password") or "")
    with connect() as db:
        row = db.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
        if len(current) > MAX_PASSWORD_LENGTH or not row or not verify_password(row["password_hash"], current):
            raise HTTPException(403, "Your current password is not correct.")
        try:
            set_user_password(db, user["id"], new, keep_session=user["token_hash"])
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    return {"status": "success"}


# ----- user management (admin only: not in READER_GET, so the gate rejects readers) -----
@app.get("/users")
def list_users():
    with connect() as db:
        rows = db.execute("""SELECT u.id, u.username, u.role, u.disabled, u.created_at, u.last_login_at,
                             (SELECT COUNT(*) FROM sessions s WHERE s.user_id = u.id AND s.expires_at > ?) AS sessions
                             FROM users u ORDER BY u.username COLLATE NOCASE""", (now_ms(),)).fetchall()
    return {"items": [dict(r) for r in rows]}


@app.post("/users")
def create_user(payload: dict = Body(...)):
    with connect() as db:
        try:
            uid = add_user(db, str(payload.get("username") or ""), str(payload.get("password") or ""), str(payload.get("role") or "reader"))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    return {"status": "success", "id": uid}


@app.patch("/users/{uid}")
def update_user(uid: str, request: Request, payload: dict = Body(...)):
    me = request.state.user
    with connect() as db:
        row = db.execute("SELECT id, username, role, disabled FROM users WHERE id = ?", (uid,)).fetchone()
        if not row:
            raise HTTPException(404, "User not found.")
        role = payload.get("role", row["role"])
        disabled = 1 if payload.get("disabled", bool(row["disabled"])) else 0
        if role not in ROLES:
            raise HTTPException(400, "Role must be admin or reader.")
        loses_admin = row["role"] == "admin" and not row["disabled"] and (role != "admin" or disabled)
        if loses_admin and other_active_admins(db, uid) == 0:
            raise HTTPException(400, "There must always be at least one active administrator.")
        if uid == me["id"] and (role != row["role"] or disabled):
            raise HTTPException(400, "You can't change your own role or disable your own account.")
        db.execute("UPDATE users SET role = ?, disabled = ? WHERE id = ?", (role, disabled, uid))
        if role != row["role"] or disabled != row["disabled"]:
            db.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
        if payload.get("password"):
            try:
                set_user_password(db, uid, str(payload["password"]))
            except ValueError as exc:
                raise HTTPException(400, str(exc))
    return {"status": "success"}


@app.delete("/users/{uid}")
def delete_user(uid: str, request: Request):
    with connect() as db:
        row = db.execute("SELECT id, role, disabled FROM users WHERE id = ?", (uid,)).fetchone()
        if not row:
            raise HTTPException(404, "User not found.")
        if uid == request.state.user["id"]:
            raise HTTPException(400, "You can't delete your own account.")
        if row["role"] == "admin" and not row["disabled"] and other_active_admins(db, uid) == 0:
            raise HTTPException(400, "There must always be at least one active administrator.")
        for table in ("annotations", "saved_searches", "collections", "doc_links", "research_notes"):
            db.execute(f"DELETE FROM {table} WHERE user_id = ?", (uid,))      # collections cascade to their items
        db.execute("DELETE FROM note_search WHERE user_id = ?", (uid,))
        db.execute("DELETE FROM users WHERE id = ?", (uid,))   # sessions and favourites cascade
    return {"status": "success"}




def process_pdf(path: Path, filename: str, category: str = "Uncategorized", tags: str = "", doc_type: str = ""):
    filename = clean_filename(filename)
    category = clean_category(category)
    tags = clean_tags(tags)
    doc_type = clean_line(doc_type, 40)

    with IMPORT_LOCK:
        digest = hash_file(path)
        with connect() as db:
            existing = db.execute("SELECT id, title FROM documents WHERE sha256 = ? LIMIT 1", (digest,)).fetchone()
        if existing:
            path.unlink(missing_ok=True)
            return {"id": existing["id"], "filename": filename, "title": existing["title"], "duplicate": True}

        doc_id = uuid.uuid4().hex
        destination = ORIGINALS / f"{doc_id}.pdf"
        text_path = TEXT_DIR / f"{doc_id}.txt"
        try:
            file_size = path.stat().st_size
            with fitz.open(path, filetype="pdf") as pdf:
                if pdf.is_encrypted:
                    raise ValueError("Password-protected PDFs are not supported.")
                page_count = len(pdf)
                metadata = pdf.metadata or {}
                title = (" ".join((metadata.get("title") or "").split()) or Path(filename).stem)[:MAX_TITLE_LENGTH]
                author = clean_line(metadata.get("author"), 200)
                page_texts = [page.get_text("text") or "" for page in pdf]
            if page_count == 0:
                raise ValueError("This PDF contains no pages.")
            if not doc_type or doc_type.lower() == "auto":
                doc_type = guess_doc_type(page_count)
            chars, ocr_status = text_stats(page_texts)

            path.replace(destination)
            write_text_file(text_path, page_texts)
            with connect() as db:
                db.execute("""INSERT INTO documents
                    (id, filename, stored_path, title, pages, size_bytes, sha256, text_path, category, tags,
                     author, doc_type, text_chars, ocr_status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (doc_id, filename, str(destination), title, page_count, file_size, digest, str(text_path),
                            category, tags, author, doc_type, chars, ocr_status))
                replace_page_index(db, doc_id, page_texts)
            if ocr_status == "needed" and AUTO_OCR and ocr_engine_available():
                enqueue_job("ocr", doc_id)
            return {"id": doc_id, "filename": filename, "title": title, "author": author, "pages": page_count,
                    "category": category, "tags": tags, "doc_type": doc_type, "ocr_status": ocr_status, "duplicate": False}
        except Exception:
            try:
                with connect() as db:
                    db.execute("DELETE FROM page_search WHERE doc_id = ?", (doc_id,))
                    db.execute("DELETE FROM search_index_state WHERE doc_id = ?", (doc_id,))
                    db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            except sqlite3.Error:
                pass
            destination.unlink(missing_ok=True)
            text_path.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            raise


@app.get("/health")
def health():
    return {"status": "ok", "application": "PDF Research Library"}


@app.get("/", response_class=HTMLResponse)
def home():
    configured_frontend = os.environ.get("PDF_LIBRARY_FRONTEND")
    candidates = [Path(configured_frontend)] if configured_frontend else []
    candidates.extend([
        Path(__file__).resolve().parent / "index.html",
        Path(__file__).resolve().parent / "templates" / "index.html",
        BASE / "templates" / "index.html",
    ])
    for frontend_path in candidates:
        try:
            if frontend_path.resolve().is_file():
                return HTMLResponse(frontend_path.resolve().read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})
        except OSError:
            continue
    return HTMLResponse("<!doctype html><title>DocuVault</title><body style='font:16px system-ui;padding:40px'>"
                        "<h1>DocuVault</h1><p>index.html was not found next to app.py. Copy it there (or set "
                        "<code>PDF_LIBRARY_FRONTEND</code>) and reload.</p></body>", status_code=500)


async def spool_upload(file: UploadFile) -> Path:
    """Stream an upload into inbox/ in 1 MiB chunks, enforcing the size limit. The caller owns the returned temp file."""
    temp_path = INBOX / f"{uuid.uuid4().hex}.upload"
    size = 0
    try:
        with temp_path.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_SIZE:
                    raise HTTPException(413, "Maximum upload size is 150 MB.")
                output.write(chunk)
        if size == 0:
            raise HTTPException(400, "The uploaded file is empty.")
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return temp_path


@app.post("/documents/upload")
async def upload_pdf(file: UploadFile = File(...), category: str = Form("Uncategorized"), tags: str = Form(""),
                     doc_type: str = Form("")):
    filename = clean_filename(file.filename or "document.pdf")
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(400, "Please upload a PDF file.")
    temp_path = None
    try:
        temp_path = await spool_upload(file)
        return await run_in_threadpool(lambda: process_pdf(temp_path, filename, category, tags, doc_type))
    except HTTPException:
        if temp_path:
            temp_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        if temp_path:
            temp_path.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not process PDF: {exc}") from exc
    finally:
        await file.close()


@app.post("/documents/batch-upload")
async def batch_upload_pdfs(files: List[UploadFile] = File(...), category: str = Form("Uncategorized"),
                            tags: str = Form(""), doc_type: str = Form("")):
    """Import several PDFs in ONE multipart request. Files are processed one after another (imports are serialised by
    IMPORT_LOCK anyway), and one bad file never stops the rest: every file gets its own result entry."""
    if not files:
        raise HTTPException(400, "Choose at least one PDF file.")
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(413, f"Send at most {MAX_BATCH_FILES} files per request.")
    results = []
    for file in files:
        filename = clean_filename(file.filename or "document.pdf")
        entry = {"filename": filename}
        temp_path = None
        try:
            if not filename.lower().endswith(".pdf"):
                raise HTTPException(400, "Please upload a PDF file.")
            temp_path = await spool_upload(file)
            result = await run_in_threadpool(process_pdf, temp_path, filename, category, tags, doc_type)
            entry.update(result)
            entry["status"] = "duplicate" if result.get("duplicate") else "imported"
        except HTTPException as exc:
            entry.update(status="failed", error=str(exc.detail))
            if temp_path:
                temp_path.unlink(missing_ok=True)
        except Exception as exc:
            entry.update(status="failed", error=f"Could not process PDF: {exc}")
            if temp_path:
                temp_path.unlink(missing_ok=True)
        finally:
            await file.close()
        results.append(entry)
    summary = Counter(r["status"] for r in results)
    return {"results": results, "summary": {"imported": summary["imported"], "duplicates": summary["duplicate"],
                                            "failed": summary["failed"]}}


@app.post("/documents/check-duplicates")
def check_duplicates(payload: dict = Body(...)):
    """Lets the browser warn before uploading a file whose SHA-256 is already in the library."""
    hashes = [str(h.get("sha256", "")).lower() for h in payload.get("files", []) if isinstance(h, dict)][:500]
    if not hashes:
        return {"duplicates": []}
    with connect() as db:
        marks = ",".join("?" * len(hashes))
        rows = db.execute(f"SELECT id, title, filename, sha256, added_at FROM documents WHERE sha256 IN ({marks})", hashes).fetchall()
    return {"duplicates": [dict(r) for r in rows]}


# --------------------------------------------------------------------------- filters shared by library list and search
def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


PREFIX_COLUMNS = {"category": "category", "tag": "tags", "author": "author", "type": "doc_type"}


def doc_where(f: dict, alias: str = "d"):
    p = f"{alias}." if alias else ""
    clauses, params = [], []

    def like(column, value, negate=False):
        clauses.append(f"COALESCE({p}{column}, '') {'NOT LIKE' if negate else 'LIKE'} ? ESCAPE '\\'")
        params.append(f"%{escape_like(value)}%")

    if f.get("category"):
        clauses.append(f"{p}category = ?"); params.append(f["category"])
    if f.get("doc_type"):
        clauses.append(f"{p}doc_type = ?"); params.append(f["doc_type"])
    if f.get("author"):
        like("author", f["author"])
    if f.get("tag"):
        like("tags", f["tag"])
    if f.get("exact_tag"):  # whole-tag match (the Tags view), unlike "tag" which matches substrings
        clauses.append(f"(',' || REPLACE(REPLACE(COALESCE({p}tags, ''), ', ', ','), ' ,', ',') || ',') LIKE ? ESCAPE '\\'")
        params.append(f"%,{escape_like(str(f['exact_tag']).strip())},%")
    if f.get("text"):  # library filter box: every word must appear in title, filename, author or tags
        for word in str(f["text"]).split()[:8]:
            clauses.append(f"(COALESCE({p}title, '') || ' ' || COALESCE({p}filename, '') || ' ' || COALESCE({p}author, '')"
                           f" || ' ' || COALESCE({p}tags, '')) LIKE ? ESCAPE '\\'")
            params.append(f"%{escape_like(word)}%")
    if str(f.get("favorite", "")) == "1":
        clauses.append(fav_expr(p))
    if f.get("min_pages") is not None:
        clauses.append(f"{p}pages >= ?"); params.append(f["min_pages"])
    if f.get("max_pages") is not None:
        clauses.append(f"{p}pages <= ?"); params.append(f["max_pages"])
    if f.get("date_from"):
        clauses.append(f"DATE({p}added_at) >= DATE(?)"); params.append(f["date_from"])
    if f.get("date_to"):
        clauses.append(f"DATE({p}added_at) <= DATE(?)"); params.append(f["date_to"])
    if f.get("ocr") == "missing":
        clauses.append(f"{p}ocr_status IN ('needed', 'failed')")
    elif f.get("ocr"):
        clauses.append(f"{p}ocr_status = ?"); params.append(f["ocr"])
    if f.get("doc_id"):
        clauses.append(f"{p}id = ?"); params.append(f["doc_id"])
    for field, value, negate in f.get("prefix", []):
        like(PREFIX_COLUMNS[field], value, negate)
    return clauses, params


def doc_columns() -> str:
    return ("id, filename, title, author, doc_type, pages, size_bytes, category, tags, " + fav_expr("") +
            " AS favorite, added_at, text_chars, ocr_status, ocr_message")


@app.get("/documents")
def list_documents(
    limit: int = Query(25, ge=1, le=PAGE_SIZE_MAX),
    offset: int = Query(0, ge=0),
    category: str = Query(""), tag: str = Query(""), exact_tag: str = Query(""), favorite: str = Query(""),
    author: str = Query(""), doc_type: str = Query(""), ocr: str = Query(""),
    q: str = Query("", max_length=MAX_SEARCH_LENGTH),
    min_pages: int = Query(None), max_pages: int = Query(None),
    date_from: str = Query(""), date_to: str = Query(""), sort: str = Query("newest"),
    ids_only: int = Query(0),
):
    """One page of documents (limit/offset) plus the total number of matches for the current filters.
    ocr=missing means "no text layer" (needed or failed). ids_only=1 returns just the matching ids so the browser can
    select "everything that matches" for a batch action without downloading the whole library."""
    clauses, params = doc_where({"category": category, "tag": tag, "exact_tag": exact_tag, "favorite": favorite, "author": author,
                                 "doc_type": doc_type, "ocr": ocr, "text": q, "min_pages": min_pages, "max_pages": max_pages,
                                 "date_from": date_from, "date_to": date_to}, alias="")
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    order_sql = {"newest": "added_at DESC", "oldest": "added_at ASC", "title": "title COLLATE NOCASE ASC",
                 "pages": "pages DESC", "size": "size_bytes DESC"}.get(sort, "added_at DESC") + ", id ASC"  # id keeps paging stable
    with connect() as db:
        total = db.execute(f"SELECT COUNT(*) AS total FROM documents {where_sql}", params).fetchone()["total"]
        if ids_only:
            ids = [r["id"] for r in db.execute(f"SELECT id FROM documents {where_sql} ORDER BY {order_sql} LIMIT ?",
                                               params + [MAX_SELECT_IDS]).fetchall()]
            return {"ids": ids, "total": total, "truncated": total > len(ids)}
        categories = [r["category"] for r in db.execute("SELECT DISTINCT category FROM documents ORDER BY category").fetchall()]
        rows = db.execute(f"SELECT {doc_columns()} FROM documents {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                          params + [limit, offset]).fetchall()
    return {"items": [dict(r) for r in rows], "total": total, "categories": categories,
            "offset": offset, "limit": limit, "has_more": offset + len(rows) < total}


@app.get("/documents/titles")
def document_titles():
    """Id and title of every document (a few dozen bytes each) for pickers such as research-note sources and links."""
    with connect() as db:
        rows = db.execute("SELECT id, COALESCE(NULLIF(TRIM(title), ''), filename) AS title FROM documents "
                          "ORDER BY title COLLATE NOCASE, id").fetchall()
    return {"items": [dict(r) for r in rows]}


@app.get("/facets")
def facets():
    """Values for the filter drop-downs."""
    with connect() as db:
        rows = db.execute("SELECT author, doc_type, category, tags, pages, added_at, ocr_status, " + fav_expr("") + " AS favorite FROM documents").fetchall()
    authors = Counter(r["author"] for r in rows if r["author"])
    types = Counter(r["doc_type"] for r in rows if r["doc_type"])
    cats = Counter(r["category"] for r in rows if r["category"])
    tags = Counter(t.strip() for r in rows for t in (r["tags"] or "").split(",") if t.strip())
    pages = [r["pages"] for r in rows if r["pages"]]
    dates = [str(r["added_at"])[:10] for r in rows if r["added_at"]]
    as_list = lambda c: [{"value": k, "count": v} for k, v in sorted(c.items(), key=lambda kv: kv[0].casefold())]
    return {"authors": as_list(authors), "doc_types": sorted(set(DOC_TYPES) | set(types)), "doc_type_counts": dict(types),
            "categories": as_list(cats), "tags": as_list(tags),
            "pages": {"min": min(pages) if pages else 0, "max": max(pages) if pages else 0},
            "dates": {"min": min(dates) if dates else "", "max": max(dates) if dates else ""},
            "needs_ocr": sum(1 for r in rows if r["ocr_status"] in ("needed", "failed")),
            "totals": {"documents": len(rows), "favorites": sum(1 for r in rows if r["favorite"]), "pages": sum(pages)}}


@app.patch("/documents/{doc_id}/metadata")
def update_metadata(doc_id: str, payload: dict = Body(...)):
    fields, params = [], []
    if "title" in payload:
        title = clean_line(payload["title"], MAX_TITLE_LENGTH)
        if not title:
            raise HTTPException(400, "Title cannot be empty.")
        fields.append("title = ?"); params.append(title)
    if "author" in payload:
        fields.append("author = ?"); params.append(clean_line(payload["author"], 200))
    if "category" in payload:
        fields.append("category = ?"); params.append(clean_category(payload["category"]))
    if "tags" in payload:
        fields.append("tags = ?"); params.append(clean_tags(payload["tags"] if isinstance(payload["tags"], str) else ", ".join(payload["tags"])))
    if "doc_type" in payload:
        fields.append("doc_type = ?"); params.append(clean_line(payload["doc_type"], 40) or "Other")
    if not fields:
        raise HTTPException(400, "Nothing to update.")
    with connect() as db:
        if not db.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,)).fetchone():
            raise HTTPException(404, "Document not found.")
        db.execute(f"UPDATE documents SET {', '.join(fields)} WHERE id = ?", params + [doc_id])
        row = db.execute(f"SELECT {doc_columns()} FROM documents WHERE id = ?", (doc_id,)).fetchone()
    return dict(row)


# --------------------------------------------------------------------------- batch actions on several documents
def chunked(items: list, size: int = 400):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def tag_names(value) -> list:
    raw = value if isinstance(value, str) else ", ".join(str(t) for t in value) if isinstance(value, list) else ""
    return [t for t in clean_tags(raw.replace("#", "")).split(", ") if t]


@app.post("/documents/batch")
def batch_documents(payload: dict = Body(...)):
    """Apply one action to many documents at once.
    action: delete | favorite | set_category | add_tags | remove_tags | add_to_collection"""
    action = str(payload.get("action") or "")
    raw_ids = payload.get("ids")
    if not isinstance(raw_ids, list):
        raise HTTPException(400, "ids must be a list of document ids.")
    requested = list(dict.fromkeys(str(i) for i in raw_ids if i))
    if not requested:
        raise HTTPException(400, "Select at least one document.")
    if len(requested) > MAX_BATCH_IDS:
        raise HTTPException(413, f"Select at most {MAX_BATCH_IDS} documents per batch action.")
    if action not in ("delete", "favorite", "set_category", "add_tags", "remove_tags", "add_to_collection"):
        raise HTTPException(400, "Unknown batch action.")
    if action not in ("favorite", "add_to_collection"):
        require_admin()      # these change the shared library; favourites and collections are personal

    with connect() as db:
        found = set()
        for chunk in chunked(requested):
            found.update(r["id"] for r in db.execute(f"SELECT id FROM documents WHERE id IN ({','.join('?' * len(chunk))})", chunk))
    ids = [i for i in requested if i in found]
    result = {"action": action, "affected": 0, "skipped": len(requested) - len(ids)}
    if not ids:
        return result

    if action == "delete":
        for chunk in chunked(ids, 200):
            delete_documents(chunk)
        result["affected"] = len(ids)
    elif action == "favorite":
        flag = 1 if payload.get("value", True) else 0
        with connect() as db:
            for chunk in chunked(ids):
                if flag:
                    db.executemany("INSERT OR IGNORE INTO user_favorites (user_id, doc_id, created_at) VALUES (?, ?, ?)", [(me(), i, now_ms()) for i in chunk])
                else:
                    db.execute(f"DELETE FROM user_favorites WHERE user_id = ? AND doc_id IN ({','.join('?' * len(chunk))})", [me(), *chunk])
        result["affected"] = len(ids)
    elif action == "set_category":
        if not clean_line(payload.get("category"), MAX_CATEGORY_LENGTH):
            raise HTTPException(400, "Enter a category name.")
        category = clean_category(payload.get("category"))
        with connect() as db:
            for chunk in chunked(ids):
                db.execute(f"UPDATE documents SET category = ? WHERE id IN ({','.join('?' * len(chunk))})", [category, *chunk])
        result["affected"], result["category"] = len(ids), category
    elif action in ("add_tags", "remove_tags"):
        names = tag_names(payload.get("tags"))
        if not names:
            raise HTTPException(400, "Enter at least one tag.")
        drop = {n.casefold() for n in names}
        with connect() as db:
            for chunk in chunked(ids):
                for row in db.execute(f"SELECT id, tags FROM documents WHERE id IN ({','.join('?' * len(chunk))})", chunk).fetchall():
                    current = [t.strip() for t in (row["tags"] or "").split(",") if t.strip()]
                    wanted = clean_tags(", ".join(current + names)) if action == "add_tags" \
                        else clean_tags(", ".join(t for t in current if t.casefold() not in drop))
                    if wanted != (row["tags"] or ""):
                        db.execute("UPDATE documents SET tags = ? WHERE id = ?", (wanted, row["id"]))
                        result["affected"] += 1
    elif action == "add_to_collection":
        cid = str(payload.get("collection_id") or "")
        with connect() as db:
            own_collection(db, cid)
            position = db.execute("SELECT COALESCE(MAX(position), -1) + 1 AS p FROM collection_items WHERE collection_id = ?", (cid,)).fetchone()["p"]
            for doc_id in ids:  # keep the order the documents were selected in
                cur = db.execute("INSERT OR IGNORE INTO collection_items (collection_id, doc_id, position, added_at) VALUES (?, ?, ?, ?)",
                                 (cid, doc_id, position, now_ms()))
                if cur.rowcount:
                    position += 1
                    result["affected"] += 1
        result["collection_id"] = cid
    return result


# --------------------------------------------------------------------------- tag management (rename and merge)
@app.post("/tags/rename")
def rename_tags(payload: dict = Body(...)):
    """Rename a tag everywhere, or merge several tags into one: {"from": "sec", "to": "security"} or
    {"sources": ["sec", "secuirty"], "to": "security"}. Matching ignores upper/lower case. A document that already has the
    target tag simply ends up with it once."""
    sources = payload.get("sources") if isinstance(payload.get("sources"), list) else [payload.get("from")]
    sources = [s for s in (clean_line(x, 100).lstrip("#").strip() for x in sources) if s]
    target = clean_line(payload.get("to"), 100).lstrip("#").strip()
    if not sources:
        raise HTTPException(400, "Choose the tag to rename.")
    if not target or "," in target:
        raise HTTPException(400, "A tag name cannot be empty or contain commas.")
    wanted = {s.casefold() for s in sources}
    updated = 0
    with connect() as db:
        for row in db.execute("SELECT id, tags FROM documents WHERE tags IS NOT NULL AND TRIM(tags) != ''").fetchall():
            current = [t.strip() for t in row["tags"].split(",") if t.strip()]
            if not any(t.casefold() in wanted for t in current):
                continue
            replaced, placed = [], False
            for t in current:
                if t.casefold() in wanted:
                    if not placed:  # the renamed tag takes the position of the first tag it replaces
                        replaced.append(target)
                        placed = True
                else:
                    replaced.append(t)
            new_tags = clean_tags(", ".join(replaced))
            if new_tags != row["tags"]:
                db.execute("UPDATE documents SET tags = ? WHERE id = ?", (new_tags, row["id"]))
                updated += 1
    return {"updated": updated, "to": target}


# --------------------------------------------------------------------------- annotations
def load_annotation_items(db, doc_id: str, user_id: str = None) -> list:
    user_id = me() if user_id is None else user_id
    row = db.execute("SELECT data FROM annotations WHERE doc_id = ? AND user_id = ?", (doc_id, user_id)).fetchone()
    if not row:
        return []
    try:
        data = json.loads(row["data"])
    except (TypeError, json.JSONDecodeError):
        raise HTTPException(500, "Stored annotation data is invalid; it was not overwritten.")
    return normalize_annotations(data)


def store_annotation_items(db, doc_id: str, items: list, user_id: str = None) -> int:
    user_id = me() if user_id is None else user_id
    serialized = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > 12 * 1024 * 1024:
        raise HTTPException(413, "Annotation data exceeds the 12 MiB limit.")
    now = now_ms()
    db.execute("""INSERT INTO annotations(doc_id, user_id, data, updated_at) VALUES (?, ?, ?, ?)
                  ON CONFLICT(doc_id, user_id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at""", (doc_id, user_id, serialized, now))
    reindex_annotations(db, doc_id, items, user_id)
    return now


@app.get("/documents/{doc_id}/annotations")
def get_annotations(doc_id: str):
    with connect() as db:
        if not db.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,)).fetchone():
            raise HTTPException(404, "Document not found.")
        row = db.execute("SELECT updated_at FROM annotations WHERE doc_id = ? AND user_id = ?", (doc_id, me())).fetchone()
        items = load_annotation_items(db, doc_id)
    return {"data": items, "updated_at": row["updated_at"] if row else 0}


@app.post("/documents/{doc_id}/annotations")
def save_annotations(doc_id: str, payload: dict = Body(...)):
    data = payload.get("data")
    if not isinstance(data, list):
        raise HTTPException(400, "Annotation data must be a list.")
    if len(data) > 20000:
        raise HTTPException(413, "Too many annotations in one document.")
    items = normalize_annotations(data)
    with connect() as db:
        if not db.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,)).fetchone():
            raise HTTPException(404, "Document not found.")
        now = store_annotation_items(db, doc_id, items)
    return {"status": "success", "count": len(items), "updated_at": now, "data": items}


@app.patch("/documents/{doc_id}/annotations/{ann_id}")
def patch_annotation(doc_id: str, ann_id: str, payload: dict = Body(...)):
    with connect() as db:
        items = load_annotation_items(db, doc_id)
        target = next((i for i in items if i.get("id") == ann_id), None)
        if not target:
            raise HTTPException(404, "Annotation not found.")
        if "text" in payload:
            target["text"] = str(payload["text"] or "")[:20000]
        if "title" in payload:
            target["title"] = clean_line(payload["title"], 300)
        if "tags" in payload:
            target["tags"] = clean_tag_list(payload["tags"])
        if "color" in payload and re.fullmatch(r"#[0-9a-fA-F]{6}", str(payload["color"])):
            target["color"] = payload["color"]
        store_annotation_items(db, doc_id, items)
    return target


@app.delete("/documents/{doc_id}/annotations/{ann_id}")
def delete_annotation(doc_id: str, ann_id: str):
    with connect() as db:
        items = load_annotation_items(db, doc_id)
        kept = [i for i in items if i.get("id") != ann_id]
        if len(kept) == len(items):
            raise HTTPException(404, "Annotation not found.")
        store_annotation_items(db, doc_id, kept)
    return {"status": "deleted"}


# --------------------------------------------------------------------------- search
TOKEN_RE = re.compile(r'"[^"]*"|\(|\)|[^\s()]+')
PREFIX_RE = re.compile(r'(?:(?P<neg>\bNOT)\s+)?\b(?P<field>category|tag|author|type):(?P<value>"[^"]+"|[^\s()]+)', re.IGNORECASE)


def parse_query(q: str) -> dict:
    """Split a query into field filters (author:, tag:, category:, type:) and a full-text expression."""
    prefix, spans = [], []
    for m in PREFIX_RE.finditer(q):
        value = m.group("value").strip('"').strip()
        if value:
            prefix.append((m.group("field").lower(), value, bool(m.group("neg"))))
        spans.append(m.span())
    chars = list(q)
    for begin, end in spans:
        chars[begin:end] = [" "] * (end - begin)
    text = re.sub(r"\s+", " ", "".join(chars)).strip()

    parts, positive, negative, has_or, negate_next = [], [], [], False, False
    for token in TOKEN_RE.findall(text):
        upper = token.upper()
        if upper in ("AND", "OR", "NOT", "(", ")"):
            has_or = has_or or upper == "OR"
            negate_next = negate_next or upper == "NOT"
            parts.append(upper)
            continue
        phrase = len(token) >= 2 and token.startswith('"') and token.endswith('"')
        value = token[1:-1] if phrase else token
        value = re.sub(r"\s+", " ", value.replace('"', " ")).strip()
        if not phrase:
            value = re.sub(r"[^\w'\-]+", " ", value).strip()
        if not value:
            continue
        (negative if negate_next else positive).append(value)
        negate_next = False
        star = "*" if not phrase and " " not in value and len(value) >= 3 else ""
        parts.append(f'"{value}"{star}')

    cleaned = []  # make the boolean expression valid for FTS5
    for part in parts:
        if part == "AND" and cleaned and cleaned[-1] in ("AND", "OR", "NOT", "("):
            continue
        if part in ("AND", "OR") and (not cleaned or cleaned[-1] in ("AND", "OR", "NOT", "(")):
            continue
        if part == "NOT" and cleaned and cleaned[-1] == "AND":
            cleaned.pop()
        if part == "NOT" and (not cleaned or cleaned[-1] in ("NOT", "(")):
            continue
        cleaned.append(part)
    while cleaned and cleaned[-1] in ("AND", "OR", "NOT"):
        cleaned.pop()
    depth = 0
    balanced = []
    for part in cleaned:
        if part == "(":
            depth += 1
        elif part == ")":
            if depth == 0:
                continue
            depth -= 1
        balanced.append(part)
    balanced += [")"] * depth
    return {"prefix": prefix, "fts": " ".join(balanced), "positive": positive, "negative": negative, "has_or": has_or}


def simple_fts(parsed: dict) -> str:
    base = " ".join(f'"{t}"' for t in parsed["positive"])
    return base + "".join(f' NOT "{t}"' for t in parsed["negative"]) if base else ""


@app.get("/search")
def advanced_search(
    q: str = Query("", max_length=MAX_SEARCH_LENGTH),
    author: str = Query(""), doc_type: str = Query(""), category: str = Query(""), tag: str = Query(""),
    favorite: str = Query(""), date_from: str = Query(""), date_to: str = Query(""),
    min_pages: int = Query(None), max_pages: int = Query(None), ocr: str = Query(""),
    scope: str = Query("text,meta,notes"), doc_id: str = Query(""), limit: int = Query(100, ge=1, le=300),
):
    parsed = parse_query(q.strip())
    filters = {"author": author, "doc_type": doc_type, "category": category, "tag": tag, "favorite": favorite,
               "date_from": date_from, "date_to": date_to, "min_pages": min_pages, "max_pages": max_pages,
               "ocr": ocr, "doc_id": doc_id, "prefix": parsed["prefix"]}
    clauses, params = doc_where(filters)
    where_sql = (" AND " + " AND ".join(clauses)) if clauses else ""
    scopes = {s.strip() for s in scope.split(",")}
    has_text = bool(parsed["fts"])
    has_filters = bool(clauses)
    if not has_text and not has_filters:
        return {"items": [], "terms": [], "query": q}

    select = "d.id, d.filename, d.title, d.author, d.doc_type, d.category, d.tags, " + fav_expr("d.") + " AS favorite, d.pages, d.added_at"
    results, seen = [], set()

    def add(row, page, excerpt, source, ann_id=""):
        key = (row["id"], page, source, ann_id)
        if key not in seen and len(results) < limit * 3:
            seen.add(key)
            results.append({**{k: row[k] for k in row.keys() if k in ("id", "filename", "title", "author", "doc_type", "category",
                                                                       "tags", "favorite", "pages", "added_at")},
                            "page": page, "excerpt": excerpt, "source": source, "ann_id": ann_id})

    with connect() as db:
        def fts(table, extra_cols, snippet_col):
            queries = [parsed["fts"], simple_fts(parsed)]
            for expression in dict.fromkeys(e for e in queries if e):
                try:
                    return db.execute(f"""
                        SELECT {select}, CAST(p.page_number AS INTEGER) AS page, {extra_cols}
                               snippet({table}, {snippet_col}, char(1), char(2), ' … ', 24) AS excerpt
                        FROM {table} p JOIN documents d ON d.id = p.doc_id
                        WHERE {table} MATCH ? {"AND p.user_id = '" + me() + "'" if table == "note_search" else ""} {where_sql}
                        ORDER BY bm25({table}) LIMIT ?""", [expression, *params, limit]).fetchall()
                except sqlite3.OperationalError:
                    continue  # malformed expression: retry with the simplified one
            return []

        if has_text:
            if "meta" in scopes and parsed["positive"]:
                conds, values = [], []
                haystack = ("(COALESCE(d.title,'') || ' ' || d.filename || ' ' || COALESCE(d.author,'') || ' ' || COALESCE(d.category,'')"
                            " || ' ' || COALESCE(d.tags,'') || ' ' || COALESCE(d.doc_type,''))")
                for term in parsed["positive"]:
                    conds.append(f"{haystack} LIKE ? ESCAPE '\\'"); values.append(f"%{escape_like(term)}%")
                joiner = " OR " if parsed["has_or"] else " AND "
                neg = "".join(f" AND {haystack} NOT LIKE ? ESCAPE '\\'" for _ in parsed["negative"])
                values += [f"%{escape_like(t)}%" for t in parsed["negative"]]
                for row in db.execute(f"SELECT {select} FROM documents d WHERE ({joiner.join(conds)}){neg}{where_sql} "
                                      f"ORDER BY d.added_at DESC LIMIT ?", [*values, *params, limit]).fetchall():
                    fields = [name for name, text in (("title", f"{row['title']} {row['filename']}"), ("author", row["author"]),
                                                      ("category", row["category"]), ("tags", row["tags"]), ("type", row["doc_type"]))
                              if text and any(t.casefold() in text.casefold() for t in parsed["positive"])]
                    add(row, 1, "Matches " + ", ".join(fields or ["details"]), "meta")
            if "notes" in scopes:
                for row in fts("note_search", "p.kind AS kind, p.ann_id AS ann_id,", 5):
                    add(row, row["page"] or 1, row["excerpt"], {"note": "note", "bookmark": "bookmark"}.get(row["kind"], "highlight"), row["ann_id"])
            if "text" in scopes:
                for row in fts("page_search", "", 2):
                    add(row, row["page"] or 1, row["excerpt"], "text")
        else:  # filters only
            for row in db.execute(f"SELECT {select} FROM documents d WHERE 1=1 {where_sql} ORDER BY d.added_at DESC LIMIT ?",
                                  [*params, limit]).fetchall():
                add(row, 1, "Matches the selected filters", "filter")
    return {"items": results[:limit * 3], "terms": parsed["positive"], "query": q}


# --------------------------------------------------------------------------- saved searches
@app.get("/saved-searches")
def list_saved_searches():
    with connect() as db:
        rows = db.execute("SELECT id, name, query, filters, created_at FROM saved_searches WHERE user_id = ? ORDER BY name COLLATE NOCASE", (me(),)).fetchall()
    out = []
    for r in rows:
        try:
            filters = json.loads(r["filters"])
        except ValueError:
            filters = {}
        out.append({"id": r["id"], "name": r["name"], "query": r["query"], "filters": filters, "created_at": r["created_at"]})
    return {"items": out}


@app.post("/saved-searches")
def create_saved_search(payload: dict = Body(...)):
    name = clean_line(payload.get("name"), 100)
    query = str(payload.get("query") or "")[:MAX_SEARCH_LENGTH]
    filters = payload.get("filters") if isinstance(payload.get("filters"), dict) else {}
    if not name:
        raise HTTPException(400, "Give the saved search a name.")
    if not query.strip() and not any(filters.values()):
        raise HTTPException(400, "There is nothing to save yet. Enter a query or choose a filter first.")
    with connect() as db:
        cur = db.execute("INSERT INTO saved_searches (name, query, filters, created_at, user_id) VALUES (?, ?, ?, ?, ?)",
                         (name, query, json.dumps(filters), now_ms(), me()))
    return {"id": cur.lastrowid, "name": name, "query": query, "filters": filters}


@app.delete("/saved-searches/{search_id}")
def delete_saved_search(search_id: int):
    with connect() as db:
        db.execute("DELETE FROM saved_searches WHERE id = ? AND user_id = ?", (search_id, me()))
    return {"status": "deleted"}


# --------------------------------------------------------------------------- unified notes + Markdown export
KIND_OF_TYPE = {"textmark": "highlight", "note": "note", "bookmark": "bookmark"}


def collect_notes(doc_id="", tag="", kind="", q="", color="") -> list:
    with connect() as db:
        sql = ("SELECT a.doc_id, a.data, d.title, d.filename, d.author, d.pages, d.category, d.tags FROM annotations a "
               "JOIN documents d ON d.id = a.doc_id WHERE a.user_id = ?" + (" AND a.doc_id = ?" if doc_id else ""))
        rows = db.execute(sql, [me()] + ([doc_id] if doc_id else [])).fetchall()
    needle, out = q.strip().casefold(), []
    for row in rows:
        try:
            items = json.loads(row["data"])
        except (TypeError, json.JSONDecodeError):
            continue
        for item in items if isinstance(items, list) else []:
            k = KIND_OF_TYPE.get(item.get("type")) if isinstance(item, dict) else None
            if not k or (kind and kind != "all" and k != kind):
                continue
            tags = clean_tag_list(item.get("tags"))
            if tag and tag.lower() not in tags:
                continue
            if color and str(item.get("color", "")).lower() != color.lower():
                continue
            entry = {"id": item.get("id", ""), "doc_id": row["doc_id"], "doc_title": row["title"] or row["filename"],
                     "author": row["author"] or "", "doc_pages": row["pages"], "kind": k, "section": bool(item.get("section")),
                     "page": int(item.get("page") or 1), "quote": item.get("quote", ""), "before": item.get("before", ""),
                     "after": item.get("after", ""), "text": item.get("text", ""), "title": item.get("title", ""),
                     "tags": tags, "color": item.get("color", ""), "created": item.get("created", 0)}
            if needle and needle not in " ".join([entry["quote"], entry["text"], entry["title"], entry["doc_title"], *tags]).casefold():
                continue
            out.append(entry)
    return out


@app.get("/notes")
def list_notes(doc_id: str = Query(""), tag: str = Query(""), kind: str = Query(""), q: str = Query(""),
               color: str = Query(""), sort: str = Query("recent"), limit: int = Query(500, ge=1, le=2000), offset: int = Query(0, ge=0)):
    items = collect_notes(doc_id, tag, kind, q, color)
    tag_counts = Counter(t for i in collect_notes(doc_id) for t in i["tags"])
    if sort == "document":
        items.sort(key=lambda i: (i["doc_title"].casefold(), i["page"], i["created"]))
    else:
        items.sort(key=lambda i: i["created"] or 0, reverse=True)
    return {"items": items[offset:offset + limit], "total": len(items),
            "tags": [{"value": t, "count": c} for t, c in sorted(tag_counts.items())]}


def md_quote(text: str) -> str:
    return "\n".join("> " + line if line.strip() else ">" for line in text.strip().splitlines())


@app.get("/notes/export")
def export_notes(doc_id: str = Query(""), tag: str = Query(""), context: int = Query(0), research: int = Query(1)):
    items = collect_notes(doc_id, tag)
    by_doc = {}
    for item in items:
        by_doc.setdefault(item["doc_id"], []).append(item)
    lines = ["# DocuVault research notes", ""]
    n_marks = sum(1 for i in items if i["kind"] == "highlight")
    n_notes = sum(1 for i in items if i["kind"] == "note")
    n_books = sum(1 for i in items if i["kind"] == "bookmark")
    lines += [f"_Exported {datetime.now():%Y-%m-%d} · {len(by_doc)} document(s) · {n_marks} highlight(s), {n_notes} note(s), {n_books} bookmark(s)"
              + (f" · tag: #{tag}" if tag else "") + "_", ""]
    for entries in sorted(by_doc.values(), key=lambda e: e[0]["doc_title"].casefold()):
        head = entries[0]
        lines += [f"## {head['doc_title']}", ""]
        meta = " · ".join(x for x in (head["author"], f"{head['doc_pages']} pages" if head["doc_pages"] else "") if x)
        if meta:
            lines += [f"*{meta}*", ""]
        marks = sorted((e for e in entries if e["kind"] == "bookmark"), key=lambda e: e["page"])
        if marks:
            lines += ["### Bookmarks and sections", ""]
            lines += [f"- p. {e['page']} — {e['title'] or 'Bookmark'}" + (" (section)" if e["section"] else "")
                      + (f": {e['text']}" if e["text"] else "") for e in marks]
            lines.append("")
        body = sorted((e for e in entries if e["kind"] != "bookmark"), key=lambda e: (e["page"], e["created"] or 0))
        if body:
            lines += ["### Highlights and notes", ""]
            for e in body:
                tags = " ".join(f"`#{t}`" for t in e["tags"])
                lines.append(f"**p. {e['page']}**" + (f" {tags}" if tags else ""))
                lines.append("")
                if e["kind"] == "highlight" and e["quote"]:
                    quote_text = e["quote"]
                    if context and (e["before"] or e["after"]):
                        quote_text = f"…{e['before'].strip()} **{e['quote'].strip()}** {e['after'].strip()}…"
                    lines += [md_quote(quote_text), ""]
                if e["text"]:
                    lines += [e["text"].strip() if e["kind"] == "highlight" else e["text"].strip(), ""]
    if research and not doc_id:
        with connect() as db:
            notes = db.execute("SELECT * FROM research_notes WHERE user_id = ? ORDER BY updated_at DESC", (me(),)).fetchall()
            titles = {r["id"]: r["title"] or r["filename"] for r in db.execute("SELECT id, title, filename FROM documents")}
        if notes:
            lines += ["## Research notes", ""]
            for n in notes:
                lines += [f"### {n['title']}", "", n["body"].strip(), ""]
                try:
                    sources = json.loads(n["sources"])
                except ValueError:
                    sources = []
                if sources:
                    lines += ["Sources:", ""]
                    lines += [f"- {titles.get(s.get('doc_id'), 'Unknown document')}" + (f", p. {s['page']}" if s.get("page") else "") for s in sources]
                    lines.append("")
    name = f"docuvault-notes-{datetime.now():%Y%m%d}.md"
    return PlainTextResponse("\n".join(lines).rstrip() + "\n", media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


# --------------------------------------------------------------------------- research notes (free-form, citing several sources)
def research_row(row, titles) -> dict:
    try:
        sources = json.loads(row["sources"])
    except ValueError:
        sources = []
    sources = [{"doc_id": s.get("doc_id"), "page": int(s.get("page") or 0), "title": titles.get(s.get("doc_id"), "Missing document")}
               for s in sources if isinstance(s, dict)]
    return {"id": row["id"], "title": row["title"], "body": row["body"], "sources": sources,
            "created_at": row["created_at"], "updated_at": row["updated_at"]}


def clean_sources(value) -> str:
    out = []
    for s in value if isinstance(value, list) else []:
        if isinstance(s, dict) and s.get("doc_id"):
            out.append({"doc_id": str(s["doc_id"]), "page": max(0, int(s.get("page") or 0))})
    return json.dumps(out[:100])


@app.get("/research-notes")
def list_research_notes():
    with connect() as db:
        titles = {r["id"]: r["title"] or r["filename"] for r in db.execute("SELECT id, title, filename FROM documents")}
        rows = db.execute("SELECT * FROM research_notes WHERE user_id = ? ORDER BY updated_at DESC", (me(),)).fetchall()
    return {"items": [research_row(r, titles) for r in rows]}


@app.post("/research-notes")
def create_research_note(payload: dict = Body(...)):
    title = clean_line(payload.get("title"), 200) or "Untitled note"
    note_id, now = new_id(), now_ms()
    with connect() as db:
        db.execute("INSERT INTO research_notes (id, title, body, sources, created_at, updated_at, user_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (note_id, title, str(payload.get("body") or "")[:200000], clean_sources(payload.get("sources")), now, now, me()))
    return {"id": note_id}


@app.put("/research-notes/{note_id}")
def update_research_note(note_id: str, payload: dict = Body(...)):
    with connect() as db:
        if not db.execute("SELECT 1 FROM research_notes WHERE id = ? AND user_id = ?", (note_id, me())).fetchone():
            raise HTTPException(404, "Note not found.")
        db.execute("UPDATE research_notes SET title = ?, body = ?, sources = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                   (clean_line(payload.get("title"), 200) or "Untitled note", str(payload.get("body") or "")[:200000],
                    clean_sources(payload.get("sources")), now_ms(), note_id, me()))
    return {"status": "saved"}


@app.delete("/research-notes/{note_id}")
def delete_research_note(note_id: str):
    with connect() as db:
        db.execute("DELETE FROM research_notes WHERE id = ? AND user_id = ?", (note_id, me()))
    return {"status": "deleted"}


@app.post("/documents/{doc_id}/favorite")
def toggle_favorite(doc_id: str):
    with connect() as db:
        row = db.execute("SELECT " + fav_expr("") + " AS favorite FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Document not found.")
        new_fav = 0 if row["favorite"] else 1
        if new_fav:
            db.execute("INSERT OR IGNORE INTO user_favorites (user_id, doc_id, created_at) VALUES (?, ?, ?)", (me(), doc_id, now_ms()))
        else:
            db.execute("DELETE FROM user_favorites WHERE user_id = ? AND doc_id = ?", (me(), doc_id))
    return {"status": "success", "favorite": new_fav}


@app.patch("/documents/{doc_id}/title")
def update_title(doc_id: str, payload: dict = Body(...)):
    new_title = payload.get("title", "").strip()[:MAX_TITLE_LENGTH]
    if not new_title:
        raise HTTPException(400, "Title cannot be empty.")
    with connect() as db:
        db.execute("UPDATE documents SET title = ? WHERE id = ?", (new_title, doc_id))
    return {"status": "success", "title": new_title}


@app.get("/documents/{doc_id}/text")
def download_text(doc_id: str):
    with connect() as db:
        row = db.execute("SELECT text_path, filename FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found.")
    txt_path = Path(row["text_path"]).resolve()
    if not txt_path.is_file():
        raise HTTPException(404, "Extracted text file missing.")
    return PlainTextResponse(txt_path.read_text(encoding="utf-8"), media_type="text/plain; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(Path(row['filename']).stem)}.txt"})


@app.get("/documents/{doc_id}/download")
def download_pdf(doc_id: str):
    with connect() as db:
        row = db.execute("SELECT filename, stored_path FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found.")
    path = Path(row["stored_path"]).resolve()
    if not path.is_file():
        raise HTTPException(404, "PDF file missing.")
    return FileResponse(path, media_type="application/pdf", filename=clean_filename(row["filename"]), content_disposition_type="inline")


# --------------------------------------------------------------------------- collections and reading lists
def own_collection(db, cid: str):
    """A collection or reading list, only if it belongs to the signed-in account (otherwise it 'does not exist')."""
    row = db.execute("SELECT * FROM collections WHERE id = ? AND user_id = ?", (cid, me())).fetchone()
    if not row:
        raise HTTPException(404, "Collection not found.")
    return row


def require_doc(db, doc_id: str):
    row = db.execute("SELECT id, title, filename FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found.")
    return row


@app.get("/collections")
def list_collections():
    with connect() as db:
        rows = db.execute("""SELECT c.id, c.name, c.description, c.kind, c.created_at, COUNT(i.doc_id) AS docs,
                                    COALESCE(SUM(i.is_read), 0) AS read_docs
                             FROM collections c LEFT JOIN collection_items i ON i.collection_id = c.id
                             WHERE c.user_id = ?
                             GROUP BY c.id ORDER BY c.kind, c.name COLLATE NOCASE""", (me(),)).fetchall()
    return {"items": [dict(r) for r in rows]}


@app.post("/collections")
def create_collection(payload: dict = Body(...)):
    name = clean_line(payload.get("name"), 100)
    if not name:
        raise HTTPException(400, "Give the collection a name.")
    kind = "reading_list" if payload.get("kind") == "reading_list" else "collection"
    cid = new_id()
    with connect() as db:
        db.execute("INSERT INTO collections (id, name, description, kind, created_at, user_id) VALUES (?, ?, ?, ?, ?, ?)",
                   (cid, name, clean_line(payload.get("description"), 500), kind, now_ms(), me()))
    return {"id": cid, "name": name, "kind": kind}


@app.patch("/collections/{cid}")
def update_collection(cid: str, payload: dict = Body(...)):
    with connect() as db:
        row = own_collection(db, cid)
        db.execute("UPDATE collections SET name = ?, description = ? WHERE id = ?",
                   (clean_line(payload.get("name"), 100) or row["name"],
                    clean_line(payload["description"], 500) if "description" in payload else row["description"], cid))
    return {"status": "saved"}


@app.delete("/collections/{cid}")
def delete_collection(cid: str):
    with connect() as db:
        own_collection(db, cid)
        db.execute("DELETE FROM collections WHERE id = ? AND user_id = ?", (cid, me()))
    return {"status": "deleted"}


@app.get("/collections/{cid}")
def get_collection(cid: str):
    with connect() as db:
        coll = own_collection(db, cid)
        rows = db.execute("""SELECT d.id, d.title, d.filename, d.author, d.pages, d.category, d.tags, """ + fav_expr("d.") + """ AS favorite, i.is_read, i.position
                             FROM collection_items i JOIN documents d ON d.id = i.doc_id
                             WHERE i.collection_id = ? ORDER BY i.position, i.added_at""", (cid,)).fetchall()
    return {**dict(coll), "documents": [dict(r) for r in rows]}


@app.get("/documents/{doc_id}/collections")
def document_collections(doc_id: str):
    with connect() as db:
        return {"ids": [r["collection_id"] for r in db.execute(
            "SELECT i.collection_id FROM collection_items i JOIN collections c ON c.id = i.collection_id WHERE i.doc_id = ? AND c.user_id = ?", (doc_id, me()))]}


@app.post("/collections/{cid}/items")
def add_collection_item(cid: str, payload: dict = Body(...)):
    doc_id = str(payload.get("doc_id") or "")
    with connect() as db:
        own_collection(db, cid)
        require_doc(db, doc_id)
        pos = db.execute("SELECT COALESCE(MAX(position), -1) + 1 AS p FROM collection_items WHERE collection_id = ?", (cid,)).fetchone()["p"]
        db.execute("INSERT OR IGNORE INTO collection_items (collection_id, doc_id, position, added_at) VALUES (?, ?, ?, ?)",
                   (cid, doc_id, pos, now_ms()))
    return {"status": "added"}


@app.delete("/collections/{cid}/items/{doc_id}")
def remove_collection_item(cid: str, doc_id: str):
    with connect() as db:
        own_collection(db, cid)
        db.execute("DELETE FROM collection_items WHERE collection_id = ? AND doc_id = ?", (cid, doc_id))
    return {"status": "removed"}


@app.patch("/collections/{cid}/items/{doc_id}")
def update_collection_item(cid: str, doc_id: str, payload: dict = Body(...)):
    with connect() as db:
        own_collection(db, cid)
        if "is_read" in payload:
            db.execute("UPDATE collection_items SET is_read = ? WHERE collection_id = ? AND doc_id = ?",
                       (1 if payload["is_read"] else 0, cid, doc_id))
        move = payload.get("move")
        if move in ("up", "down"):
            ids = [r["doc_id"] for r in db.execute("SELECT doc_id FROM collection_items WHERE collection_id = ? ORDER BY position, added_at", (cid,))]
            if doc_id in ids:
                i, j = ids.index(doc_id), ids.index(doc_id) + (-1 if move == "up" else 1)
                if 0 <= j < len(ids):
                    ids[i], ids[j] = ids[j], ids[i]
                for pos, d in enumerate(ids):
                    db.execute("UPDATE collection_items SET position = ? WHERE collection_id = ? AND doc_id = ?", (pos, cid, d))
    return {"status": "saved"}


# --------------------------------------------------------------------------- cross-document links
@app.get("/documents/{doc_id}/related")
def related_documents(doc_id: str):
    with connect() as db:
        this = db.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if not this:
            raise HTTPException(404, "Document not found.")
        links = []
        for r in db.execute("""SELECT l.*, s.title AS src_title, s.filename AS src_file, t.title AS dst_title, t.filename AS dst_file
                               FROM doc_links l JOIN documents s ON s.id = l.src_doc JOIN documents t ON t.id = l.dst_doc
                               WHERE (l.src_doc = ? OR l.dst_doc = ?) AND l.user_id = ? ORDER BY l.created_at DESC""", (doc_id, doc_id, me())):
            outgoing = r["src_doc"] == doc_id
            links.append({"id": r["id"], "direction": "out" if outgoing else "in",
                          "doc_id": r["dst_doc"] if outgoing else r["src_doc"],
                          "title": (r["dst_title"] or r["dst_file"]) if outgoing else (r["src_title"] or r["src_file"]),
                          "this_page": r["src_page"] if outgoing else r["dst_page"],
                          "other_page": r["dst_page"] if outgoing else r["src_page"], "note": r["note"]})
        linked = {l["doc_id"] for l in links} | {doc_id}
        my_tags = {t.casefold() for t in (this["tags"] or "").split(",") if t.strip()}
        generic = {"uncategorized", "general", ""}
        suggestions = []
        for d in db.execute("SELECT id, title, filename, author, category, tags FROM documents WHERE id != ?", (doc_id,)):
            if d["id"] in linked:
                continue
            reasons, score = [], 0
            shared = my_tags & {t.strip().casefold() for t in (d["tags"] or "").split(",") if t.strip()}
            if shared:
                reasons.append("shared tags: " + ", ".join(sorted(shared))); score += 2 * len(shared)
            if this["author"] and d["author"] and this["author"].casefold() == d["author"].casefold():
                reasons.append("same author"); score += 3
            if (this["category"] or "").casefold() not in generic and (this["category"] or "").casefold() == (d["category"] or "").casefold():
                reasons.append("same category"); score += 1
            if score:
                suggestions.append({"doc_id": d["id"], "title": d["title"] or d["filename"], "reasons": reasons, "score": score})
        suggestions.sort(key=lambda s: -s["score"])
    return {"links": links, "suggested": suggestions[:8]}


@app.post("/links")
def create_link(payload: dict = Body(...)):
    src, dst = str(payload.get("src_doc") or ""), str(payload.get("dst_doc") or "")
    with connect() as db:
        require_doc(db, src)
        require_doc(db, dst)
        if src == dst and int(payload.get("src_page") or 0) == int(payload.get("dst_page") or 0):
            raise HTTPException(400, "Choose a different document or page to link to.")
        link_id = new_id()
        db.execute("INSERT INTO doc_links (id, src_doc, src_page, dst_doc, dst_page, note, created_at, user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                   (link_id, src, max(0, int(payload.get("src_page") or 0)), dst, max(0, int(payload.get("dst_page") or 0)),
                    clean_line(payload.get("note"), 500), now_ms(), me()))
    return {"id": link_id}


@app.delete("/links/{link_id}")
def delete_link(link_id: str):
    with connect() as db:
        db.execute("DELETE FROM doc_links WHERE id = ? AND user_id = ?", (link_id, me()))
    return {"status": "deleted"}


# --------------------------------------------------------------------------- library health, duplicates and cleanup
def safe_unlink(path_str: str, root: Path) -> None:
    try:
        path = Path(path_str).resolve()
        if root.resolve() in path.parents:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def build_report(verify_hashes: bool = False) -> dict:
    with connect() as db:
        docs = db.execute("SELECT * FROM documents ORDER BY added_at").fetchall()
        indexed_pages = {r["doc_id"]: r["n"] for r in db.execute("SELECT doc_id, COUNT(*) AS n FROM page_search GROUP BY doc_id")}
        state = {r["doc_id"] for r in db.execute("SELECT doc_id FROM search_index_state")}
        annotation_docs = {r["doc_id"] for r in db.execute("SELECT doc_id FROM annotations")}
    brief = lambda d, extra="": {"id": d["id"], "title": d["title"] or d["filename"], "filename": d["filename"], "detail": extra}
    report = {k: [] for k in ("missing_pdf", "missing_text_file", "hash_mismatch", "no_text", "needs_ocr", "missing_metadata", "not_indexed")}
    by_hash, known_files = {}, set()
    for d in docs:
        pdf, txt = Path(d["stored_path"]), Path(d["text_path"])
        known_files.add(pdf.name)
        by_hash.setdefault(d["sha256"], []).append(d)
        if not pdf.is_file():
            report["missing_pdf"].append(brief(d, f"Expected at {pdf}"))
        elif verify_hashes and hash_file(pdf) != d["sha256"]:
            report["hash_mismatch"].append(brief(d, "File contents changed or are corrupted"))
        if not txt.is_file():
            report["missing_text_file"].append(brief(d, f"Expected at {txt}"))
        if (d["text_chars"] or 0) == 0:
            report["no_text"].append(brief(d, "No extractable text"))
        if d["ocr_status"] in ("needed", "failed"):
            report["needs_ocr"].append(brief(d, d["ocr_message"] or "Scanned or image-only pages"))
        missing = [n for n, v in (("title", d["title"]), ("author", d["author"]), ("page count", d["pages"])) if not v]
        if missing:
            report["missing_metadata"].append(brief(d, "Missing " + ", ".join(missing)))
        if d["id"] not in state or ((d["text_chars"] or 0) > 0 and not indexed_pages.get(d["id"])):
            report["not_indexed"].append(brief(d, "Not in the full-text index"))
    report["duplicates"] = [[{**brief(d), "added_at": d["added_at"], "has_annotations": d["id"] in annotation_docs} for d in group]
                            for group in by_hash.values() if len(group) > 1]
    report["orphan_files"] = [{"filename": p.name, "size_bytes": p.stat().st_size} for p in sorted(ORIGINALS.glob("*"))
                              if p.is_file() and p.name not in known_files][:200]
    report["summary"] = {"documents": len(docs), **{k: len(v) for k, v in report.items() if isinstance(v, list)},
                         "verified_hashes": verify_hashes}
    return report


@app.get("/library/report")
def library_report(verify_hashes: int = Query(0)):
    return build_report(bool(verify_hashes))


@app.get("/library/export-json")
def export_library_json():
    """Portable, human-readable copy of the library's data (not the PDFs): documents with their metadata and tags,
    collections and their items, research notes and saved searches. Use the full tar.gz backup to move the PDF files."""
    def parse(value, default):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, type(default)) else default
        except (TypeError, ValueError):
            return default

    with connect() as db:
        documents = [dict(r) for r in db.execute(
            """SELECT id, filename, title, author, doc_type, category, tags, favorite, pages, size_bytes, sha256,
                      text_chars, ocr_status, added_at FROM documents ORDER BY added_at, id""")]
        collections = [dict(r) for r in db.execute("SELECT id, user_id, name, description, kind, created_at FROM collections ORDER BY created_at, id")]
        collection_items = [dict(r) for r in db.execute(
            "SELECT collection_id, doc_id, position, is_read, added_at FROM collection_items ORDER BY collection_id, position, added_at")]
        research_notes = [dict(r) for r in db.execute(
            "SELECT id, user_id, title, body, sources, created_at, updated_at FROM research_notes ORDER BY created_at, id")]
        saved_searches = [dict(r) for r in db.execute("SELECT id, user_id, name, query, filters, created_at FROM saved_searches ORDER BY id")]
    for d in documents:
        d["tags"] = [t.strip() for t in (d["tags"] or "").split(",") if t.strip()]
        d["favorite"] = bool(d["favorite"])
    for item in collection_items:
        item["is_read"] = bool(item["is_read"])
    for note in research_notes:
        note["sources"] = parse(note["sources"], [])
    for search in saved_searches:
        search["filters"] = parse(search["filters"], {})
    payload = {
        "format": "docuvault-library-export", "version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": "Library data only. collection_items.doc_id and research_notes.sources[].doc_id refer to documents.id; "
                "documents.sha256 identifies the same PDF in another library.",
        "counts": {"documents": len(documents), "collections": len(collections), "collection_items": len(collection_items),
                   "research_notes": len(research_notes), "saved_searches": len(saved_searches)},
        "documents": documents, "collections": collections, "collection_items": collection_items,
        "research_notes": research_notes, "saved_searches": saved_searches,
    }
    name = f"docuvault-library-{datetime.now():%Y%m%d}.json"
    return Response(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", media_type="application/json; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


def delete_documents(ids) -> None:
    with connect() as db:
        rows = db.execute(f"SELECT stored_path, text_path FROM documents WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall() if ids else []
        for doc_id in ids:
            for table in ("page_search", "note_search"):
                db.execute(f"DELETE FROM {table} WHERE doc_id = ?", (doc_id,))
            db.execute("DELETE FROM search_index_state WHERE doc_id = ?", (doc_id,))
            db.execute("DELETE FROM jobs WHERE doc_id = ?", (doc_id,))
            db.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    with connect() as db:  # never delete a file that a remaining record still points at
        for row in rows:
            if not db.execute("SELECT 1 FROM documents WHERE stored_path = ? LIMIT 1", (row["stored_path"],)).fetchone():
                safe_unlink(row["stored_path"], ORIGINALS)
            if not db.execute("SELECT 1 FROM documents WHERE text_path = ? LIMIT 1", (row["text_path"],)).fetchone():
                safe_unlink(row["text_path"], TEXT_DIR)


@app.post("/library/cleanup")
def library_cleanup(payload: dict = Body(...)):
    """Dry run by default. Nothing is changed unless dry_run is false AND confirm is true."""
    actions = [a for a in payload.get("actions", []) if a in ("reindex", "remove_missing_records", "remove_duplicates")]
    dry_run = payload.get("dry_run", True) is not False
    if not dry_run and payload.get("confirm") is not True:
        raise HTTPException(400, "Confirmation required. Review the report, then confirm the cleanup.")
    report = build_report()
    result = {"dry_run": dry_run, "actions": {}}
    if "reindex" in actions:
        targets = [d["id"] for d in report["not_indexed"] if d["id"] not in {m["id"] for m in report["missing_pdf"]}]
        if not dry_run:
            for doc_id in targets:
                enqueue_job("reindex", doc_id)
        result["actions"]["reindex"] = {"count": len(targets), "items": report["not_indexed"][:50]}
    if "remove_missing_records" in actions:
        targets = [d["id"] for d in report["missing_pdf"]]
        if not dry_run:
            delete_documents(targets)
        result["actions"]["remove_missing_records"] = {"count": len(targets), "items": report["missing_pdf"][:50]}
    if "remove_duplicates" in actions:
        removed, items = [], []
        for group in report["duplicates"]:
            keep, extras = group[0], group[1:]
            for extra in extras:
                removed.append(extra["id"]); items.append({**extra, "detail": f"Duplicate of “{keep['title']}”; kept the oldest copy"})
                if not dry_run:
                    with connect() as db:
                        for owner in [r["user_id"] for r in db.execute("SELECT user_id FROM annotations WHERE doc_id = ?", (extra["id"],)).fetchall()]:
                            moved = load_annotation_items(db, extra["id"], owner)
                            if moved:  # identical file, so page numbers still apply: merge (per account) instead of losing the notes
                                store_annotation_items(db, keep["id"], normalize_annotations(load_annotation_items(db, keep["id"], owner) + moved), owner)
                        db.execute("INSERT OR IGNORE INTO user_favorites (user_id, doc_id, created_at) SELECT user_id, ?, created_at FROM user_favorites WHERE doc_id = ?",
                                   (keep["id"], extra["id"]))
                        db.execute("""INSERT OR IGNORE INTO collection_items (collection_id, doc_id, position, is_read, added_at)
                                      SELECT collection_id, ?, position, is_read, added_at FROM collection_items WHERE doc_id = ?""",
                                   (keep["id"], extra["id"]))
                        db.execute("UPDATE doc_links SET src_doc = ? WHERE src_doc = ?", (keep["id"], extra["id"]))
                        db.execute("UPDATE doc_links SET dst_doc = ? WHERE dst_doc = ?", (keep["id"], extra["id"]))
                        db.execute("DELETE FROM doc_links WHERE src_doc = dst_doc")
        if not dry_run:
            delete_documents(removed)
        result["actions"]["remove_duplicates"] = {"count": len(removed), "items": items[:50]}
    return result


# --------------------------------------------------------------------------- OCR and jobs
@app.get("/ocr/status")
def ocr_status():
    with connect() as db:
        needed = db.execute("SELECT COUNT(*) AS n FROM documents WHERE ocr_status IN ('needed', 'failed')").fetchone()["n"]
        active = db.execute("SELECT COUNT(*) AS n FROM jobs WHERE status IN ('queued', 'running')").fetchone()["n"]
    return {"available": ocr_engine_available(), "language": OCR_LANG, "auto": AUTO_OCR, "needed": needed, "active_jobs": active,
            "help": "" if ocr_engine_available() else "Install Tesseract in the container, e.g. apt-get install tesseract-ocr tesseract-ocr-eng"}


@app.post("/documents/{doc_id}/ocr")
def start_ocr(doc_id: str):
    with connect() as db:
        require_doc(db, doc_id)
    if not ocr_engine_available():
        raise HTTPException(409, "OCR engine not installed. Install Tesseract (apt-get install tesseract-ocr) in the container.")
    return {"job_id": enqueue_job("ocr", doc_id)}


@app.post("/ocr/scan")
def ocr_scan():
    """Queue OCR for every document that has little or no extractable text."""
    if not ocr_engine_available():
        raise HTTPException(409, "OCR engine not installed. Install Tesseract (apt-get install tesseract-ocr) in the container.")
    with connect() as db:
        ids = [r["id"] for r in db.execute("SELECT id FROM documents WHERE ocr_status IN ('needed', 'failed') ORDER BY added_at")]
    for doc_id in ids:
        enqueue_job("ocr", doc_id)
    return {"queued": len(ids)}


@app.get("/jobs")
def list_jobs(limit: int = Query(50, ge=1, le=200)):
    with connect() as db:
        rows = db.execute("""SELECT j.*, COALESCE(d.title, d.filename, 'Deleted document') AS title FROM jobs j
                             LEFT JOIN documents d ON d.id = j.doc_id
                             ORDER BY CASE j.status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, j.created_at DESC LIMIT ?""",
                          (limit,)).fetchall()
    return {"items": [dict(r) for r in rows]}


@app.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    with connect() as db:
        row = db.execute("SELECT kind, doc_id, status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row or row["status"] not in ("queued", "running"):
            raise HTTPException(404, "No active job with that id.")
        db.execute("UPDATE jobs SET status = 'cancelled', message = 'Cancelled', finished_at = ? WHERE id = ?", (now_ms(), job_id))
        if row["kind"] == "ocr" and row["status"] == "queued":
            db.execute("UPDATE documents SET ocr_status = 'needed' WHERE id = ?", (row["doc_id"],))
    return {"status": "cancelled"}


@app.post("/jobs/{job_id}/retry")
def retry_job(job_id: str):
    """Put a failed job back in the queue without touching the document by hand."""
    with connect() as db:
        job = db.execute("SELECT id, kind, doc_id, status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not job:
            raise HTTPException(404, "Job not found.")
        if job["status"] != "failed":
            raise HTTPException(409, "Only failed jobs can be retried.")
        if not db.execute("SELECT 1 FROM documents WHERE id = ?", (job["doc_id"],)).fetchone():
            raise HTTPException(409, "The document no longer exists, so this job cannot be retried.")
        if db.execute("SELECT 1 FROM jobs WHERE kind = ? AND doc_id = ? AND status IN ('queued', 'running') AND id != ?",
                      (job["kind"], job["doc_id"], job_id)).fetchone():
            raise HTTPException(409, "This document already has an active job of the same kind.")
    if job["kind"] == "ocr" and not ocr_engine_available():
        raise HTTPException(409, "OCR engine not installed. Install Tesseract (apt-get install tesseract-ocr) in the container.")
    with connect() as db:
        cur = db.execute("""UPDATE jobs SET status = 'queued', done = 0, total = 0, message = 'Waiting in queue (retry)',
                            started_at = NULL, finished_at = NULL WHERE id = ? AND status = 'failed'""", (job_id,))
        if not cur.rowcount:
            raise HTTPException(409, "This job is no longer in a failed state.")
        if job["kind"] == "ocr":
            db.execute("UPDATE documents SET ocr_status = 'queued', ocr_message = '' WHERE id = ?", (job["doc_id"],))
    JOB_QUEUE.put(job_id)
    return {"status": "queued", "job_id": job_id}


@app.post("/jobs/clear")
def clear_jobs():
    with connect() as db:
        db.execute("DELETE FROM jobs WHERE status NOT IN ('queued', 'running')")
    return {"status": "cleared"}


# --------------------------------------------------------------------------- backup status and controls
def list_backup_archives() -> list:
    if not BACKUP_DIR.is_dir():
        return []
    items = sorted(BACKUP_DIR.glob("docuvault-*.tar.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"name": p.name, "size_bytes": p.stat().st_size, "modified": int(p.stat().st_mtime * 1000)} for p in items]


def backup_summary(status: dict) -> dict:
    reasons, level = [], "ok"

    def flag(new_level, text):
        nonlocal level
        reasons.append(text)
        if new_level == "failed" or (new_level == "warning" and level == "ok"):
            level = new_level

    last, last_ok = status.get("last_backup"), status.get("last_successful_backup")
    if not last:
        flag("warning", "No backup has been made yet.")
    else:
        if not last.get("ok"):
            flag("failed", "The latest backup failed: " + last.get("message", ""))
        age = _age_hours(last_ok)
        if last_ok and age is not None and BACKUP_INTERVAL_HOURS and age > BACKUP_INTERVAL_HOURS * 2 + 1:
            flag("warning", f"The last good backup is {age / 96:.1f} days old.")
        if last_ok and (last_ok.get("offsite") or {}).get("configured") is False:
            flag("warning", "Backups are only stored on this machine. Set PDF_LIBRARY_OFFSITE_DIR to another device or network share.")
        elif last_ok and (last_ok.get("offsite") or {}).get("ok") is False:
            flag("failed", "The off-site copy failed: " + (last_ok["offsite"].get("message") or ""))
    lv = status.get("last_verify")
    if lv and not lv.get("ok"):
        flag("failed", "Archive verification failed: " + lv.get("message", ""))
    lt = status.get("last_test_restore")
    if lt and not lt.get("ok"):
        flag("failed", "The last restore test failed: " + lt.get("message", ""))
    elif last and not status.get("last_successful_test_restore"):
        flag("warning", "A restore has never been tested. Run “Test restore” to prove the backup can recover your library.")
    headline = {"ok": "Backups are healthy", "warning": "Backups need attention", "failed": "Backup problem"}[level]
    if level == "ok" and last_ok:
        headline += f" · last backup {last_ok['time_utc'][:16].replace('T', ' ')} UTC"
    return {"level": level, "headline": headline, "reasons": reasons}


@app.get("/backup/status")
def backup_status():
    status = read_backup_status()
    return {"summary": backup_summary(status), "status": status, "archives": list_backup_archives(),
            "job": dict(BACKUP_JOB), "script_found": BACKUP_SCRIPT.is_file(),
            "config": {"dir": str(BACKUP_DIR), "interval_hours": BACKUP_INTERVAL_HOURS, "offsite_dir": OFFSITE_DIR,
                       "offsite_configured": bool(OFFSITE_DIR), "base": str(BASE),
                       "retention": int(os.environ.get("PDF_LIBRARY_BACKUP_RETENTION", "14") or 14)}}


@app.post("/backup/run")
def backup_run(payload: dict = Body(default={})):
    kind = {"backup": "backup", "verify": "verify", "test-restore": "test-restore"}.get(payload.get("action", "backup"))
    if not kind:
        raise HTTPException(400, "Unknown backup action.")
    extra = []
    archive = payload.get("archive")
    if kind != "backup" and archive:
        if not re.fullmatch(r"docuvault-[0-9TZ]+\.tar\.gz", str(archive)) or not (BACKUP_DIR / archive).is_file():
            raise HTTPException(404, "Archive not found.")
        extra = [str(BACKUP_DIR / archive)]
    if not BACKUP_SCRIPT.is_file():
        raise HTTPException(500, "docuvault_backup.py was not found next to app.py.")
    if not start_backup_thread(kind, extra):
        raise HTTPException(409, "A backup task is already running.")
    return {"status": "started", "action": kind}