"""Rebuild the offline 1970–2100 solar calendar from a local JPL DE440s kernel.

Developer-only dependencies: skyfield==1.55, jplephem, sgp4, numpy.
Run: python tools/build_solar_calendar.py /path/to/de440s.bsp
Kernel: https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de440s.bsp
Method: https://rhodesmill.org/skyfield/almanac.html#solar-terms
"""
import argparse
from contextlib import closing
import json
from pathlib import Path

from skyfield import almanac, almanac_east_asia
from skyfield.api import load, load_file


def build(kernel):
    # A solar term begins each time the Sun's apparent geocentric ecliptic
    # longitude of date crosses a multiple of 15°. January starts at 285°.
    ts = load.timescale(builtin=True)
    result = {}
    with closing(load_file(str(kernel))) as ephemeris:
        solar_longitude = almanac_east_asia.solar_terms(ephemeris)
        for year in range(1970, 2101):
            times, indices = almanac.find_discrete(ts.utc(year, 1, 1), ts.utc(year+1, 1, 1),
                                                   solar_longitude)
            if list(indices) != [(19+i) % 24 for i in range(24)]:
                raise ValueError(f"Incomplete or unordered solar terms for {year}")
            result[str(year)] = list(times.utc_strftime("%m-%dT%H:%M:%S"))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--output", type=Path,
                        default=Path(__file__).resolve().parents[1] / "assets/solar-terms-utc.json")
    args = parser.parse_args()
    years = build(args.kernel)
    lines = [f'  "{year}": {json.dumps(row)}' for year, row in years.items()]
    args.output.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")
