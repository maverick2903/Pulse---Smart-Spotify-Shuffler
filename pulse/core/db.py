"""
pulse.core.db — Database initialization and connection management.
"""

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
-- Core track catalog (all unique tracks from history + library)
CREATE TABLE IF NOT EXISTS tracks (
    spotify_uri         TEXT PRIMARY KEY,
    track_name          TEXT NOT NULL,
    artist_name         TEXT NOT NULL,
    album_name          TEXT,
    is_liked            BOOLEAN DEFAULT 0,
    -- API-enriched fields (nullable until backfilled)
    release_date        TEXT,
    popularity          INTEGER,
    duration_ms         INTEGER,
    explicit            BOOLEAN,
    -- audio_features
    valence             REAL,
    energy              REAL,
    danceability        REAL,
    tempo               REAL,
    acousticness        REAL,
    instrumentalness    REAL,
    loudness            REAL,
    key                 INTEGER,
    mode                INTEGER,
    -- artist metadata
    genres              TEXT,       -- JSON array string
    -- derived fields
    language_tag        TEXT,
    era_tag             TEXT,
    enriched_at         TIMESTAMP
);

-- Full streaming history
CREATE TABLE IF NOT EXISTS plays (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    spotify_uri         TEXT NOT NULL,
    track_name          TEXT,
    artist_name         TEXT,
    album_name          TEXT,
    played_at           TIMESTAMP NOT NULL,
    ms_played           INTEGER NOT NULL,
    reason_start        TEXT,
    reason_end          TEXT,
    shuffle             BOOLEAN,
    skipped             BOOLEAN,
    platform            TEXT,
    offline             BOOLEAN,
    FOREIGN KEY (spotify_uri) REFERENCES tracks(spotify_uri)
);

-- Playlist membership
CREATE TABLE IF NOT EXISTS playlist_tracks (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_name       TEXT NOT NULL,
    spotify_uri         TEXT,
    track_name          TEXT,
    artist_name         TEXT,
    album_name          TEXT,
    added_date          TEXT,
    position            INTEGER,
    FOREIGN KEY (spotify_uri) REFERENCES tracks(spotify_uri)
);

-- Materialized track stats (rebuilt after ingestion)
CREATE TABLE IF NOT EXISTS track_stats (
    spotify_uri         TEXT PRIMARY KEY,
    track_name          TEXT,
    artist_name         TEXT,
    total_plays         INTEGER DEFAULT 0,
    total_ms            INTEGER DEFAULT 0,
    full_listens        INTEGER DEFAULT 0,
    skips               INTEGER DEFAULT 0,
    skip_rate           REAL DEFAULT 0.0,
    completion_rate     REAL DEFAULT 0.0,
    last_played_at      TIMESTAMP,
    first_played_at     TIMESTAMP,
    avg_hour            REAL,
    most_common_dow     INTEGER,
    is_liked            BOOLEAN DEFAULT 0,
    FOREIGN KEY (spotify_uri) REFERENCES tracks(spotify_uri)
);

-- Indexes for fast queries
CREATE INDEX IF NOT EXISTS idx_plays_uri ON plays(spotify_uri);
CREATE INDEX IF NOT EXISTS idx_plays_played_at ON plays(played_at);
CREATE INDEX IF NOT EXISTS idx_tracks_artist ON tracks(artist_name);
CREATE INDEX IF NOT EXISTS idx_tracks_era ON tracks(era_tag);
CREATE INDEX IF NOT EXISTS idx_tracks_language ON tracks(language_tag);
CREATE INDEX IF NOT EXISTS idx_playlist_tracks_name ON playlist_tracks(playlist_name);
"""

REBUILD_STATS_SQL = """
DELETE FROM track_stats;

INSERT INTO track_stats (
    spotify_uri, track_name, artist_name,
    total_plays, total_ms, full_listens, skips,
    skip_rate, completion_rate,
    last_played_at, first_played_at,
    avg_hour, most_common_dow, is_liked
)
SELECT
    p.spotify_uri,
    COALESCE(t.track_name, p.track_name) AS track_name,
    COALESCE(t.artist_name, p.artist_name) AS artist_name,
    COUNT(*) AS total_plays,
    SUM(p.ms_played) AS total_ms,
    SUM(CASE WHEN p.reason_end = 'trackdone' THEN 1 ELSE 0 END) AS full_listens,
    SUM(CASE WHEN p.skipped = 1 OR p.ms_played < 30000 THEN 1 ELSE 0 END) AS skips,
    CAST(SUM(CASE WHEN p.skipped = 1 OR p.ms_played < 30000 THEN 1 ELSE 0 END) AS REAL) / COUNT(*) AS skip_rate,
    CAST(SUM(CASE WHEN p.reason_end = 'trackdone' THEN 1 ELSE 0 END) AS REAL) / COUNT(*) AS completion_rate,
    MAX(p.played_at) AS last_played_at,
    MIN(p.played_at) AS first_played_at,
    AVG(CAST(strftime('%H', p.played_at) AS REAL)) AS avg_hour,
    (
        SELECT CAST(strftime('%w', sub.played_at) AS INTEGER)
        FROM plays sub
        WHERE sub.spotify_uri = p.spotify_uri
        GROUP BY CAST(strftime('%w', sub.played_at) AS INTEGER)
        ORDER BY COUNT(*) DESC
        LIMIT 1
    ) AS most_common_dow,
    COALESCE(t.is_liked, 0) AS is_liked
FROM plays p
LEFT JOIN tracks t ON p.spotify_uri = t.spotify_uri
WHERE p.spotify_uri IS NOT NULL AND p.spotify_uri != ''
GROUP BY p.spotify_uri;
"""


def get_connection(db_path: str = "./pulse.db") -> sqlite3.Connection:
    """Get a database connection with WAL mode and foreign keys enabled."""
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str = "./pulse.db") -> sqlite3.Connection:
    """Initialize the database schema. Idempotent."""
    conn = get_connection(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


def rebuild_stats(conn: sqlite3.Connection) -> int:
    """Rebuild the track_stats materialized view. Returns row count."""
    conn.executescript(REBUILD_STATS_SQL)
    conn.commit()
    count = conn.execute("SELECT COUNT(*) FROM track_stats").fetchone()[0]
    return count
