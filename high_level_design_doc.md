Pulse: Smart "Live DJ" Shuffler Design Document

1. Objective

To create a high-control Spotify shuffling system that moves away from "pseudo-random" lists. Pulse uses a hybrid approach—combining 5+ years of local historical data with real-time API polling—to inject songs into the user's queue based on complex intersections of Era, Mood, Language, and Time of Day.

2. System Architecture

2.1 Data Layer (The Intelligence)

We will transition from raw JSON files to a SQLite or PostgreSQL database to enable complex relational queries.

Source A: Local Snapshot (Historical)

StreamingHistory_Audio_*.json: Used to calculate "Song Weight."

Formula: Higher weight for songs with high play counts but low "recency" (to avoid fatigue).

YourLibrary.json: The master list of "Liked Songs."

Source B: Spotify API (Live)

audio_features: Fetches Valence (Mood), Energy, and Tempo.

playback_state: Monitors what is playing right now to trigger the next injection.

artist_metadata: Fetches genres and language tags (often inferred from artist origin or specific genre labels like "J-Pop" or "Hindi Indie").

2.2 Functional Buckets

The shuffler categorizes the library into "Buckets" which can be combined using Union or Intersection logic:

Bucket

Logic Provider

Description

Era

Local DB

Based on release_year. (e.g., "90s", "Early 2010s").

Mood

API (valence)

$0.0-0.3$ (Melancholy), $0.7-1.0$ (Euphoric).

Energy

API (energy)

High intensity vs. Acoustic/Ambient.

Language

API (Artist Tags)

Filtering by specific linguistic genres.

Time of Day

System Clock

Automatic weighting (e.g., Chill after 11 PM).

3. The Execution Flow

Step 1: Ingestion & Enrichment

Parse all Streaming_History JSONs into a plays table.

Parse YourLibrary.json into a tracks table.

The API Sync: A background worker identifies tracks in the tracks table missing audio_features and fetches them in batches of 100.

Step 2: The Selection Algorithm (The "Brain")

When a shuffle is requested, the script generates a candidate pool:

Apply hard filters (e.g., "Must be 90s" AND "Must be High Energy").

Apply weighted randomness:


$$Score = (TotalPlays \times 1.5) - (DaysSinceLastPlay \times 0.5)$$

Sort by Score and pick the top $N$ candidates.

Step 3: Real-Time Injection (The "DJ")

Mode A (The Injector): Pushes $N$ songs to the queue and stops.

Mode B (The Sentinel): Runs a loop every 20 seconds.

Checks progress_ms. If the song is within 30 seconds of ending, it calculates the next "Perfect Match" and calls sp.add_to_queue().

Rule: Never inject the same artist twice in a 3-song window.

4. Technology Stack

Language: Python 3.11+

API Wrapper: spotipy

Database: SQLAlchemy (for local SQLite/Postgres flexibility)

Environment: Initially local; designed for containerization (Docker) to host on Render or Supabase.

5. Roadmap

v1.0 (The Parser): Python script to convert your current JSON images into a structured DB.

v1.1 (The Backfiller): Use Client ID/Secret to pull missing Mood data for the DB.

v2.0 (The Sentinel): Real-time queue injection loop based on Time/Mood/Era.