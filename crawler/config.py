from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEEDS_PATH = ROOT / "seeds" / "seeds.csv"
RAW_DIR = ROOT / "data" / "raw"
INTERIM_DIR = ROOT / "data" / "interim"
ROSTER_ENTITIES_PATH = INTERIM_DIR / "magazine_roster_entities.csv"
LOG_DIR = ROOT / "logs"

PERIOD_START = date(2016, 1, 1)
PERIOD_END = date(2026, 10, 21)

VN_TZ = timezone(timedelta(hours=7))


def social_period_end() -> date:
    # YouTube/Spotify mở rộng tới hôm nay; PERIOD_END chỉ còn khóa snapshot báo chí stage2.
    return datetime.now(VN_TZ).date()
