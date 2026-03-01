"""
pulse.core.config — Load and validate configuration from config.yaml.
"""

import yaml
from pathlib import Path

DEFAULT_CONFIG_PATH = Path(__file__).parent.parent.parent / "config.yaml"


def load_config(config_path: str | Path | None = None) -> dict:
    """Load the YAML config file. Falls back to project root config.yaml."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def get_scoring_weights(config: dict) -> dict:
    """Extract scoring weights from config."""
    return config.get("scoring", {
        "completion_rate": 3.0,
        "log_total_plays": 1.5,
        "skip_rate": -2.0,
        "recency_penalty": -1.0,
        "time_of_day_fit": 1.0,
        "random_jitter": 0.5,
    })


def get_data_paths(config: dict) -> dict:
    """Extract data directory paths from config."""
    data = config.get("data", {})
    return {
        "extended_history_dir": Path(data.get("extended_history_dir", "./my_spotify_data/Spotify Extended Streaming History")),
        "account_data_dir": Path(data.get("account_data_dir", "./my_spotify_data_acc/Spotify Account Data")),
        "database": data.get("database", "./pulse.db"),
    }
