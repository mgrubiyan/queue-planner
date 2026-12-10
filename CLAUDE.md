# queue-planner

Flask app: discrete-event simulation of a service-window queue plus a schedule planner (coursework, «Языки и методы программирования»).

## Commands
- Install: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` (CI uses Python 3.14).
- Run locally: `flask --app app run` (DB in `instance/queue.db`; without `SECRET_KEY` a random key is used).
- Tests: `python -m unittest -v` (~10 s). JS syntax, as in CI: `for f in static/*.js; do node --check "$f"; done`.
- Style: `python -m pycodestyle --exclude=.venv,__pycache__ .` must stay clean.
- Model check against Erlang C: `python validate.py` (~25 s).
- Deploy: push to `main` → CI runs tests, then `deploy/deploy.sh` on the server via a restricted key (see `deploy/README.md`). Never deploy by hand from a session.

## Layout
- Pure model, no Flask: `sim.py` (event loop), `services.py` (many days → pandas), `planner.py`, `staffing.py` (shifts), `erlang.py`.
- Web layer: `app.py` (routes only), `scenarios.py` (DB lookups, calc queue, limits), `planning.py` (plan in-request or as SSE), `explain.py`, `live.py` (day.json for the animation), `sandbox.py` (try.json for the «По часам» window sliders), `formatting.py`, `charts.py` (Matplotlib → SVG), `forms.py`, `models.py`.
- `static/erlang.js` (Erlang C and `longWait` globals shared by hours.js, sandbox.js and planner.js; load it before them), `static/hours.js` (form editor), `static/planner.js` (plan progress dialog), `static/live.js` («живой день» canvas animation), `static/sandbox.js` (turns the server-rendered «По часам» table into window sliders; tells live.js about a trial schedule with a `live:trial` event), `static/theme.js` (theme switch in the menu), `static/fold.js` (collapsible sections of the scenario page); no build step.

## Conventions and constraints
- UI text, comments and docstrings are Russian; commits and PRs are English.
- The coursework report quotes `app.py`, `models.py`, `forms.py` in full and line ranges `sim.py:122-141`, `planner.py:130-154`. Any change there means re-syncing the report (snapshot + listings) before the defence.
- Keep `app.py` under ~500 lines (the methodology counts it as poor style otherwise).
- Prod is 1 gunicorn process × 4 threads in a 600 MB container: one calculation and one planner run at a time (`CALC_SLOT`, `PLANNER_SLOT`); keep peak memory of `run_days` low.
- Every calculation creates a new `Run`; runs are never edited.
- Show waits through the `minutes` macro (`_macros.html`): from 1000 min hours, from 48 h days, with the unit; JS uses `longWait`, chart labels `formatting.format_wait_text` (a test pins them to the macro). A bare ± next to a wait goes through `wait_margin` so it is in the same unit. CSV stays in minutes.
- `try.json` never saves anything and waits at most `sandbox.TRY_WAIT` (1 s) for `CALC_SLOT`, else JSON 503: with 4 threads, requests blocked on the slot would freeze the site. Unchanged windows use the stored `Run` (the page embeds it, the client never asks); other schedules go through `run_scenario` and a small in-process cache. A big scenario is tried on `planning_days`, and `base_cost` is the current windows on those same days.
- `sim.Result.customers` holds `(arrival, wait, service)` in service-start order (FIFO). `services.day_trace` replays day d by skipping 2·d draws: `simulate` takes exactly two numbers from the outer RNG; `test_live.py` pins this. Keep `sim.py` edits line-neutral before the defence: the report and defence notes cite many of its line numbers.
- Scenario page «По часам»: the template renders the whole table (bars, CI, window cells) so it works without JS; `sandbox.js` only enhances it. The bar scale (3 × limit) is set once in the template and reaches JS as `data-top`. A trial schedule (windows ≠ current, answered or not) has only p95 (`try.json`): hide CI and mean for it, never show the stored run's values. Don't reuse the `hours__*` class prefix: it belongs to the form editor. Window cells: the mouse drags; touch and pen only tap a cell (a swipe must scroll the page, so `touch-action` stays `manipulation`). Bars grow once on first view via the inline `is-waiting` script after the section, not `@starting-style` (that replays on every unfold).
- Themes: colours are `light-dark(light, dark)` vars in one `:root` block; `color-scheme` picks the side (system by default, `data-theme` on `<html>` from the menu switch, `static/theme.js` + an inline `<head>` script against a flash). Never add `@media (prefers-color-scheme)` in page CSS; a new colour var also goes into the `@supports not (light-dark)` light fallback. JS that needs a colour must resolve it on an element (see `readColors` in `live.js`): the var's text is `light-dark(...)`. A theme switch fires `theme:change` on `document`, with `.theme-switching` on `<html>` for one frame to suppress transitions.
- Scenario page sections fold via `fold.js`: a section with `data-fold` gets its `h2` turned into a button; folded (`.is-folded`), every child except the one holding the heading hides. Without JS everything stays open; a `#link` to a folded section opens it, and so does a `fold:open` event dispatched from inside (live.js does this before scrolling to the live day; folding pauses it)). Entrance motion inside folding sections runs from JS on the action (`element.animate`), never `@starting-style`: that replays on every unfold.
- Charts are SVG in `<img>`, so page CSS can't recolour them: dark colours come from `DARK_COLORS` in `charts.py` (an `@media (prefers-color-scheme)` `<style>` inside the SVG; Safari resolves it by the OS, so with a picked theme `theme.js` rewrites that media query in each chart's data URI). Any new chart colour must work on both backgrounds or get a `DARK_COLORS` entry.
- Look is a warm "report": paper palette in the `:root` vars of `style.css`, headings and big figures in self-hosted PT Serif Bold (`static/fonts`, no ₽ glyph, Golos fills it), body Golos Text. `charts.py` text/axis colours mirror `--text`/`--muted`/`--line-strong`; change both together. Compare-page charts (hourly panels and worst-interval bars) cap the scale at `charts.CAP` × limit when something exceeds it; a clipped bar gets a break mark, its real value and no error bar. Colour still means only the limit (blue ok, orange breached), in charts too (`charts.state_color`); anything else is neutral (ink, muted, `NEUTRAL_COLOR`), never blue (focus rings and links excepted).
- No per-browser scenario ownership before the defence (decided with the user).
- PRs go against `main`, not stacked; no draft PRs.
