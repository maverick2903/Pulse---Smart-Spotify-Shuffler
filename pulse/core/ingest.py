"""
pulse.core.ingest — Parse local Spotify JSON exports into the SQLite database.

Handles:
  - Extended Streaming History (3 files, ~33K records) → plays table
  - YourLibrary.json (770 liked tracks) → tracks table
  - Playlist1.json (8 playlists) → playlist_tracks table
  - Deduplication: tracks seen in history but not in library get inserted too
  - Rebuilds track_stats materialized view at the end
"""

import json
import sqlite3
from pathlib import Path
from datetime import datetime


def _load_json(path: Path) -> list | dict:
    """Load a JSON file with UTF-8 encoding."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def ingest_streaming_history(conn: sqlite3.Connection, history_dir: Path) -> int:
    """
    Parse all Streaming_History_Audio_*.json files into the plays table.
    Returns number of records inserted.
    """
    files = sorted(history_dir.glob("Streaming_History_Audio_*.json"))
    if not files:
        raise FileNotFoundError(f"No streaming history files found in {history_dir}")

    total = 0
    for f in files:
        records = _load_json(f)
        rows = []
        for r in records:
            uri = r.get("spotify_track_uri") or ""
            # Skip entries with no URI (podcasts, local files, etc.)
            if not uri or not uri.startswith("spotify:track:"):
                continue

            rows.append((
                uri,
                r.get("master_metadata_track_name", ""),
                r.get("master_metadata_album_artist_name", ""),
                r.get("master_metadata_album_album_name", ""),
                r.get("ts", ""),
                r.get("ms_played", 0),
                r.get("reason_start", ""),
                r.get("reason_end", ""),
                r.get("shuffle", False),
                r.get("skipped", False),
                r.get("platform", ""),
                r.get("offline", False),
            ))

        conn.executemany("""
            INSERT INTO plays (
                spotify_uri, track_name, artist_name, album_name,
                played_at, ms_played, reason_start, reason_end,
                shuffle, skipped, platform, offline
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)
        conn.commit()

        print(f"  ✓ {f.name}: {len(rows)} play records ingested")
        total += len(rows)

    return total


def ingest_library(conn: sqlite3.Connection, account_dir: Path) -> int:
    """
    Parse YourLibrary.json → tracks table (with is_liked=1).
    Returns number of liked tracks inserted.
    """
    lib_path = account_dir / "YourLibrary.json"
    if not lib_path.exists():
        raise FileNotFoundError(f"YourLibrary.json not found in {account_dir}")

    lib = _load_json(lib_path)
    tracks = lib.get("tracks", [])

    rows = []
    for t in tracks:
        uri = t.get("uri", "")
        if not uri or not uri.startswith("spotify:track:"):
            continue
        rows.append((
            uri,
            t.get("track", ""),
            t.get("artist", ""),
            t.get("album", ""),
            True,  # is_liked
        ))

    conn.executemany("""
        INSERT OR IGNORE INTO tracks (spotify_uri, track_name, artist_name, album_name, is_liked)
        VALUES (?, ?, ?, ?, ?)
    """, rows)

    # For tracks that already exist, just mark them as liked
    conn.executemany("""
        UPDATE tracks SET is_liked = 1
        WHERE spotify_uri = ? AND is_liked = 0
    """, [(r[0],) for r in rows])

    conn.commit()
    print(f"  ✓ YourLibrary.json: {len(rows)} liked tracks ingested")
    return len(rows)


def ingest_playlists(conn: sqlite3.Connection, account_dir: Path) -> int:
    """
    Parse Playlist1.json → playlist_tracks table.
    Returns total number of playlist track entries.
    """
    pl_path = account_dir / "Playlist1.json"
    if not pl_path.exists():
        raise FileNotFoundError(f"Playlist1.json not found in {account_dir}")

    data = _load_json(pl_path)
    playlists = data.get("playlists", [])

    total = 0
    for pl in playlists:
        name = pl.get("name", "Unknown")
        items = pl.get("items", [])
        rows = []
        for i, item in enumerate(items):
            track_info = item.get("track", {})
            if not track_info:
                continue
            uri = track_info.get("trackUri", "")
            if not uri or not uri.startswith("spotify:track:"):
                continue
            rows.append((
                name,
                uri,
                track_info.get("trackName", ""),
                track_info.get("artistName", ""),
                track_info.get("albumName", ""),
                item.get("addedDate", ""),
                i,
            ))

        conn.executemany("""
            INSERT INTO playlist_tracks (
                playlist_name, spotify_uri, track_name, artist_name,
                album_name, added_date, position
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """, rows)
        total += len(rows)
        print(f"  ✓ Playlist '{name}': {len(rows)} tracks")

    conn.commit()
    return total


def discover_tracks_from_history(conn: sqlite3.Connection) -> int:
    """
    Find tracks that appear in plays but not in tracks table.
    Insert them with is_liked=0 (discovered through listening, never explicitly liked).
    Returns number of new tracks discovered.
    """
    cursor = conn.execute("""
        INSERT OR IGNORE INTO tracks (spotify_uri, track_name, artist_name, album_name, is_liked)
        SELECT DISTINCT
            p.spotify_uri,
            p.track_name,
            p.artist_name,
            p.album_name,
            0
        FROM plays p
        WHERE p.spotify_uri IS NOT NULL
          AND p.spotify_uri != ''
          AND p.spotify_uri NOT IN (SELECT spotify_uri FROM tracks)
    """)
    conn.commit()
    count = cursor.rowcount
    print(f"  ✓ Discovered {count} additional tracks from listening history")
    return count


def run_full_ingest(
    history_dir: str | Path,
    account_dir: str | Path,
    db_path: str | Path = "./pulse.db",
) -> dict:
    """
    Run the full ingestion pipeline:
      1. Init DB
      2. Ingest streaming history → plays
      3. Ingest library → tracks (liked)
      4. Ingest playlists → playlist_tracks
      5. Discover unlisted tracks from history → tracks
      6. Rebuild track_stats

    Returns a summary dict with counts.
    """
    from pulse.core.db import init_db, rebuild_stats

    history_dir = Path(history_dir)
    account_dir = Path(account_dir)

    print("=" * 60)
    print("  PULSE — Data Ingestion Pipeline")
    print("=" * 60)

    # 1. Init DB
    print("\n[1/6] Initializing database...")
    conn = init_db(str(db_path))

    # Disable FK checks during bulk ingest (re-enabled after)
    conn.execute("PRAGMA foreign_keys=OFF")

    # Clear existing data for a clean ingest
    for table in ["plays", "playlist_tracks", "track_stats"]:
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM tracks")
    conn.commit()
    print("  ✓ Database initialized (clean slate)")

    # 2. Library first (so tracks exist before plays reference them)
    print("\n[2/6] Ingesting liked songs library...")
    liked_count = ingest_library(conn, account_dir)

    # 3. Streaming history
    print("\n[3/6] Ingesting streaming history...")
    plays_count = ingest_streaming_history(conn, history_dir)

    # 4. Discover tracks from history (inserts tracks not in library)
    print("\n[4/6] Discovering tracks from listening history...")
    discovered_count = discover_tracks_from_history(conn)

    # 5. Playlists
    print("\n[5/6] Ingesting playlists...")
    playlist_count = ingest_playlists(conn, account_dir)

    # 6. Rebuild stats
    print("\n[6/6] Rebuilding track statistics...")
    stats_count = rebuild_stats(conn)
    print(f"  ✓ Stats computed for {stats_count} unique tracks")

    # Re-enable FK checks
    conn.execute("PRAGMA foreign_keys=ON")

    # Summary
    total_tracks = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
    summary = {
        "plays_ingested": plays_count,
        "liked_tracks": liked_count,
        "playlist_entries": playlist_count,
        "discovered_tracks": discovered_count,
        "total_unique_tracks": total_tracks,
        "stats_computed": stats_count,
    }

    print("\n" + "=" * 60)
    print("  Ingestion Complete!")
    print("=" * 60)
    print(f"  Play records:       {plays_count:,}")
    print(f"  Liked tracks:       {liked_count:,}")
    print(f"  Playlist entries:   {playlist_count:,}")
    print(f"  Discovered tracks:  {discovered_count:,}")
    print(f"  Total unique tracks: {total_tracks:,}")
    print(f"  Stats rows:         {stats_count:,}")
    print(f"  Database:           {db_path}")
    print("=" * 60)

    conn.close()
    return summary
