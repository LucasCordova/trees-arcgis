#!/usr/bin/env python3
"""Build a *real* land-cover time series for an area of interest.

Unlike the ArcGIS scraper in this repo (which hits a single, static,
non-time-enabled hardwood model and therefore returns identical counts for
every date), this script queries Google Dynamic World V1 — a near-real-time
land-cover product derived per Sentinel-2 pass (~5-day revisit) that actually
has a time axis. That means you get genuinely different counts for each period,
suitable for a weekly/monthly trend over multiple years.

This version collects ONLY the 'trees' class. Output is a tidy CSV with one row
per period giving the tree pixel count and tree-covered area for the AOI.

Note: Dynamic World is a 10 m/pixel land-cover classification, so "trees" is
tree-covered AREA (count of 10 m x 10 m pixels classified as tree-dominated),
NOT a count of individual trees.

--------------------------------------------------------------------------- #
Setup
--------------------------------------------------------------------------- #
    pip install earthengine-api            # already added to requirements.txt
    earthengine authenticate               # one-time, opens a browser

You also need a Google Cloud project with the Earth Engine API enabled. Pass it
with --project, or set the EARTHENGINE_PROJECT environment variable.

--------------------------------------------------------------------------- #
Examples
--------------------------------------------------------------------------- #
    # Weekly trees for the repo's Corvallis-ish AOI, 2018-2025
    python tree_timeseries.py --project my-gcp-project \
        --start 2018-01-01 --end 2025-12-29 --step-days 7

    # Monthly, custom bbox (min_lon min_lat max_lon max_lat), custom output
    python tree_timeseries.py --project my-gcp-project \
        --start 2018-01-01 --end 2025-12-31 --step-days 30 \
        --bbox -123.10 44.90 -123.00 44.99 --out dynamicworld_monthly.csv
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import sys

# Default AOI matches BBOX in scrape_trees.py (a small Corvallis-ish window),
# expressed as (min_lon, min_lat, max_lon, max_lat) in WGS84.
DEFAULT_BBOX = (-123.045, 44.940, -123.034, 44.949)

DYNAMIC_WORLD_COLLECTION = "GOOGLE/DYNAMICWORLD/V1"

# The only class we care about: Dynamic World 'label' value 1 == trees.
TREES_CLASS_VALUE = 1

# Dynamic World native resolution (meters per pixel).
DW_SCALE_M = 10.0


def iter_periods(
    start: dt.date, end: dt.date, step_days: int
) -> list[tuple[dt.date, dt.date]]:
    """Half-open [period_start, period_end) windows covering [start, end]."""
    periods: list[tuple[dt.date, dt.date]] = []
    cur = start
    while cur <= end:
        nxt = cur + dt.timedelta(days=step_days)
        periods.append((cur, nxt))
        cur = nxt
    return periods


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Build a real weekly/monthly land-cover time series from "
        "Google Dynamic World via Earth Engine.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--start", type=dt.date.fromisoformat, required=True,
                   help="Start date (YYYY-MM-DD), inclusive.")
    p.add_argument("--end", type=dt.date.fromisoformat, required=True,
                   help="End date (YYYY-MM-DD), inclusive.")
    p.add_argument("--step-days", type=int, default=7,
                   help="Days per period (7=weekly, 30=~monthly).")
    p.add_argument("--bbox", type=float, nargs=4, default=list(DEFAULT_BBOX),
                   metavar=("MIN_LON", "MIN_LAT", "MAX_LON", "MAX_LAT"),
                   help="AOI bounding box in WGS84.")
    p.add_argument("--scale", type=float, default=DW_SCALE_M,
                   help="Reduction scale in meters (DW native is 10).")
    p.add_argument("--project", default=os.environ.get("EARTHENGINE_PROJECT"),
                   help="Google Cloud project with Earth Engine API enabled "
                        "(or set EARTHENGINE_PROJECT).")
    p.add_argument("--out", default="tree_timeseries.csv",
                   help="Output CSV path.")
    return p.parse_args(argv)


def build_aoi(ee, bbox: list[float]):
    """A rectangle geometry from (min_lon, min_lat, max_lon, max_lat)."""
    min_lon, min_lat, max_lon, max_lat = bbox
    return ee.Geometry.Rectangle(
        [min_lon, min_lat, max_lon, max_lat], proj="EPSG:4326", geodesic=False
    )


def period_tree_count(ee, aoi, start: dt.date, end: dt.date, scale: float):
    """Return (n_images, tree_pixel_count) for one period.

    The weekly classification is the per-pixel mode of the Dynamic World
    'label' band across all passes in the window; we then count only the pixels
    whose class is trees. Returns (0, 0) when the collection is empty.
    """
    coll = (
        ee.ImageCollection(DYNAMIC_WORLD_COLLECTION)
        .filterBounds(aoi)
        .filterDate(start.isoformat(), end.isoformat())
        .select("label")
    )
    n_images = int(coll.size().getInfo())
    if n_images == 0:
        return 0, 0

    composite = coll.reduce(ee.Reducer.mode())
    # eq(trees) -> 1 where the pixel is trees, 0 otherwise; summing counts them.
    tree_mask = composite.eq(TREES_CLASS_VALUE).rename("trees")
    total = tree_mask.reduceRegion(
        reducer=ee.Reducer.sum(),
        geometry=aoi,
        scale=scale,
        maxPixels=int(1e13),
        bestEffort=False,
    ).get("trees").getInfo()

    tree_pixels = int(round(float(total))) if total is not None else 0
    return n_images, tree_pixels


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    if args.end < args.start:
        print("End date is before start date.", file=sys.stderr)
        return 2
    if args.step_days < 1:
        print("--step-days must be >= 1", file=sys.stderr)
        return 2

    try:
        import ee  # noqa: PLC0415 - imported here so --help works without EE
    except ImportError:
        print(
            "earthengine-api is not installed. Run: pip install earthengine-api",
            file=sys.stderr,
        )
        return 1

    try:
        ee.Initialize(project=args.project)
    except Exception as exc:  # noqa: BLE001 - surface auth/init problems clearly
        print(
            f"Earth Engine init failed: {exc}\n"
            "Did you run 'earthengine authenticate' and pass a valid --project?",
            file=sys.stderr,
        )
        return 1

    aoi = build_aoi(ee, args.bbox)
    periods = iter_periods(args.start, args.end, args.step_days)
    pixel_area_ha = (args.scale * args.scale) / 10_000.0

    print(
        f"Dynamic World time series: {len(periods)} period(s) "
        f"({args.step_days}-day step), AOI {tuple(args.bbox)}, "
        f"scale {args.scale}m",
        file=sys.stderr,
    )

    fieldnames = [
        "period_start", "period_end", "source", "n_images",
        "class_name", "tree_pixel_count", "tree_area_ha",
    ]
    written = 0
    empty_periods = 0

    # Write incrementally so a long run leaves partial results on disk.
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()

        for i, (p_start, p_end) in enumerate(periods, start=1):
            try:
                n_images, tree_pixels = period_tree_count(
                    ee, aoi, p_start, p_end, args.scale
                )
            except Exception as exc:  # noqa: BLE001 - report and keep going
                print(
                    f"  ! {p_start} -> {p_end} failed: {exc}", file=sys.stderr
                )
                continue

            if n_images == 0:
                empty_periods += 1

            writer.writerow({
                "period_start": p_start.isoformat(),
                "period_end": p_end.isoformat(),
                "source": "dynamicworld_v1",
                "n_images": n_images,
                "class_name": "trees",
                "tree_pixel_count": tree_pixels,
                "tree_area_ha": round(tree_pixels * pixel_area_ha, 4),
            })
            written += 1

            print(
                f"  [{i}/{len(periods)}] {p_start} -> {p_end}: "
                f"{n_images} image(s), trees={tree_pixels}px",
                file=sys.stderr,
            )
            fh.flush()

    print(
        f"\nWrote {written} row(s) to {args.out} "
        f"({empty_periods} period(s) had no imagery).",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
