# Berkeley Macro Tracker
Macro tracker for dining halls and nearby restaurants at UC Berkeley; runs locally on iOS

## Daily dining menu

Downloads Berkeley Dining's daily menus, with calories, protein, carbs and fat for every dish, into `menu.json` for the Bear Macros app.

- `scripts/update_menu.py` reads the per-location menu files Berkeley Dining publishes on dining.berkeley.edu and writes `menu.json` (yesterday through three days ahead).
- `app/index.html` is the Bear Macros app itself. `scripts/build_app.py` puts the new menu inside it and writes `dist/index.html`; a daily Claude task publishes that page and `menu.json` to the Bear Macros artifact. Edit the app in `app/index.html`, not in the artifact, or the next morning's publish will replace your change.
- `.github/workflows/update-menu.yml` runs it every morning (about 3:17 AM Pacific) and again mid-morning, and commits the result. You can also run it by hand from the **Actions** tab → **Update dining menu** → **Run workflow**.

Nutrition numbers are Berkeley Dining's own listings. A few listings are wrong at the source (for example whole-batch entries of thousands of calories); the script drops any single serving over 2,500 kcal.

`menu.json` format:

```
{ "generated": "<UTC time>", "days": { "YYYY-MM-DD": [
    { "loc": "Crossroads", "meals": [
        { "name": "Breakfast", "start": "07:00", "end": "10:00",
          "items": [ [name, station, serving, kcal, protein_g, carbs_g, fat_g, "VG,V,H,K flags"] ] } ] } ] } }
```
