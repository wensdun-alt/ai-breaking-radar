import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .models import Article, BreakingAlert, Report


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        PRAGMA journal_mode=DELETE;
        CREATE TABLE IF NOT EXISTS articles (
          id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL,
          fingerprint TEXT NOT NULL, published_at TEXT NOT NULL,
          event_key TEXT NOT NULL, fact TEXT NOT NULL, evidence TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS article_pub ON articles(published_at);
        CREATE TABLE IF NOT EXISTS reports (day TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS deliveries (
          day TEXT NOT NULL, recipient TEXT NOT NULL, status TEXT NOT NULL,
          updated_at TEXT NOT NULL, PRIMARY KEY(day, recipient));
        CREATE TABLE IF NOT EXISTS seen_candidates (
          id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, url TEXT NOT NULL,
          title TEXT NOT NULL, seen_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS seen_at_idx ON seen_candidates(seen_at);
        CREATE TABLE IF NOT EXISTS breaking_alerts (
          article_id TEXT PRIMARY KEY, event_key TEXT NOT NULL, shock_score INTEGER NOT NULL,
          headline TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS breaking_event_idx ON breaking_alerts(event_key);
        """)

    def history(self, end: datetime) -> list[dict]:
        rows = self.db.execute(
            "SELECT id,url,title,fingerprint,event_key,fact,evidence FROM articles WHERE julianday(published_at) >= julianday(?) AND julianday(published_at) < julianday(?) ORDER BY julianday(published_at)",
            ((end - timedelta(days=45)).isoformat(), end.isoformat()),
        ).fetchall()
        keys = ["id", "url", "title", "fingerprint", "event_key", "fact", "evidence"]
        return [dict(zip(keys, row)) for row in rows]

    def seen_history(self, now: datetime, days: int = 45) -> list[dict]:
        cutoff = (now - timedelta(days=days)).isoformat()
        seen_rows = self.db.execute(
            "SELECT id, fingerprint, title FROM seen_candidates WHERE julianday(seen_at) >= julianday(?)",
            (cutoff,),
        ).fetchall()
        art_rows = self.db.execute(
            "SELECT id, fingerprint, title FROM articles WHERE julianday(published_at) >= julianday(?)",
            (cutoff,),
        ).fetchall()
        combined = {r[0]: {"id": r[0], "fingerprint": r[1], "title": r[2]} for r in seen_rows}
        for r in art_rows:
            combined.setdefault(r[0], {"id": r[0], "fingerprint": r[1], "title": r[2]})
        return list(combined.values())

    def mark_seen(self, articles: list[Article], now: datetime):
        ts = now.isoformat()
        with self.db:
            for a in articles:
                self.db.execute(
                    "INSERT OR IGNORE INTO seen_candidates VALUES (?,?,?,?,?)",
                    (a.id, a.fingerprint, str(a.url), a.title, ts),
                )

    def recent_breaking_events(self, now: datetime, days: int = 30) -> list[dict]:
        cutoff = (now - timedelta(days=days)).isoformat()
        rows = self.db.execute(
            "SELECT article_id, event_key, headline, payload FROM breaking_alerts WHERE status IN ('sent', 'sending', 'uncertain') AND julianday(created_at) >= julianday(?) ORDER BY julianday(created_at)",
            (cutoff,),
        ).fetchall()
        result = []
        for aid, event_key, headline, payload in rows:
            try:
                alert = BreakingAlert.model_validate_json(payload)
                fact = alert.fact
            except Exception:
                fact = headline
            result.append({"id": aid, "event_key": event_key, "title": headline, "fact": fact})
        return result

    def breaking_status(self, article_id: str) -> str | None:
        row = self.db.execute(
            "SELECT status FROM breaking_alerts WHERE article_id=?", (article_id,)
        ).fetchone()
        return row[0] if row else None

    def save_breaking(self, alert: BreakingAlert, status: str, now: datetime):
        ts = now.isoformat()
        with self.db:
            existing = self.db.execute(
                "SELECT created_at FROM breaking_alerts WHERE article_id=?", (alert.article_id,)
            ).fetchone()
            created = existing[0] if existing else ts
            self.db.execute(
                "INSERT OR REPLACE INTO breaking_alerts VALUES (?,?,?,?,?,?,?,?)",
                (alert.article_id, alert.event_key, alert.shock_score, alert.headline,
                 status, alert.model_dump_json(), created, ts),
            )

    def report(self, day: str) -> Report | None:
        row = self.db.execute("SELECT payload FROM reports WHERE day=?", (day,)).fetchone()
        return Report.model_validate_json(row[0]) if row else None

    def save_report(self, report: Report):
        with self.db:
            self.db.execute("INSERT INTO reports VALUES (?,?)", (report.date, report.model_dump_json()))
            for item in report.items:
                a = report.articles[item.article_id]
                self.db.execute("INSERT OR IGNORE INTO articles VALUES (?,?,?,?,?,?,?,?)", (
                    a.id, str(a.url), a.title, a.fingerprint, a.published_at.isoformat(),
                    item.event_key, item.fact, a.evidence,
                ))

    def status(self, day: str, recipient: str) -> str | None:
        row = self.db.execute("SELECT status FROM deliveries WHERE day=? AND recipient=?", (day, recipient)).fetchone()
        return row[0] if row else None

    def delivery(self, day: str, recipient: str, status: str):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO deliveries VALUES (?,?,?,?)", (
                day, recipient, status, datetime.now().astimezone().isoformat(),
            ))

    def close(self):
        self.db.close()
