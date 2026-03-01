"""
pulse.core.backfill — Enrich tracks with Spotify API data.

Current API reality (as of 2024+):
  - audio_features endpoint → 403 (deprecated for new apps)
  - sp.tracks() batch → 403 (batch endpoints restricted)
  - sp.artist().genres → empty for most artists
  - sp.track() single → WORKS (release_date, popularity, duration, explicit)
  - sp.search() → WORKS

Strategy:
  1. Fetch track metadata one-by-one via sp.track()
  2. Derive era_tag from release_date
  3. Infer language from artist name using a local heuristic map
  4. Skip audio_features (valence, energy) — will use behavioral signals instead
"""

import json
import os
import sqlite3
import time
from pathlib import Path
from datetime import datetime, timezone

from dotenv import load_dotenv
import spotipy
from spotipy.oauth2 import SpotifyClientCredentials


# ── Language inference from artist name ────────────────────────────────────
# Since Spotify removed genres from the API, we infer language from
# well-known artist names. This covers the bulk of Indian/non-English artists.
# English is the fallback.

ARTIST_LANGUAGE_MAP = {
    # Hindi
    "hindi": [
        "arijit singh", "pritam", "a.r. rahman", "ar rahman", "vishal-shekhar",
        "vishal mishra", "shreya ghoshal", "sonu nigam", "atif aslam",
        "neha kakkar", "badshah", "yo yo honey singh", "jubin nautiyal",
        "b praak", "darshan raval", "armaan malik", "kumar sanu",
        "kishore kumar", "lata mangeshkar", "asha bhosle", "mohammed rafi",
        "amit trivedi", "shankar-ehsaan-loy", "shankar mahadevan",
        "raftaar", "divine", "kk", "mohit chauhan", "mika singh",
        "sunidhi chauhan", "alka yagnik", "udit narayan", "jasleen royal",
        "ritviz", "anuv jain", "the local train", "prateek kuhad",
        "sachin-jigar", "tanishk bagchi", "sachet-parampara", "salim-sulaiman",
        "irshad kamil", "gulzar", "rahat fateh ali khan", "nusrat fateh ali khan",
        "javed-mohsin", "meet bros", "rabbi", "papon", "nucleya",
        "raja kumari", "fotty seven", "mc stan", "talha anjum", "talha yunus",
        "seedhe maut", "prabh deep", "ikka", "emiway bantai",
        "shankar tucker", "farhan akhtar", "lucky ali", "strings",
        "indian ocean", "euphoria", "jeet gannguli", "mithoon",
        "rochak kohli", "sachet tandon", "dhvani bhanushali", "guru randhawa",
        "harrdy sandhu", "sidhu moose wala", "ap dhillon",
        "diljit dosanjh", "kailash kher", "sukhwinder singh",
        "rekha bhardwaj", "monali thakur", "palak muchhal",
        "himesh reshammiya", "ankit tiwari", "tulsi kumar",
        "aashiqui", "kabir singh", "rockstar",
    ],
    # Punjabi
    "punjabi": [
        "sidhu moose wala", "ap dhillon", "diljit dosanjh", "guru randhawa",
        "harrdy sandhu", "amrinder gill", "gippy grewal", "jazzy b",
        "garry sandhu", "jassie gill", "karan aujla", "shubh",
        "prem dhillon", "ammy virk", "babbu maan", "sharry maan",
        "mankirt aulakh", "nimrat khaira", "sunanda sharma",
    ],
    # Japanese
    "japanese": [
        "yoasobi", "ado", "kenshi yonezu", "lisa", "aimer",
        "radwimps", "eve", "yorushika", "vaundy", "fujii kaze",
        "mrs. green apple", "king gnu", "official hige dandism",
        "tuyu", "zutomayo", "reol", "myth & roid",
    ],
    # Korean
    "korean": [
        "bts", "blackpink", "twice", "stray kids", "aespa",
        "iu", "newjeans", "(g)i-dle", "seventeen", "txt",
        "le sserafim", "nct", "red velvet", "exo", "got7",
        "day6", "enhypen", "itzy", "ateez", "monsta x",
    ],
    # Spanish
    "spanish": [
        "bad bunny", "j balvin", "ozuna", "daddy yankee", "maluma",
        "rosalia", "rauw alejandro", "karol g", "anuel aa",
        "sech", "nicky jam", "farruko", "becky g",
    ],
}

# Build a reverse lookup: lowercase artist name → language
_ARTIST_LANG_LOOKUP: dict[str, str] = {}
for lang, artists in ARTIST_LANGUAGE_MAP.items():
    for artist in artists:
        _ARTIST_LANG_LOOKUP[artist.lower()] = lang


def infer_language_from_artist(artist_name: str) -> str:
    """Infer language from artist name using the local heuristic map."""
    if not artist_name:
        return "unknown"
    name_lower = artist_name.lower().strip()

    # Direct match
    if name_lower in _ARTIST_LANG_LOOKUP:
        return _ARTIST_LANG_LOOKUP[name_lower]

    # Partial match (for "feat." artists, etc.)
    for known_artist, lang in _ARTIST_LANG_LOOKUP.items():
        if known_artist in name_lower or name_lower in known_artist:
            return lang

    return "english"  # default fallback


# ── Era derivation from release date ───────────────────────────────────────

def derive_era(release_date: str | None) -> str:
    """Derive an era tag from a release date string (YYYY, YYYY-MM, or YYYY-MM-DD)."""
    if not release_date:
        return "unknown"
    try:
        year = int(release_date[:4])
    except (ValueError, IndexError):
        return "unknown"

    if year < 1990:
        return "pre-90s"
    elif year < 2000:
        return "90s"
    elif year < 2010:
        return "00s"
    elif year < 2015:
        return "early-2010s"
    elif year < 2020:
        return "late-2010s"
    else:
        return "2020s"


# ── Spotify API client setup ──────────────────────────────────────────────

def get_spotify_client(env_path: str | Path = ".env") -> spotipy.Spotify:
    """Create an authenticated Spotify client with retry handling."""
    load_dotenv(env_path)
    client_id = os.getenv("CLIENT_ID")
    client_secret = os.getenv("CLIENT_SECRET")
    if not client_id or not client_secret:
        raise ValueError("CLIENT_ID and CLIENT_SECRET must be set in .env file")
    auth_manager = SpotifyClientCredentials(
        client_id=client_id,
        client_secret=client_secret,
    )
    # retries + backoff_factor let spotipy handle 429s automatically
    return spotipy.Spotify(
        auth_manager=auth_manager,
        retries=5,
        backoff_factor=0.5,
        requests_timeout=10,
    )


# ── Helpers ───────────────────────────────────────────────────────────────

def _uri_to_id(uri: str) -> str:
    """Extract the Spotify ID from a URI like 'spotify:track:xxxx'."""
    return uri.split(":")[-1] if ":" in uri else uri


# ── Core backfill: track-by-track metadata ────────────────────────────────

def backfill_track_metadata(
    sp: spotipy.Spotify,
    conn: sqlite3.Connection,
    track_uris: list[str],
    progress_every: int = 200,
) -> dict:
    """
    Fetch track metadata via sp.track() serially.
    Spotipy's built-in retry handles 429 rate limits.
    Updates: release_date, popularity, duration_ms, explicit, era_tag.
    """
    updated = 0
    failed = 0
    total = len(track_uris)

    for i, uri in enumerate(track_uris):
        track_id = _uri_to_id(uri)
        try:
            t = sp.track(track_id)
        except Exception as e:
            failed += 1
            if failed <= 5:
                print(f"    ⚠ Track {track_id}: {e}")
            continue

        album = t.get("album", {})
        release_date = album.get("release_date", "")
        era = derive_era(release_date)

        conn.execute("""
            UPDATE tracks SET
                release_date = ?, popularity = ?,
                duration_ms = ?, explicit = ?, era_tag = ?
            WHERE spotify_uri = ?
        """, (
            release_date,
            t.get("popularity"),
            t.get("duration_ms"),
            t.get("explicit"),
            era,
            uri,
        ))
        updated += 1

        if (i + 1) % progress_every == 0:
            conn.commit()
            pct = (i + 1) / total * 100
            print(f"    [{i+1}/{total}] ({pct:.0f}%) — {updated} updated, {failed} failed")

        time.sleep(0.05)

    conn.commit()
    return {"updated": updated, "failed": failed}


# ── Language tagging (local, no API) ──────────────────────────────────────

def tag_languages(conn: sqlite3.Connection) -> dict:
    """
    Tag all tracks with a language based on artist name heuristics.
    Purely local — no API calls.
    """
    rows = conn.execute(
        "SELECT spotify_uri, artist_name FROM tracks WHERE artist_name IS NOT NULL"
    ).fetchall()

    counts: dict[str, int] = {}
    for uri, artist_name in rows:
        lang = infer_language_from_artist(artist_name)
        conn.execute(
            "UPDATE tracks SET language_tag = ? WHERE spotify_uri = ?",
            (lang, uri),
        )
        counts[lang] = counts.get(lang, 0) + 1

    conn.commit()
    return counts


# ── Main backfill orchestrator ────────────────────────────────────────────

def run_backfill(
    db_path: str | Path = "./pulse.db",
    env_path: str | Path = ".env",
    force: bool = False,
) -> dict:
    """
    Run the enrichment pipeline:
      1. Authenticate with Spotify
      2. Fetch track metadata (release_date, popularity, etc.) one-by-one
      3. Derive era_tag from release_date
      4. Tag language from artist name (local heuristic, no API)
      5. Mark tracks as enriched

    If force=True, re-enriches all tracks regardless of enriched_at.
    Returns a summary dict.
    """
    from pulse.core.db import get_connection

    print("=" * 60)
    print("  PULSE — API Backfill Pipeline")
    print("=" * 60)

    # 1. Connect
    conn = get_connection(str(db_path))

    # 2. Get tracks to enrich
    if force:
        rows = conn.execute("SELECT spotify_uri FROM tracks").fetchall()
    else:
        rows = conn.execute(
            "SELECT spotify_uri FROM tracks WHERE enriched_at IS NULL"
        ).fetchall()
    track_uris = [r[0] for r in rows]

    if not track_uris:
        print("\n  All tracks already enriched! Use --force to re-enrich.")
        # Still run language tagging in case map was updated
        print("\n[2/3] Tagging languages (local)...")
        lang_counts = tag_languages(conn)
        for lang, count in sorted(lang_counts.items(), key=lambda x: -x[1]):
            print(f"    {lang:<15} {count:,}")
        conn.close()
        return {"enriched": 0}

    print(f"\n  Tracks to enrich: {len(track_uris):,}")
    print(f"  Estimated time: ~{len(track_uris) * 0.12 / 60:.0f} minutes")

    # 3. Authenticate
    print("\n[1/3] Authenticating with Spotify API...")
    sp = get_spotify_client(env_path)
    print("  ✓ Authenticated (Client Credentials)")

    # 4. Track metadata (the big one)
    print(f"\n[2/3] Fetching track metadata ({len(track_uris):,} tracks)...")
    print("  ℹ  Note: audio_features endpoint is deprecated by Spotify.")
    print("  ℹ  Fetching: release_date, popularity, duration, explicit")
    meta_result = backfill_track_metadata(sp, conn, track_uris)
    print(f"  ✓ Track metadata: {meta_result['updated']:,} updated, {meta_result['failed']:,} failed")

    # 5. Language tagging (local, fast)
    print("\n[3/3] Tagging languages from artist names (local)...")
    lang_counts = tag_languages(conn)

    # 6. Mark enriched
    now = datetime.now(timezone.utc).isoformat()
    for uri in track_uris:
        conn.execute(
            "UPDATE tracks SET enriched_at = ? WHERE spotify_uri = ?",
            (now, uri),
        )
    conn.commit()

    # Stats
    era_dist = conn.execute("""
        SELECT era_tag, COUNT(*) FROM tracks
        WHERE era_tag IS NOT NULL AND era_tag != 'unknown'
        GROUP BY era_tag ORDER BY COUNT(*) DESC
    """).fetchall()

    enriched_total = conn.execute(
        "SELECT COUNT(*) FROM tracks WHERE enriched_at IS NOT NULL"
    ).fetchone()[0]

    print("\n" + "=" * 60)
    print("  Backfill Complete!")
    print("=" * 60)
    print(f"  Track metadata:   {meta_result['updated']:,} updated, {meta_result['failed']:,} failed")
    print(f"  Total enriched:   {enriched_total:,}")

    print(f"\n  Era Distribution:")
    for era, count in era_dist:
        print(f"    {era:<15} {count:,}")

    print(f"\n  Language Distribution:")
    for lang, count in sorted(lang_counts.items(), key=lambda x: -x[1]):
        print(f"    {lang:<15} {count:,}")

    print("=" * 60)

    conn.close()
    return {
        "track_metadata": meta_result["updated"],
        "failed": meta_result["failed"],
        "total_enriched": enriched_total,
    }
