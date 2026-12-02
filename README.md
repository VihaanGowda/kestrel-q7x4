# kestrel

A small personal web app.

Notes for working on it:

- `app/index.html` is the app's source. Edit it there; `scripts/build_app.py` builds `site/` (served by GitHub Pages) and `dist/index.html` from it.
- `scripts/update_menu.py` refreshes `menu.json`. `.github/workflows/update-menu.yml` runs both scripts twice a day and on every push to `app/` or `scripts/`, then deploys `site/` to GitHub Pages.
- Run it by hand from the **Actions** tab → **Update dining menu** → **Run workflow**.
