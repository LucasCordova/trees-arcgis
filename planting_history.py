#!/usr/bin/env python3
"""Build a per-year planting history for a species group from an ArcGIS layer.

This is the first genuinely *historical* series in this repo. City inventory
layers only hold current state (a removed tree just disappears), but a dated
PLANTING layer records when each tree was planted, so you can chart plantings
per year for a species — e.g. ash (genus Fraxinus) to study the emerald ash
borer era and Oregon's replant dynamics.

Defaults reproduce a worked example: ASH plantings in the City of Portland
Urban Forestry planting layer (Parks_UF_Planting), aggregated by planting year.

How it works (robust against this service's quirks):
  * The layer is a join (plantings + species table) with long qualified field
    names, no pagination, and flaky server-side group-by. So we fetch the
    matching object IDs, pull them in OID batches, and aggregate by year in
    Python.

--------------------------------------------------------------------------- #
Removals note
--------------------------------------------------------------------------- #
Removals (the most direct EAB signal) are NOT in these public feature layers.
They live in the city permit system (Portland: BDS/TRACS tree permits, via the
PortlandMaps Advanced Permit Search CSV/JSON export) and in annual Citywide
Tree Project reports. Pair removals with ODA EAB detection dates to attribute
them to EAB. This script handles the planting side; removals need that export.

--------------------------------------------------------------------------- #
Examples
--------------------------------------------------------------------------- #
    # Worked example: Portland ash plantings per year (all defaults)
    python planting_history.py

    # All plantings per year (no species filter), custom output
    python planting_history.py --include "" --label "Portland all plantings" \
        --out all_plantings_by_year.csv
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import sys

# Worked-example defaults: City of Portland Urban Forestry planting layer.
DEFAULT_SERVICE_URL = (
    "https://www.portlandmaps.com/arcgis/rest/services/Public/"
    "Parks_UF_Planting/MapServer/0"
)
# Filter on the joined species table's scientific name (most precise for ash).
DEFAULT_SPECIES_FIELD = (
    "AGS_MAINT_PARKS.PARKS_ADMIN.uf_plantings_species_table.Genus_species"
)
DEFAULT_YEAR_FIELD = "AGS_MAINT_PARKS.PARKS_ADMIN.uf_plantings.Planting_Fiscal_Year"
DEFAULT_DATE_FIELD = "AGS_MAINT_PARKS.PARKS_ADMIN.uf_plantings.Planting_Date"
DEFAULT_INCLUDE = ["Fraxinus"]   # genus Fraxinus == true ash (EAB hosts)
DEFAULT_EXCLUDE: list[str] = []

REQUEST_TIMEOUT = 120
OID_BATCH = 500


def build_where(field: str, include: list[str], exclude: list[str]) -> str:
    """Case-insensitive (LIKE any include) AND (NOT LIKE any exclude)."""
    upper = f"UPPER({field})"
    inc = [t.strip() for t in include if t.strip()]
    exc = [t.strip() for t in exclude if t.strip()]
    clause = "1=1" if not inc else "(" + " OR ".join(
        f"{upper} LIKE '%{t.upper()}%'" for t in inc
    ) + ")"
    for t in exc:
        clause += f" AND {upper} NOT LIKE '%{t.upper()}%'"
    return clause


def arcgis_query(requests, query_url: str, params: dict) -> dict:
    resp = requests.get(query_url, params={**params, "f": "json"}, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict) and "error" in data:
        raise RuntimeError(f"ArcGIS error: {data['error']}")
    return data


def fetch_object_ids(requests, query_url: str, where: str) -> tuple[str, list[int]]:
    data = arcgis_query(requests, query_url, {"where": where, "returnIdsOnly": "true"})
    oid_field = data.get("objectIdFieldName") or "OBJECTID"
    return oid_field, list(data.get("objectIds") or [])


def fetch_rows(
    requests, query_url: str, oid_field: str, oids: list[int], out_fields: list[str]
) -> list[dict]:
    """Pull rows in OID batches; returns attribute dicts with short field names."""
    rows: list[dict] = []
    fields = ",".join(out_fields)
    for i in range(0, len(oids), OID_BATCH):
        batch = oids[i : i + OID_BATCH]
        where = f"{oid_field} IN ({','.join(str(o) for o in batch)})"
        data = arcgis_query(requests, query_url, {
            "where": where,
            "outFields": fields,
            "returnGeometry": "false",
        })
        for feat in data.get("features", []):
            rows.append({k.split(".")[-1]: v for k, v in feat.get("attributes", {}).items()})
    return rows


def year_of(row: dict, year_key: str, date_key: str) -> int | None:
    """Prefer the explicit (fiscal) year field; fall back to the date field's year."""
    yr = row.get(year_key)
    if yr:
        try:
            return int(yr)
        except (TypeError, ValueError):
            pass
    ms = row.get(date_key)
    if ms:
        return dt.datetime.utcfromtimestamp(ms / 1000).year
    return None


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Per-year planting history for a species group from an "
        "ArcGIS planting layer.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--service-url", default=DEFAULT_SERVICE_URL,
                   help="ArcGIS Feature/Map Server LAYER url (…/MapServer/<id>).")
    p.add_argument("--species-field", default=DEFAULT_SPECIES_FIELD,
                   help="Field to filter species on (scientific name preferred).")
    p.add_argument("--year-field", default=DEFAULT_YEAR_FIELD,
                   help="Integer planting-year field (e.g. fiscal year).")
    p.add_argument("--date-field", default=DEFAULT_DATE_FIELD,
                   help="Date field used as a fallback when year is null.")
    p.add_argument("--include", nargs="*", default=DEFAULT_INCLUDE,
                   help="Species substrings to include (ORed); '' for all.")
    p.add_argument("--exclude", nargs="*", default=DEFAULT_EXCLUDE,
                   help="Species substrings to exclude.")
    p.add_argument("--label", default="Portland ash plantings",
                   help="Label recorded in the output CSV.")
    p.add_argument("--out", default="planting_history.csv", help="Output CSV path.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    try:
        import requests  # noqa: PLC0415 - imported here so --help works without it
    except ImportError:
        print("requests is not installed. Run: pip install requests", file=sys.stderr)
        return 1

    query_url = args.service_url.rstrip("/")
    if not query_url.endswith("/query"):
        query_url += "/query"

    where = build_where(args.species_field, args.include, args.exclude)
    print(f"Service : {args.service_url}", file=sys.stderr)
    print(f"WHERE   : {where}", file=sys.stderr)

    try:
        oid_field, oids = fetch_object_ids(requests, query_url, where)
        print(f"Matched {len(oids)} planting record(s).", file=sys.stderr)
        rows = fetch_rows(
            requests, query_url, oid_field, oids,
            [args.year_field, args.date_field, args.species_field],
        )
    except Exception as exc:  # noqa: BLE001 - surface service/network errors clearly
        print(f"Query failed: {exc}", file=sys.stderr)
        return 1

    year_key = args.year_field.split(".")[-1]
    date_key = args.date_field.split(".")[-1]

    counts: dict[int | None, int] = {}
    for row in rows:
        yr = year_of(row, year_key, date_key)
        counts[yr] = counts.get(yr, 0) + 1

    total = sum(counts.values())
    print(f"\n=== {args.label}: {total:,} planting(s) ===")
    for yr in sorted(counts, key=lambda x: (x is None, x)):
        label = "(unknown year)" if yr is None else yr
        print(f"  {label}: {counts[yr]}")

    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["label", "year", "plantings"])
        writer.writeheader()
        for yr in sorted(counts, key=lambda x: (x is None, x)):
            writer.writerow({
                "label": args.label,
                "year": "" if yr is None else yr,
                "plantings": counts[yr],
            })

    print(f"\nWrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
