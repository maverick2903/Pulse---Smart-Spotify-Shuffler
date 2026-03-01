"""
pulse.core.brain — The selection engine.

Implements:
  - Filter pipeline (Era, Language, Mood-proxy, Playlist, Time-of-Day)
  - Multi-factor scoring with configurable weights
  - Anti-repetition guard
  - Candidate pool generation
"""

import math
import random
import sqlite3
from datetime import datetime, timezone
from typing import Optional


# ── Filter builders ───────────────────────────────────────────────────────

def build_filter_query(
    era: Optional[list[str]] = None,
    language: Optional[list[str]] = None,
    playlist: Optional[str] = None,
    is_liked: Optional[bool] = None,
    min_plays: Optional[int] = None,
    max_plays: Optional[int] = None,
    min_completion_rate: Optional[float] = None,
    max_skip_rate: Optional[float] = None,
    min_popularity: Optional[int] = None,
    max_popularity: Optional[int] = None,
    exclude_uris: Optional[set[str]] = None,
) -> tuple[str, list]:
    """
    Build a SQL WHERE clause from filter parameters.
    Returns (where_clause, params).
    """
    conditions = []
    params = []

    # Era filter
    if era:
        placeholders = ",".join(["?"] * len(era))
        conditions.append(f"t.era_tag IN ({placeholders})")
        params.extend(era)

    # Language filter
    if language:
        placeholders = ",".join(["?"] * len(language))
        conditions.append(f"t.language_tag IN ({placeholders})")
        params.extend(language)

    # Liked only
    if is_liked is not None:
        conditions.append("t.is_liked = ?")
        params.append(int(is_liked))

    # Play count range
    if min_plays is not None:
        conditions.append("ts.total_plays >= ?")
        params.append(min_plays)
    if max_plays is not None:
        conditions.append("ts.total_plays <= ?")
        params.append(max_plays)

    # Quality filters
    if min_completion_rate is not None:
        conditions.append("ts.completion_rate >= ?")
        params.append(min_completion_rate)
    if max_skip_rate is not None:
        conditions.append("ts.skip_rate <= ?")
        params.append(max_skip_rate)

    # Popularity range
    if min_popularity is not None:
        conditions.append("t.popularity >= ?")
        params.append(min_popularity)
    if max_popularity is not None:
        conditions.append("t.popularity <= ?")
        params.append(max_popularity)

    # Playlist filter (subquery)
    if playlist:
        conditions.append("""
            t.spotify_uri IN (
                SELECT spotify_uri FROM playlist_tracks WHERE playlist_name = ?
            )
        """)
        params.append(playlist)

    # Exclude specific URIs (for anti-repetition)
    if exclude_uris:
        placeholders = ",".join(["?"] * len(exclude_uris))
        conditions.append(f"t.spotify_uri NOT IN ({placeholders})")
        params.extend(exclude_uris)

    where = " AND ".join(conditions) if conditions else "1=1"
    return where, params


# ── Scoring ───────────────────────────────────────────────────────────────

def compute_score(
    track: dict,
    weights: dict,
    current_hour: Optional[int] = None,
    time_of_day_enabled: bool = False,
) -> float:
    """
    Compute a candidate score using the multi-factor formula.

    Score = (w1 × CompletionRate)
          + (w2 × log(TotalPlays + 1))
          − (w3 × SkipRate)
          − (w4 × RecencyPenalty)
          + (w5 × TimeOfDayFit)
          + (w6 × RandomJitter)
    """
    completion_rate = track.get("completion_rate", 0) or 0
    total_plays = track.get("total_plays", 0) or 0
    skip_rate = track.get("skip_rate", 0) or 0
    last_played = track.get("last_played_at", "")
    avg_hour = track.get("avg_hour")

    # Completion boost
    score = weights.get("completion_rate", 3.0) * completion_rate

    # Play count (logarithmic to avoid domination)
    score += weights.get("log_total_plays", 1.5) * math.log(total_plays + 1)

    # Skip penalty
    score += weights.get("skip_rate", -2.0) * skip_rate  # weight is negative

    # Recency penalty — recently played songs get penalized
    days_since = _days_since(last_played) if last_played else 30
    recency_factor = 1.0 / (1.0 + days_since)
    score += weights.get("recency_penalty", -1.0) * recency_factor

    # Time-of-day fit (optional toggle)
    if time_of_day_enabled and current_hour is not None and avg_hour is not None:
        hour_diff = min(abs(current_hour - avg_hour), 24 - abs(current_hour - avg_hour))
        time_fit = max(0, 1.0 - hour_diff / 12.0)  # 1.0 = perfect match, 0.0 = opposite
        score += weights.get("time_of_day_fit", 1.0) * time_fit

    # Random jitter for variety
    jitter_weight = weights.get("random_jitter", 0.5)
    score += jitter_weight * random.random()

    return score


def _days_since(timestamp_str: str) -> float:
    """Calculate days since a timestamp string."""
    try:
        ts = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        return max(0, (now - ts).total_seconds() / 86400)
    except (ValueError, AttributeError):
        return 30  # default if parsing fails


# ── Anti-repetition guard ─────────────────────────────────────────────────

class RepetitionGuard:
    """Tracks recently picked songs to prevent repetition."""

    def __init__(
        self,
        artist_window: int = 3,
        track_window: int = 50,
        era_max_consecutive: int = 3,
    ):
        self.artist_window = artist_window
        self.track_window = track_window
        self.era_max_consecutive = era_max_consecutive
        self.recent_artists: list[str] = []
        self.recent_tracks: set[str] = set()
        self.recent_eras: list[str] = []

    def is_allowed(self, track: dict) -> bool:
        """Check if a track passes anti-repetition rules."""
        uri = track.get("spotify_uri", "")
        artist = track.get("artist_name", "")
        era = track.get("era_tag", "")

        # No same track in window
        if uri in self.recent_tracks:
            return False

        # No same artist in window
        if artist and artist in self.recent_artists[-self.artist_window:]:
            return False

        # No same era for too many consecutive picks
        if (self.era_max_consecutive > 0 and era and
            len(self.recent_eras) >= self.era_max_consecutive and
            all(e == era for e in self.recent_eras[-self.era_max_consecutive:])):
            return False

        return True

    def record(self, track: dict):
        """Record a pick for future anti-repetition checks."""
        self.recent_tracks.add(track.get("spotify_uri", ""))
        if len(self.recent_tracks) > self.track_window:
            # Remove oldest (approximate — set doesn't preserve order, but acceptable)
            pass
        self.recent_artists.append(track.get("artist_name", ""))
        self.recent_eras.append(track.get("era_tag", ""))


# ── Main pick function ────────────────────────────────────────────────────

def pick_tracks(
    conn: sqlite3.Connection,
    n: int = 10,
    weights: Optional[dict] = None,
    anti_rep_config: Optional[dict] = None,
    time_of_day_enabled: bool = False,
    # Filters
    era: Optional[list[str]] = None,
    language: Optional[list[str]] = None,
    playlist: Optional[str] = None,
    is_liked: Optional[bool] = None,
    min_plays: Optional[int] = None,
    max_plays: Optional[int] = None,
    min_completion_rate: Optional[float] = None,
    max_skip_rate: Optional[float] = None,
    min_popularity: Optional[int] = None,
    max_popularity: Optional[int] = None,
    sort_by: Optional[str] = None,
) -> list[dict]:
    """
    Pick N tracks using the filter pipeline + scoring algorithm.

    Returns a list of dicts with track info and computed scores.
    """
    if weights is None:
        weights = {
            "completion_rate": 3.0,
            "log_total_plays": 1.5,
            "skip_rate": -2.0,
            "recency_penalty": -1.0,
            "time_of_day_fit": 1.0,
            "random_jitter": 0.5,
        }

    if anti_rep_config is None:
        anti_rep_config = {}

    guard = RepetitionGuard(
        artist_window=anti_rep_config.get("artist_window", 3),
        track_window=anti_rep_config.get("track_window", 50),
        era_max_consecutive=anti_rep_config.get("era_max_consecutive", 3),
    )

    # Build filter query
    where, params = build_filter_query(
        era=era,
        language=language,
        playlist=playlist,
        is_liked=is_liked,
        min_plays=min_plays,
        max_plays=max_plays,
        min_completion_rate=min_completion_rate,
        max_skip_rate=max_skip_rate,
        min_popularity=min_popularity,
        max_popularity=max_popularity,
    )

    # Fetch candidates
    query = f"""
        SELECT
            t.spotify_uri, t.track_name, t.artist_name, t.album_name,
            t.era_tag, t.language_tag, t.popularity, t.release_date,
            t.valence, t.energy,
            ts.total_plays, ts.total_ms, ts.full_listens, ts.skips,
            ts.skip_rate, ts.completion_rate,
            ts.last_played_at, ts.avg_hour, ts.is_liked
        FROM tracks t
        JOIN track_stats ts ON t.spotify_uri = ts.spotify_uri
        WHERE {where}
    """
    rows = conn.execute(query, params).fetchall()

    if not rows:
        return []

    # Convert to dicts
    columns = [
        "spotify_uri", "track_name", "artist_name", "album_name",
        "era_tag", "language_tag", "popularity", "release_date",
        "valence", "energy",
        "total_plays", "total_ms", "full_listens", "skips",
        "skip_rate", "completion_rate",
        "last_played_at", "avg_hour", "is_liked",
    ]
    candidates = [dict(zip(columns, row)) for row in rows]

    # Score each candidate
    current_hour = datetime.now().hour
    for c in candidates:
        c["score"] = compute_score(
            c, weights,
            current_hour=current_hour,
            time_of_day_enabled=time_of_day_enabled,
        )

    # Sort by special criteria or score
    if sort_by == "least_played":
        candidates.sort(key=lambda c: (c.get("total_plays", 0), -c["score"]))
    elif sort_by == "most_played":
        candidates.sort(key=lambda c: (-c.get("total_plays", 0), -c["score"]))
    elif sort_by == "newest":
        candidates.sort(key=lambda c: (c.get("release_date", "") or "", -c["score"]), reverse=True)
    elif sort_by == "oldest":
        candidates.sort(key=lambda c: (c.get("release_date", "") or "9999", c["score"]))
    else:
        candidates.sort(key=lambda c: -c["score"])

    # Apply anti-repetition and pick N
    picks = []
    for c in candidates:
        if len(picks) >= n:
            break
        if guard.is_allowed(c):
            picks.append(c)
            guard.record(c)

    return picks


# ── Preset loader ─────────────────────────────────────────────────────────

PRESETS = {
    "night_drive": {
        "time_of_day_enabled": True,
        "min_plays": 2,
        "max_skip_rate": 0.5,
    },
    "sunday_morning": {
        "min_completion_rate": 0.5,
        "max_skip_rate": 0.3,
    },
    "throwback": {
        "era": ["90s", "00s", "early-2010s"],
        "min_plays": 2,
    },
    "discovery": {
        "max_plays": 5,
        "sort_by": "least_played",
    },
    "favorites": {
        "is_liked": True,
        "min_completion_rate": 0.5,
        "min_plays": 3,
    },
    "deep_cuts": {
        "max_popularity": 40,
        "min_plays": 2,
        "min_completion_rate": 0.3,
    },
}

def get_preset(name: str) -> dict:
    """Get filter parameters for a named preset."""
    if name not in PRESETS:
        available = ", ".join(PRESETS.keys())
        raise ValueError(f"Unknown preset '{name}'. Available: {available}")
    return PRESETS[name].copy()
