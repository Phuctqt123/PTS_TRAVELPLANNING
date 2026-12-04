"""Create an isolated CSV-backed local demo store without touching data/generated.

The source service CSVs are copied once. Flight rows are synthetic fixtures for
the Ho Chi Minh City–Da Nang route; they are never presented as live fares.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
from datetime import date, datetime, time, timedelta
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "generated"
DEFAULT_TARGET = ROOT / "data" / "sandbox"
USER_COLUMNS = ["user_id", "age", "country", "travel_style", "budget_level", "preferences", "dislikes"]
REVIEW_COLUMNS = ["review_id", "user_id", "poi_id", "rating", "review_text"]
FLIGHT_COLUMNS = ["flight_id", "origin", "destination", "departure_time", "arrival_time", "price", "airline"]


def _write_empty(path: Path, columns: list[str]) -> None:
    if path.exists():
        return
    with path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerow(columns)


def _flight_rows(today: date) -> list[dict[str, object]]:
    rows = []
    for offset in range(1, 121):
        day = today + timedelta(days=offset)
        for origin, destination, depart_hour, flight_id in (
            ("TP Hồ Chí Minh", "Đà Nẵng", 8, 2 * offset - 1),
            ("Đà Nẵng", "TP Hồ Chí Minh", 18, 2 * offset),
        ):
            depart = datetime.combine(day, time(depart_hour, 0))
            rows.append({
                "flight_id": flight_id,
                "origin": origin,
                "destination": destination,
                "departure_time": depart.isoformat(timespec="minutes"),
                "arrival_time": (depart + timedelta(hours=1, minutes=25)).isoformat(timespec="minutes"),
                "price": 25.0,
                "airline": "SANDBOX SYNTHETIC - NOT BOOKABLE",
            })
    return rows


def initialize(target: Path = DEFAULT_TARGET, *, today: date | None = None) -> Path:
    target = target.resolve()
    today = today or date.today()
    target.mkdir(parents=True, exist_ok=True)
    for name in ("attractions", "restaurants", "hotels"):
        destination = target / f"{name}.csv"
        if destination.exists():
            continue
        source = SOURCE / f"{name}.csv"
        if not source.is_file():
            raise FileNotFoundError(f"Missing local seed data: {source}")
        shutil.copy2(source, destination)
    _write_empty(target / "users.csv", USER_COLUMNS)
    _write_empty(target / "reviews.csv", REVIEW_COLUMNS)

    flights_path = target / "flights.csv"
    refresh_flights = True
    if flights_path.exists():
        with flights_path.open(newline="", encoding="utf-8") as handle:
            refresh_flights = not any(row["departure_time"].startswith((today + timedelta(days=10)).isoformat())
                                      for row in csv.DictReader(handle))
    if refresh_flights:
        temporary = target / ".flights.new.csv"
        with temporary.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=FLIGHT_COLUMNS)
            writer.writeheader()
            writer.writerows(_flight_rows(today))
        temporary.replace(flights_path)

    manifest = target / "sandbox_manifest.json"
    if not manifest.exists():
        manifest.write_text(json.dumps({
            "kind": "isolated_local_demo_store",
            "service_data": "snapshot of existing local Da Nang CSVs",
            "flight_data": "synthetic fixtures; not bookable; not live fares",
            "coverage": "TP Ho Chi Minh City <-> Da Nang, next 120 days",
        }, indent=2), encoding="utf-8")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize an isolated local travel demo store.")
    parser.add_argument("--directory", type=Path, default=DEFAULT_TARGET)
    args = parser.parse_args()
    target = initialize(args.directory)
    print("Sandbox ready.")
    print("Flight prices are synthetic fixtures, not live or bookable fares.")


if __name__ == "__main__":
    main()
