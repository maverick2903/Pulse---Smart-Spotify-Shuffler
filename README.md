# Pulse — Smart Spotify Shuffler

> A high-control Spotify shuffling system that replaces pseudo-random play with intelligent, filter-driven song selection.

Pulse fuses **~33K local streaming history records** (2019–2026) with the Spotify API to inject songs into your queue based on intersections of **Era, Language, Time of Day, and behavioral signals** — with full user control over every knob.

---

## Why This Exists

Spotify's shuffle is a black box. You can't tell it:

- "Play me Hindi songs from the 2010s, but not the ones I always skip"
- "Give me a late-night chill mix from my actual history, not algorithmic recommendations"
- "Resurface songs I played 3 years ago but forgot about"

Pulse exists because **your own listening history is the best signal**, not a recommendation engine trained on everyone else. With 5+ years of play data and fine-grained filters, it builds a shuffle that actually understands *your* taste — and lets you control exactly how smart vs. random it is.

---

## Architecture

```
┌──────────────────────────────────────────────────┐
│                    DATA LAYER                     │
│                                                  │
│  Local JSONs (33K plays)  ──┐                    │
│  YourLibrary.json (770)   ──┼──▶  SQLite DB      │
│  Playlist1.json (8)       ──┘    (pulse.db)      │
│  Spotify API (metadata)   ──────▶                │
│                                                  │
├──────────────────────────────────────────────────┤
│                   BRAIN LAYER                     │
│                                                  │
│  Filter Pipeline  ──▶  Scoring Algorithm  ──▶    │
│  (era, language,       (completion rate,     Anti-│
│   playlist, plays,      skip rate, recency,  Rep  │
│   skip rate, etc.)      time-of-day, jitter) Guard│
│                                                  │
├──────────────────────────────────────────────────┤
│                   OUTPUT LAYER                    │
│                                                  │
│  CLI `pick`   ──▶  Print ranked list             │
│  CLI `dj`     ──▶  Inject into Spotify queue     │
│    batch mode:    push N songs at once            │
│    sentinel mode: poll & inject in real-time      │
│                                                  │
└──────────────────────────────────────────────────┘
```

### Database Schema

- **`tracks`** — Master catalog (6,649 unique tracks from history + library), with API-enriched fields (release_date, popularity, era_tag, language_tag)
- **`plays`** — Full streaming history (~33K records) with `ms_played`, `reason_end`, `skipped`, `shuffle`, `platform`
- **`track_stats`** — Materialized view: `total_plays`, `skip_rate`, `completion_rate`, `avg_hour`, `most_common_dow` per track
- **`playlist_tracks`** — 8 user playlists with track URIs and dates

### Scoring Formula

```
Score = 3.0 × CompletionRate        (strongest positive signal)
      + 1.5 × log(TotalPlays + 1)   (logarithmic to avoid domination)
      − 2.0 × SkipRate              (strong negative)
      − 1.0 × RecencyPenalty        (avoid repeating recent plays)
      + 1.0 × TimeOfDayFit          (opt-in: match track to current hour)
      + 0.5 × RandomJitter          (controlled randomness)
```

All weights are tunable in `config.yaml`.

---

## Setup

### Prerequisites

- Python 3.11+
- A [Spotify Developer](https://developer.spotify.com/dashboard) app with Client ID & Secret
- Your Spotify data export (request from [Spotify Privacy](https://www.spotify.com/account/privacy/))

### Installation

```bash
# Clone the repo
git clone https://github.com/YOUR_USERNAME/pulse.git
cd pulse

# Create virtual environment
python -m venv spot
spot\Scripts\activate        # Windows
# source spot/bin/activate   # Mac/Linux

# Install dependencies
pip install -r requirements.txt
```

### Configuration

1. Copy your Spotify data exports into the project:
   - Extended streaming history → `my_spotify_data/Spotify Extended Streaming History/`
   - Account data → `my_spotify_data_acc/Spotify Account Data/`

2. Create `.env` with your [Spotify Developer](https://developer.spotify.com/dashboard) credentials:
   ```
   CLIENT_ID = "your_client_id"
   CLIENT_SECRET = "your_client_secret"
   ```

3. Copy the config template and adjust to your liking:
   ```bash
   cp config.example.yaml config.yaml
   ```

4. For DJ mode: Add `http://127.0.0.1:8888/callback` as a Redirect URI in your Spotify Developer Dashboard.

---

## Usage

```bash
# Shorthand (from project root, with venv active)
python -m pulse.cli.main <command>
```

### Commands

| Command | Description |
|---------|-------------|
| `ingest` | Parse local JSON data into SQLite |
| `stats` | View database statistics |
| `backfill` | Enrich tracks with Spotify API metadata |
| `pick` | Smart track selection with filters + scoring |
| `dj` | Live DJ — inject into Spotify's queue |

### Examples

```bash
# Ingest your data
python -m pulse.cli.main ingest

# Enrich with API metadata (release dates, popularity)
python -m pulse.cli.main backfill

# ── Smart Pick ──────────────────────────────────────
# Top 10 by score
python -m pulse.cli.main pick -n 10

# Hindi songs with at least 3 plays
python -m pulse.cli.main pick --lang hindi --min-plays 3

# 90s/00s throwback
python -m pulse.cli.main pick --preset throwback -n 15

# Discover least-played songs
python -m pulse.cli.main pick --preset discovery

# Liked songs only, time-of-day weighted
python -m pulse.cli.main pick --liked --time-of-day

# Deep cuts (low popularity, but you've listened)
python -m pulse.cli.main pick --preset deep_cuts

# ── Live DJ ─────────────────────────────────────────
# Push 10 songs to queue at once
python -m pulse.cli.main dj --mode batch -n 10 --lang hindi

# Sentinel mode: continuously inject as songs end
python -m pulse.cli.main dj --mode sentinel --preset night_drive

# Sentinel with custom filters
python -m pulse.cli.main dj --mode sentinel --lang hindi --liked --time-of-day
```

### Available Presets

| Preset | What It Does |
|--------|-------------|
| `night_drive` | Moderate energy, neutral mood, time-of-day enabled |
| `sunday_morning` | High completion rate, low skip rate |
| `throwback` | 90s, 00s, early 2010s tracks |
| `discovery` | Least-played tracks (≤5 plays) |
| `favorites` | Liked songs with high completion, 3+ plays |
| `deep_cuts` | Low popularity (≤40), but you've listened |

### Available Filters

| Flag | Description |
|------|-------------|
| `--era 90s 00s` | Filter by era(s) |
| `--lang hindi english` | Filter by language(s) |
| `--playlist "my playlist"` | Filter to a specific playlist |
| `--liked` | Only liked tracks |
| `--min-plays N` | Minimum play count |
| `--max-plays N` | Maximum play count |
| `--sort least_played` | Sort mode: `least_played`, `most_played`, `newest`, `oldest` |
| `--time-of-day` | Enable time-of-day weighting |
| `--preset NAME` | Use a preset (overridable with other flags) |

---

## Data

### What We Use

| Source | Records | Fields |
|--------|---------|--------|
| Extended Streaming History (×3 files) | 32,897 | `ms_played`, `spotify_track_uri`, `reason_start/end`, `skipped`, `shuffle`, `platform` |
| YourLibrary.json | 770 liked tracks | `artist`, `album`, `track`, `uri` |
| Playlist1.json | 8 playlists | Track URIs, added dates |
| Spotify API | Per-track | `release_date`, `popularity`, `duration_ms`, `explicit` |

### Key Behavioral Signals (Derived Locally)

- **Completion rate**: `reason_end = 'trackdone'` / total plays — the strongest honest signal
- **Skip rate**: `skipped = true` or `ms_played < 30s` — strongest negative signal
- **Time-of-day patterns**: Average hour-of-day each track is played
- **Recency**: Days since last play — penalizes recently overplayed songs

---

## Tech Stack

| Component | Choice |
|-----------|--------|
| Language | Python 3.11+ |
| API | [spotipy](https://github.com/spotipy-dev/spotipy) |
| Database | SQLite (stdlib `sqlite3`) |
| Config | YAML (`pyyaml`) |
| Env | `python-dotenv` |

---

## Project Structure

```
pulse/
├── .gitignore                # Secrets, data, venv, db excluded
├── .env                      # CLIENT_ID, CLIENT_SECRET (gitignored)
├── config.example.yaml       # Config template (committed)
├── config.yaml               # Your config with tuned weights (gitignored)
├── requirements.txt          # Python dependencies
├── README.md
├── PROGRESS.md               # Development journal
├── pulse.db                  # SQLite database (gitignored, generated)
├── pulse/
│   ├── __init__.py
│   ├── core/
│   │   ├── db.py             # Schema, indexes, materialized stats
│   │   ├── ingest.py         # JSON → SQLite pipeline
│   │   ├── backfill.py       # Spotify API enrichment + language tags
│   │   ├── brain.py          # Filter pipeline, scoring, anti-repetition
│   │   ├── dj.py             # Queue injection (batch + sentinel)
│   │   └── config.py         # YAML config loader
│   └── cli/
│       └── main.py           # CLI entrypoint (5 commands)
├── my_spotify_data/           # Your streaming history (gitignored)
└── my_spotify_data_acc/       # Your account data (gitignored)
```

---

## Roadmap

- [x] **v0.1** — Parser: local data → SQLite
- [x] **v0.2** — Backfiller: Spotify API enrichment + language tags
- [x] **v0.3** — Brain: filter pipeline + scoring + anti-repetition
- [x] **v1.0** — DJ: batch + sentinel queue injection
- [ ] **v1.1** — Vibe presets refinement, YAML-driven custom presets
- [ ] **v2.0** — Web dashboard (FastAPI + HTMX) for live DJ control
