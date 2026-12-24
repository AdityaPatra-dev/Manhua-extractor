import os
import re
import sqlite3
import hashlib
import hmac
import secrets
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from typing import Dict, List, Optional, Any, Tuple

DEFAULT_DB_PATH = os.environ.get("MANHUA_DB_PATH") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "library.db")

def get_connection(db_path: str = None) -> sqlite3.Connection:
    target_path = db_path or os.environ.get("MANHUA_DB_PATH") or DEFAULT_DB_PATH
    conn = sqlite3.connect(target_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    except Exception:
        pass
    return conn

def init_db(db_path: str = DEFAULT_DB_PATH) -> None:
    """Initialize SQLite database schemas for series, chapters, downloads, and site diagnostics."""
    conn = get_connection(db_path)
    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS series (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                alt_titles TEXT,
                author TEXT,
                artist TEXT,
                status TEXT DEFAULT 'Ongoing',
                synopsis TEXT,
                cover_url TEXT,
                cover_path TEXT,
                source_url TEXT,
                engine TEXT,
                sort_order INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS chapters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                series_id INTEGER NOT NULL,
                chapter_num REAL NOT NULL,
                chapter_slug TEXT,
                title TEXT,
                source_url TEXT,
                panel_count INTEGER DEFAULT 0,
                file_path TEXT,
                file_format TEXT,
                file_size INTEGER DEFAULT 0,
                status TEXT DEFAULT 'pending', -- pending, downloading, completed, failed
                read_status INTEGER DEFAULT 0,  -- 0: unread, 1: reading, 2: completed
                last_read_page INTEGER DEFAULT 0,
                downloaded_at TIMESTAMP,
                FOREIGN KEY (series_id) REFERENCES series(id) ON DELETE CASCADE,
                UNIQUE (series_id, chapter_num)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS site_diagnostics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT UNIQUE NOT NULL,
                domain TEXT NOT NULL,
                engine_detected TEXT,
                status TEXT NOT NULL, -- PASS, PARTIAL, BLOCKED, FAILED
                panels_found INTEGER DEFAULT 0,
                next_chapter_found INTEGER DEFAULT 0,
                protection TEXT,
                last_checked TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                notes TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS promo_signatures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT,
                phash TEXT UNIQUE NOT NULL,
                match_threshold INTEGER DEFAULT 10,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS search_cache (
                query_hash TEXT PRIMARY KEY,
                query_string TEXT NOT NULL,
                results_json TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at TIMESTAMP NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS series_sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
                source_key TEXT NOT NULL,
                source_name TEXT NOT NULL,
                source_url TEXT NOT NULL,
                total_chapters INTEGER DEFAULT 0,
                latest_chapter_num REAL DEFAULT 0,
                quality_tag TEXT DEFAULT 'Standard',
                latency_ms INTEGER DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(series_id, source_key)
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS cloudflare_clearance_cache (
                domain TEXT PRIMARY KEY,
                cookie_string TEXT NOT NULL,
                user_agent TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at TIMESTAMP NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS library_folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                sort_order INTEGER DEFAULT 0,
                color TEXT DEFAULT '#4f46e5',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS folder_items (
                folder_id INTEGER NOT NULL REFERENCES library_folders(id) ON DELETE CASCADE,
                series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
                sort_order INTEGER DEFAULT 0,
                added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (folder_id, series_id)
            )
        """)

        # Migration columns for series table
        try:
            conn.execute("ALTER TABLE series ADD COLUMN anilist_id INTEGER")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE series ADD COLUMN mal_id INTEGER")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE library_folders ADD COLUMN description TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE series ADD COLUMN mangadex_id TEXT")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE series ADD COLUMN genres TEXT")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE series ADD COLUMN tags TEXT")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE series ADD COLUMN year INTEGER")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE series ADD COLUMN sort_order INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE series ADD COLUMN auto_update INTEGER DEFAULT 1")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("UPDATE series SET auto_update = 1 WHERE auto_update IS NULL")
        except Exception:
            pass
        try:
            conn.execute("ALTER TABLE chapters ADD COLUMN read_status INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE chapters ADD COLUMN last_read_page INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE chapters ADD COLUMN downloaded_at TIMESTAMP")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE series ADD COLUMN is_private INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE library_folders ADD COLUMN is_private INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("UPDATE series SET is_private = 0 WHERE is_private IS NULL")
            conn.execute("UPDATE library_folders SET is_private = 0 WHERE is_private IS NULL")
        except Exception:
            pass

        # Deduplicate any existing duplicate series records sharing the same normalized title
        try:
            dup_rows = conn.execute("""
                SELECT lower(trim(title)) as norm_title, COUNT(*) as cnt
                FROM series
                WHERE title IS NOT NULL AND lower(trim(title)) != 'unknown series'
                GROUP BY lower(trim(title))
                HAVING cnt > 1
            """).fetchall()

            for dup in dup_rows:
                norm_title = dup["norm_title"]
                series_records = conn.execute("""
                    SELECT id FROM series
                    WHERE lower(trim(title)) = ?
                    ORDER BY id ASC
                """, (norm_title,)).fetchall()
                if len(series_records) > 1:
                    primary_id = series_records[0]["id"]
                    other_ids = [r["id"] for r in series_records[1:]]
                    placeholders = ",".join("?" for _ in other_ids)
                    conn.execute(f"""
                        UPDATE OR IGNORE chapters
                        SET series_id = ?
                        WHERE series_id IN ({placeholders})
                    """, [primary_id] + other_ids)
                    conn.execute(f"""
                        DELETE FROM chapters
                        WHERE series_id IN ({placeholders})
                    """, other_ids)
                    conn.execute(f"""
                        DELETE FROM series
                        WHERE id IN ({placeholders})
                    """, other_ids)
        except Exception:
            pass

    conn.close()
    try:
        migrate_legacy_user_data(db_path)
    except Exception:
        pass
    try:
        fix_legacy_hitomi_series(db_path)
    except Exception:
        pass
    try:
        consolidate_duplicate_series(db_path)
    except Exception:
        pass

def migrate_legacy_user_data(db_path: str = DEFAULT_DB_PATH) -> None:
    """
    Seamless migration for users upgrading from older versions:
    1. Backfills downloaded_at for existing completed chapters from file mtime or series creation.
    2. Establishes a clean read_status baseline so existing libraries don't light up with false unread badges.
    3. Moving forward, newly downloaded chapters will track download dates and trigger unread badges properly.
    """
    conn = get_connection(db_path)
    try:
        with conn:
            # 1. Backfill downloaded_at from disk mtime for chapters that were completed before this version
            rows = conn.execute("""
                SELECT id, file_path, status, downloaded_at
                FROM chapters
                WHERE status = 'completed' AND (downloaded_at IS NULL OR downloaded_at = '')
            """).fetchall()

            for r in rows:
                ch_id = r["id"]
                fpath = r["file_path"]
                dl_time = None
                if fpath and os.path.exists(fpath):
                    try:
                        mtime = os.path.getmtime(fpath)
                        dl_time = datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    except Exception:
                        pass
                if not dl_time:
                    dl_time = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                conn.execute("UPDATE chapters SET downloaded_at = ? WHERE id = ?", (dl_time, ch_id))

            # 2. Exclude old/existing series from static manga websites & completed series from future auto-updates
            conn.execute("""
                UPDATE series
                SET auto_update = 0
                WHERE engine IN ('hitomi', 'hentaifox', 'threehentai', 'nhentaito', 'nhentaicom', 'hentainame', 'comicland')
                   OR slug LIKE 'hitomi%'
                   OR slug LIKE 'hentaifox%'
                   OR slug LIKE '3hentai%'
                   OR slug LIKE '%threehentai%'
                   OR slug LIKE 'nhentai%'
                   OR slug LIKE 'comicland%'
                   OR source_url LIKE '%hitomi.la%'
                   OR source_url LIKE '%hentaifox.com%'
                   OR source_url LIKE '%3hentai.net%'
                   OR source_url LIKE '%nhentai.net%'
                   OR source_url LIKE '%nhentai.to%'
                   OR source_url LIKE '%nhentai.xxx%'
                   OR source_url LIKE '%nhentai.com%'
                   OR source_url LIKE '%nhentai.io%'
                   OR source_url LIKE '%hentai.name%'
                   OR source_url LIKE '%comicland.org%'
                   OR source_url LIKE '%e-hentai.org%'
                   OR source_url LIKE '%exhentai.org%'
                   OR source_url LIKE '%tsumino.com%'
                   OR source_url LIKE '%pururin.io%'
                   OR lower(status) IN ('completed', 'finished', 'cancelled', 'ended')
                   OR id IN (
                       SELECT DISTINCT series_id FROM chapters
                       WHERE source_url LIKE '%hitomi.la%'
                          OR source_url LIKE '%hentaifox.com%'
                          OR source_url LIKE '%3hentai.net%'
                          OR source_url LIKE '%nhentai.net%'
                          OR source_url LIKE '%nhentai.to%'
                          OR source_url LIKE '%nhentai.xxx%'
                          OR source_url LIKE '%nhentai.com%'
                          OR source_url LIKE '%nhentai.io%'
                          OR source_url LIKE '%hentai.name%'
                          OR source_url LIKE '%comicland.org%'
                          OR source_url LIKE '%e-hentai.org%'
                          OR source_url LIKE '%exhentai.org%'
                          OR source_url LIKE '%tsumino.com%'
                          OR source_url LIKE '%pururin.io%'
                   )
            """)

            # 3. Establish reading baseline for legacy data (runs once upon upgrade)
            # Only runs if v2_6_baseline_migrated setting is not yet recorded.
            setting_row = conn.execute("SELECT value FROM settings WHERE key = 'v2_6_baseline_migrated'").fetchone()
            if not setting_row or str(setting_row["value"]) != "1":
                series_rows = conn.execute("SELECT id FROM series").fetchall()
                for s_row in series_rows:
                    s_id = s_row["id"]
                    chaps = conn.execute("""
                        SELECT id, chapter_num, read_status, last_read_page, panel_count, status
                        FROM chapters
                        WHERE series_id = ?
                        ORDER BY chapter_num ASC
                    """, (s_id,)).fetchall()

                    if not chaps:
                        continue

                    # If the user was reading a specific chapter (last_read_page > 0 or read_status == 1)
                    reading_chaps = [c for c in chaps if (c["last_read_page"] or 0) > 0 or (c["read_status"] or 0) == 1]
                    if reading_chaps:
                        curr_chap = reading_chaps[-1]
                        curr_num = curr_chap["chapter_num"]
                        # Chapters prior to current reading chapter were completed
                        conn.execute("""
                            UPDATE chapters
                            SET read_status = 2
                            WHERE series_id = ? AND chapter_num < ? AND status = 'completed'
                        """, (s_id, curr_num))
                        # Current chapter: if read past the end, mark completed, else reading
                        if (curr_chap["last_read_page"] or 0) >= (curr_chap["panel_count"] or 1) and (curr_chap["panel_count"] or 0) > 0:
                            conn.execute("UPDATE chapters SET read_status = 2 WHERE id = ?", (curr_chap["id"],))
                    else:
                        # Legacy series with completed chapters where read_status was never recorded:
                        # Mark existing completed chapters as read so existing libraries start clean.
                        conn.execute("""
                            UPDATE chapters
                            SET read_status = 2
                            WHERE series_id = ? AND status = 'completed' AND (read_status IS NULL OR read_status = 0)
                        """, (s_id,))

                conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('v2_6_baseline_migrated', '1')")
    except Exception:
        pass
    finally:
        conn.close()

def fix_legacy_hitomi_series(db_path: str = DEFAULT_DB_PATH) -> None:
    """Repair any legacy Hitomi series records that were merged under slug='hitomi'."""
    conn = get_connection(db_path)
    try:
        with conn:
            hitomi_series = conn.execute("SELECT id, title, slug, source_url FROM series WHERE slug = 'hitomi' OR engine = 'hitomi'").fetchall()
            for s in hitomi_series:
                s_id = s["id"]
                chaps = conn.execute("SELECT id, title, source_url, file_path, chapter_num FROM chapters WHERE series_id = ? ORDER BY id ASC", (s_id,)).fetchall()
                if len(chaps) <= 1 and s["slug"] != "hitomi":
                    continue
                from extractors.hitomi import HitomiExtractor
                for idx, ch in enumerate(chaps):
                    c_url = ch["source_url"] or ""
                    gid = HitomiExtractor.extract_gallery_id(c_url)
                    if not gid and ch["file_path"]:
                        m = re.search(r'[-_](\d{5,9})\.(?:cbz|pdf)$', ch["file_path"])
                        if m:
                            gid = int(m.group(1))
                    if not gid:
                        gid = HitomiExtractor.extract_gallery_id(s["source_url"] or "")

                    if gid:
                        target_slug = f"hitomi-{gid}"
                        if idx == 0:
                            ginfo = HitomiExtractor.fetch_gallery_info(gid)
                            t = (ginfo.get("title") or ginfo.get("japanese_title")) if ginfo else s["title"]
                            conn.execute("UPDATE series SET slug = ?, title = ? WHERE id = ?", (target_slug, t or s["title"], s_id))
                        else:
                            ginfo = HitomiExtractor.fetch_gallery_info(gid)
                            t = (ginfo.get("title") or ginfo.get("japanese_title")) if ginfo else (ch["title"] or f"Hitomi Gallery {gid}")
                            cov = HitomiExtractor.build_thumbnail_url(ginfo["files"][0]["hash"]) if (ginfo and ginfo.get("files")) else None
                            desc = ""
                            arts = []
                            if ginfo:
                                d_lines = []
                                if ginfo.get("type"): d_lines.append(f"Type: {ginfo.get('type').title()}")
                                if ginfo.get("language"): d_lines.append(f"Language: {ginfo.get('language').title()}")
                                arts = [a.get("artist") for a in (ginfo.get("artists") or []) if a and a.get("artist")]
                                if arts: d_lines.append(f"Artist(s): {', '.join(arts)}")
                                tgs = [t.get("tag") for t in (ginfo.get("tags") or []) if t and t.get("tag")]
                                if tgs: d_lines.append(f"Tags: {', '.join(tgs)}")
                                desc = "\n".join(d_lines)
                            cur = conn.execute("""
                                INSERT INTO series (slug, title, author, status, synopsis, cover_url, source_url, engine)
                                VALUES (?, ?, ?, 'Completed', ?, ?, ?, 'hitomi')
                            """, (target_slug, t, ", ".join(arts) if arts else None, desc, cov, c_url or f"https://hitomi.la/reader/{gid}.html"))
                            new_s_id = cur.lastrowid
                            conn.execute("UPDATE chapters SET series_id = ?, chapter_num = 1.0 WHERE id = ?", (new_s_id, ch["id"]))
    except Exception:
        pass
    finally:
        conn.close()

# --- Series Operations ---

def get_or_create_series(
    slug: str,
    title: str,
    alt_titles: Optional[str] = None,
    author: Optional[str] = None,
    status: str = "Ongoing",
    synopsis: Optional[str] = None,
    cover_url: Optional[str] = None,
    source_url: Optional[str] = None,
    engine: Optional[str] = None,
    db_path: str = DEFAULT_DB_PATH
) -> int:
    conn = get_connection(db_path)
    clean_title = (title or "").strip()
    is_hitomi = (engine == "hitomi") or (slug and str(slug).lower().startswith("hitomi"))

    # Strip any trailing chapter or episode indicators from the title (except for Hitomi where works are standalone)
    if not is_hitomi:
        clean_title = re.sub(r'(?:[-—|:]\s*)?(?:chapter|episode|ep|ch|vol|volume|#)\s*[\d\.\-]+.*', '', clean_title, flags=re.I).strip(' -:|—')
        clean_title = re.sub(r'\s+[\d\.\-]+(?:\s*raw|\s*end)?$', '', clean_title, flags=re.I).strip(' -:|—')
    if not clean_title:
        clean_title = (title or "").strip()

    clean_slug = (slug or "").strip().lower()
    if not is_hitomi:
        # Strip chapter numbering suffix from slug (e.g. island-of-stars-and-chains-1 -> island-of-stars-and-chains)
        clean_slug = re.sub(r'[-_](?:chapter|episode|ch|ep|vol|volume)?[-_.]?\d+(?:\.\d+)?$', '', clean_slug, flags=re.I)

        # If slug looks like a chapter number or unknown, derive from clean_title if available
        is_chapter_slug = bool(clean_slug and (clean_slug.startswith("ch") or clean_slug.isdigit() or re.search(r'^(?:ch(?:apter)?|ep(?:isode)?)[-_.]?\d+|^\d+(?:\.\d+)?$', clean_slug, re.I)))
        if (is_chapter_slug or not clean_slug or clean_slug == "unknown-series") and clean_title and clean_title.lower() != "unknown series":
            clean_slug = re.sub(r'[^a-z0-9]+', '-', clean_title.lower()).strip('-')

    try:
        with conn:
            row = None
            # 1. Match by slug
            if clean_slug and clean_slug != "unknown-series":
                row = conn.execute("SELECT id, title FROM series WHERE slug = ?", (clean_slug,)).fetchone()

            # For Hitomi, galleries are unique per slug (hitomi-<id>) or source_url - do NOT merge with other series!
            if not is_hitomi:
                # 2. Match by exact/case-insensitive title
                if not row and clean_title and clean_title.lower() != "unknown series":
                    row = conn.execute("SELECT id, title FROM series WHERE lower(trim(title)) = lower(trim(?))", (clean_title,)).fetchone()

                # 3. Match by normalized title slug
                if not row and clean_title and clean_title.lower() != "unknown series":
                    title_slug = re.sub(r'[^a-z0-9]+', '-', clean_title.lower()).strip('-')
                    if title_slug:
                        row = conn.execute("SELECT id, title FROM series WHERE slug = ?", (title_slug,)).fetchone()

                # 4. Match using is_same_series across existing series to prevent duplicate cards
                if not row and clean_title and clean_title.lower() != "unknown series":
                    all_s = conn.execute("SELECT id, title, slug FROM series WHERE engine != 'hitomi'").fetchall()
                    from core.search.clustering import is_same_series
                    for s_item in all_s:
                        if is_same_series(clean_title, s_item["title"]):
                            row = s_item
                            break
            elif not row and source_url:
                # For Hitomi, if slug didn't match, check if exact source_url was registered
                row = conn.execute("SELECT id, title FROM series WHERE source_url = ?", (source_url,)).fetchone()

            if row:
                series_id = row["id"]
                conn.execute("""
                    UPDATE series 
                    SET title = coalesce(nullif(?, ''), title),
                        author = coalesce(?, author),
                        synopsis = coalesce(?, synopsis),
                        cover_url = coalesce(?, cover_url),
                        source_url = coalesce(?, source_url),
                        engine = coalesce(?, engine),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (clean_title or title, author, synopsis, cover_url, source_url, engine, series_id))
                return series_id

            # Automatically set auto_update = 0 for static manga websites and completed titles
            is_static_manga = False
            if engine and str(engine).lower() in STATIC_ENGINES:
                is_static_manga = True
            elif clean_slug and any(str(clean_slug).lower().startswith(p) for p in ("hitomi", "hentaifox", "threehentai", "3hentai", "nhentai", "comicland", "tsumino", "pururin", "hentainame")):
                is_static_manga = True
            elif source_url and any(d in str(source_url).lower() for d in STATIC_DOMAINS):
                is_static_manga = True
            elif status and str(status).strip().lower() in ("completed", "finished", "cancelled", "ended"):
                is_static_manga = True

            init_auto_update = 0 if is_static_manga else 1

            cursor = conn.execute("""
                INSERT INTO series (slug, title, alt_titles, author, status, synopsis, cover_url, source_url, engine, auto_update)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (clean_slug or slug, clean_title or title, alt_titles, author, status, synopsis, cover_url, source_url, engine, init_auto_update))
            return cursor.lastrowid
    finally:
        conn.close()

def consolidate_duplicate_series(db_path: str = DEFAULT_DB_PATH) -> int:
    """
    Find series records that are duplicates of the same series
    (e.g., created per-chapter like 'Series 1' vs 'Series 2'),
    reassign all chapters to the canonical series, and remove the duplicates.
    """
    from core.search.clustering import is_same_series
    conn = get_connection(db_path)
    merged_count = 0
    try:
        with conn:
            all_series = conn.execute("SELECT id, slug, title, cover_path, cover_url, source_url, engine FROM series ORDER BY id ASC").fetchall()
            canonical_map: Dict[int, int] = {}

            for i, s1 in enumerate(all_series):
                s1_id = s1["id"]
                if s1_id in canonical_map:
                    continue
                s1_engine = s1["engine"] or ""
                s1_is_hitomi = (s1_engine == "hitomi") or (s1["slug"] and s1["slug"].lower().startswith("hitomi"))
                if s1_is_hitomi:
                    # Hitomi galleries are unique standalone works, never consolidate across different gallery IDs
                    continue

                t1 = re.sub(r'(?:[-—|:]\s*)?(?:chapter|episode|ep|ch|vol|volume|#)\s*[\d\.\-]+.*', '', s1["title"], flags=re.I).strip(' -:|—')
                t1 = re.sub(r'\s+[\d\.\-]+(?:\s*raw|\s*end)?$', '', t1, flags=re.I).strip(' -:|—')
                if not t1:
                    t1 = s1["title"]

                slug1 = re.sub(r'[-_](?:chapter|episode|ch|ep|vol|volume)?[-_.]?\d+(?:\.\d+)?$', '', s1["slug"], flags=re.I)

                for j in range(i + 1, len(all_series)):
                    s2 = all_series[j]
                    s2_id = s2["id"]
                    if s2_id in canonical_map:
                        continue
                    s2_engine = s2["engine"] or ""
                    s2_is_hitomi = (s2_engine == "hitomi") or (s2["slug"] and s2["slug"].lower().startswith("hitomi"))
                    if s2_is_hitomi:
                        continue

                    t2 = re.sub(r'(?:[-—|:]\s*)?(?:chapter|episode|ep|ch|vol|volume|#)\s*[\d\.\-]+.*', '', s2["title"], flags=re.I).strip(' -:|—')
                    t2 = re.sub(r'\s+[\d\.\-]+(?:\s*raw|\s*end)?$', '', t2, flags=re.I).strip(' -:|—')
                    if not t2:
                        t2 = s2["title"]

                    slug2 = re.sub(r'[-_](?:chapter|episode|ch|ep|vol|volume)?[-_.]?\d+(?:\.\d+)?$', '', s2["slug"], flags=re.I)

                    if slug1 == slug2 or t1.lower() == t2.lower() or is_same_series(t1, t2):
                        canonical_map[s2_id] = s1_id

            for dup_id, can_id in canonical_map.items():
                dup_chaps = conn.execute("SELECT id, chapter_num, file_path FROM chapters WHERE series_id = ?", (dup_id,)).fetchall()
                for ch in dup_chaps:
                    existing = conn.execute("SELECT id FROM chapters WHERE series_id = ? AND chapter_num = ?", (can_id, ch["chapter_num"])).fetchone()
                    if not existing:
                        conn.execute("UPDATE chapters SET series_id = ? WHERE id = ?", (can_id, ch["id"]))
                    else:
                        conn.execute("DELETE FROM chapters WHERE id = ?", (ch["id"],))

                conn.execute("DELETE FROM series WHERE id = ?", (dup_id,))
                merged_count += 1

            # Clean up titles and slugs for canonical series (exempt Hitomi)
            for s in all_series:
                if s["id"] not in canonical_map:
                    s_engine = s["engine"] or ""
                    if s_engine != "hitomi" and not (s["slug"] and s["slug"].lower().startswith("hitomi")):
                        clean_t = re.sub(r'(?:[-—|:]\s*)?(?:chapter|episode|ep|ch|vol|volume|#)\s*[\d\.\-]+.*', '', s["title"], flags=re.I).strip(' -:|—')
                        clean_t = re.sub(r'\s+[\d\.\-]+(?:\s*raw|\s*end)?$', '', clean_t, flags=re.I).strip(' -:|—')
                        clean_slug = re.sub(r'[-_](?:chapter|episode|ch|ep|vol|volume)?[-_.]?\d+(?:\.\d+)?$', '', s["slug"], flags=re.I)
                        if clean_t and (clean_t != s["title"] or clean_slug != s["slug"]):
                            conn.execute("UPDATE series SET title = ?, slug = coalesce(nullif(?, ''), slug) WHERE id = ?", (clean_t, clean_slug, s["id"]))
    finally:
        conn.close()
    return merged_count


def update_series_cover(series_id: int, cover_path: str, cover_url: Optional[str] = None, db_path: str = DEFAULT_DB_PATH) -> bool:
    """Update series record with locally downloaded cover image path."""
    conn = get_connection(db_path)
    with conn:
        conn.execute("""
            UPDATE series
            SET cover_path = ?,
                cover_url = coalesce(?, cover_url),
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (cover_path, cover_url, series_id))
    conn.close()
    return True

STATIC_DOMAINS = {
    "hitomi.la", "hentaifox.com", "3hentai.net", "nhentai.net",
    "nhentai.to", "nhentai.xxx", "nhentai.com", "nhentai.io", "hentai.name",
    "comicland.org", "e-hentai.org", "exhentai.org", "tsumino.com", "pururin.io",
    "asmhentai.com", "simply-hentai.com", "imhentai.xxx", "hentai2read.com", "fakku.net"
}
STATIC_ENGINES = {
    "hitomi", "hentaifox", "threehentai", "nhentaito",
    "nhentaicom", "hentainame", "comicland"
}

def is_series_updatable(
    series: Dict[str, Any],
    chaps: Optional[List[Dict[str, Any]]] = None,
    conn: Optional[sqlite3.Connection] = None,
    db_path: str = DEFAULT_DB_PATH
) -> Tuple[bool, str]:
    """
    Check if a series should be checked for periodic updates.
    Excludes static manga archives, single-volume/gallery sites, completed titles, and manually disabled series.
    Returns (can_update, reason).
    """
    if not series:
        return False, "Invalid series data"

    # 1. Static one-shot / manga gallery engines
    engine = str(series.get("engine") or "").strip().lower()
    if engine in STATIC_ENGINES:
        return False, f"Static manga source ({engine})"

    # 2. Slug pattern match (for legacy entries e.g. hitomi-1234, nhentai-5678, etc.)
    slug = str(series.get("slug") or "").strip().lower()
    if slug:
        for prefix in ("hitomi", "hentaifox", "threehentai", "3hentai", "nhentai", "comicland", "tsumino", "pururin", "hentainame", "e-hentai", "exhentai"):
            if slug == prefix or slug.startswith(prefix + "-") or slug.startswith(prefix + "_"):
                return False, f"Static manga source ({prefix})"

    # 3. URL domain match (checking netloc and full URL for mirrors)
    url = str(series.get("source_url") or "").strip()
    if url:
        parsed = urlparse(url)
        domain = (parsed.netloc or "").lower()
        url_lower = url.lower()
        if any(d in domain or d in url_lower for d in STATIC_DOMAINS):
            return False, f"Static manga website ({domain or 'gallery'})"

    # 4. Deep check on chapters for legacy data where series source_url or engine was missing
    if chaps:
        for cr in chaps:
            ch_url = (cr.get("source_url") or "").lower()
            for d in STATIC_DOMAINS:
                if d in ch_url:
                    return False, f"Static manga website ({d})"
    else:
        series_id = series.get("id")
        if series_id:
            try:
                active_conn = conn or get_connection(db_path)
                chap_rows = active_conn.execute("""
                    SELECT source_url FROM chapters 
                    WHERE series_id = ? AND source_url IS NOT NULL AND source_url != ''
                    LIMIT 5
                """, (series_id,)).fetchall()
                if not conn:
                    active_conn.close()
                for cr in chap_rows:
                    ch_url = (cr["source_url"] or "").lower()
                    for d in STATIC_DOMAINS:
                        if d in ch_url:
                            return False, f"Static manga website ({d})"
            except Exception:
                pass

    # 5. Completed / Finished status
    status = str(series.get("status") or "").strip().lower()
    if status in ("completed", "finished", "cancelled", "ended"):
        return False, "Series status is Completed"

    # 6. Explicit user toggle or database flag
    auto_up = series.get("auto_update")
    if auto_up is not None and int(auto_up) == 0:
        return False, "Auto-update disabled"

    return True, "Eligible for updates"

def _calc_release_schedule(latest_dl_str: Optional[str]) -> Tuple[str, str, Optional[str]]:
    """Calculate next expected release window based on a 7-day chapter cadence."""
    if not latest_dl_str:
        return "Weekly release (~7 days)", "Weekly", None
    try:
        clean = latest_dl_str.replace("T", " ").split(".")[0]
        dt = datetime.strptime(clean, "%Y-%m-%d %H:%M:%S")
    except Exception:
        try:
            dt = datetime.strptime(latest_dl_str[:10], "%Y-%m-%d")
        except Exception:
            return "Weekly release (~7 days)", "Weekly", None

    expected = dt + timedelta(days=7)
    now = datetime.now()
    diff_days = (expected - now).total_seconds() / 86400.0

    exp_date_str = expected.strftime("%Y-%m-%d")
    if diff_days > 1.0:
        days_int = int(round(diff_days))
        return f"Expected ~{expected.strftime('%b %d')} (in {days_int}d)", f"In {days_int}d", exp_date_str
    elif diff_days > 0.0:
        return f"Expected tomorrow ({expected.strftime('%b %d')})", "Tomorrow", exp_date_str
    else:
        overdue_days = int(abs(diff_days))
        if overdue_days <= 1:
            return "Expected now (weekly cadence)", "Due now", exp_date_str
        return f"Due soon (last ch ~{overdue_days + 7}d ago)", "Due soon", exp_date_str

def set_series_auto_update(series_id: int, auto_update: int, db_path: str = DEFAULT_DB_PATH) -> bool:
    """Enable or disable automated chapter update checks for a specific series."""
    conn = get_connection(db_path)
    with conn:
        conn.execute("UPDATE series SET auto_update = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (auto_update, series_id))
    conn.close()
    return True

def _attach_resume_info(s: Dict[str, Any], conn: sqlite3.Connection) -> None:
    """Compute exact chapter to resume reading for a series, unread badge status, and release anticipation."""
    try:
        raw_chaps = conn.execute("""
            SELECT *
            FROM chapters
            WHERE series_id = ?
            ORDER BY chapter_num ASC
        """, (s["id"],)).fetchall()
        chaps = [dict(r) for r in raw_chaps]
    except Exception:
        chaps = []

    resume_chap = None
    if chaps:
        def get_rs(c):
            return c["read_status"] if "read_status" in c.keys() else 0
        def get_stat(c):
            return c["status"] if "status" in c.keys() else "completed"

        # 1. Currently reading chapter (read_status = 1)
        reading = [c for c in chaps if get_rs(c) == 1]
        if reading:
            resume_chap = reading[-1]
        else:
            # 2. Completed chapters (read_status = 2) -> Next unread chapter
            completed = [c for c in chaps if get_rs(c) == 2]
            if completed:
                max_comp = max(c["chapter_num"] for c in completed)
                unread_after = [c for c in chaps if c["chapter_num"] > max_comp and get_rs(c) < 2]
                if unread_after:
                    resume_chap = unread_after[0]
                else:
                    resume_chap = completed[-1]
            else:
                # 3. First downloaded chapter or first chapter
                comp_chaps = [c for c in chaps if get_stat(c) == "completed"]
                resume_chap = comp_chaps[0] if comp_chaps else chaps[0]

    if resume_chap:
        s["resume_chapter_id"] = resume_chap["id"]
        s["resume_chapter_num"] = resume_chap["chapter_num"]
        title_val = resume_chap["title"] if "title" in resume_chap.keys() else None
        s["resume_chapter_title"] = title_val or f"Chapter {resume_chap['chapter_num']}"
        s["last_read_page"] = (resume_chap["last_read_page"] if "last_read_page" in resume_chap.keys() else 0) or 0
        s["read_status"] = (resume_chap["read_status"] if "read_status" in resume_chap.keys() else 0) or 0
    else:
        s["resume_chapter_id"] = None
        s["resume_chapter_num"] = None
        s["resume_chapter_title"] = None
        s["last_read_page"] = 0
        s["read_status"] = 0

    # Downloaded chapters
    comp_chaps = [c for c in chaps if (c.get("status") == "completed") or (c.get("file_path") and os.path.exists(c.get("file_path")))]

    # Red dot indicator: True if downloaded chapters exist and user hasn't read up to the latest one
    if comp_chaps:
        latest_dl_ch = max(comp_chaps, key=lambda c: c.get("chapter_num", 0))
        latest_rs = (latest_dl_ch.get("read_status") if "read_status" in latest_dl_ch else 0) or 0
        s["has_unread"] = bool(latest_rs < 2)
        s["unread_count"] = sum(1 for c in comp_chaps if ((c.get("read_status") if "read_status" in c else 0) or 0) < 2)
        
        # Downloaded date tracking
        dated_chaps = [c for c in comp_chaps if c.get("downloaded_at")]
        if dated_chaps:
            newest_dated = max(dated_chaps, key=lambda c: str(c.get("downloaded_at") or ""))
            s["latest_downloaded_at"] = str(newest_dated.get("downloaded_at"))
            s["latest_downloaded_chapter_num"] = newest_dated.get("chapter_num")
        else:
            s["latest_downloaded_at"] = None
            s["latest_downloaded_chapter_num"] = None
    else:
        s["has_unread"] = False
        s["unread_count"] = 0
        s["latest_downloaded_at"] = None
        s["latest_downloaded_chapter_num"] = None

    # Updatability and release anticipation
    can_update, reason = is_series_updatable(s, chaps=chaps, conn=conn)
    s["updatable"] = can_update
    s["updatable_reason"] = reason

    status_lower = str(s.get("status") or "").strip().lower()
    if status_lower in ("completed", "finished", "cancelled", "ended"):
        s["next_expected_desc"] = "Series Completed"
        s["next_expected_short"] = "Completed"
        s["next_expected_date"] = None
    elif not can_update and "Static" in reason:
        s["next_expected_desc"] = "Static Archive (Single Release)"
        s["next_expected_short"] = "Static"
        s["next_expected_date"] = None
    elif s.get("latest_downloaded_at"):
        desc, short_desc, exp_date = _calc_release_schedule(s["latest_downloaded_at"])
        s["next_expected_desc"] = desc
        s["next_expected_short"] = short_desc
        s["next_expected_date"] = exp_date
    else:
        s["next_expected_desc"] = "Weekly release (~7 days)"
        s["next_expected_short"] = "Weekly"
        s["next_expected_date"] = None


def get_all_series(db_path: str = DEFAULT_DB_PATH, private_only: Optional[bool] = False) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    where_clause = ""
    if private_only is False:
        where_clause = "WHERE COALESCE(s.is_private, 0) = 0"
    elif private_only is True:
        where_clause = "WHERE COALESCE(s.is_private, 0) = 1"

    rows = conn.execute(f"""
        SELECT s.*, 
               COUNT(c.id) as total_chapters,
               SUM(CASE WHEN c.status = 'completed' THEN 1 ELSE 0 END) as downloaded_chapters
        FROM series s
        LEFT JOIN chapters c ON s.id = c.series_id
        {where_clause}
        GROUP BY s.id
        ORDER BY s.sort_order ASC, s.updated_at DESC
    """).fetchall()
    series_list = [dict(r) for r in rows]
    for s in series_list:
        _attach_resume_info(s, conn)
    conn.close()
    return series_list

def get_series_by_id(series_id: int, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM series WHERE id = ?", (series_id,)).fetchone()
    if not row:
        conn.close()
        return None
    s = dict(row)
    _attach_resume_info(s, conn)
    conn.close()
    return s

def delete_series(series_id: int, db_path: str = DEFAULT_DB_PATH) -> bool:
    conn = get_connection(db_path)
    with conn:
        conn.execute("DELETE FROM chapters WHERE series_id = ?", (series_id,))
        conn.execute("DELETE FROM folder_items WHERE series_id = ?", (series_id,))
        # Dissolve any folders that have become empty
        conn.execute("DELETE FROM library_folders WHERE id NOT IN (SELECT DISTINCT folder_id FROM folder_items)")
        cursor = conn.execute("DELETE FROM series WHERE id = ?", (series_id,))
    conn.close()
    return cursor.rowcount > 0

def delete_chapter(chapter_id: int, db_path: str = DEFAULT_DB_PATH) -> bool:
    conn = get_connection(db_path)
    with conn:
        cursor = conn.execute("DELETE FROM chapters WHERE id = ?", (chapter_id,))
    conn.close()
    return cursor.rowcount > 0

# --- Chapter Operations ---

def add_or_update_chapter(
    series_id: int,
    chapter_num: float,
    chapter_slug: Optional[str] = None,
    title: Optional[str] = None,
    source_url: Optional[str] = None,
    panel_count: int = 0,
    file_path: Optional[str] = None,
    file_format: Optional[str] = None,
    file_size: int = 0,
    status: str = "pending",
    db_path: str = DEFAULT_DB_PATH
) -> int:
    conn = get_connection(db_path)
    try:
        with conn:
            row = conn.execute(
                "SELECT id FROM chapters WHERE series_id = ? AND chapter_num = ?",
                (series_id, chapter_num)
            ).fetchone()

            if row:
                chap_id = row["id"]
                conn.execute("""
                    UPDATE chapters 
                    SET chapter_slug = coalesce(?, chapter_slug),
                        title = coalesce(?, title),
                        source_url = coalesce(?, source_url),
                        panel_count = CASE WHEN ? > 0 THEN ? ELSE panel_count END,
                        file_path = coalesce(?, file_path),
                        file_format = coalesce(?, file_format),
                        file_size = CASE WHEN ? > 0 THEN ? ELSE file_size END,
                        status = coalesce(?, status),
                        downloaded_at = CASE WHEN ? = 'completed' THEN coalesce(downloaded_at, CURRENT_TIMESTAMP) ELSE downloaded_at END
                    WHERE id = ?
                """, (chapter_slug, title, source_url, panel_count, panel_count, file_path, file_format, file_size, file_size, status, status, chap_id))
                return chap_id

            cursor = conn.execute("""
                INSERT INTO chapters (series_id, chapter_num, chapter_slug, title, source_url, panel_count, file_path, file_format, file_size, status, downloaded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CASE WHEN ? = 'completed' THEN CURRENT_TIMESTAMP ELSE NULL END)
            """, (series_id, chapter_num, chapter_slug, title, source_url, panel_count, file_path, file_format, file_size, status, status))
            return cursor.lastrowid
    finally:
        conn.close()

def get_chapters_for_series(series_id: int, db_path: str = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    rows = conn.execute(
        "SELECT * FROM chapters WHERE series_id = ? ORDER BY chapter_num ASC",
        (series_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_downloaded_chapters_map(series_title: str, db_path: str = DEFAULT_DB_PATH) -> Dict[float, Dict[str, Any]]:
    """Return dictionary mapping chapter_num to local chapter record for quick O(1) status lookup."""
    conn = get_connection(db_path)
    series = conn.execute(
        "SELECT id FROM series WHERE title = ? OR slug = ?",
        (series_title, series_title.lower().replace(' ', '-'))
    ).fetchone()
    if not series:
        conn.close()
        return {}
    rows = conn.execute(
        "SELECT * FROM chapters WHERE series_id = ? AND status = 'completed'",
        (series["id"],)
    ).fetchall()
    conn.close()
    return {row["chapter_num"]: dict(row) for row in rows}


def get_chapter_by_id(chapter_id: int, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    conn = get_connection(db_path)
    row = conn.execute("SELECT * FROM chapters WHERE id = ?", (chapter_id,)).fetchone()
    conn.close()
    return dict(row) if row else None

def update_reading_progress(chapter_id: int, read_status: int, last_read_page: int, db_path: str = DEFAULT_DB_PATH) -> None:
    conn = get_connection(db_path)
    with conn:
        conn.execute(
            "UPDATE chapters SET read_status = ?, last_read_page = ? WHERE id = ?",
            (read_status, last_read_page, chapter_id)
        )
    conn.close()

# --- Site Diagnostics Operations ---

def record_site_diagnostic(
    url: str,
    domain: str,
    engine_detected: str,
    status: str,
    panels_found: int = 0,
    next_chapter_found: int = 0,
    protection: Optional[str] = None,
    notes: Optional[str] = None,
    db_path: str = DEFAULT_DB_PATH
) -> int:
    conn = get_connection(db_path)
    with conn:
        cursor = conn.execute("""
            INSERT INTO site_diagnostics (url, domain, engine_detected, status, panels_found, next_chapter_found, protection, notes, last_checked)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(url) DO UPDATE SET
                engine_detected = excluded.engine_detected,
                status = excluded.status,
                panels_found = excluded.panels_found,
                next_chapter_found = excluded.next_chapter_found,
                protection = excluded.protection,
                notes = excluded.notes,
                last_checked = CURRENT_TIMESTAMP
        """, (url, domain, engine_detected, status, panels_found, next_chapter_found, protection, notes))
        return cursor.lastrowid

def get_all_site_diagnostics(db_path: str = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    rows = conn.execute("SELECT * FROM site_diagnostics ORDER BY last_checked DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

# --- App Settings Operations ---

def get_setting(key: str, default: Optional[str] = None, db_path: str = DEFAULT_DB_PATH) -> Optional[str]:
    conn = get_connection(db_path)
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default

def set_setting(key: str, value: str, db_path: str = DEFAULT_DB_PATH) -> None:
    conn = get_connection(db_path)
    with conn:
        conn.execute("""
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (key, str(value)))
    conn.close()

def get_all_settings(db_path: str = DEFAULT_DB_PATH) -> Dict[str, str]:
    conn = get_connection(db_path)
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    return {r["key"]: r["value"] for r in rows}


# --- Promotional Signatures Operations ---

def add_promo_signature(
    phash: str,
    label: str = "Promo",
    match_threshold: int = 10,
    db_path: str = DEFAULT_DB_PATH
) -> int:
    conn = get_connection(db_path)
    with conn:
        cursor = conn.execute("""
            INSERT INTO promo_signatures (phash, label, match_threshold)
            VALUES (?, ?, ?)
            ON CONFLICT(phash) DO UPDATE SET label = excluded.label, match_threshold = excluded.match_threshold
        """, (phash, label, match_threshold))
        sig_id = cursor.lastrowid
    conn.close()
    return sig_id


def get_all_promo_signatures(db_path: str = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    conn = get_connection(db_path)
    rows = conn.execute("SELECT * FROM promo_signatures ORDER BY created_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_promo_signature(signature_id: int, db_path: str = DEFAULT_DB_PATH) -> bool:
    conn = get_connection(db_path)
    with conn:
        cursor = conn.execute("DELETE FROM promo_signatures WHERE id = ?", (signature_id,))
        deleted = cursor.rowcount > 0
    conn.close()
    return deleted


def update_series_trackers(
    series_id: int,
    anilist_id: Optional[int] = None,
    mal_id: Optional[int] = None,
    db_path: str = DEFAULT_DB_PATH
) -> None:
    conn = get_connection(db_path)
    with conn:
        conn.execute("""
            UPDATE series
            SET anilist_id = COALESCE(?, anilist_id),
                mal_id = COALESCE(?, mal_id),
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (anilist_id, mal_id, series_id))
    conn.close()


def update_series_rich_metadata(
    series_id: int,
    metadata: Dict[str, Any],
    db_path: str = DEFAULT_DB_PATH
) -> None:
    conn = get_connection(db_path)
    genres_str = ", ".join(metadata.get("genres") or []) if isinstance(metadata.get("genres"), list) else metadata.get("genres")
    tags_str = ", ".join(metadata.get("tags") or []) if isinstance(metadata.get("tags"), list) else metadata.get("tags")
    with conn:
        conn.execute("""
            UPDATE series
            SET author = COALESCE(?, author),
                artist = COALESCE(?, artist),
                synopsis = COALESCE(?, synopsis),
                genres = COALESCE(?, genres),
                tags = COALESCE(?, tags),
                year = COALESCE(?, year),
                status = COALESCE(?, status),
                mangadex_id = COALESCE(?, mangadex_id),
                anilist_id = COALESCE(?, anilist_id),
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (
            metadata.get("author"),
            metadata.get("artist"),
            metadata.get("synopsis"),
            genres_str,
            tags_str,
            metadata.get("year"),
            metadata.get("status"),
            metadata.get("mangadex_id"),
            metadata.get("anilist_id"),
            series_id
        ))
    conn.close()


def get_cached_search(query: str, db_path: str = DEFAULT_DB_PATH) -> Optional[List[Dict[str, Any]]]:
    """Retrieve non-expired search results from the search_cache table."""
    norm_query = query.strip().lower()
    q_hash = hashlib.sha256(norm_query.encode("utf-8")).hexdigest()
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT results_json FROM search_cache WHERE query_hash = ? AND expires_at > CURRENT_TIMESTAMP",
            (q_hash,)
        ).fetchone()
        if row and row["results_json"]:
            return json.loads(row["results_json"])
        return None
    except Exception:
        return None
    finally:
        conn.close()


def set_cached_search(query: str, results: List[Dict[str, Any]], ttl_seconds: int = 1800, db_path: str = DEFAULT_DB_PATH) -> None:
    """Store search results into the search_cache table with a TTL."""
    norm_query = query.strip().lower()
    q_hash = hashlib.sha256(norm_query.encode("utf-8")).hexdigest()
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
    expires_str = expires_at.strftime("%Y-%m-%d %H:%M:%S")
    results_json = json.dumps(results)
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute("""
                INSERT INTO search_cache (query_hash, query_string, results_json, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(query_hash) DO UPDATE SET
                    results_json = excluded.results_json,
                    expires_at = excluded.expires_at,
                    created_at = CURRENT_TIMESTAMP
            """, (q_hash, norm_query, results_json, expires_str))
    except Exception:
        pass
    finally:
        conn.close()


def add_or_update_series_source(
    series_id: int,
    source_key: str,
    source_name: str,
    source_url: str,
    total_chapters: int = 0,
    latest_chapter_num: float = 0.0,
    quality_tag: str = "Standard",
    latency_ms: int = 0,
    db_path: str = DEFAULT_DB_PATH
) -> None:
    """Register or update an external hosting source for a series."""
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute("""
                INSERT INTO series_sources (
                    series_id, source_key, source_name, source_url,
                    total_chapters, latest_chapter_num, quality_tag, latency_ms, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(series_id, source_key) DO UPDATE SET
                    source_name = excluded.source_name,
                    source_url = excluded.source_url,
                    total_chapters = MAX(series_sources.total_chapters, excluded.total_chapters),
                    latest_chapter_num = MAX(series_sources.latest_chapter_num, excluded.latest_chapter_num),
                    quality_tag = excluded.quality_tag,
                    latency_ms = excluded.latency_ms,
                    updated_at = CURRENT_TIMESTAMP
            """, (
                series_id, source_key, source_name, source_url,
                total_chapters, latest_chapter_num, quality_tag, latency_ms
            ))
    finally:
        conn.close()


def get_series_sources(series_id: int, db_path: str = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    """Retrieve all recorded sources for a series."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM series_sources WHERE series_id = ? ORDER BY latest_chapter_num DESC, latency_ms ASC",
            (series_id,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def save_clearance_cookie(
    domain: str,
    cookie_string: str,
    user_agent: str = "",
    ttl_hours: int = 48,
    db_path: str = DEFAULT_DB_PATH
) -> None:
    """Store or update a Cloudflare clearance cookie and UA with TTL."""
    conn = get_connection(db_path)
    try:
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=ttl_hours)).strftime("%Y-%m-%d %H:%M:%S")
        with conn:
            conn.execute("""
                INSERT INTO cloudflare_clearance_cache (domain, cookie_string, user_agent, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET
                    cookie_string = excluded.cookie_string,
                    user_agent = excluded.user_agent,
                    expires_at = excluded.expires_at,
                    created_at = CURRENT_TIMESTAMP
            """, (domain, cookie_string, user_agent, expires_at))
    finally:
        conn.close()


def get_clearance_cookie(domain: str, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, str]]:
    """Retrieve non-expired Cloudflare clearance cookie and UA for a domain."""
    conn = get_connection(db_path)
    try:
        row = conn.execute("""
            SELECT cookie_string, user_agent FROM cloudflare_clearance_cache
            WHERE domain = ? AND expires_at > CURRENT_TIMESTAMP
        """, (domain,)).fetchone()
        if row:
            return {"cookie_string": row["cookie_string"], "user_agent": row["user_agent"]}
        return None
    finally:
        conn.close()


# --- Library Folders & Android-Style Grouping Operations ---

def create_folder(
    name: str,
    description: Optional[str] = "",
    color: Optional[str] = None,
    series_ids: Optional[List[int]] = None,
    is_private: int = 0,
    db_path: str = DEFAULT_DB_PATH
) -> int:
    """Create a new library folder, optionally initializing it with series IDs."""
    clean_name = (name or "").strip() or "New Folder"
    clean_desc = (description or "").strip()
    priv_flag = 1 if is_private else 0
    conn = get_connection(db_path)
    try:
        with conn:
            cursor = conn.execute("""
                INSERT INTO library_folders (name, description, color, sort_order, is_private)
                VALUES (?, ?, ?, (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM library_folders), ?)
            """, (clean_name, clean_desc, color or "#4f46e5", priv_flag))
            folder_id = cursor.lastrowid

            if series_ids:
                for idx, s_id in enumerate(series_ids):
                    # In Android launcher behavior, an item moves to the new folder
                    conn.execute("DELETE FROM folder_items WHERE series_id = ?", (s_id,))
                    conn.execute("""
                        INSERT INTO folder_items (folder_id, series_id, sort_order)
                        VALUES (?, ?, ?)
                    """, (folder_id, s_id, idx))
                    conn.execute("UPDATE series SET is_private = ? WHERE id = ?", (priv_flag, s_id))
            return folder_id
    finally:
        conn.close()


def update_folder_metadata(
    folder_id: int,
    name: Optional[str] = None,
    description: Optional[str] = None,
    color: Optional[str] = None,
    db_path: str = DEFAULT_DB_PATH
) -> bool:
    """Update name, description/note, or color of a library folder."""
    conn = get_connection(db_path)
    try:
        with conn:
            updates = []
            params = []
            if name is not None:
                updates.append("name = ?")
                params.append((name or "").strip() or "New Folder")
            if description is not None:
                updates.append("description = ?")
                params.append((description or "").strip())
            if color is not None:
                updates.append("color = ?")
                params.append(color)
            if not updates:
                return True
            updates.append("updated_at = CURRENT_TIMESTAMP")
            params.append(folder_id)
            query = f"UPDATE library_folders SET {', '.join(updates)} WHERE id = ?"
            cur = conn.execute(query, tuple(params))
            return cur.rowcount > 0
    finally:
        conn.close()


def rename_folder(folder_id: int, new_name: str, db_path: str = DEFAULT_DB_PATH) -> bool:
    """Rename a library folder."""
    return update_folder_metadata(folder_id, name=new_name, db_path=db_path)


def delete_folder(folder_id: int, db_path: str = DEFAULT_DB_PATH) -> bool:
    """
    Dissolve a library folder without deleting any member series or their downloaded files.
    All series return to the top-level library grid.
    """
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute("DELETE FROM folder_items WHERE folder_id = ?", (folder_id,))
            cur = conn.execute("DELETE FROM library_folders WHERE id = ?", (folder_id,))
            return cur.rowcount > 0
    finally:
        conn.close()


def add_series_to_folder(folder_id: int, series_id: int, db_path: str = DEFAULT_DB_PATH) -> bool:
    """Add a series into a folder (moving it from any previous folder and matching privacy scope)."""
    conn = get_connection(db_path)
    try:
        with conn:
            # Ensure folder exists
            f = conn.execute("SELECT id, COALESCE(is_private, 0) as is_private FROM library_folders WHERE id = ?", (folder_id,)).fetchone()
            if not f:
                return False
            # Remove from old folder if any
            conn.execute("DELETE FROM folder_items WHERE series_id = ?", (series_id,))
            conn.execute("""
                INSERT INTO folder_items (folder_id, series_id, sort_order)
                VALUES (?, ?, (SELECT COALESCE(MAX(sort_order), 0) + 1 FROM folder_items WHERE folder_id = ?))
            """, (folder_id, series_id, folder_id))
            conn.execute("UPDATE series SET is_private = ? WHERE id = ?", (f["is_private"], series_id))
            conn.execute("UPDATE library_folders SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (folder_id,))
            return True
    finally:
        conn.close()


def remove_series_from_folder(
    folder_id: int,
    series_id: int,
    auto_delete_empty: bool = True,
    db_path: str = DEFAULT_DB_PATH
) -> bool:
    """Remove a series from a folder back to the root library grid."""
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute("DELETE FROM folder_items WHERE folder_id = ? AND series_id = ?", (folder_id, series_id))
            if cur.rowcount > 0:
                conn.execute("UPDATE library_folders SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (folder_id,))
                if auto_delete_empty:
                    remaining = conn.execute("SELECT COUNT(*) as c FROM folder_items WHERE folder_id = ?", (folder_id,)).fetchone()["c"]
                    if remaining == 0:
                        conn.execute("DELETE FROM library_folders WHERE id = ?", (folder_id,))
                return True
            return False
    finally:
        conn.close()


def get_all_folders_with_items(db_path: str = DEFAULT_DB_PATH, private_only: Optional[bool] = False) -> List[Dict[str, Any]]:
    """Retrieve library folders along with their member series IDs and up to 4 cover URLs for 2x2 preview."""
    conn = get_connection(db_path)
    try:
        where_clause = ""
        if private_only is False:
            where_clause = "WHERE COALESCE(is_private, 0) = 0"
        elif private_only is True:
            where_clause = "WHERE COALESCE(is_private, 0) = 1"

        folders = conn.execute(f"""
            SELECT id, name, description, sort_order, color, COALESCE(is_private, 0) as is_private, created_at, updated_at
            FROM library_folders
            {where_clause}
            ORDER BY sort_order ASC, updated_at DESC
        """).fetchall()

        result = []
        for f in folders:
            f_id = f["id"]
            items = conn.execute("""
                SELECT s.id, s.title, s.slug, s.cover_url, s.cover_path, fi.sort_order
                FROM folder_items fi
                JOIN series s ON fi.series_id = s.id
                WHERE fi.folder_id = ?
                ORDER BY fi.sort_order ASC, s.id ASC
            """, (f_id,)).fetchall()

            series_ids = [item["id"] for item in items]
            preview_covers = []
            for item in items[:4]:
                preview_covers.append(f"/api/series/{item['id']}/cover")

            desc = ""
            if "description" in f.keys() and f["description"]:
                desc = f["description"]

            result.append({
                "id": f["id"],
                "name": f["name"],
                "description": desc,
                "sort_order": f["sort_order"],
                "color": f["color"],
                "is_private": bool(f["is_private"]),
                "created_at": f["created_at"],
                "updated_at": f["updated_at"],
                "item_count": len(series_ids),
                "series_ids": series_ids,
                "preview_covers": preview_covers
            })
        return result
    finally:
        conn.close()


def get_folder_by_id(folder_id: int, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    """Retrieve full details of a folder and all its member series."""
    conn = get_connection(db_path)
    try:
        f = conn.execute("SELECT * FROM library_folders WHERE id = ?", (folder_id,)).fetchone()
        if not f:
            return None
        items = conn.execute("""
            SELECT s.id, s.title, s.slug, s.author, s.synopsis, s.cover_url, s.engine,
                   fi.sort_order,
                   (SELECT COUNT(*) FROM chapters c WHERE c.series_id = s.id AND c.status = 'completed') as downloaded_chapters
            FROM folder_items fi
            JOIN series s ON fi.series_id = s.id
            WHERE fi.folder_id = ?
            ORDER BY fi.sort_order ASC, s.id ASC
        """, (folder_id,)).fetchall()

        series_list = [dict(it) for it in items]
        desc = ""
        if "description" in f.keys() and f["description"]:
            desc = f["description"]

        return {
            "id": f["id"],
            "name": f["name"],
            "description": desc,
            "sort_order": f["sort_order"],
            "color": f["color"],
            "is_private": bool(f["is_private"]) if "is_private" in f.keys() and f["is_private"] else False,
            "created_at": f["created_at"],
            "updated_at": f["updated_at"],
            "item_count": len(series_list),
            "series": series_list
        }
    finally:
        conn.close()


def get_folder_by_name(name: str, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    """Retrieve folder metadata by case-insensitive name."""
    if not name or not str(name).strip():
        return None
    conn = get_connection(db_path)
    try:
        f = conn.execute("SELECT * FROM library_folders WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))", (name.strip(),)).fetchone()
        if not f:
            return None
        return dict(f)
    finally:
        conn.close()


def update_library_order(
    items: List[Dict[str, Any]],
    db_path: str = DEFAULT_DB_PATH
) -> bool:
    """
    Persist unified custom ordering of library items (series cards and folder blocks).
    items is an ordered list: [{"type": "series"|"folder", "id": int}, ...]
    """
    if not items:
        return True
    conn = get_connection(db_path)
    try:
        with conn:
            for idx, it in enumerate(items):
                i_type = it.get("type")
                i_id = it.get("id")
                if not i_id:
                    continue
                if i_type == "series":
                    conn.execute("UPDATE series SET sort_order = ? WHERE id = ?", (idx, i_id))
                elif i_type == "folder":
                    conn.execute("UPDATE library_folders SET sort_order = ? WHERE id = ?", (idx, i_id))
        return True
    except Exception as e:
        print(f"[DB] Error updating library order: {e}")
        return False
    finally:
        conn.close()


def update_folder_items_order(
    folder_id: int,
    series_ids: List[int],
    db_path: str = DEFAULT_DB_PATH
) -> bool:
    """Persist custom ordering of series inside a specific folder."""
    if not folder_id or not series_ids:
        return True
    conn = get_connection(db_path)
    try:
        with conn:
            for idx, sid in enumerate(series_ids):
                conn.execute(
                    "UPDATE folder_items SET sort_order = ? WHERE folder_id = ? AND series_id = ?",
                    (idx, folder_id, sid)
                )
        return True
    except Exception as e:
        print(f"[DB] Error updating folder items order: {e}")
        return False
    finally:
        conn.close()


# --- Private Space Password & Privacy Scope Operations ---

def _hash_private_password(password: str, salt_hex: str) -> str:
    """Derive a PBKDF2-HMAC-SHA256 digest for the Private Space password."""
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        200_000,
    )
    return dk.hex()


def has_private_password(db_path: str = DEFAULT_DB_PATH) -> bool:
    """Return True if a Private Space password has been configured."""
    pw_hash = get_setting("private_space_password_hash", db_path=db_path)
    pw_salt = get_setting("private_space_salt", db_path=db_path)
    return bool(pw_hash and pw_salt)


def set_private_password(password: str, db_path: str = DEFAULT_DB_PATH) -> None:
    """Hash and store a new Private Space password with a fresh random salt."""
    salt_hex = secrets.token_hex(16)
    pw_hash = _hash_private_password(password, salt_hex)
    set_setting("private_space_salt", salt_hex, db_path=db_path)
    set_setting("private_space_password_hash", pw_hash, db_path=db_path)


def verify_private_password(password: str, db_path: str = DEFAULT_DB_PATH) -> bool:
    """Verify a candidate password against the stored Private Space hash."""
    if not password:
        return False
    pw_hash = get_setting("private_space_password_hash", db_path=db_path)
    pw_salt = get_setting("private_space_salt", db_path=db_path)
    if not pw_hash or not pw_salt:
        return False
    candidate = _hash_private_password(password, pw_salt)
    return hmac.compare_digest(candidate, pw_hash)


def clear_private_password(db_path: str = DEFAULT_DB_PATH) -> None:
    """Remove the configured Private Space password from settings."""
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute(
                "DELETE FROM settings WHERE key IN ('private_space_password_hash', 'private_space_salt')"
            )
    finally:
        conn.close()


def is_series_private(series_id: int, db_path: str = DEFAULT_DB_PATH) -> bool:
    """Check whether a series is marked private."""
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT COALESCE(is_private, 0) as is_private FROM series WHERE id = ?",
            (series_id,),
        ).fetchone()
        return bool(row and row["is_private"])
    finally:
        conn.close()


def is_chapter_private(chapter_id: int, db_path: str = DEFAULT_DB_PATH) -> bool:
    """Check whether the parent series of a chapter is marked private."""
    conn = get_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT COALESCE(s.is_private, 0) as is_private
            FROM chapters c
            JOIN series s ON c.series_id = s.id
            WHERE c.id = ?
            """,
            (chapter_id,),
        ).fetchone()
        return bool(row and row["is_private"])
    finally:
        conn.close()


def set_series_private(series_id: int, is_private: bool, db_path: str = DEFAULT_DB_PATH) -> bool:
    """Move an individual series into or out of Private Space, detaching from opposite-scope folders."""
    priv_val = 1 if is_private else 0
    opposite_val = 0 if is_private else 1
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute("UPDATE series SET is_private = ? WHERE id = ?", (priv_val, series_id))
            if cur.rowcount == 0:
                return False
            conn.execute(
                """
                DELETE FROM folder_items
                WHERE series_id = ?
                  AND folder_id IN (
                      SELECT id FROM library_folders WHERE COALESCE(is_private, 0) = ?
                  )
                """,
                (series_id, opposite_val),
            )
            conn.execute(
                "DELETE FROM library_folders WHERE id NOT IN (SELECT DISTINCT folder_id FROM folder_items)"
            )
            return True
    finally:
        conn.close()


def set_folder_private(folder_id: int, is_private: bool, db_path: str = DEFAULT_DB_PATH) -> bool:
    """Move a folder/group and all its member series into or out of Private Space."""
    priv_val = 1 if is_private else 0
    conn = get_connection(db_path)
    try:
        with conn:
            cur = conn.execute(
                "UPDATE library_folders SET is_private = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (priv_val, folder_id),
            )
            if cur.rowcount == 0:
                return False
            conn.execute(
                """
                UPDATE series
                SET is_private = ?
                WHERE id IN (SELECT series_id FROM folder_items WHERE folder_id = ?)
                """,
                (priv_val, folder_id),
            )
            return True
    finally:
        conn.close()




