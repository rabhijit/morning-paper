from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from src.config import load_constitution, load_sources
from src.editor import generate_edition
from src.fetcher import fetch_all_sections
from src.renderer import load_all_editions, render_site, save_edition_json
from src.weather import fetch_weather

EASTERN_TZ = ZoneInfo("America/New_York")


def _print_feed_report(statuses: list) -> None:
    ok_count = sum(1 for s in statuses if s.ok)
    total_kept = sum(s.kept_items for s in statuses)
    print(f"\nFeed Fetch Summary: {ok_count}/{len(statuses)} feeds OK | {total_kept} recent articles kept")
    for s in statuses:
        marker = "OK  " if s.ok else "FAIL"
        detail = f"{s.kept_items}/{s.total_items} recent" if s.ok else f"ERROR: {s.error}"
        print(f"  [{marker}] {s.section_key:12s} | {s.name:24s} | {detail}")


def _load_prior_week_editions(edition_date: str) -> list[dict]:
    target = datetime.strptime(edition_date, "%Y-%m-%d").date()
    cutoff = target - timedelta(days=7)
    editions = load_all_editions()
    return [
        ed
        for ed in editions
        if cutoff <= datetime.strptime(ed["date"], "%Y-%m-%d").date() < target
        and ed.get("mode") == "daily"
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate and render The Morning Paper personal broadsheet."
    )
    parser.add_argument(
        "--mode",
        choices=["auto", "daily", "sunday"],
        default="auto",
        help="Edition type. 'auto' runs Sunday Week-in-Review on Sundays (ET) and Daily Mon-Sat.",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Override edition date (YYYY-MM-DD). Defaults to today in America/New_York.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and report RSS feed health without calling Gemini or writing output.",
    )
    parser.add_argument(
        "--render-only",
        action="store_true",
        help="Re-render HTML pages from existing JSON editions in docs/editions/.",
    )
    args = parser.parse_args()

    if args.render_only:
        index_path = render_site()
        print(f"Re-rendered static site from archived editions -> {index_path}")
        return 0

    now_et = datetime.now(EASTERN_TZ)
    edition_date = args.date or now_et.strftime("%Y-%m-%d")

    if args.mode == "auto":
        parsed_day = datetime.strptime(edition_date, "%Y-%m-%d")
        mode = "sunday" if parsed_day.weekday() == 6 else "daily"
    else:
        mode = args.mode

    sections = load_sources()
    constitution = load_constitution()

    lookback_hours = 172 if mode == "sunday" else 28
    max_per_feed = 25 if mode == "sunday" else 18

    print(
        f"Morning Paper | date={edition_date} | mode={mode} | lookback={lookback_hours}h",
        file=sys.stderr,
    )
    articles_by_section, statuses = fetch_all_sections(
        sections=sections,
        lookback_hours=lookback_hours,
        max_per_feed=max_per_feed,
    )
    _print_feed_report(statuses)

    if args.dry_run:
        return 0

    prior_editions = _load_prior_week_editions(edition_date) if mode == "sunday" else []
    weather_data = fetch_weather()
    edition = generate_edition(
        constitution=constitution,
        sections=sections,
        articles_by_section=articles_by_section,
        edition_date=edition_date,
        generated_at=now_et,
        mode=mode,
        prior_week_editions=prior_editions,
    )
    edition["weather"] = weather_data

    json_path = save_edition_json(edition)
    index_path = render_site(edition)

    stats = edition["stats"]
    print(
        f"\nPublished {mode} edition for {edition_date}: "
        f"{stats['published_stories']} stories (~{stats['read_minutes']} min read) "
        f"from {stats['raw_articles_scanned']} articles -> {stats['stage1_clusters']} clusters."
    )
    print(f"  JSON: {json_path}")
    print(f"  HTML: {index_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
