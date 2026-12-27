# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Privacy-preserving download event storage for the public portal."""
import hashlib, os, sqlite3, time
from typing import Any, Dict

DB_PATH = os.environ.get("CALDREXA_ANALYTICS_DB") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "download_analytics.db")

def _db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=15)
    c.execute("CREATE TABLE IF NOT EXISTS downloads (id INTEGER PRIMARY KEY, occurred_at REAL NOT NULL, day TEXT NOT NULL, asset TEXT NOT NULL, version TEXT, platform TEXT, source TEXT, visitor_hash TEXT NOT NULL)")
    return c

def record_download(asset: str, platform: str = "unknown", source: str = "direct", version: str = "") -> None:
    salt = os.environ.get("CALDREXA_ANALYTICS_SALT", "caldrexa-local-analytics")
    visitor = hashlib.sha256(f"{salt}|{platform}|{source}".encode()).hexdigest()[:24]
    now = time.time()
    with _db() as c:
        c.execute("INSERT INTO downloads (occurred_at,day,asset,version,platform,source,visitor_hash) VALUES (?,?,?,?,?,?,?)", (now, time.strftime("%Y-%m-%d", time.gmtime(now)), asset[:120], version[:40], platform[:40], source[:160], visitor))

def summary() -> Dict[str, Any]:
    with _db() as c:
        total = c.execute("SELECT COUNT(*) FROM downloads").fetchone()[0]
        unique = c.execute("SELECT COUNT(DISTINCT visitor_hash) FROM downloads").fetchone()[0]
        by_asset = dict(c.execute("SELECT asset,COUNT(*) FROM downloads GROUP BY asset ORDER BY COUNT(*) DESC").fetchall())
        by_platform = dict(c.execute("SELECT platform,COUNT(*) FROM downloads GROUP BY platform ORDER BY COUNT(*) DESC").fetchall())
        by_source = dict(c.execute("SELECT source,COUNT(*) FROM downloads GROUP BY source ORDER BY COUNT(*) DESC").fetchall())
        today = time.strftime("%Y-%m-%d", time.gmtime())
        today_count = c.execute("SELECT COUNT(*) FROM downloads WHERE day=?", (today,)).fetchone()[0]
    return {"total_downloads": total, "unique_visitors": unique, "today": today_count, "by_asset": by_asset, "by_platform": by_platform, "by_source": by_source}
