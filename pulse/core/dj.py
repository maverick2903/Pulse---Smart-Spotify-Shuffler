"""
pulse.core.dj — Real-time queue injection (Sentinel / Live DJ mode).

Modes:
  A) Batch: Push N songs to queue at once
  B) Sentinel: Poll every 15s, inject when song is near ending

Requires user-scoped OAuth (Authorization Code flow) for playback control.
"""

import os
import time
from pathlib import Path
from datetime import datetime

from dotenv import load_dotenv
import spotipy
from spotipy.oauth2 import SpotifyOAuth

from pulse.core.brain import pick_tracks, RepetitionGuard


def get_user_spotify_client(
    env_path: str | Path = ".env",
    redirect_uri: str = "http://127.0.0.1:8888/callback",
    scope: str = "user-read-playback-state user-modify-playback-state user-read-currently-playing",
) -> spotipy.Spotify:
    """
    Create a user-authenticated Spotify client (Authorization Code flow).
    Required for playback control (add_to_queue, currently_playing).
    """
    load_dotenv(env_path)
    client_id = os.getenv("CLIENT_ID")
    client_secret = os.getenv("CLIENT_SECRET")
    if not client_id or not client_secret:
        raise ValueError("CLIENT_ID and CLIENT_SECRET must be set in .env file")

    auth_manager = SpotifyOAuth(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        scope=scope,
        cache_path=".spotify_cache",
    )

    return spotipy.Spotify(
        auth_manager=auth_manager,
        retries=3,
        backoff_factor=0.5,
    )


def inject_batch(
    sp: spotipy.Spotify,
    picks: list[dict],
) -> int:
    """
    Push a batch of tracks to the user's queue.
    Returns count of successfully queued tracks.
    """
    queued = 0
    for p in picks:
        uri = p["spotify_uri"]
        try:
            sp.add_to_queue(uri)
            queued += 1
            name = p.get("track_name", "?")
            artist = p.get("artist_name", "?")
            print(f"    ✓ Queued: {name} — {artist}")
        except Exception as e:
            print(f"    ⚠ Failed to queue {uri}: {e}")
    return queued


def run_sentinel(
    conn,
    sp: spotipy.Spotify,
    weights: dict,
    anti_rep_config: dict,
    poll_interval: int = 15,
    inject_threshold: int = 30,
    time_of_day_enabled: bool = False,
    **filter_kwargs,
):
    """
    Sentinel mode — continuously monitors playback and injects tracks.

    1. Polls currently_playing every `poll_interval` seconds
    2. When the current track is within `inject_threshold` seconds of ending,
       picks the next track and adds it to the queue
    3. Applies anti-repetition rules across the session

    Press Ctrl+C to stop.
    """
    guard = RepetitionGuard(
        artist_window=anti_rep_config.get("artist_window", 3),
        track_window=anti_rep_config.get("track_window", 50),
        era_max_consecutive=anti_rep_config.get("era_max_consecutive", 3),
    )

    last_injected_for: str | None = None  # track URI we last injected for
    injected_count = 0

    print("\n" + "=" * 60)
    print("  PULSE DJ — Sentinel Mode")
    print("  Monitoring playback... (Ctrl+C to stop)")
    print("=" * 60)

    try:
        while True:
            try:
                current = sp.current_playback()
            except Exception as e:
                print(f"  ⚠ Playback check failed: {e}")
                time.sleep(poll_interval)
                continue

            if not current or not current.get("is_playing"):
                # Nothing playing — wait
                time.sleep(poll_interval)
                continue

            item = current.get("item")
            if not item:
                time.sleep(poll_interval)
                continue

            track_name = item.get("name", "?")
            track_uri = item.get("uri", "")
            duration_ms = item.get("duration_ms", 0)
            progress_ms = current.get("progress_ms", 0)
            remaining_ms = duration_ms - progress_ms
            remaining_s = remaining_ms / 1000

            # Only inject if we haven't already injected for this track
            if (remaining_s <= inject_threshold and
                remaining_s > 0 and
                track_uri != last_injected_for):

                now = datetime.now().strftime("%H:%M:%S")
                print(f"\n  [{now}] {track_name} — {remaining_s:.0f}s remaining")
                print(f"  Picking next track...")

                # Build exclude set from guard
                picks = pick_tracks(
                    conn=conn,
                    n=1,
                    weights=weights,
                    anti_rep_config=anti_rep_config,
                    time_of_day_enabled=time_of_day_enabled,
                    exclude_uris=guard.recent_tracks,
                    **filter_kwargs,
                )

                if picks:
                    pick = picks[0]
                    try:
                        sp.add_to_queue(pick["spotify_uri"])
                        guard.record(pick)
                        injected_count += 1
                        print(f"  ✓ Queued #{injected_count}: "
                              f"{pick['track_name']} — {pick['artist_name']} "
                              f"(score={pick['score']:.2f})")
                    except Exception as e:
                        print(f"  ⚠ Queue injection failed: {e}")

                    last_injected_for = track_uri
                else:
                    print(f"  ⚠ No matching tracks found!")
                    last_injected_for = track_uri

            time.sleep(poll_interval)

    except KeyboardInterrupt:
        print(f"\n\n  Sentinel stopped. {injected_count} tracks injected.")
        return injected_count


def run_dj(
    db_path: str | Path = "./pulse.db",
    env_path: str | Path = ".env",
    mode: str = "batch",
    n: int = 10,
    weights: dict | None = None,
    anti_rep_config: dict | None = None,
    poll_interval: int = 15,
    inject_threshold: int = 30,
    time_of_day_enabled: bool = False,
    redirect_uri: str = "http://127.0.0.1:8888/callback",
    scope: str = "user-read-playback-state user-modify-playback-state user-read-currently-playing",
    **filter_kwargs,
) -> dict:
    """
    Main DJ entry point.

    mode="batch": Pick N tracks and push them all to queue at once.
    mode="sentinel": Continuously monitor and inject one track at a time.
    """
    from pulse.core.db import get_connection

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

    conn = get_connection(str(db_path))

    print("=" * 60)
    print("  PULSE DJ — Connecting to Spotify...")
    print("=" * 60)

    sp = get_user_spotify_client(env_path, redirect_uri=redirect_uri, scope=scope)

    # Verify active device
    try:
        current = sp.current_playback()
        if current and current.get("device"):
            device = current["device"]
            print(f"  ✓ Connected to: {device['name']} ({device['type']})")
        else:
            print("  ⚠ No active Spotify device found!")
            print("    Start playing something on Spotify first.")
            conn.close()
            return {"injected": 0}
    except Exception as e:
        print(f"  ⚠ Could not check playback: {e}")
        print("    The DJ will attempt to inject anyway.")

    if mode == "batch":
        print(f"\n  Mode: BATCH — Picking {n} tracks...")
        picks = pick_tracks(
            conn=conn,
            n=n,
            weights=weights,
            anti_rep_config=anti_rep_config,
            time_of_day_enabled=time_of_day_enabled,
            **filter_kwargs,
        )

        if not picks:
            print("  No matching tracks found!")
            conn.close()
            return {"injected": 0}

        print(f"  Injecting {len(picks)} tracks into queue...\n")
        queued = inject_batch(sp, picks)

        print(f"\n  ✓ {queued}/{len(picks)} tracks added to queue!")
        conn.close()
        return {"injected": queued}

    elif mode == "sentinel":
        injected = run_sentinel(
            conn=conn,
            sp=sp,
            weights=weights,
            anti_rep_config=anti_rep_config,
            poll_interval=poll_interval,
            inject_threshold=inject_threshold,
            time_of_day_enabled=time_of_day_enabled,
            **filter_kwargs,
        )
        conn.close()
        return {"injected": injected}

    else:
        print(f"  Unknown mode: {mode}")
        conn.close()
        return {"injected": 0}
