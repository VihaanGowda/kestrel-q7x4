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
CORRECTIONS: list[str] = []   # filled while parsing; printed to the workflow log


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


# Some Berkeley Dining listings leave the meat itself out of the nutrition total
# (e.g. "Herb Grilled Chicken Breast", 4.1 oz, listed at 15 kcal and 0.1 g protein:
# only the marinade was counted). For a meat dish whose protein is impossibly low,
# add the meat back: the amount comes from the dish's ingredient list when it gives
# one ("Chicken Breast B/S Raw 4 oz"), otherwise 85% of the serving weight, and
# the nutrition from typical USDA values for the raw meat (per 100 g).
MEATS = [  # (name pattern, label, kcal, protein g, carbs g, fat g) per 100 g raw
    (r"chicken\s+thigh", "chicken thigh", 121, 19.7, 0.0, 4.1),
    (r"chicken", "chicken breast", 120, 22.5, 0.0, 2.6),
    (r"turkey", "turkey breast", 114, 23.7, 0.0, 1.5),
    (r"salmon", "salmon", 208, 20.4, 0.0, 13.4),
    (r"shrimp", "shrimp", 85, 20.1, 0.0, 0.5),
    (r"\b(cod|tilapia|pollock|halibut|white ?fish|fish)\b", "white fish", 82, 17.8, 0.0, 0.7),
    (r"\bpork\b", "pork loin", 143, 21.0, 0.0, 5.9),
    (r"\b(beef|steak|sirloin|tri[- ]?tip|brisket)\b", "lean beef", 176, 20.0, 0.0, 10.0),
]
# Dishes where meat is only part of the serving, so low protein per ounce can be real.
MIXED_DISH = re.compile(r"soup|chowder|chili|stew|salad|sauce|gravy|broth|pasta|rice|noodle|wrap|sandwich|burrito|"
                        r"taco|pizza|fries|bowl|stir|curry|quesadilla|burger|melt|slider|dumpling|\bbun\b|egg roll|pie|"
                        r"casserole|hash|scramble|omelet|frittata|dip|spread", re.I)
MIN_PROTEIN_PER_OZ = 2.0   # plain cooked meat or fish has roughly 5-9 g per oz
# Breaded or fried meat: low protein might be a missing ingredient or just a lot of breading,
# so these get a "check" note instead of a correction.
BREADED = re.compile(r"tender|nugget|fried|crispy|breaded|popcorn|katsu|karaage|wing|schnitzel|cutlet|\bstrips?\b", re.I)


def correct_missing_meat(name: str, size_oz: float, ingredients: str, kcal: float, prot: float, carb: float, fat: float):
    """Return ("fix", (kcal, prot, carb, fat, note)), ("check", note), or None if the listing looks fine."""
    if size_oz < 2 or MIXED_DISH.search(name) or prot / size_oz >= MIN_PROTEIN_PER_OZ:
        return None
    meat = next((m for m in MEATS if re.search(m[0], name, re.I)), None)
    if not meat:
        return None
    pattern, label, m_kcal, m_p, m_c, m_f = meat
    kind = label.split()[0]
    if BREADED.search(name):
        return "check", (f"Protein looks low for {kind} ({round(prot, 1):g} g in {size_oz:g} oz), so Berkeley Dining's listing may "
                         f"leave some of the {kind} out. It's breaded, so the app doesn't guess a correction.")
    meat_oz, source = None, "about 85% of the serving weight"
    for part in ingredients.split(";"):
        if re.search(pattern, part, re.I):
            amount = re.search(r"(\d+(?:\.\d+)?)\s*oz\b", part, re.I)
            if amount:
                meat_oz, source = float(amount.group(1)), "the amount in its ingredient list"
            break
    if not meat_oz or meat_oz > size_oz * 1.2:
        meat_oz = round(size_oz * 0.85, 1)
        source = "about 85% of the serving weight"
    g = meat_oz * 28.3495 / 100
    note = (f"Berkeley Dining lists {round(kcal)} kcal and {round(prot, 1):g} g protein, which leaves out the {label.split()[0]}. "
            f"Corrected by adding {meat_oz:g} oz raw {label} ({source}, USDA values).")
    return "fix", (kcal + m_kcal * g, prot + m_p * g, carb + m_c * g, fat + m_f * g, note)


def parse_xml(data: bytes) -> list[dict]:
    """Return [{loc, meal, start, end, items:[[name, station, serving, kcal, p, c, f, flags, note?], ...]}]."""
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
            note = ""
            verdict = correct_missing_meat(name, size if unit == "oz" else 0, rec.findtext("ingredients") or "", kcal, prot, carb, fat)
            if verdict and verdict[0] == "fix":
                kcal, prot, carb, fat, note = verdict[1]
                flags.append("C")   # "C": corrected here; the note says how
                CORRECTIONS.append(f"{loc} | {name} | {note}")
            elif verdict and verdict[0] == "check":
                note = verdict[1]
                flags.append("?")
                CORRECTIONS.append(f"{loc} | {name} | CHECK: {note}")
            # "?" marks a listing whose macros can't add up to its calories (e.g. sodium typed into carbs).
            elif kcal > 0 and abs(4 * prot + 4 * carb + 9 * fat - kcal) > max(80, 0.6 * kcal):
                flags.append("?")
            item = [name, station, nice_serving(rec.get("servingSize"), rec.get("servingSizeUnit")),
                    round(kcal), round(prot, 1), round(carb, 1), round(fat, 1), ",".join(flags)]
            if note:
                item.append(note)
            items.append(item)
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
    for line in sorted(set(CORRECTIONS)):
        print("corrected:", line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
