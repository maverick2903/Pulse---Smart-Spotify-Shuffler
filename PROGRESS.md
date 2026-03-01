# Pulse — Progress Log

A chronicle of every step, misstep, and decision made while building Pulse. This is a living document — updated with each development session.

---

## Session 1 — Feb 21, 2026

**Goal:** Design revision + data foundation (v0.1)

### Phase 0: Design Audit

The project started with a high-level design doc outlining the vision for a smart Spotify shuffler. Before writing any code, a thorough audit of all local data files was conducted.

**Data inventory:**

| File | Records | Size |
|------|---------|------|
| `Streaming_History_Audio_2019-2023_0.json` | 15,270 | 12.7 MB |
| `Streaming_History_Audio_2023-2025_1.json` | 15,759 | 12.8 MB |
| `Streaming_History_Audio_2025-2026_2.json` | 1,930 | 1.6 MB |
| `YourLibrary.json` | 770 tracks | 128 KB |
| `Playlist1.json` | 8 playlists | 349 KB |
| `StreamingHistory_music_0.json` | 6,527 (redundant, ignored) | 847 KB |

**Key findings that changed the design:**
- The extended streaming history has **rich behavioral signals** (`skipped`, `reason_end`, `ms_played`) that the original design didn't leverage
- `reason_end = 'trackdone'` gives us **completion rate** — the most honest positive signal
- `skipped = true` gives us **skip rate** — the strongest negative signal
- The original scoring formula (`plays × 1.5 − recency × 0.5`) would reward grinding a song to death. Replaced with a multi-factor formula using log(plays) to prevent domination

The design doc was thoroughly revised with:
- Data-grounded architecture
- Multi-factor scoring with 6 configurable weights
- 7 filter buckets (up from 4)
- 3 execution modes
- SQLite-only stack (dropped SQLAlchemy/Postgres — overkill for 33K rows)

**6 open questions were posed to the user.** All answered:
1. Candidate pool → All tracks, not just liked
2. Playlist filtering → Yes
3. Queue vs playlist → Queue only for now
4. Language overrides → Automated, no manual review
5. Time-of-day → Opt-in toggle
6. Spotify credentials → Already has them

### Phase 1: v0.1 — The Parser

Built the ingestion pipeline:
- `pulse/core/db.py` — SQLite schema with 4 tables, 7 indexes, and a materialized stats rebuild query
- `pulse/core/ingest.py` — Parses all 3 streaming history JSONs, library, playlists
- `pulse/core/config.py` — YAML config loader
- `pulse/cli/main.py` — CLI with `ingest` and `stats` commands

**First run failure:** Foreign key constraint error — plays were being inserted before tracks existed. Fixed by reordering the pipeline (library → plays → discover → playlists) and disabling FK checks during bulk ingest.

**Result:** 
- 32,897 play records ingested
- 6,649 unique tracks (770 liked + 5,879 discovered from history)
- 8 playlists
- Stats computed for 6,603 tracks

---

## Session 2 — Mar 1, 2026

**Goal:** API enrichment (v0.2), selection engine (v0.3), live DJ (v1.0)

### Phase 2: v0.2 — The Backfiller

#### Attempt 1: Batch API Endpoints

**Plan:** Use Spotify's batch endpoints (`sp.tracks()`, `sp.audio_features()`, `sp.artists()`) to enrich all 6,649 tracks efficiently (50-100 IDs per call).

**Results:**
- `sp.audio_features()` → **403 Forbidden**. Spotify deprecated this endpoint for new developer apps in late 2024. Valence, energy, danceability — all inaccessible.
- `sp.tracks()` batch → **403 Forbidden**. Batch track endpoint is also restricted.
- `sp.artists().genres` → Returns **empty arrays** for every artist tested (Coldplay, Arijit Singh). Spotify appears to have removed genres from the artist API.
- `sp.track()` single → **Works**. Release date, popularity, duration, explicit.
- `sp.search()` → **Works**.

**Takeaway:** Spotify's API has been significantly locked down. The design had to pivot away from valence/energy-based mood filtering to **behavioral signals** (skip rate, completion rate, time-of-day patterns).

#### Attempt 2: Single-Track Serial Calls

**Plan:** Fall back to `sp.track()` one-by-one for 6,649 tracks with 0.1s delay (~11 minutes).

**Result:** Successfully enriched **500 tracks** before I decided to speed things up. Zero failures at this rate.

#### Attempt 3: Concurrent Fetching (5 threads)

**Plan:** Use ThreadPoolExecutor with 5 workers to parallelize the remaining calls.

**Result:** Immediately triggered Spotify's rate limiter. Got a **853-second (14-minute) ban**. The concurrent burst was too aggressive.

#### Attempt 4: Serial with spotipy Retry

**Plan:** Revert to serial calls with spotipy's built-in retry mechanism (`retries=5, backoff_factor=0.5`).

**Result:** Rate limit from the concurrent burst was still active. Spotipy's retry was waiting for the cooldown.

#### Attempt 5: Wait and Retry

**Plan:** Wait for the rate limit to expire and resume.

**Result:** The rate limit extended to **74,671 seconds (~20 hours)** — Spotify escalated the ban due to the earlier burst. Backfill suspended until cooldown expires.

**Current state:**
- ✅ 500 tracks have full API metadata (release_date, popularity, era_tag)
- ✅ All 6,649 tracks have language tags (artist-name heuristic, no API needed)
- ⏳ 6,149 tracks awaiting API enrichment (rate-limited)

**Language tagging results (local, no API):**

| Language | Tracks |
|----------|--------|
| English | 5,466 |
| Hindi | 1,043 |
| Japanese | 57 |
| Punjabi | 37 |
| Spanish | 27 |
| Korean | 19 |

#### Language Inference Approach

Since Spotify's genre API returned empty arrays, language is inferred from a **hand-built artist-name lookup table** mapping ~150 known artists to their languages. English is the fallback. This covers the majority of Hindi/Punjabi/Japanese/Korean/Spanish artists in the user's library.

### Phase 3: v0.3 — The Brain

Built the core selection engine (`pulse/core/brain.py`):

- **Filter pipeline:** Generates SQL WHERE clauses from 10+ filter parameters (era, language, playlist, liked, min/max plays, completion rate, skip rate, popularity)
- **Scoring algorithm:** 6-factor weighted formula with all weights configurable via YAML
- **Anti-repetition guard:** Tracks recent picks to prevent same artist within 3 songs, same track within 50 songs, same era for 3+ consecutive picks
- **6 built-in presets:** night_drive, sunday_morning, throwback, discovery, favorites, deep_cuts

**Testing results:** All 5 test cases passed:
1. Top 5 overall → "Hey There Delilah" scored highest
2. Hindi filter → Correctly filtered to Hindi artists
3. Discovery preset → Returned least-played tracks
4. Favorites preset → Returned liked songs with high completion
5. Stats verification → 6,603 stats rows, 6,649 language tags, 500 era tags

### Phase 4: v1.0 — The DJ

Built the queue injection module (`pulse/core/dj.py`):

- **Batch mode:** Pick N tracks and push them all to the queue at once via `sp.add_to_queue()`
- **Sentinel mode:** Poll `sp.current_playback()` every 15 seconds. When current track is within 30 seconds of ending, compute the next "perfect match" and inject it. Anti-repetition guard persists across the entire session.
- **OAuth:** Uses Authorization Code flow (SpotifyOAuth) for user playback control — separate from the Client Credentials flow used by the backfiller.

**Not yet tested live** — requires OAuth setup (redirect URI in Spotify Dashboard). The code is complete and wired into the CLI.

---

## What's Next

- [ ] **Resume backfill** — once the 20h rate limit expires, enrich remaining 6,149 tracks
- [ ] **Test DJ mode live** — requires OAuth redirect URI setup in Spotify Dashboard
- [ ] **v1.1** — Refine presets, add custom user-defined presets via YAML
- [ ] **v2.0** — Web dashboard for live DJ control and weight tuning
