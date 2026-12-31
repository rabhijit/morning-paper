from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
CONSTITUTION_PATH = ROOT_DIR / "constitution.md"
SOURCES_PATH = ROOT_DIR / "sources.yaml"
DOCS_DIR = ROOT_DIR / "docs"
EDITIONS_DIR = DOCS_DIR / "editions"

load_dotenv(ROOT_DIR / ".env")


@dataclass
class FeedConfig:
    name: str
    url: str


@dataclass
class SectionConfig:
    key: str
    title: str
    max_stories: int
    feeds: list[FeedConfig]


def get_api_key() -> str:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add it to .env or your environment variables."
        )
    return key


def get_stage1_model() -> str:
    return os.getenv("STAGE1_MODEL", "gemini-3.5-flash-lite").strip()


def get_stage2_model() -> str:
    return os.getenv("STAGE2_MODEL", "gemini-3.8-flash").strip()


def use_vertex_ai(api_key: str | None = None) -> bool:
    explicit = os.getenv("GEMINI_USE_VERTEXAI", "").strip().lower()
    return explicit in {"1", "true", "yes"}


def load_constitution() -> str:
    return CONSTITUTION_PATH.read_text(encoding="utf-8")


def load_sources() -> list[SectionConfig]:
    raw = yaml.safe_load(SOURCES_PATH.read_text(encoding="utf-8"))
    sections: list[SectionConfig] = []
    for key, data in raw.get("sections", {}).items():
        feeds = [
            FeedConfig(name=f["name"], url=f["url"])
            for f in data.get("feeds", [])
        ]
        sections.append(
            SectionConfig(
                key=key,
                title=data["title"],
                max_stories=int(data.get("max_stories", 3)),
                feeds=feeds,
            )
        )
    return sections
