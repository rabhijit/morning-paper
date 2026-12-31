from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from typing import Literal

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field

from src.config import (
    SectionConfig,
    get_api_key,
    get_stage1_model,
    get_stage2_model,
    use_vertex_ai,
)
from src.fetcher import RawArticle


# ---------------------------------------------------------------------------
# Pydantic Schemas for Strict Structured Output
# ---------------------------------------------------------------------------


class CandidateCluster(BaseModel):
    cluster_id: str = Field(description="Short unique ID such as c1, c2, c3")
    section_key: str = Field(
        description="Exact section key from the provided sections list"
    )
    topic: str = Field(description="Brief factual label of the concrete event")
    article_ids: list[str] = Field(
        description="Exact article IDs from the input that cover this event"
    )
    source_count: int = Field(
        description="Number of distinct news sources covering this event"
    )
    summary_notes: str = Field(
        description="Dense factual summary combining concrete facts/numbers from all linked articles"
    )


class Stage1Output(BaseModel):
    clusters: list[CandidateCluster] = Field(
        description="Deduplicated candidate event clusters worth evaluating in Stage 2"
    )


class StoryEvaluation(BaseModel):
    cluster_id: str
    headline_candidate: str = Field(
        description="Short label of the candidate being evaluated"
    )
    concrete_event: str = Field(
        description="One sentence naming what physically, legally, economically, or competitively changed. Write 'NONE' if it is only talk, opinion, rumor, or speculation."
    )
    significance_score: int = Field(
        ge=1,
        le=10,
        description="1-10 significance score strictly relative to this section's bar in the Constitution",
    )
    publish: bool = Field(
        description="True ONLY if concrete_event != 'NONE', significance_score >= 7, and within section cap"
    )
    rejection_reason: str = Field(
        description="Short reason if publish is False; empty string if publish is True"
    )


class PublishedStory(BaseModel):
    cluster_id: str
    headline: str = Field(
        description="Calm, dry, specific broadsheet headline with zero sensationalism"
    )
    summary: str = Field(
        description="3-5 neutral factual sentences covering what happened, key numbers/context, and why it matters"
    )
    significance_score: int = Field(ge=7, le=10)
    article_ids: list[str] = Field(
        description="1-3 exact article IDs from the cluster supporting this story"
    )


class SectionEdition(BaseModel):
    section_key: str
    evaluations: list[StoryEvaluation] = Field(
        description="Evaluation of every candidate cluster assigned to this section"
    )
    stories: list[PublishedStory] = Field(
        description="Published stories for this section (empty list [] on quiet days)"
    )


class DailyEditionOutput(BaseModel):
    editor_note: str = Field(
        description="One calm, plain sentence summarizing the overall tone/focus of today's edition"
    )
    sections: list[SectionEdition]


class BigThread(BaseModel):
    headline: str = Field(description="Calm broadsheet headline for the multi-day thread")
    beat: str = Field(description="Human-readable section title (e.g. US National, World, Tech & AI)")
    summary: str = Field(
        description="4-6 factual sentences synthesizing how this story evolved over the past week and why it matters"
    )
    article_ids: list[str] = Field(
        description="1-3 exact article IDs supporting this thread"
    )


class RollupItem(BaseModel):
    headline: str = Field(description="Crisp factual headline")
    summary: str = Field(description="2-3 concise factual sentences")
    article_ids: list[str] = Field(default_factory=list)


class WeeklySectionRollup(BaseModel):
    section_key: str
    items: list[RollupItem] = Field(
        description="0-3 most consequential outcomes from the week for this beat"
    )


class LookingAheadItem(BaseModel):
    date_label: str = Field(description="Day or timeframe in the coming week (e.g. 'Wednesday', 'This weekend')")
    beat: str = Field(description="Section title")
    event: str = Field(description="Concrete scheduled event or fixture")
    why_to_watch: str = Field(description="One calm sentence on why it matters")


class SundayEditionOutput(BaseModel):
    editor_note: str = Field(
        description="One calm sentence framing the past week"
    )
    big_threads: list[BigThread] = Field(
        description="3-5 major multi-day developments that moved the needle this week"
    )
    weekly_rollup: list[WeeklySectionRollup]
    looking_ahead: list[LookingAheadItem] = Field(
        description="3-5 concrete upcoming events, policy dates, or marquee fixtures in the coming week"
    )


# ---------------------------------------------------------------------------
# Gemini Client Helper
# ---------------------------------------------------------------------------


def build_genai_client() -> genai.Client:
    api_key = get_api_key()
    vertex = use_vertex_ai(api_key)
    if vertex:
        return genai.Client(api_key=api_key, vertexai=True)
    return genai.Client(api_key=api_key)


def _generate_with_retry(
    client: genai.Client,
    model: str,
    contents: str,
    config: types.GenerateContentConfig,
    fallback_model: str | None = None,
) -> types.GenerateContentResponse:
    models_to_try = [model]
    if fallback_model and fallback_model != model:
        models_to_try.append(fallback_model)

    delays = (5, 15, 30)
    last_exc: Exception | None = None
    for current_model in models_to_try:
        for attempt in range(len(delays) + 1):
            try:
                return client.models.generate_content(
                    model=current_model,
                    contents=contents,
                    config=config,
                )
            except genai_errors.APIError as exc:
                last_exc = exc
                status = getattr(exc, "code", None)
                retryable = status in {429, 500, 502, 503, 504}
                if not retryable:
                    raise
                if attempt < len(delays):
                    wait_s = delays[attempt]
                    print(
                        f"  [Retry] {current_model} returned {status}; retrying in {wait_s}s...",
                        file=sys.stderr,
                    )
                    time.sleep(wait_s)
                else:
                    print(
                        f"  [Fallback] {current_model} unavailable after retries ({status}).",
                        file=sys.stderr,
                    )
    assert last_exc is not None
    raise last_exc


def _format_articles_for_stage1(
    sections: list[SectionConfig],
    articles_by_section: dict[str, list[RawArticle]],
) -> str:
    blocks: list[str] = []
    for sec in sections:
        items = articles_by_section.get(sec.key, [])
        lines = [
            f"=== SECTION: {sec.key} ({sec.title}) | max_stories={sec.max_stories} | raw_items={len(items)} ==="
        ]
        if not items:
            lines.append("(No articles fetched for this section)")
        for art in items:
            lines.append(
                f"[{art.id}] ({art.source} | {art.published_at[:16]}) {art.title}\n"
                f"  Snippet: {art.snippet}"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _run_stage1_triage(
    client: genai.Client,
    constitution: str,
    sections: list[SectionConfig],
    articles_by_section: dict[str, list[RawArticle]],
    mode: Literal["daily", "sunday"],
) -> Stage1Output:
    model = get_stage1_model()
    raw_feed_text = _format_articles_for_stage1(sections, articles_by_section)
    max_clusters = 60 if mode == "sunday" else 50

    system_prompt = (
        "You are Stage 1 (Triage & Clustering Desk) of a calm, high-signal personal newspaper.\n"
        "Your job is ONLY to deduplicate overlapping stories, group articles covering the same event, "
        "and discard obvious noise (clickbait, transfer rumors, pundit rants, crime blotter, lifestyle listicles, "
        "social media outrage with no concrete action).\n\n"
        "Rules:\n"
        "1. Keep exact article_ids from the input—never invent an ID or attach an unrelated article ID.\n"
        "2. Assign each cluster to the single most appropriate section_key from the input based on the story's actual topic.\n"
        f"3. Return at most {max_clusters} candidate clusters total across all sections.\n"
        "4. If a section has no plausible candidates, include 0 clusters for it—never pad.\n"
        "5. STRICT GROUNDING: Only include facts, names, scores, and numbers explicitly present in the linked article titles/snippets. Never invent details from memory.\n"
    )

    user_prompt = (
        f"EDITORIAL CONSTITUTION (for context on what counts as signal vs noise):\n"
        f"{constitution}\n\n"
        f"RAW FETCHED ARTICLES:\n{raw_feed_text}"
    )

    print(f"[Stage 1] Triaging & clustering with {model}...", file=sys.stderr)
    response = _generate_with_retry(
        client=client,
        model=model,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            response_schema=Stage1Output,
            temperature=0.1,
        ),
        fallback_model="gemini-3.5-flash-lite",
    )
    return Stage1Output.model_validate_json(response.text)


def _format_clusters_with_sources(
    stage1: Stage1Output,
    article_index: dict[str, RawArticle],
) -> str:
    enriched: list[dict] = []
    for cl in stage1.clusters:
        sources = []
        for aid in cl.article_ids:
            art = article_index.get(aid)
            if art:
                sources.append(
                    {
                        "id": art.id,
                        "source": art.source,
                        "published_at": art.published_at[:16],
                        "title": art.title,
                        "snippet": art.snippet,
                    }
                )
        enriched.append(
            {
                "cluster_id": cl.cluster_id,
                "section_key": cl.section_key,
                "topic": cl.topic,
                "source_count": len(sources) or cl.source_count,
                "summary_notes": cl.summary_notes,
                "source_articles": sources,
            }
        )
    return json.dumps(enriched, indent=2, ensure_ascii=False)


def _run_stage2_daily(
    client: genai.Client,
    constitution: str,
    sections: list[SectionConfig],
    stage1: Stage1Output,
    article_index: dict[str, RawArticle],
    edition_date: str,
) -> DailyEditionOutput:
    model = get_stage2_model()
    section_spec = "\n".join(
        f"- {s.key} ({s.title}): max {s.max_stories} stories" for s in sections
    )

    system_prompt = (
        "You are Stage 2 (Editor-in-Chief) of The Morning Paper.\n"
        "You strictly enforce the Editorial Constitution provided below.\n\n"
        "CRITICAL EDITORIAL DISCIPLINE:\n"
        "1. For EVERY candidate cluster in a section, you MUST first fill out an evaluation with "
        "`concrete_event`, `significance_score` (1-10), `publish`, and `rejection_reason`.\n"
        "2. Apply the Action-Over-Talk rule ruthlessly: if nothing physically, legally, economically, "
        "or competitively changed, set `concrete_event` to 'NONE' and `publish` to false.\n"
        "3. Apply the Silence Rule: returning `stories: []` for a quiet section is a SUCCESS, not a failure. "
        "Never lower the 7/10 bar to fill space.\n"
        "4. Respect every section's max_stories cap.\n"
        "5. Include ALL 7 sections in `sections` (in exact order), even when `stories` is empty.\n"
        "6. STRICT FACTUAL GROUNDING: Use ONLY facts, people, scores, numbers, and outcomes explicitly stated "
        "in each cluster's `source_articles` titles and snippets. NEVER extrapolate, guess, or fill in details "
        "(such as goalscorers, vote margins, player names, or background figures) that are not in the snippets. "
        "If snippets are brief, write a crisp, accurate 2-3 sentence summary rather than padding.\n"
        "7. Write calm, dry, factual broadsheet headlines and neutral summaries. Zero outrage framing.\n"
        "8. Only reference exact `article_ids` from that cluster's `source_articles` that genuinely support the story.\n"
    )

    user_prompt = (
        f"EDITION DATE: {edition_date} (Daily Edition)\n\n"
        f"SECTIONS & CAPS:\n{section_spec}\n\n"
        f"EDITORIAL CONSTITUTION:\n{constitution}\n\n"
        f"STAGE 1 CANDIDATE CLUSTERS WITH VERBATIM SOURCE SNIPPETS (JSON):\n"
        f"{_format_clusters_with_sources(stage1, article_index)}"
    )

    print(f"[Stage 2] Final editorial cut & writing with {model}...", file=sys.stderr)
    response = _generate_with_retry(
        client=client,
        model=model,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            response_schema=DailyEditionOutput,
            temperature=0.15,
        ),
        fallback_model=get_stage1_model(),
    )
    return DailyEditionOutput.model_validate_json(response.text)


def _run_stage2_sunday(
    client: genai.Client,
    constitution: str,
    sections: list[SectionConfig],
    stage1: Stage1Output,
    article_index: dict[str, RawArticle],
    edition_date: str,
    prior_week_editions: list[dict],
) -> SundayEditionOutput:
    model = get_stage2_model()
    section_spec = "\n".join(f"- {s.key} ({s.title})" for s in sections)

    prior_context = ""
    if prior_week_editions:
        compact_prior = [
            {
                "date": ed.get("date"),
                "sections": {
                    sec["key"]: [
                        {"headline": st["headline"], "summary": st["summary"]}
                        for st in sec.get("stories", [])
                    ]
                    for sec in ed.get("sections", [])
                    if sec.get("stories")
                },
            }
            for ed in prior_week_editions
        ]
        prior_context = (
            "\n\nEARLIER DAILY EDITIONS FROM THIS WEEK (for continuity):\n"
            + json.dumps(compact_prior, indent=2)
        )

    system_prompt = (
        "You are Stage 2 (Sunday Editor-in-Chief) of The Morning Paper.\n"
        "Produce the Sunday 'Week in Review' edition following Section 4 of the Editorial Constitution.\n\n"
        "Rules:\n"
        "1. Synthesize multi-day developments into 3-5 Big Threads (catching slower-burn stories that mattered across the week).\n"
        "2. Provide a crisp Beat-by-Beat Weekly Rollup across all 7 sections (0-3 items per beat; empty list is fine for quiet beats).\n"
        "3. Include 3-5 concrete Looking Ahead markers only if clearly grounded in the week's reporting (never fabricate dates or fixtures).\n"
        "4. STRICT FACTUAL GROUNDING: State ONLY facts, names, scores, and numbers explicitly supported by the provided source snippets or earlier daily editions.\n"
        "5. Maintain calm, dry, factual broadsheet tone throughout.\n"
        "6. Only reference exact `article_ids` present in the candidate clusters.\n"
    )

    user_prompt = (
        f"EDITION DATE: {edition_date} (Sunday Week in Review)\n\n"
        f"SECTIONS:\n{section_spec}\n\n"
        f"EDITORIAL CONSTITUTION:\n{constitution}\n\n"
        f"STAGE 1 WEEKLY CANDIDATE CLUSTERS WITH VERBATIM SOURCE SNIPPETS (JSON):\n"
        f"{_format_clusters_with_sources(stage1, article_index)}"
        f"{prior_context}"
    )

    print(f"[Stage 2] Writing Sunday Week in Review with {model}...", file=sys.stderr)
    response = _generate_with_retry(
        client=client,
        model=model,
        contents=user_prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt,
            response_mime_type="application/json",
            response_schema=SundayEditionOutput,
            temperature=0.15,
        ),
        fallback_model=get_stage1_model(),
    )
    return SundayEditionOutput.model_validate_json(response.text)


# ---------------------------------------------------------------------------
# Public Pipeline Entrypoint
# ---------------------------------------------------------------------------


def _resolve_links(
    article_ids: list[str], article_index: dict[str, RawArticle]
) -> list[dict[str, str]]:
    candidates: list[RawArticle] = []
    seen_urls: set[str] = set()
    for aid in article_ids:
        art = article_index.get(aid)
        if not art or art.url in seen_urls:
            continue
        seen_urls.add(art.url)
        candidates.append(art)

    # Prefer written articles over video-only links when picking per source
    candidates.sort(key=lambda a: ("/video" in a.url.lower(), a.source))

    links: list[dict[str, str]] = []
    seen_sources: set[str] = set()
    for art in candidates:
        if art.source in seen_sources:
            continue
        seen_sources.add(art.source)
        links.append({"source": art.source, "title": art.title, "url": art.url})
        if len(links) >= 3:
            break
    return links


def _estimate_read_minutes(word_count: int) -> int:
    # Comfortable calm broadsheet reading pace ~200 wpm
    return max(1, round(word_count / 200))


def generate_edition(
    constitution: str,
    sections: list[SectionConfig],
    articles_by_section: dict[str, list[RawArticle]],
    edition_date: str,
    generated_at: datetime,
    mode: Literal["daily", "sunday"] = "daily",
    prior_week_editions: list[dict] | None = None,
) -> dict:
    article_index: dict[str, RawArticle] = {
        art.id: art
        for items in articles_by_section.values()
        for art in items
    }
    section_map = {s.key: s for s in sections}

    client = build_genai_client()
    stage1 = _run_stage1_triage(
        client=client,
        constitution=constitution,
        sections=sections,
        articles_by_section=articles_by_section,
        mode=mode,
    )

    total_raw = sum(len(v) for v in articles_by_section.values())

    if mode == "daily":
        stage2 = _run_stage2_daily(
            client=client,
            constitution=constitution,
            sections=sections,
            stage1=stage1,
            article_index=article_index,
            edition_date=edition_date,
        )
        by_key = {sec.section_key: sec for sec in stage2.sections}

        final_sections: list[dict] = []
        rejected_log: list[dict] = []
        word_count = len(stage2.editor_note.split())
        story_count = 0

        for sec_cfg in sections:
            sec_out = by_key.get(sec_cfg.key)
            stories_data: list[dict] = []
            if sec_out:
                for ev in sec_out.evaluations:
                    if not ev.publish:
                        rejected_log.append(
                            {
                                "section": sec_cfg.title,
                                "candidate": ev.headline_candidate,
                                "concrete_event": ev.concrete_event,
                                "score": ev.significance_score,
                                "reason": ev.rejection_reason,
                            }
                        )
                # Enforce cap & 7/10 threshold defensively in code as well
                for st in sec_out.stories:
                    if st.significance_score < 7:
                        continue
                    if len(stories_data) >= sec_cfg.max_stories:
                        break
                    links = _resolve_links(st.article_ids, article_index)
                    stories_data.append(
                        {
                            "headline": st.headline.strip(),
                            "summary": st.summary.strip(),
                            "significance_score": st.significance_score,
                            "sources": links,
                        }
                    )
                    word_count += len(st.headline.split()) + len(st.summary.split())
                    story_count += 1

            final_sections.append(
                {
                    "key": sec_cfg.key,
                    "title": sec_cfg.title,
                    "max_stories": sec_cfg.max_stories,
                    "stories": stories_data,
                }
            )

        return {
            "date": edition_date,
            "mode": "daily",
            "generated_at": generated_at.isoformat(),
            "models": {
                "stage1": get_stage1_model(),
                "stage2": get_stage2_model(),
            },
            "editor_note": stage2.editor_note.strip(),
            "stats": {
                "raw_articles_scanned": total_raw,
                "stage1_clusters": len(stage1.clusters),
                "published_stories": story_count,
                "read_minutes": _estimate_read_minutes(word_count),
            },
            "sections": final_sections,
            "editorial_log": rejected_log,
        }

    # Sunday Week in Review
    stage2_sun = _run_stage2_sunday(
        client=client,
        constitution=constitution,
        sections=sections,
        stage1=stage1,
        article_index=article_index,
        edition_date=edition_date,
        prior_week_editions=prior_week_editions or [],
    )
    word_count = len(stage2_sun.editor_note.split())
    big_threads_data: list[dict] = []
    for th in stage2_sun.big_threads:
        big_threads_data.append(
            {
                "headline": th.headline.strip(),
                "beat": th.beat.strip(),
                "summary": th.summary.strip(),
                "sources": _resolve_links(th.article_ids, article_index),
            }
        )
        word_count += len(th.headline.split()) + len(th.summary.split())

    rollup_by_key = {r.section_key: r for r in stage2_sun.weekly_rollup}
    rollup_sections: list[dict] = []
    rollup_count = 0
    for sec_cfg in sections:
        r_out = rollup_by_key.get(sec_cfg.key)
        items_data: list[dict] = []
        if r_out:
            for item in r_out.items[:3]:
                items_data.append(
                    {
                        "headline": item.headline.strip(),
                        "summary": item.summary.strip(),
                        "sources": _resolve_links(item.article_ids, article_index),
                    }
                )
                word_count += len(item.headline.split()) + len(item.summary.split())
                rollup_count += 1
        rollup_sections.append(
            {
                "key": sec_cfg.key,
                "title": sec_cfg.title,
                "stories": items_data,
            }
        )

    looking_ahead_data = [
        {
            "date_label": item.date_label.strip(),
            "beat": item.beat.strip(),
            "event": item.event.strip(),
            "why_to_watch": item.why_to_watch.strip(),
        }
        for item in stage2_sun.looking_ahead
    ]
    for item in looking_ahead_data:
        word_count += len(item["event"].split()) + len(item["why_to_watch"].split())

    return {
        "date": edition_date,
        "mode": "sunday",
        "generated_at": generated_at.isoformat(),
        "models": {
            "stage1": get_stage1_model(),
            "stage2": get_stage2_model(),
        },
        "editor_note": stage2_sun.editor_note.strip(),
        "stats": {
            "raw_articles_scanned": total_raw,
            "stage1_clusters": len(stage1.clusters),
            "published_stories": len(big_threads_data) + rollup_count,
            "read_minutes": _estimate_read_minutes(word_count),
        },
        "big_threads": big_threads_data,
        "sections": rollup_sections,
        "looking_ahead": looking_ahead_data,
        "editorial_log": [],
    }
