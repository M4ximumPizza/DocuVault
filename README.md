# DocuVault — Self-Hosted PDF Research Library

DocuVault is a self-hosted, multi-user PDF management and research workspace built with FastAPI, SQLite (with FTS5 full-text search), and PDF.js. It allows you to organize, search, annotate, and back up your PDF collection entirely on your own hardware without modifying the original files.

---

## Core Features

* **Non-Destructive Storage & Deduplication:** Original PDFs are stored untouched and hashed with SHA-256 upon upload to prevent duplicate imports. Extracted text is stored separately alongside the originals.
* **Full-Text Search (SQLite FTS5):** Searches across the full text of every page, document metadata (titles, authors, categories, tags), and personal annotations. Supports boolean operators (`AND`, `OR`, `NOT`), exact phrases, and field prefixes (`author:`, `tag:`, `category:`, `type:`).
* **Continuous PDF Reader & Annotations:** Built on PDF.js with a selectable text layer, text highlighting, freehand pen/marker drawing, sticky notes, page bookmarks, section markers, and table-of-contents outline navigation.
* **Research Synthesis & Organization:** Group documents into collections or ordered reading lists with progress tracking, link related pages across different documents, write multi-source research notes, and export all notes to Markdown.
* **Built-in OCR Processing:** Background job queue powered by Tesseract OCR (via PyMuPDF) to extract searchable text from scanned or image-only PDFs.
* **Multi-User & Role-Based Access Control:** Supports `admin` and `reader` roles using Argon2id password hashing and HTTP-only session cookies. Readers can browse, search, and maintain private highlights, notes, favorites, and collections without altering the shared library.
* **Library Health & Automated Backups:** Includes a diagnostic health dashboard to detect missing files, checksum mismatches, or unindexed documents, alongside an automated backup, verification, and restore tool (`docuvault_backup.py`).

---

## Architecture & Directory Layout

DocuVault separates application code from library data. By default, data is stored under `/pdf-library` (configurable via `PDF_LIBRARY_BASE`):

```text
/pdf-library/
├── originals/        # Immutable PDF files stored by internal document ID
├── extracted-text/   # Plain-text extractions separated by page markers
├── inbox/            # Temporary upload spooling directory
├── metadata/         # library.db (SQLite database & FTS5 search indexes)
└── backups/          # Compressed .tar.gz archives and backup-status.json
```

### Repository Files

* `app.py` — Main FastAPI backend, authentication middleware, background OCR/indexing workers, and REST API.
* `index.html` — Single-file frontend application containing the UI, CSS themes (dark/light), and PDF.js reader.
* `docuvault_backup.py` — Standalone CLI and background module for creating, SHA-256 verifying, test-restoring, and restoring library backups.
* `docuvault_users.py` — CLI utility for creating and managing user accounts directly against the database.
* `library.py` — Quick command-line diagnostic script to check directory presence and database health.

---

## Requirements & Installation
## Requirements & Installation

### 1. System Requirements

* **Python:** 3.10 or newer
* **pip:** Python package installer (included with most Python installations)
* **Tesseract OCR (Optional):** Required only for OCR processing of scanned or image-only PDFs.
  * Debian/Ubuntu: `sudo apt-get install tesseract-ocr tesseract-ocr-eng`
  * macOS (Homebrew): `brew install tesseract`

### 2. Clone the Repository

Clone the repository and navigate into the project directory:

```bash
git clone https://github.com/M4ximumPizza/DocuVault.git
cd DocuVault
```

### 3. Create a Python Virtual Environment

DocuVault should be installed and run inside a dedicated Python virtual environment. This keeps its dependencies isolated from system-wide Python packages and other projects.

Create the environment:

```bash
python3 -m venv .venv
```

Activate it:

**Linux / macOS:**
```bash
source .venv/bin/activate
```

**Windows (PowerShell):**
```powershell
.\.venv\Scripts\Activate.ps1
```

Once activated, your terminal should indicate that the virtual environment is active, usually by displaying `(.venv)` before the command prompt.

### 4. Install Python Dependencies

With the virtual environment activated, install the required packages:

```bash
python -m pip install --upgrade pip
python -m pip install fastapi uvicorn python-multipart pymupdf argon2-cffi
```

**Note:** `pymupdf` provides the `fitz` module used for PDF parsing, text extraction, and OCR integration. Uvicorn is required to serve the FastAPI application.

### 5. Configure the Library Data Directory

By default, DocuVault stores its library data under `/pdf-library`. You can specify a different location using `PDF_LIBRARY_BASE`.

For example:

**Linux / macOS:**
```bash
export PDF_LIBRARY_BASE="$HOME/docuvault-data"
```

**Windows (PowerShell):**
```powershell
$env:PDF_LIBRARY_BASE="$HOME\docuvault-data"
```

Choose a location with sufficient storage space and appropriate read/write permissions.

### 6. Create the Initial Administrator Account

With the virtual environment still activated, create an administrator account:

```bash
python docuvault_users.py add admin --role admin
```

The utility will securely prompt you for the account password.

### 7. Start the Application with Uvicorn

DocuVault uses FastAPI and must be served through an ASGI server such as Uvicorn.

From the project directory, with the virtual environment activated, run:

```bash
uvicorn app:app --host 0.0.0.0 --port 8000
```

Alternatively, you can use Python's module invocation:

```bash
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

The application will be available at:

```text
http://localhost:8000
```

Open the address in your browser and sign in using your administrator account.

### 8. Stopping and Restarting the Application

To stop the server, press `Ctrl + C` in the terminal running Uvicorn.

When starting DocuVault again, navigate to the project directory and reactivate the virtual environment before launching Uvicorn:

```bash
source .venv/bin/activate
python -m uvicorn app:app --host 0.0.0.0 --port 8000
```

**Important:** The virtual environment must be activated whenever running DocuVault or its Python command-line utilities. If you open a new terminal, you must activate it again.

### 9. Updating Dependencies

To update the installed dependencies, activate the virtual environment and run:

```bash
python -m pip install --upgrade fastapi uvicorn python-multipart pymupdf argon2-cffi
```

---

## Configuration (Environment Variables)

All settings are configured via environment variables:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `PDF_LIBRARY_BASE` | `/pdf-library` | Root directory for PDFs, extracted text, database, and backups. |
| `PDF_LIBRARY_FRONTEND` | `./index.html` | Path to `index.html` if located outside the application directory. |
| `PDF_LIBRARY_OCR_LANG` | `eng` | Tesseract language code(s) used during OCR (e.g., `eng`, `eng+fra`). |
| `PDF_LIBRARY_OCR_DPI` | `200` | Rendering resolution in DPI when running OCR on scanned pages. |
| `PDF_LIBRARY_AUTO_OCR` | `0` | Set to `1` to automatically queue OCR for newly uploaded image-only PDFs. |
| `PDF_LIBRARY_BACKUP_DIR` | `$BASE/backups` | Directory where `.tar.gz` backup archives are stored. |
| `PDF_LIBRARY_BACKUP_INTERVAL_HOURS` | `96` | Hours between automatic background backups (`0` disables scheduled backups). |
| `PDF_LIBRARY_BACKUP_RETENTION` | `14` | Number of backup archives to keep before pruning older ones. |
| `PDF_LIBRARY_OFFSITE_DIR` | *(empty)* | Optional path to a secondary mount/network share for off-site backup copies. |
| `PDF_LIBRARY_TEST_RESTORE_DAYS` | `7` | Automatically run a scratch restore test if the last test is older than $N$ days (`0` disables). |
| `DOCUVAULT_ADMIN_USER` | *(empty)* | Optional username to auto-create on first startup if no users exist. |
| `DOCUVAULT_ADMIN_PASSWORD` | *(empty)* | Optional password for `DOCUVAULT_ADMIN_USER` on first startup. |
| `DOCUVAULT_COOKIE_SECURE` | `auto` | Session cookie `Secure` flag behavior (`auto`, `always`, or `never`). |
| `DOCUVAULT_TRUSTED_ORIGINS` | *(empty)* | Comma-separated list of trusted origins for CSRF validation behind reverse proxies. |

---

## Command-Line Utilities

### User Management (`docuvault_users.py`)

Manage user accounts directly from the terminal (passwords are prompted securely and never passed as CLI arguments):

```bash
# Create an administrator
python docuvault_users.py add admin --role admin

# Create a read-only user
python docuvault_users.py add alex --role reader

# List all accounts
python docuvault_users.py list

# Reset a user's password (signs them out of all active sessions)
python docuvault_users.py passwd alex

# Change role, disable, enable, or delete an account
python docuvault_users.py role alex admin
python docuvault_users.py disable alex
python docuvault_users.py enable alex
python docuvault_users.py delete alex
```

### Backups & Disaster Recovery (`docuvault_backup.py`)

Backups take a consistent SQLite snapshot (including WAL data), package `originals/`, `extracted-text/`, and `metadata/library.db` into a `.tar.gz` archive, generate a `SHA256SUMS.txt` manifest, and verify every checksum.

```bash
# Create a backup, verify checksums, and copy off-site (if configured)
python docuvault_backup.py backup

# Verify the latest (or a specific) archive
python docuvault_backup.py verify latest

# Extract to a temporary folder and verify database/file consistency
python docuvault_backup.py test-restore latest

# Restore an archive into the live library (STOP THE WEB SERVER FIRST)
# Existing library folders are safely moved to a pre-restore-* directory
python docuvault_backup.py restore /path/to/docuvault-YYYYMMDDTHHMMSSZ.tar.gz --replace
```

### Diagnostics (`library.py`)

Check that expected folders exist and view document/page index counts:

```bash
python library.py
```

---

## Keyboard Shortcuts

* `Ctrl + K` / `⌘ + K` — Open global search
* `?` — Open the keyboard shortcuts cheat sheet
* `Esc` — Close dialogs, popovers, or the PDF reader (or clear batch selection)
* **Inside the PDF Reader:**
  * `V` — Text selection tool
  * `H` — Highlight tool
  * `P` — Freehand pen tool
  * `M` — Freehand marker tool
  * `N` — Sticky note tool
  * `B` — Bookmark current page
  * `←` / `→` — Previous / Next page
  * `Ctrl + S` / `⌘ + S` — Save annotations immediately
