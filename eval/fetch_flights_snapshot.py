"""Chụp snapshot chuyến bay THẬT (SerpApi Google Flights) cho một tuyến, để đánh giá batch tất định.

Lấy 1 ngày đi + các ngày về (ngày đi + 2..6 ngày), ghi ra file snapshot cùng định dạng eval/flights_snapshot.json.
Chỉ gọi SerpApi (tắt nhánh web-search qua CLI); ngày nào đã có trong cache data/cache thì dùng lại, không gọi mạng.

Chạy:  .venv/Scripts/python.exe eval/fetch_flights_snapshot.py --city "Hà Nội" --depart 2026-12-05 \
           --out eval/flights_snapshot_hanoi.json
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from app.config import settings  # noqa: E402
from app.modules.flight_provider import FlightProvider  # noqa: E402
from app.schemas.travel import TravelQuery  # noqa: E402

ORIGIN = "TP Hồ Chí Minh"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", required=True)
    ap.add_argument("--depart", required=True, help="YYYY-MM-DD")
    ap.add_argument("--days", type=int, nargs="*", default=[2, 3, 4, 5, 6])
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    settings.use_live_flights = True
    settings.ai_cli_cmd = "___no_cli___"          # chỉ SerpApi, không ước lượng bằng web-search
    fp = FlightProvider()
    depart = datetime.date.fromisoformat(args.depart)
    legs = [(ORIGIN, args.city, depart)] + [(args.city, ORIGIN, depart + datetime.timedelta(days=d)) for d in args.days]
    routes, sources = {}, {}
    for o, d, day in legs:
        q = TravelQuery(origin=o, destination=d, days=1, budget=1000.0, depart_date=day.isoformat())
        df = fp.search_flights(q)
        key = f"{o}__{d}__{day.isoformat()}"
        routes[key] = df.to_dict(orient="records")
        sources[key] = fp.last_source if not df.empty else f"{fp.last_source}: {fp.last_error}"
        print(f"{key}: {len(df)} chuyến ({sources[key]})", flush=True)
    out = ROOT / args.out
    out.write_text(json.dumps({"fetched": datetime.date.today().isoformat(), "currency_internal": "USD",
                               "sources": sources, "routes": routes}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("->", out)


if __name__ == "__main__":
    main()
