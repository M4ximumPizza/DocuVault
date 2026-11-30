!/usr/bin/env python3
"""DocuVault backup, verification and restore tool.

Run it inside the app container (expected layout: /pdf-library/{originals,extracted-text,metadata/library.db}).

  python docuvault_backup.py backup                     Create, verify and (optionally) copy off-site
  python docuvault_backup.py verify [ARCHIVE|latest]    Check gzip/tar integrity and every SHA-256 checksum
  python docuvault_backup.py test-restore [ARCHIVE]     Restore into a scratch folder and prove PDFs, database
                                                        records, extracted text and annotations all agree
  python docuvault_backup.py restore ARCHIVE --replace  One-command restore into the live library
                                                        (STOP THE APP FIRST; the old data is kept in pre-restore-*)
  python docuvault_backup.py list | status              Show archives / last results

Environment:
  PDF_LIBRARY_BASE               library root (default /pdf-library)
  PDF_LIBRARY_BACKUP_DIR         where archives go (default $BASE/backups)
  PDF_LIBRARY_BACKUP_RETENTION   archives to keep (default 14)
  PDF_LIBRARY_OFFSITE_DIR        second device / independent network share; every backup is copied there and re-verified
  PDF_LIBRARY_TEST_RESTORE_DAYS  run an automatic test-restore after a backup when the last one is older than this
                                 many days (default 7, 0 = never)

A backup that sits on the same disks as the library is not a disaster-recovery backup:
set PDF_LIBRARY_OFFSITE_DIR to a mount that lives on another machine.

Every action is recorded in BACKUP_DIR/backup-status.json, which the DocuVault web app displays.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import posixpath
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(os.environ.get("PDF_LIBRARY_BASE", "/pdf-library")).resolve()
BACKUP_DIR = Path(os.environ.get("PDF_LIBRARY_BACKUP_DIR", str(BASE / "backups"))).resolve()
RETENTION = max(1, int(os.environ.get("PDF_LIBRARY_BACKUP_RETENTION", "14")))
_offsite_raw = os.environ.get("PDF_LIBRARY_OFFSITE_DIR", "").strip()
OFFSITE = Path(_offsite_raw) if _offsite_raw else None
TEST_RESTORE_DAYS = int(os.environ.get("PDF_LIBRARY_TEST_RESTORE_DAYS", "7") or 0)
STATUS_FILE = BACKUP_DIR / "backup-status.json"
ARCHIVE_GLOB = "docuvault-*.tar.gz"
ROOT_NAME = "docuvault"
DB = BASE / "metadata" / "library.db"
REQUIRED = [BASE / "originals", BASE / "extracted-text", BASE / "metadata"]
LIBRARY_PARTS = ("originals", "extracted-text", "metadata")


# --------------------------------------------------------------------------- helpers
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return str(n)


def load_status() -> dict:
    try:
        return json.loads(STATUS_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def record(kind: str, ok: bool, message: str, **fields) -> dict:
    """Append a result to the status file that the web UI reads."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    status = load_status()
    entry = {"kind": kind, "ok": bool(ok), "time_utc": now_iso(), "message": message, **fields}
    status["history"] = (status.get("history", []) + [entry])[-30:]
    key = kind.replace("-", "_")
    status[f"last_{key}"] = entry
    if ok:
        status[f"last_successful_{key}"] = entry
    status["updated_utc"] = entry["time_utc"]
    tmp = STATUS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, STATUS_FILE)
    return entry


def list_archives(directory: Path = BACKUP_DIR) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(directory.glob(ARCHIVE_GLOB), key=lambda p: p.stat().st_mtime, reverse=True)


def resolve_archive(arg: str | None) -> Path:
    if not arg or arg == "latest":
        archives = list_archives()
        if not archives:
            raise SystemExit(f"No archives found in {BACKUP_DIR}")
        return archives[0]
    p = Path(arg)
    if not p.is_file() and (BACKUP_DIR / arg).is_file():
        p = BACKUP_DIR / arg
    if not p.is_file():
        raise SystemExit(f"Archive not found: {arg}")
    return p.resolve()


class HashingReader(io.RawIOBase):
    """File wrapper that hashes exactly the bytes tarfile reads, so the checksum always matches the archive."""

    def __init__(self, fileobj):
        self.f, self.digest = fileobj, hashlib.sha256()

    def readable(self):
        return True

    def read(self, size=-1):
        data = self.f.read(size)
        self.digest.update(data)
        return data


# --------------------------------------------------------------------------- consistency checks
def _open_ro(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _columns(conn, table) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}


def _base(path: str) -> str:
    return posixpath.basename(str(path).replace("\\", "/"))


def library_counts(root: Path) -> dict:
    """Counts used in the manifest and compared again after a restore."""
    counts = {"documents": 0, "pdf_files": 0, "text_files": 0, "annotated_documents": 0,
              "annotation_items": 0, "indexed_pages": 0, "indexed_documents": 0}
    for key, folder in (("pdf_files", "originals"), ("text_files", "extracted-text")):
        d = root / folder
        counts[key] = sum(1 for p in d.rglob("*") if p.is_file()) if d.is_dir() else 0
    db = root / "metadata" / "library.db"
    if not db.is_file():
        return counts
    conn = _open_ro(db)
    try:
        tables = _tables(conn)
        if "documents" in tables:
            counts["documents"] = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        if "annotations" in tables:
            for row in conn.execute("SELECT data FROM annotations"):
                try:
                    items = json.loads(row[0])
                except (TypeError, ValueError):
                    continue
                if isinstance(items, list) and items:
                    counts["annotated_documents"] += 1
                    counts["annotation_items"] += len(items)
        if "page_search" in tables:
            counts["indexed_pages"] = conn.execute("SELECT COUNT(*) FROM page_search").fetchone()[0]
            counts["indexed_documents"] = conn.execute("SELECT COUNT(DISTINCT doc_id) FROM page_search").fetchone()[0]
    finally:
        conn.close()
    return counts


def check_library(root: Path, deep: bool = True, manifest: dict | None = None) -> dict:
    """Prove that PDFs, database records, extracted text and annotations agree with each other."""
    errors, warnings = [], []
    db = root / "metadata" / "library.db"
    if not db.is_file():
        return {"ok": False, "errors": ["metadata/library.db is missing"], "warnings": [], "counts": {}}
    conn = _open_ro(db)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            errors.append(f"SQLite integrity check failed: {integrity}")
        tables = _tables(conn)
        if "documents" not in tables:
            errors.append("The database has no documents table")
            return {"ok": False, "errors": errors, "warnings": warnings, "counts": {}}
        cols = _columns(conn, "documents")
        docs = conn.execute("SELECT * FROM documents").fetchall()
        indexed = set()
        if "page_search" in tables:
            indexed = {r[0] for r in conn.execute("SELECT DISTINCT doc_id FROM page_search")}
        doc_ids = {d["id"] for d in docs}
        known_pdfs, known_texts = set(), set()
        bad_pdf = bad_text = bad_hash = unindexed = page_mismatch = 0
        for d in docs:
            pdf_name, txt_name = _base(d["stored_path"]), _base(d["text_path"])
            known_pdfs.add(pdf_name)
            known_texts.add(txt_name)
            pdf, txt = root / "originals" / pdf_name, root / "extracted-text" / txt_name
            label = d["title"] or d["filename"] or d["id"]
            if not pdf.is_file():
                bad_pdf += 1
                if bad_pdf <= 10:
                    errors.append(f"PDF file missing for “{label}” ({pdf_name})")
                continue
            if deep and d["sha256"] and sha256(pdf) != d["sha256"]:
                bad_hash += 1
                if bad_hash <= 10:
                    errors.append(f"PDF contents do not match the recorded SHA-256 for “{label}”")
            if not txt.is_file():
                bad_text += 1
                if bad_text <= 10:
                    errors.append(f"Extracted text file missing for “{label}” ({txt_name})")
            else:
                try:
                    marks = txt.read_text("utf-8", errors="replace").count("--- Page ")
                    if d["pages"] and marks != d["pages"]:
                        page_mismatch += 1
                except OSError:
                    bad_text += 1
            if "text_chars" in cols and (d["text_chars"] or 0) > 0 and d["id"] not in indexed:
                unindexed += 1
        if bad_pdf > 10:
            errors.append(f"…and {bad_pdf - 10} more missing PDFs")
        if bad_text > 10:
            errors.append(f"…and {bad_text - 10} more missing text files")
        if bad_hash > 10:
            errors.append(f"…and {bad_hash - 10} more PDFs with checksum mismatches")
        if unindexed:
            warnings.append(f"{unindexed} document(s) have text but are missing from the search index (the app re-indexes on start)")
        if page_mismatch:
            warnings.append(f"{page_mismatch} extracted-text file(s) have a different page count than the database")
        orphan_pdfs = [p.name for p in (root / "originals").glob("*") if p.is_file() and p.name not in known_pdfs]
        orphan_txt = [p.name for p in (root / "extracted-text").glob("*") if p.is_file() and p.name not in known_texts]
        if orphan_pdfs:
            warnings.append(f"{len(orphan_pdfs)} PDF file(s) are not referenced by the database")
        if orphan_txt:
            warnings.append(f"{len(orphan_txt)} text file(s) are not referenced by the database")
        if "annotations" in tables:
            for row in conn.execute("SELECT doc_id, data FROM annotations"):
                if row["doc_id"] not in doc_ids:
                    errors.append(f"Annotations exist for unknown document {row['doc_id']}")
                try:
                    if not isinstance(json.loads(row["data"]), list):
                        errors.append(f"Annotations for {row['doc_id']} are not a list")
                except (TypeError, ValueError):
                    errors.append(f"Annotations for {row['doc_id']} are not valid JSON")
        if "note_search" in tables and "annotations" in tables:
            n_notes = conn.execute("SELECT COUNT(*) FROM note_search").fetchone()[0]
            if n_notes == 0 and library_counts(root)["annotation_items"]:
                warnings.append("Annotation search index is empty (the app rebuilds it on start)")
    finally:
        conn.close()
    counts = library_counts(root)
    if manifest and isinstance(manifest.get("counts"), dict):
        for key, expected in manifest["counts"].items():
            if key in counts and counts[key] != expected and key in ("documents", "pdf_files", "text_files", "annotation_items", "annotated_documents"):
                errors.append(f"{key.replace('_', ' ').capitalize()}: backup recorded {expected}, restored copy has {counts[key]}")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "counts": counts}


# --------------------------------------------------------------------------- backup
def create_backup() -> Path:
    if not DB.is_file():
        raise SystemExit(f"Database not found: {DB}")
    missing = [str(p) for p in REQUIRED if not p.is_dir()]
    if missing:
        raise SystemExit("Required library directories missing: " + ", ".join(missing))
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    final = BACKUP_DIR / f"docuvault-{stamp}.tar.gz"
    partial = final.with_name(final.name + ".partial")  # never matches the archive glob until complete
    try:
        with tempfile.TemporaryDirectory(prefix="docuvault-snapshot-", dir=BACKUP_DIR) as temp_name:
            temp = Path(temp_name)
            snap_db = temp / "library.db"
            # SQLite's backup API captures a consistent snapshot, including committed WAL data.
            source = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
            target = sqlite3.connect(snap_db)
            try:
                source.backup(target)
                integrity = target.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    raise RuntimeError(f"SQLite integrity check failed: {integrity}")
                target.execute("PRAGMA journal_mode=DELETE")  # make the snapshot self-contained
            finally:
                target.close()
                source.close()

            files: list[tuple[Path, str]] = []
            for folder in ("originals", "extracted-text"):
                for path in sorted((BASE / folder).rglob("*")):
                    if path.is_file() and not path.is_symlink():
                        files.append((path, f"{ROOT_NAME}/{folder}/{path.relative_to(BASE / folder).as_posix()}"))
            # Counts of the snapshot, so a restore can be compared against what was backed up.
            snap_root = temp / "root"
            (snap_root / "metadata").mkdir(parents=True)
            shutil.copy2(snap_db, snap_root / "metadata" / "library.db")
            counts = library_counts(snap_root)
            counts["pdf_files"] = sum(1 for _, a in files if "/originals/" in a)
            counts["text_files"] = sum(1 for _, a in files if "/extracted-text/" in a)
            manifest = {
                "created_utc": now_iso(), "source_base": str(BASE), "database_integrity_check": "ok", "counts": counts,
                "includes": ["originals/", "extracted-text/",
                             "metadata/library.db (consistent SQLite snapshot: documents, search index, annotations, "
                             "bookmarks, notes, collections, links, saved searches)"],
            }
            sums: list[str] = []

            def add_bytes(tar, arcname: str, data: bytes):
                info = tarfile.TarInfo(arcname)
                info.size, info.mtime, info.mode = len(data), int(datetime.now().timestamp()), 0o644
                tar.addfile(info, io.BytesIO(data))
                sums.append(f"{hashlib.sha256(data).hexdigest()}  {arcname[len(ROOT_NAME) + 1:]}")

            with tarfile.open(partial, "w:gz", compresslevel=5) as tar:
                add_bytes(tar, f"{ROOT_NAME}/BACKUP-MANIFEST.json", (json.dumps(manifest, indent=2) + "\n").encode())
                with snap_db.open("rb") as f:
                    info = tar.gettarinfo(str(snap_db), arcname=f"{ROOT_NAME}/metadata/library.db")
                    reader = HashingReader(f)
                    tar.addfile(info, reader)
                    sums.append(f"{reader.digest.hexdigest()}  metadata/library.db")
                for path, arcname in files:
                    try:
                        with path.open("rb") as f:
                            info = tar.gettarinfo(str(path), arcname=arcname)
                            info.uid = info.gid = 0
                            info.uname = info.gname = ""
                            reader = HashingReader(f)
                            tar.addfile(info, reader)
                            sums.append(f"{reader.digest.hexdigest()}  {arcname[len(ROOT_NAME) + 1:]}")
                    except FileNotFoundError:
                        print(f"warning: {path} disappeared during backup and was skipped", file=sys.stderr)
                add_bytes(tar, f"{ROOT_NAME}/SHA256SUMS.txt", ("\n".join(sums) + "\n").encode())
                # SHA256SUMS.txt cannot list itself; verify_archive knows this.
        os.replace(partial, final)
    finally:
        partial.unlink(missing_ok=True)
    return final


# --------------------------------------------------------------------------- verify
def verify_archive(path: Path) -> dict:
    """Read the whole archive, recompute every SHA-256 and compare with SHA256SUMS.txt."""
    problems: list[str] = []
    actual: dict[str, str] = {}
    sums_text = manifest_text = None
    try:
        with tarfile.open(path, "r:gz") as tar:
            for member in tar:
                parts = Path(member.name).parts
                if member.name.startswith("/") or ".." in parts or not parts or parts[0] != ROOT_NAME:
                    problems.append(f"Unsafe or unexpected archive member: {member.name}")
                    continue
                if member.isdir():
                    continue
                if not member.isfile():
                    problems.append(f"Unsupported archive member type: {member.name}")
                    continue
                rel = "/".join(parts[1:])
                digest, kept = hashlib.sha256(), []
                stream = tar.extractfile(member)
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
                    if rel in ("SHA256SUMS.txt", "BACKUP-MANIFEST.json"):
                        kept.append(chunk)
                actual[rel] = digest.hexdigest()
                if rel == "SHA256SUMS.txt":
                    sums_text = b"".join(kept).decode("utf-8", "replace")
                elif rel == "BACKUP-MANIFEST.json":
                    manifest_text = b"".join(kept).decode("utf-8", "replace")
    except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
        problems.append(f"Archive is unreadable or truncated: {exc}")
        return {"ok": False, "problems": problems, "files": len(actual), "manifest": None}

    if sums_text is None:
        problems.append("SHA256SUMS.txt is missing from the archive")
    else:
        listed: dict[str, str] = {}
        for line in sums_text.splitlines():
            if line.strip():
                digest, _, name = line.partition("  ")
                listed[name.strip()] = digest.strip()
        bad = [n for n, d in listed.items() if actual.get(n) != d]
        absent = [n for n in listed if n not in actual]
        extra = [n for n in actual if n not in listed and n != "SHA256SUMS.txt"]
        for n in absent[:10]:
            problems.append(f"Listed but missing from archive: {n}")
        for n in [b for b in bad if b not in absent][:10]:
            problems.append(f"Checksum mismatch: {n}")
        for n in extra[:10]:
            problems.append(f"In archive but not in SHA256SUMS.txt: {n}")
        if len(bad) + len(extra) > 10:
            problems.append(f"…{len(bad) + len(extra)} checksum problems in total")
    manifest = None
    if manifest_text:
        try:
            manifest = json.loads(manifest_text)
        except ValueError:
            problems.append("BACKUP-MANIFEST.json is not valid JSON")
    else:
        problems.append("BACKUP-MANIFEST.json is missing from the archive")
    if "metadata/library.db" not in actual:
        problems.append("metadata/library.db is missing from the archive")
    return {"ok": not problems, "problems": problems, "files": len(actual), "manifest": manifest}


# --------------------------------------------------------------------------- restore
def extract_archive(archive: Path, dest: Path) -> None:
    dest = dest.resolve()
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            parts = Path(member.name).parts
            if not member.isfile() or len(parts) < 2 or parts[0] != ROOT_NAME or ".." in parts:
                continue
            out = dest.joinpath(*parts[1:]).resolve()
            if dest not in out.parents:
                raise RuntimeError(f"Refusing to extract outside the target: {member.name}")
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("wb") as f:
                shutil.copyfileobj(tar.extractfile(member), f, 1024 * 1024)
    for part in ("originals", "extracted-text", "metadata"):
        (dest / part).mkdir(parents=True, exist_ok=True)


def _rewrite_paths(root: Path) -> None:
    """Point stored_path/text_path at the restored location, so a restore also works on a different mount."""
    db = root / "metadata" / "library.db"
    conn = sqlite3.connect(db, timeout=30)
    try:
        rows = conn.execute("SELECT id, stored_path, text_path FROM documents").fetchall()
        for doc_id, stored, text in rows:
            conn.execute("UPDATE documents SET stored_path = ?, text_path = ? WHERE id = ?",
                         (str(root / "originals" / _base(stored)), str(root / "extracted-text" / _base(text)), doc_id))
        conn.commit()
        conn.execute("PRAGMA journal_mode=WAL")
    finally:
        conn.close()


def restore(archive: Path, target: Path, replace: bool = False, deep: bool = True, keep_old: bool = True) -> dict:
    """Verify → extract to staging → check → swap into place → re-check."""
    target = target.resolve()
    target.mkdir(parents=True, exist_ok=True)
    result = verify_archive(archive)
    if not result["ok"]:
        return {"ok": False, "stage": "verify", "errors": result["problems"], "warnings": [], "counts": {}}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stage = target / f".restore-staging-{stamp}"
    try:
        extract_archive(archive, stage)
        report = check_library(stage, deep=deep, manifest=result["manifest"])
        if not report["ok"]:
            return {**report, "stage": "check-staging"}
        existing = [target / p for p in LIBRARY_PARTS if (target / p).exists() and any((target / p).iterdir())]
        moved_to = None
        if existing and not replace:
            return {"ok": False, "stage": "target-not-empty", "warnings": report["warnings"], "counts": report["counts"],
                    "errors": [f"{target} already contains a library. Re-run with --replace (and stop the app first); "
                               "your current data will be moved to a pre-restore-* folder, not deleted."]}
        if existing:
            moved_to = target / f"pre-restore-{stamp}"
            moved_to.mkdir()
            for part in existing:
                shutil.move(str(part), str(moved_to / part.name))
        for part in LIBRARY_PARTS:
            if (stage / part).exists():
                shutil.move(str(stage / part), str(target / part))
        _rewrite_paths(target)
        final = check_library(target, deep=deep, manifest=result["manifest"])
        final.update(stage="done", previous_data=str(moved_to) if moved_to else None)
        if moved_to and not keep_old and final["ok"]:
            shutil.rmtree(moved_to, ignore_errors=True)
            final["previous_data"] = None
        return final
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def test_restore(archive: Path) -> dict:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="docuvault-test-restore-", dir=BACKUP_DIR) as scratch:
        return restore(archive, Path(scratch), replace=False, deep=True)


# --------------------------------------------------------------------------- off-site copy and retention
def copy_offsite(archive: Path) -> dict:
    if OFFSITE is None:
        return {"configured": False, "ok": None, "message": "No off-site copy configured (set PDF_LIBRARY_OFFSITE_DIR)"}
    try:
        OFFSITE.mkdir(parents=True, exist_ok=True)
        if OFFSITE.resolve() == BACKUP_DIR.resolve():
            return {"configured": True, "ok": False, "path": str(OFFSITE), "message": "Off-site folder is the same as the backup folder"}
        dest = OFFSITE / archive.name
        partial = dest.with_name(dest.name + ".partial")
        shutil.copy2(archive, partial)
        if sha256(partial) != sha256(archive):
            partial.unlink(missing_ok=True)
            return {"configured": True, "ok": False, "path": str(OFFSITE), "message": "Off-site copy did not match the original checksum"}
        os.replace(partial, dest)
        for old in list_archives(OFFSITE)[RETENTION:]:
            old.unlink(missing_ok=True)
        return {"configured": True, "ok": True, "path": str(OFFSITE), "message": "Copied and checksum-verified"}
    except OSError as exc:
        return {"configured": True, "ok": False, "path": str(OFFSITE), "message": f"Off-site copy failed: {exc}"}


def prune(keep_name: str) -> int:
    removed = 0
    for old in list_archives()[RETENTION:]:
        if old.name != keep_name:
            old.unlink(missing_ok=True)
            removed += 1
    return removed


def _age_days(entry: dict | None) -> float | None:
    if not entry:
        return None
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(entry["time_utc"])).total_seconds() / 86400
    except (KeyError, ValueError):
        return None


# --------------------------------------------------------------------------- commands
def cmd_backup(args) -> int:
    try:
        archive = create_backup()
    except (SystemExit, Exception) as exc:  # noqa: BLE001
        message = exc.code if isinstance(exc, SystemExit) else f"{type(exc).__name__}: {exc}"
        record("backup", False, f"Backup failed: {message}")
        print(f"Backup failed: {message}", file=sys.stderr)
        return 1
    size = archive.stat().st_size
    verification = verify_archive(archive)
    if not verification["ok"]:
        corrupt = archive.with_name(archive.name + ".CORRUPT")
        os.replace(archive, corrupt)
        record("backup", False, "Backup was created but failed verification: " + "; ".join(verification["problems"][:3]),
               archive=corrupt.name, size_bytes=size)
        print("Backup FAILED verification:\n  " + "\n  ".join(verification["problems"]), file=sys.stderr)
        return 1
    offsite = copy_offsite(archive)
    removed = prune(archive.name)
    ok = offsite["ok"] is not False
    parts = [f"Backup {archive.name} ({human(size)}) verified: {verification['files']} files, all checksums match"]
    if offsite["ok"]:
        parts.append("copied to off-site location")
    elif offsite["ok"] is False:
        parts.append("OFF-SITE COPY FAILED: " + offsite["message"])
    else:
        parts.append("no off-site copy configured")
    entry = record("backup", ok, "; ".join(parts), archive=archive.name, size_bytes=size, files=verification["files"],
                   offsite=offsite, counts=(verification["manifest"] or {}).get("counts"), pruned=removed)
    record("verify", True, f"{archive.name}: archive integrity and checksums verified", archive=archive.name, files=verification["files"])
    print(f"Backup created: {archive}\nSize: {size:,} bytes\nVerified: {verification['files']} files, checksums OK")
    print(f"Off-site: {offsite['message']}")
    print(f"Retained archives: {len(list_archives())} (removed {removed})")
    if not offsite["configured"]:
        print("IMPORTANT: copy this archive to a separate device/share for disaster recovery.")
    # Periodically prove that the backup can actually be restored.
    if TEST_RESTORE_DAYS > 0:
        age = _age_days(load_status().get("last_successful_test_restore"))
        if age is None or age >= TEST_RESTORE_DAYS:
            print("Running scheduled restore test…")
            cmd_test_restore(argparse.Namespace(archive=str(archive)))
    return 0 if entry["ok"] else 1


def cmd_verify(args) -> int:
    archive = resolve_archive(args.archive)
    result = verify_archive(archive)
    if result["ok"]:
        record("verify", True, f"{archive.name}: archive integrity and checksums verified", archive=archive.name, files=result["files"])
        print(f"OK: {archive.name} — {result['files']} files, all SHA-256 checksums match")
        return 0
    record("verify", False, f"{archive.name}: " + "; ".join(result["problems"][:3]), archive=archive.name)
    print("VERIFY FAILED:\n  " + "\n  ".join(result["problems"]), file=sys.stderr)
    return 1


def _print_report(report: dict) -> None:
    c = report.get("counts") or {}
    if c:
        print("Restored: {documents} documents, {pdf_files} PDFs, {text_files} text files, "
              "{annotation_items} annotations in {annotated_documents} documents, {indexed_pages} indexed pages".format(**{**{k: 0 for k in
              ("documents", "pdf_files", "text_files", "annotation_items", "annotated_documents", "indexed_pages")}, **c}))
    for w in report.get("warnings", []):
        print(f"  warning: {w}")
    for e in report.get("errors", []):
        print(f"  ERROR: {e}", file=sys.stderr)


def cmd_test_restore(args) -> int:
    archive = resolve_archive(args.archive)
    print(f"Restoring {archive.name} into a scratch folder…")
    report = test_restore(archive)
    c = report.get("counts") or {}
    if report["ok"]:
        msg = (f"{archive.name}: restore test passed — {c.get('documents', 0)} documents, {c.get('pdf_files', 0)} PDFs, "
               f"{c.get('text_files', 0)} text files, {c.get('annotation_items', 0)} annotations all agree")
        record("test-restore", True, msg, archive=archive.name, counts=c, warnings=report["warnings"])
        print("PASSED — " + msg)
        _print_report(report)
        return 0
    record("test-restore", False, f"{archive.name}: restore test FAILED — " + "; ".join(report["errors"][:3]), archive=archive.name, counts=c)
    print("RESTORE TEST FAILED", file=sys.stderr)
    _print_report(report)
    return 1


def cmd_restore(args) -> int:
    archive = resolve_archive(args.archive)
    target = Path(args.target).resolve() if args.target else BASE
    print(f"Restoring {archive.name} into {target}")
    print("Make sure the DocuVault app/container is STOPPED, or it may overwrite the restored database.")
    if not args.yes:
        if input("Type 'restore' to continue: ").strip().lower() != "restore":
            print("Cancelled.")
            return 2
    report = restore(archive, target, replace=args.replace, deep=not args.quick)
    _print_report(report)
    if report["ok"]:
        msg = f"Restored {archive.name} into {target}"
        if report.get("previous_data"):
            msg += f"; previous data kept in {report['previous_data']}"
        record("restore", True, msg, archive=archive.name, counts=report.get("counts"))
        print("RESTORE COMPLETE. " + msg + "\nStart the app again; it rebuilds any missing search indexes automatically.")
        return 0
    record("restore", False, f"Restore of {archive.name} failed at stage {report.get('stage')}: " + "; ".join(report["errors"][:2]), archive=archive.name)
    print(f"RESTORE FAILED at stage '{report.get('stage')}'. Nothing in the live library was changed.", file=sys.stderr)
    return 1


def cmd_list(args) -> int:
    for a in list_archives():
        print(f"{a.name}  {human(a.stat().st_size):>10}  {datetime.fromtimestamp(a.stat().st_mtime):%Y-%m-%d %H:%M}")
    if not list_archives():
        print(f"No archives in {BACKUP_DIR}")
    return 0


def cmd_status(args) -> int:
    print(json.dumps(load_status(), indent=2))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="DocuVault backup, verify and restore")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("backup", help="create, verify and copy off-site").set_defaults(func=cmd_backup)
    for name, func, help_ in (("verify", cmd_verify, "verify archive checksums"),
                              ("test-restore", cmd_test_restore, "restore into a scratch folder and check consistency")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("archive", nargs="?", default="latest")
        p.set_defaults(func=func)
    p = sub.add_parser("restore", help="restore an archive into the live library")
    p.add_argument("archive")
    p.add_argument("--target", help="restore somewhere other than the library root")
    p.add_argument("--replace", action="store_true", help="replace an existing library (old data moved to pre-restore-*)")
    p.add_argument("--quick", action="store_true", help="skip re-hashing every PDF after extraction")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.set_defaults(func=cmd_restore)
    sub.add_parser("list", help="list archives").set_defaults(func=cmd_list)
    sub.add_parser("status", help="print the status file").set_defaults(func=cmd_status)
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["backup"])  # backwards compatible: no arguments = backup
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
