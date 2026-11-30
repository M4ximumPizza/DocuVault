from pathlib import Path
import sqlite3

LIBRARY = Path("/pdf-library")
DB = LIBRARY / "metadata" / "library.db"

print("=== NAS PDF Library Diagnostics ===")

folders = ("originals", "inbox", "scripts", "extracted-text", "metadata")
for folder in folders:
    path = LIBRARY / folder
    print(f" - Folder [{folder}]: {'OK' if path.is_dir() else 'MISSING'}")

if DB.is_file():
    try:
        with sqlite3.connect(DB) as conn:
            doc_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            page_count = conn.execute("SELECT COUNT(*) FROM page_search").fetchone()[0]
            print(f"\nDatabase status: HEALTHY")
            print(f" * Total Indexed Documents: {doc_count}")
            print(f" * Total Indexed Pages (FTS5): {page_count}")
    except Exception as e:
        print(f"\nDatabase status: ERROR ({e})")
else:
    print("\nDatabase status: NOT CREATED YET (Will initialize on startup)")

print("\nDiagnostics complete.")