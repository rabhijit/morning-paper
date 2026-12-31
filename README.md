# The Morning Paper

A calm, finite personal broadsheet generated once a day using your own **Editorial Constitution** and a two-stage Gemini filtering pipeline.

- **No infinite scroll, no comments, no outrage bait, no paywalls.**
- **Daily Edition (Mon–Sat):** ~10-minute breakfast read covering concrete developments across US National, World, Singapore, Boston & MetroWest, San Diego, Tech & AI, and Football & Cricket (Man Utd, marquee PL/CL/European derbies, international cricket, IPL/CSK).
- **Sunday Edition:** Week in Review synthesizing multi-day threads, beat rollups, and Looking Ahead markers.
- **The Silence Rule:** Quiet sections honestly display *"Quiet day — nothing major crossed the bar."*

## Tuning Your Newspaper

- Edit [`constitution.md`](constitution.md) to adjust rules, caps, or add noisy headlines to the **REJECT** calibration list.
- Edit [`sources.yaml`](sources.yaml) to add or remove free RSS feeds.

## Running Locally

```bash
# 1. Check RSS feed health without calling Gemini
python -m src.main --dry-run

# 2. Generate today's edition (auto-selects Daily vs Sunday)
python -m src.main

# 3. Force a specific mode
python -m src.main --mode daily
python -m src.main --mode sunday

# 4. Re-render HTML after CSS/template tweaks (no API call)
python -m src.main --render-only
```

Open `docs/index.html` in any browser to read your edition.

## Deploying Free on GitHub Pages

1. Push this repo to GitHub (keep `.env` private—it is gitignored).
2. In your GitHub repo: **Settings → Secrets and variables → Actions → New repository secret**:
   - Name: `GEMINI_API_KEY`
   - Value: your Gemini API key
3. In **Settings → Pages**:
   - Source: **Deploy from a branch**
   - Branch: `main`, Folder: `/docs`
4. Run the **Publish Morning Paper** workflow manually once from the **Actions** tab, or let it run automatically every morning.
