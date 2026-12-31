from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from src.config import DOCS_DIR, EDITIONS_DIR, ROOT_DIR

TEMPLATES_DIR = ROOT_DIR / "templates"


def _format_display_date(iso_date: str) -> str:
    dt = datetime.strptime(iso_date, "%Y-%m-%d")
    return dt.strftime("%A, %B %-d, %Y")


def _build_jinja_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    env.filters["display_date"] = _format_display_date
    return env


def save_edition_json(edition: dict) -> Path:
    EDITIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = EDITIONS_DIR / f"{edition['date']}.json"
    path.write_text(json.dumps(edition, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load_all_editions() -> list[dict]:
    if not EDITIONS_DIR.exists():
        return []
    editions: list[dict] = []
    for path in sorted(EDITIONS_DIR.glob("*.json"), reverse=True):
        try:
            editions.append(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            continue
    return editions


def render_site(latest_edition: dict | None = None) -> Path:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    EDITIONS_DIR.mkdir(parents=True, exist_ok=True)
    env = _build_jinja_env()

    editions = load_all_editions()
    if latest_edition is not None:
        # Ensure latest_edition is included even if called before disk reload
        dates = {e["date"] for e in editions}
        if latest_edition["date"] not in dates:
            editions.insert(0, latest_edition)
            editions.sort(key=lambda e: e["date"], reverse=True)

    edition_tpl = env.get_template("edition.html")
    archive_tpl = env.get_template("archive.html")

    # Render each edition's permanent archived page
    for ed in editions:
        html_out = edition_tpl.render(
            edition=ed,
            asset_prefix="../assets",
            home_href="../index.html",
            archive_href="../archive.html",
            is_latest=(ed["date"] == editions[0]["date"]),
        )
        (EDITIONS_DIR / f"{ed['date']}.html").write_text(html_out, encoding="utf-8")

    # Render latest edition as docs/index.html
    index_path = DOCS_DIR / "index.html"
    if editions:
        newest = editions[0]
        index_html = edition_tpl.render(
            edition=newest,
            asset_prefix="assets",
            home_href="index.html",
            archive_href="archive.html",
            is_latest=True,
        )
        index_path.write_text(index_html, encoding="utf-8")

    # Render archive page
    archive_html = archive_tpl.render(
        editions=editions,
        asset_prefix="assets",
        home_href="index.html",
        archive_href="archive.html",
    )
    (DOCS_DIR / "archive.html").write_text(archive_html, encoding="utf-8")

    return index_path
