#!/usr/bin/env python3
"""Build config/nwps_gauges.json: which NOAA gauge stands for which USGS station.

NOAA's gauge list has no USGS ids, so this asks for the detail of every gauge that sits near a
dashboard station (about 2,000 requests, a few minutes). Run it when stations are added, or every few
months to pick up new flood levels, then review the diff and commit.

    venv/bin/python scripts/build_nwps_gauge_map.py [--details cache.json]

--details keeps the downloaded answers in a file, so a second run asks only for what is missing.
"""

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / '.env')

from usgs_dashboard.data import nwps_client                       # noqa: E402
from usgs_dashboard.data.data_manager import get_data_manager     # noqa: E402
from usgs_dashboard.utils.flood_status import match_gauges        # noqa: E402

OUT = ROOT / 'config' / 'nwps_gauges.json'
NEAR_DEG = 0.03   # about 2 to 3 km: wide enough to hold every gauge match_gauges could accept


def _detail(lid):
    for attempt in range(4):
        try:
            r = requests.get(f"{nwps_client.NWPS_URL}/{lid}", timeout=30)
            r.raise_for_status()
            d = r.json()
            return lid, {'lid': lid, 'usgsId': d.get('usgsId'), 'flood': d.get('flood')}
        except (requests.RequestException, ValueError):
            time.sleep(2 ** attempt)
    return lid, None


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--details', type=Path)
    args = parser.parse_args()

    df = get_data_manager().load_regional_gauges()
    stations = {r.site_id: (r.latitude, r.longitude, r.station_name)
                for r in df[['site_id', 'latitude', 'longitude', 'station_name']].dropna().itertuples()}
    crosswalk = json.loads((ROOT / 'data' / 'nwrfc_usgs_crosswalk.json').read_text())

    cells = {(round(lat / NEAR_DEG), round(lon / NEAR_DEG)) for lat, lon, _ in stations.values()}

    def near(g):
        y, x = round(g['latitude'] / NEAR_DEG), round(g['longitude'] / NEAR_DEG)
        return any((y + i, x + j) in cells for i in (-1, 0, 1) for j in (-1, 0, 1))

    gauges = [g for g in nwps_client.fetch_gauges() if near(g)]
    details = json.loads(args.details.read_text()) if args.details and args.details.exists() else {}
    missing = [g['lid'] for g in gauges if g['lid'] not in details]
    print(f"{len(stations)} stations, {len(gauges)} NOAA gauges near one, {len(missing)} details to get")

    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = dict(pool.map(_detail, missing))
    details.update({lid: d for lid, d in answers.items() if d})
    if args.details:
        args.details.write_text(json.dumps(details))
    failed = [lid for lid, d in answers.items() if d is None]
    if failed:
        sys.exit(f"Nothing written: no answer for {len(failed)} gauges ({', '.join(failed[:10])} ...)")

    result = match_gauges(gauges, details, stations, crosswalk)
    lines = (f"{json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(result.items()))
    OUT.write_text("{\n" + ",\n".join(lines) + "\n}\n")
    print(f"Wrote {OUT}: {len(result)} stations, "
          f"{sum(v['has_flood_level'] for v in result.values())} with a flood level")


if __name__ == '__main__':
    main()
