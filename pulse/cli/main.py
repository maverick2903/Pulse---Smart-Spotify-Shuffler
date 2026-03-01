"""
pulse.cli.main — CLI entrypoint for Pulse.

Commands:
  pulse ingest    — Parse local JSON data into SQLite
  pulse stats     — Show database statistics
  pulse backfill  — Enrich tracks with Spotify API data
"""

import argparse
import sqlite3
import sys
from pathlib import Path


def cmd_ingest(args):
    """Run the full ingestion pipeline."""
    from pulse.core.config import load_config, get_data_paths
    from pulse.core.ingest import run_full_ingest

    config = load_config(args.config)
    paths = get_data_paths(config)

    summary = run_full_ingest(
        history_dir=paths["extended_history_dir"],
        account_dir=paths["account_data_dir"],
        db_path=paths["database"],
    )
    return summary


def cmd_stats(args):
    """Print database statistics."""
    from pulse.core.config import load_config, get_data_paths
    from pulse.core.db import get_connection

    config = load_config(args.config)
    paths = get_data_paths(config)
    db_path = paths["database"]

    if not Path(db_path).exists():
        print(f"Database not found: {db_path}")
        print("Run 'pulse ingest' first.")
        sys.exit(1)

    conn = get_connection(db_path)

    # Basic counts
    total_plays = conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0]
    total_tracks = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
    liked_tracks = conn.execute("SELECT COUNT(*) FROM tracks WHERE is_liked = 1").fetchone()[0]
    unlisted = total_tracks - liked_tracks
    playlists = conn.execute("SELECT COUNT(DISTINCT playlist_name) FROM playlist_tracks").fetchone()[0]
    playlist_entries = conn.execute("SELECT COUNT(*) FROM playlist_tracks").fetchone()[0]

    # Date range
    date_range = conn.execute(
        "SELECT MIN(played_at), MAX(played_at) FROM plays"
    ).fetchone()

    # Top tracks by completion rate (min 5 plays)
    top_completed = conn.execute("""
        SELECT track_name, artist_name, total_plays, completion_rate, skip_rate
        FROM track_stats
        WHERE total_plays >= 5
        ORDER BY completion_rate DESC, total_plays DESC
        LIMIT 10
    """).fetchall()

    # Most skipped (min 5 plays)
    most_skipped = conn.execute("""
        SELECT track_name, artist_name, total_plays, skip_rate, completion_rate
        FROM track_stats
        WHERE total_plays >= 5
        ORDER BY skip_rate DESC
        LIMIT 10
    """).fetchall()

    # Most played
    most_played = conn.execute("""
        SELECT track_name, artist_name, total_plays, total_ms / 60000 AS total_min
        FROM track_stats
        ORDER BY total_plays DESC
        LIMIT 10
    """).fetchall()

    # Stats summary
    avg_stats = conn.execute("""
        SELECT
            AVG(completion_rate) AS avg_completion,
            AVG(skip_rate) AS avg_skip,
            AVG(total_plays) AS avg_plays
        FROM track_stats
        WHERE total_plays >= 2
    """).fetchone()

    print("\n" + "=" * 60)
    print("  PULSE — Database Statistics")
    print("=" * 60)
    print(f"\n  Play records:        {total_plays:,}")
    print(f"  Total unique tracks: {total_tracks:,}")
    print(f"    ├─ Liked:          {liked_tracks:,}")
    print(f"    └─ From history:   {unlisted:,}")
    print(f"  Playlists:           {playlists}")
    print(f"  Playlist entries:    {playlist_entries:,}")
    print(f"  Date range:          {date_range[0][:10] if date_range[0] else '?'} → {date_range[1][:10] if date_range[1] else '?'}")

    if avg_stats:
        print(f"\n  Avg completion rate: {avg_stats[0]:.1%}")
        print(f"  Avg skip rate:      {avg_stats[1]:.1%}")
        print(f"  Avg plays/track:    {avg_stats[2]:.1f}")

    print(f"\n  {'─' * 56}")
    print(f"  Top 10 — Highest Completion Rate (min 5 plays)")
    print(f"  {'─' * 56}")
    for i, row in enumerate(top_completed, 1):
        print(f"  {i:2}. {row[0][:30]:<30} {row[1][:15]:<15} "
              f"plays={row[2]:3} done={row[3]:.0%} skip={row[4]:.0%}")

    print(f"\n  {'─' * 56}")
    print(f"  Top 10 — Most Played")
    print(f"  {'─' * 56}")
    for i, row in enumerate(most_played, 1):
        print(f"  {i:2}. {row[0][:30]:<30} {row[1][:15]:<15} "
              f"plays={row[2]:3} ({row[3]:,} min)")

    print(f"\n  {'─' * 56}")
    print(f"  Top 10 — Most Skipped (min 5 plays)")
    print(f"  {'─' * 56}")
    for i, row in enumerate(most_skipped, 1):
        print(f"  {i:2}. {row[0][:30]:<30} {row[1][:15]:<15} "
              f"plays={row[2]:3} skip={row[3]:.0%} done={row[4]:.0%}")

    print()
    conn.close()


def cmd_backfill(args):
    """Run the Spotify API enrichment pipeline."""
    from pulse.core.config import load_config, get_data_paths
    from pulse.core.backfill import run_backfill

    config = load_config(args.config)
    paths = get_data_paths(config)
    db_path = paths["database"]

    if not Path(db_path).exists():
        print(f"Database not found: {db_path}")
        print("Run 'pulse ingest' first.")
        sys.exit(1)

    summary = run_backfill(
        db_path=db_path,
        env_path=args.env,
        force=args.force,
    )
    return summary


def cmd_dj(args):
    """Run the Live DJ — inject tracks into Spotify's queue."""
    from pulse.core.config import load_config, get_data_paths, get_scoring_weights
    from pulse.core.dj import run_dj
    from pulse.core.brain import get_preset

    config = load_config(args.config)
    paths = get_data_paths(config)
    db_path = paths["database"]

    if not Path(db_path).exists():
        print(f"Database not found: {db_path}")
        print("Run 'pulse ingest' first.")
        sys.exit(1)

    weights = get_scoring_weights(config)
    anti_rep = config.get("anti_repetition", {})
    sentinel_cfg = config.get("sentinel", {})
    spotify_cfg = config.get("spotify", {})

    # Start with preset if specified
    kwargs = {}
    if args.preset:
        kwargs = get_preset(args.preset)
        print(f"  Using preset: {args.preset}")

    # CLI flags override preset values
    if args.era:
        kwargs["era"] = args.era
    if args.lang:
        kwargs["language"] = args.lang
    if args.playlist:
        kwargs["playlist"] = args.playlist
    if args.liked:
        kwargs["is_liked"] = True
    if args.min_plays is not None:
        kwargs["min_plays"] = args.min_plays
    if args.max_plays is not None:
        kwargs["max_plays"] = args.max_plays
    if args.time_of_day:
        kwargs["time_of_day_enabled"] = True

    result = run_dj(
        db_path=db_path,
        env_path=args.env,
        mode=args.mode,
        n=args.n,
        weights=weights,
        anti_rep_config=anti_rep,
        poll_interval=args.poll_interval or sentinel_cfg.get("poll_interval_seconds", 15),
        inject_threshold=args.inject_threshold or sentinel_cfg.get("inject_threshold_seconds", 30),
        redirect_uri=spotify_cfg.get("redirect_uri", "http://127.0.0.1:8888/callback"),
        scope=spotify_cfg.get("scope", "user-read-playback-state user-modify-playback-state user-read-currently-playing"),
        **kwargs,
    )
    return result


def cmd_pick(args):
    """Pick tracks using the filter pipeline + scoring algorithm."""
    from pulse.core.config import load_config, get_data_paths, get_scoring_weights
    from pulse.core.db import get_connection
    from pulse.core.brain import pick_tracks, get_preset

    config = load_config(args.config)
    paths = get_data_paths(config)
    db_path = paths["database"]

    if not Path(db_path).exists():
        print(f"Database not found: {db_path}")
        print("Run 'pulse ingest' first.")
        sys.exit(1)

    conn = get_connection(db_path)
    weights = get_scoring_weights(config)
    anti_rep = config.get("anti_repetition", {})

    # Start with preset if specified
    kwargs = {}
    if args.preset:
        kwargs = get_preset(args.preset)
        print(f"  Using preset: {args.preset}")

    # CLI flags override preset values
    if args.era:
        kwargs["era"] = args.era
    if args.lang:
        kwargs["language"] = args.lang
    if args.playlist:
        kwargs["playlist"] = args.playlist
    if args.liked:
        kwargs["is_liked"] = True
    if args.min_plays is not None:
        kwargs["min_plays"] = args.min_plays
    if args.max_plays is not None:
        kwargs["max_plays"] = args.max_plays
    if args.sort:
        kwargs["sort_by"] = args.sort
    if args.time_of_day:
        kwargs["time_of_day_enabled"] = True

    picks = pick_tracks(
        conn=conn,
        n=args.n,
        weights=weights,
        anti_rep_config=anti_rep,
        **kwargs,
    )

    if not picks:
        print("\n  No tracks match your filters!")
        conn.close()
        return

    print(f"\n  {'─' * 78}")
    print(f"  PULSE — {len(picks)} Picks")
    print(f"  {'─' * 78}")

    for i, p in enumerate(picks, 1):
        name = (p["track_name"] or "?")[:35]
        artist = (p["artist_name"] or "?")[:20]
        era = (p["era_tag"] or "?")[:10]
        lang = (p["language_tag"] or "?")[:5]
        plays = p.get("total_plays", 0)
        done = p.get("completion_rate", 0) or 0
        score = p.get("score", 0)
        liked = "♥" if p.get("is_liked") else " "

        print(f"  {i:2}. {liked} {name:<35} {artist:<20} "
              f"era={era:<10} lang={lang:<5} "
              f"plays={plays:3} done={done:.0%} score={score:.2f}")

    print(f"  {'─' * 78}\n")

    # Print URIs for queue injection
    if args.uris:
        print("  Track URIs:")
        for p in picks:
            print(f"    {p['spotify_uri']}")
        print()

    conn.close()


def main():
    parser = argparse.ArgumentParser(
        prog="pulse",
        description="Pulse — Smart Spotify Shuffler",
    )
    parser.add_argument("--config", default=None, help="Path to config.yaml")
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # ingest
    sub_ingest = subparsers.add_parser("ingest", help="Ingest local Spotify data into SQLite")
    sub_ingest.set_defaults(func=cmd_ingest)

    # stats
    sub_stats = subparsers.add_parser("stats", help="Show database statistics")
    sub_stats.set_defaults(func=cmd_stats)

    # backfill
    sub_backfill = subparsers.add_parser("backfill", help="Enrich tracks with Spotify API data")
    sub_backfill.add_argument("--force", action="store_true", help="Re-enrich all tracks")
    sub_backfill.add_argument("--env", default=".env", help="Path to .env file")
    sub_backfill.set_defaults(func=cmd_backfill)

    # pick
    sub_pick = subparsers.add_parser("pick", help="Pick tracks using smart shuffle")
    sub_pick.add_argument("-n", type=int, default=10, help="Number of tracks to pick")
    sub_pick.add_argument("--era", nargs="+", help="Era filter (e.g., 90s 00s 2020s)")
    sub_pick.add_argument("--lang", nargs="+", help="Language filter (e.g., hindi english)")
    sub_pick.add_argument("--playlist", type=str, help="Filter to a specific playlist")
    sub_pick.add_argument("--liked", action="store_true", help="Only liked tracks")
    sub_pick.add_argument("--preset", type=str, help="Use a preset (night_drive, throwback, etc.)")
    sub_pick.add_argument("--min-plays", type=int, help="Minimum play count")
    sub_pick.add_argument("--max-plays", type=int, help="Maximum play count")
    sub_pick.add_argument("--sort", type=str, choices=["least_played", "most_played", "newest", "oldest"], help="Sort mode")
    sub_pick.add_argument("--time-of-day", action="store_true", help="Enable time-of-day weighting")
    sub_pick.add_argument("--uris", action="store_true", help="Also print Spotify URIs")
    sub_pick.set_defaults(func=cmd_pick)

    # dj
    sub_dj = subparsers.add_parser("dj", help="Live DJ — inject tracks into Spotify queue")
    sub_dj.add_argument("--mode", choices=["batch", "sentinel"], default="batch", help="DJ mode")
    sub_dj.add_argument("-n", type=int, default=10, help="Number of tracks (batch mode)")
    sub_dj.add_argument("--era", nargs="+", help="Era filter")
    sub_dj.add_argument("--lang", nargs="+", help="Language filter")
    sub_dj.add_argument("--playlist", type=str, help="Playlist filter")
    sub_dj.add_argument("--liked", action="store_true", help="Only liked tracks")
    sub_dj.add_argument("--preset", type=str, help="Use a preset")
    sub_dj.add_argument("--min-plays", type=int, help="Minimum play count")
    sub_dj.add_argument("--max-plays", type=int, help="Maximum play count")
    sub_dj.add_argument("--time-of-day", action="store_true", help="Enable time-of-day weighting")
    sub_dj.add_argument("--poll-interval", type=int, default=15, help="Sentinel poll interval (seconds)")
    sub_dj.add_argument("--inject-threshold", type=int, default=30, help="Seconds before song end to inject")
    sub_dj.add_argument("--env", default=".env", help="Path to .env file")
    sub_dj.set_defaults(func=cmd_dj)

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    args.func(args)


if __name__ == "__main__":
    main()
