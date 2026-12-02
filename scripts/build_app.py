#!/usr/bin/env python3
"""
Build the Bear Macros page with today's menu built in.

Reads app/index.html (the app's source) and menu.json, puts the menu into the
page's <script type="application/json" id="menu-data"> tag, and writes
dist/index.html (published to the Claude artifact by a daily Claude task) and
site/ (the GitHub Pages site: the page, menu.json, icons and manifest).

Usage: python scripts/build_app.py
"""
import json
import pathlib
import re
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TAG = re.compile(r'(<script type="application/json" id="menu-data">)(.*?)(</script>)', re.S)


def main() -> int:
    page = (ROOT / "app" / "index.html").read_text(encoding="utf-8")
    menu = json.loads((ROOT / "menu.json").read_text(encoding="utf-8"))
    if not isinstance(menu.get("days"), dict) or not menu["days"]:
        print("error: menu.json has no days", file=sys.stderr)
        return 1
    # JSON inside <script> must not contain "<" (it could close the tag); < is the same character in JSON.
    data = json.dumps(menu, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    built, n = TAG.subn(lambda m: m.group(1) + data + m.group(3), page, count=1)
    if n != 1:
        print("error: app/index.html has no menu-data tag", file=sys.stderr)
        return 1
    out = ROOT / "dist" / "index.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(built, encoding="utf-8")
    print(f"wrote {out.relative_to(ROOT)} ({len(built.encode('utf-8')):,} bytes, menu generated {menu.get('generated')})")

    # The GitHub Pages site: the same page plus menu.json, the icons and the web-app manifest.
    site = ROOT / "site"
    if site.exists():
        shutil.rmtree(site)
    site.mkdir()
    (site / "index.html").write_text(built, encoding="utf-8")
    shutil.copy(ROOT / "menu.json", site / "menu.json")
    for f in (ROOT / "app" / "static").iterdir():
        if f.is_file():
            shutil.copy(f, site / f.name)
    print(f"wrote site/ ({len(list(site.iterdir()))} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
