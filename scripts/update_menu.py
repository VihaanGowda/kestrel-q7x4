#!/usr/bin/env python3
"""
Download Berkeley Dining's daily menus (with nutrition) and write menu.json
for the Bear Macros app.

Berkeley Dining publishes one XML file per location per day at
  https://dining.berkeley.edu/wp-content/uploads/menus-exportimport/<Location>_<YYYYMMDD>.xml
Each file lists every dish for each meal period with its serving size and a
pipe-separated nutrient row. This script finds the locations named on the
/menus/ page, downloads yesterday through three days ahead, and writes one
compact JSON file.

Usage: python scripts/update_menu.py [output_path]   (default: menu.json)
Standard library only.
"""
from __future__ import annotations

import base64
import json
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

BASE = "https://dining.berkeley.edu"
MENUS_PAGE = BASE + "/menus/"
EXPORT_DIR = BASE + "/wp-content/uploads/menus-exportimport/"
HEADERS = {"User-Agent": "Mozilla/5.0 (bear-macros-menu; personal nutrition tracker)"}
KNOWN_LOCATIONS = ["Crossroads", "Cafe3", "ClarkKerr", "Foothill"]
DINING_COMMONS_ORDER = ["Crossroads", "Café 3", "Cafe 3", "Clark Kerr", "Clark Kerr Campus", "Foothill"]
TZ = ZoneInfo("America/Los_Angeles")
DAYS_BACK, DAYS_AHEAD = 1, 3
MAX_KCAL = 2500          # one serving above this is a whole-batch data entry, not a portion
MAX_NAME_LEN = 70        # longer "names" are location blurbs, not dishes
MAX_SERVING_OZ = 40      # a "serving" this big is a whole batch
SEASON_PREFIX = re.compile(r"^\s*(fall|spring|summer|winter)\s*[-–]\s*", re.I)
DIET_FLAGS = {"Vegan Option": "VG", "Vegetarian Option": "V", "Halal": "H", "Kosher": "K"}


def fetch(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def discover_locations() -> list[str]:
    """File-name stems (e.g. 'Crossroads', 'Cafe3') named on the menus page, plus the known ones."""
    stems = set(KNOWN_LOCATIONS)
    try:
        html = fetch(MENUS_PAGE).decode("utf-8", "replace")
    except Exception as exc:  # the page being down shouldn't stop the known locations
        print(f"warning: could not read {MENUS_PAGE}: {exc}", file=sys.stderr)
        return sorted(stems)
    for b64 in set(re.findall(r'data-location=["\']([A-Za-z0-9+/=]+)["\']', html)):
        try:
            path = base64.b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-8", "replace")
        except Exception:
            continue
        m = re.search(r"menus-exportimport/([A-Za-z0-9_-]+?)_\d{8}\.xml", path)
        if m:
            stems.add(m.group(1))
    return sorted(stems)


def num(text: str | None) -> float:
    try:
        return float(text) if text not in (None, "") else 0.0
    except ValueError:
        return 0.0


def nice_serving(size: str | None, unit: str | None) -> str:
    s = num(size)
    if s <= 0:
        return "1 serving"
    s_txt = f"{s:.2f}".rstrip("0").rstrip(".")
    return f"{s_txt} {unit or ''}".strip()


def parse_xml(data: bytes) -> list[dict]:
    """Return [{loc, meal, start, end, items:[[name, station, serving, kcal, p, c, f, flags], ...]}]."""
    root = ET.fromstring(data)
    out = []
    for menu in root.iter("menu"):
        loc = (menu.get("location") or "").strip() or "Unknown"
        meal = SEASON_PREFIX.sub("", menu.get("mealperiodname") or "").strip() or "All Day"
        cols = [c.strip() for c in (menu.findtext("nutrients") or "").split("|")]

        def col(prefix: str) -> int:
            for i, c in enumerate(cols):
                if c.startswith(prefix):
                    return i
            return -1

        i_kcal, i_fat, i_carb, i_prot = col("Calories"), col("Total Lipid"), col("Carbohydrate"), col("Protein")
        items, seen = [], set()
        for rec in menu.iter("recipe"):
            name = (rec.get("shortName") or rec.get("description") or "").strip()
            if not name or len(name) > MAX_NAME_LEN or (name.endswith(".") and len(name.split()) >= 5):
                continue
            station = (rec.get("category") or "").strip()
            key = (name.lower(), station.lower())
            if key in seen:
                continue
            seen.add(key)
            vals = (rec.get("nutrients") or "").split("|")
            pick = lambda i: num(vals[i]) if 0 <= i < len(vals) else 0.0  # noqa: E731
            kcal, fat, carb, prot = pick(i_kcal), pick(i_fat), pick(i_carb), pick(i_prot)
            size, unit = num(rec.get("servingSize")), (rec.get("servingSizeUnit") or "").strip().lower()
            if kcal > MAX_KCAL or (unit == "oz" and size > MAX_SERVING_OZ):
                continue
            flags = [DIET_FLAGS[d.get("id")] for d in rec.iter("dietaryChoice")
                     if d.get("id") in DIET_FLAGS and (d.text or "").strip().lower() == "yes"]
            # "?" marks a listing whose macros can't add up to its calories (e.g. sodium typed into carbs).
            if kcal > 0 and abs(4 * prot + 4 * carb + 9 * fat - kcal) > max(80, 0.6 * kcal):
                flags.append("?")
            items.append([name, station, nice_serving(rec.get("servingSize"), rec.get("servingSizeUnit")),
                          round(kcal), round(prot, 1), round(carb, 1), round(fat, 1), ",".join(flags)])
        if items:
            out.append({"loc": loc, "meal": meal, "start": menu.get("mealstarttime") or "",
                        "end": menu.get("mealendtime") or "", "items": items})
    return out


def loc_sort_key(name: str):
    return (DINING_COMMONS_ORDER.index(name) if name in DINING_COMMONS_ORDER else 99, name)


def build(today=None) -> dict:
    today = today or datetime.now(TZ).date()
    stems = discover_locations()
    days: dict[str, list] = {}
    files_read = 0
    for offset in range(-DAYS_BACK, DAYS_AHEAD + 1):
        d = today + timedelta(days=offset)
        by_loc: dict[str, list] = {}
        for stem in stems:
            url = f"{EXPORT_DIR}{stem}_{d:%Y%m%d}.xml"
            try:
                data = fetch(url)
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    print(f"warning: {url}: HTTP {exc.code}", file=sys.stderr)
                continue
            except Exception as exc:
                print(f"warning: {url}: {exc}", file=sys.stderr)
                continue
            try:
                menus = parse_xml(data)
            except ET.ParseError as exc:
                print(f"warning: could not parse {url}: {exc}", file=sys.stderr)
                continue
            files_read += 1
            for m in menus:
                by_loc.setdefault(m["loc"], []).append(
                    {"name": m["meal"], "start": m["start"], "end": m["end"], "items": m["items"]})
        if by_loc:
            days[d.isoformat()] = [
                {"loc": loc, "meals": sorted(meals, key=lambda m: m["start"] or "99")}
                for loc, meals in sorted(by_loc.items(), key=lambda kv: loc_sort_key(kv[0]))
            ]
    return {
        "v": 1,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "dining.berkeley.edu",
        "files": files_read,
        "days": days,
    }


def main() -> int:
    out_path = sys.argv[1] if len(sys.argv) > 1 else "menu.json"
    menu = build()
    if not menu["days"]:
        print("error: no menu files found; leaving the existing file untouched", file=sys.stderr)
        return 1
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(menu, fh, ensure_ascii=False, separators=(",", ":"))
    n_items = sum(len(m["items"]) for day in menu["days"].values() for loc in day for m in loc["meals"])
    print(f"wrote {out_path}: {len(menu['days'])} days, {menu['files']} files, {n_items} items")
    return 0


if __name__ == "__main__":
    sys.exit(main())
