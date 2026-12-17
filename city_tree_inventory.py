#!/usr/bin/env python3
"""Query a city street-tree inventory (ArcGIS REST) for a species group.

This is the species-level, INDIVIDUAL-tree counterpart to tree_timeseries.py.
Where Dynamic World gives coarse 10 m canopy *area* and cannot tell ash from
maple, a municipal inventory has one record per planted tree with its species,
condition, and diameter — exactly what you want for an emerald-ash-borer study.

It hits an ArcGIS Feature/Map Server layer's /query endpoint and uses
server-side group-by statistics (no bulk download) to produce:
  * a total count of matching trees,
  * a breakdown by species, and
  * a breakdown by condition.

Defaults reproduce a worked example: ASH trees in the City of Portland street
tree inventory (Parks_Street_Tree_Inventory_Active).

--------------------------------------------------------------------------- #
Important gotcha (why --exclude exists)
--------------------------------------------------------------------------- #
The SPECIES field stores common names, so a naive "contains 'ash'" match also
grabs species that are NOT true ash (genus Fraxinus) and are NOT EAB hosts:
  * "mountain ash"  -> Sorbus
  * "hawthorn"      -> Crataegus (e.g. "Washington hawthorn")
  * "prickly ash"   -> Zanthoxylum
The defaults below exclude those so the count reflects real Fraxinus ash.

--------------------------------------------------------------------------- #
Examples
--------------------------------------------------------------------------- #
    # Worked example: Portland ash (uses all defaults)
    python city_tree_inventory.py

    # Same, but write the breakdown CSV somewhere specific
    python city_tree_inventory.py --out portland_ash.csv

    # A different genus on the same service (e.g. oaks), no excludes
    python city_tree_inventory.py --include oak --exclude "" --label "Portland oak"

    # Point at a different city's ArcGIS layer
    python city_tree_inventory.py \
        --service-url "https://example.gov/arcgis/rest/services/Trees/MapServer/0" \
        --species-field SPECIES --group-field Condition \
        --include ash --label "Othertown ash"
"""

from __future__ import annotations

import argparse
import csv
import sys

# Worked-example defaults: City of Portland active street tree inventory.
DEFAULT_SERVICE_URL = (
    "https://www.portlandmaps.com/arcgis/rest/services/Public/"
    "Parks_Street_Tree_Inventory_Active/MapServer/4"
)
DEFAULT_SPECIES_FIELD = "SPECIES"
DEFAULT_GROUP_FIELD = "Condition"   # health rating; used for the 2nd breakdown
DEFAULT_OID_FIELD = "OBJECTID"
DEFAULT_INCLUDE = ["ash"]
DEFAULT_EXCLUDE = ["mountain ash", "hawthorn", "prickly ash", "whitebeam"]

REQUEST_TIMEOUT = 90


def build_where(species_field: str, include: list[str], exclude: list[str]) -> str:
    """Build a case-insensitive WHERE clause: (LIKE any include) AND (NOT LIKE any exclude)."""
    field = f"UPPER({species_field})"
    inc = [t.strip() for t in include if t.strip()]
    exc = [t.strip() for t in exclude if t.strip()]
    if not inc:
        clause = "1=1"
    else:
        ors = " OR ".join(f"{field} LIKE '%{t.upper()}%'" for t in inc)
        clause = f"({ors})"
    for t in exc:
        clause += f" AND {field} NOT LIKE '%{t.upper()}%'"
    return clause


def arcgis_query(requests, query_url: str, params: dict) -> dict:
    """GET an ArcGIS /query endpoint and return parsed JSON, raising on service errors."""
    resp = requests.get(query_url, params={**params, "f": "json"}, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict) and "error" in data:
        raise RuntimeError(f"ArcGIS error: {data['error']}")
    return data


def count_only(requests, query_url: str, where: str) -> int:
    data = arcgis_query(requests, query_url, {"where": where, "returnCountOnly": "true"})
    return int(data.get("count", 0))


def group_counts(
    requests, query_url: str, where: str, group_field: str, oid_field: str
) -> list[tuple[str, int]]:
    """Server-side COUNT grouped by `group_field` for rows matching `where`."""
    stats = (
        '[{"statisticType":"count","onStatisticField":"%s",'
        '"outStatisticFieldName":"n"}]' % oid_field
    )
    data = arcgis_query(requests, query_url, {
        "where": where,
        "groupByFieldsForStatistics": group_field,
        "outStatistics": stats,
    })
    rows: list[tuple[str, int]] = []
    for feat in data.get("features", []):
        attrs = feat.get("attributes", {})
        value = attrs.get(group_field)
        rows.append((("(null)" if value is None else str(value)), int(attrs.get("n", 0))))
    rows.sort(key=lambda x: -x[1])
    return rows


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Count a species group in a city ArcGIS tree inventory and "
        "break it down by species and condition.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--service-url", default=DEFAULT_SERVICE_URL,
                   help="ArcGIS Feature/Map Server LAYER url (…/MapServer/<id>).")
    p.add_argument("--species-field", default=DEFAULT_SPECIES_FIELD,
                   help="Field holding the species/common name.")
    p.add_argument("--group-field", default=DEFAULT_GROUP_FIELD,
                   help="Field for the secondary breakdown (e.g. Condition).")
    p.add_argument("--oid-field", default=DEFAULT_OID_FIELD,
                   help="Object ID field used as the count target.")
    p.add_argument("--include", nargs="*", default=DEFAULT_INCLUDE,
                   help="Species name substrings to include (ORed).")
    p.add_argument("--exclude", nargs="*", default=DEFAULT_EXCLUDE,
                   help="Species name substrings to exclude (e.g. 'mountain ash').")
    p.add_argument("--label", default="Portland ash",
                   help="Label recorded in the output CSV.")
    p.add_argument("--out", default="city_tree_inventory.csv",
                   help="Output CSV path.")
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
        total = count_only(requests, query_url, where)
        by_species = group_counts(
            requests, query_url, where, args.species_field, args.oid_field
        )
        by_condition = group_counts(
            requests, query_url, where, args.group_field, args.oid_field
        )
    except Exception as exc:  # noqa: BLE001 - surface service/network errors clearly
        print(f"Query failed: {exc}", file=sys.stderr)
        return 1

    # Console summary.
    print(f"\n=== {args.label}: {total:,} tree(s) ===")
    print("\nBy species:")
    for name, n in by_species:
        print(f"  {n:6,d}  {name}")
    print(f"\nBy {args.group_field}:")
    for name, n in by_condition:
        pct = (100.0 * n / total) if total else 0.0
        print(f"  {n:6,d}  {name}  ({pct:.1f}%)")

    # Tidy CSV: one row per breakdown bucket, plus a TOTAL row.
    fieldnames = ["label", "dimension", "value", "count"]
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerow({"label": args.label, "dimension": "total",
                         "value": "ALL", "count": total})
        for name, n in by_species:
            writer.writerow({"label": args.label, "dimension": "species",
                             "value": name, "count": n})
        for name, n in by_condition:
            writer.writerow({"label": args.label, "dimension": args.group_field,
                             "value": name, "count": n})

    print(f"\nWrote breakdown to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
