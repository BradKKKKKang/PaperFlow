from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from paperflow.adapters.arxiv import ArxivAdapter
from paperflow.adapters.base import (
    extract_github_urls,
    make_blog_item_id,
    normalize_arxiv_id,
)
from paperflow.adapters.blogs import (
    BlogsAdapter,
    enrich_raw_item_from_linked_artifacts,
    fetch_article_with_meta,
)
from paperflow.adapters.huggingface import HuggingFaceAdapter
from paperflow.config import BlogFeedConfig, Settings
from paperflow.dates import parse_and_normalize_date
from paperflow.llm.client import LLMClient
from paperflow.models import ChunkRecord, DailyDigest, RawResearchItem, ResearchItem
from paperflow.pipeline.deep_read import DeepReader
from paperflow.storage.gdrive_sync import ArchiveManager
from paperflow.storage.lancedb_store import LanceDBStore, chunk_markdown
from paperflow.storage.sqlite_repo import SQLiteRepository

if TYPE_CHECKING:
    from paperflow.pipeline.auto_queue import DeepReadWorker
    from paperflow.pipeline.interest_profile import InterestProfileStore
    from paperflow.pipeline.semantic_filter import SemanticContentFilter
    from paperflow.pipeline.watchlist_evolver import WatchlistStore

logger = logging.getLogger(__name__)


class DailyPipeline:
    """Orchestrates multi-source fetch -> dedup -> semantic gate -> calibrated Tier-1 scoring -> vector/BM25 index."""

    def __init__(
        self,
        settings: Settings,
        repo: SQLiteRepository,
        vector_store: LanceDBStore,
        llm: LLMClient,
        archive: ArchiveManager,
        deep_reader: DeepReader,
        *,
        auto_queue: DeepReadWorker | None = None,
        watchlist_store: WatchlistStore | None = None,
        interest_profile_store: InterestProfileStore | None = None,
        semantic_filter: SemanticContentFilter | None = None,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.vector_store = vector_store
        self.llm = llm
        self.archive = archive
        self.deep_reader = deep_reader
        self.auto_queue = auto_queue
        self.watchlist_store = watchlist_store
        self.interest_profile_store = interest_profile_store
        if semantic_filter is not None:
            self.semantic_filter = semantic_filter
        elif interest_profile_store is not None:
            from paperflow.pipeline.semantic_filter import SemanticContentFilter

            self.semantic_filter = SemanticContentFilter(
                interest_profile_store,
                llm,
                settings.config.semantic_filter,
            )
        else:
            self.semantic_filter = None

    def _merge_raw_items(self, items: list[RawResearchItem]) -> list[RawResearchItem]:
        merged: dict[str, RawResearchItem] = {}
        for item in items:
            norm_pub = parse_and_normalize_date(item.published_at)
            key = f"arxiv_{item.arxiv_id}" if (item.source_type == "paper" and item.arxiv_id) else item.id
            if key not in merged:
                merged[key] = item.model_copy(update={"id": key, "published_at": norm_pub})
            else:
                cur = merged[key]
                cur.upvotes = max(cur.upvotes, item.upvotes)
                cur.categories = list(dict.fromkeys(cur.categories + item.categories))
                cur.github_urls = list(dict.fromkeys(cur.github_urls + item.github_urls))
                if not cur.abstract and item.abstract:
                    cur.abstract = item.abstract
                if not cur.pdf_url and item.pdf_url:
                    cur.pdf_url = item.pdf_url
                if norm_pub and (not cur.published_at or item.source_name == "arxiv"):
                    cur.published_at = norm_pub
                if item.source_name == "huggingface":
                    cur.extra["hf_featured"] = True
        return list(merged.values())

    def _build_blog_feeds(self) -> list[BlogFeedConfig]:
        """Merge active WatchlistStore blog/RSS/GitHub feeds with static config.yaml feeds."""
        by_id: dict[str, BlogFeedConfig] = {}
        for f in self.settings.config.sources.blogs.feeds:
            by_id[f.id] = f

        if self.watchlist_store is not None and self.settings.config.watchlist.enabled:
            cap = self.settings.config.watchlist.max_blog_sources_per_run
            wl_feeds = self.watchlist_store.active_blog_feeds_as_dicts()[:cap]
            for d in wl_feeds:
                by_id[d["id"]] = BlogFeedConfig.model_validate(d)

        return list(by_id.values())

    def run_daily(
        self,
        *,
        sources: list[str] | None = None,
        auto_deep_read: bool = False,
        max_new_items: int | None = None,
    ) -> dict:
        enabled = set(sources or ["arxiv", "huggingface", "blogs", "social"])
        raw_items: list[RawResearchItem] = []
        warnings: list[str] = []

        if "arxiv" in enabled:
            extra_queries = (
                self.interest_profile_store.build_arxiv_extra_queries()
                if self.interest_profile_store is not None
                else None
            )
            items, w = ArxivAdapter(
                self.settings.config.sources.arxiv,
                extra_queries=extra_queries,
            ).fetch()
            raw_items.extend(items)
            warnings.extend(w)

        if "huggingface" in enabled:
            items, w = HuggingFaceAdapter(self.settings.config.sources.huggingface).fetch()
            raw_items.extend(items)
            warnings.extend(w)

        if "blogs" in enabled:
            blog_feeds = self._build_blog_feeds()

            def _record_outcome(src_id: str, ok: bool, err: str, cnt: int) -> None:
                if self.watchlist_store is not None:
                    try:
                        self.watchlist_store.record_fetch_outcome(src_id, ok=ok, error=err, fetched_count=cnt)
                    except Exception:
                        pass

            items, w = BlogsAdapter(
                self.settings.config.sources.blogs,
                override_feeds=blog_feeds,
                on_outcome=_record_outcome,
            ).fetch()
            raw_items.extend(items)
            warnings.extend(w)

        if "social" in enabled and self.watchlist_store is not None and self.settings.config.watchlist.social_enabled:
            try:
                from paperflow.pipeline.watchlist_evolver import SocialBackendConfig, XSocialAdapter

                social_cfg = SocialBackendConfig(
                    x_bearer_token=self.settings.env.x_bearer_token,
                    rsshub_base_url=self.settings.env.rsshub_base_url,
                )
                social_items, social_warns = XSocialAdapter(self.watchlist_store, social_cfg).fetch()
                raw_items.extend(social_items)
                warnings.extend(social_warns)
            except Exception as exc:
                msg = f"Social adapter failed: {exc}"
                logger.warning(msg)
                warnings.append(msg)

        deduped = self._merge_raw_items(raw_items)
        # Interleave across sources so capped runs sample all sources fairly
        by_src_buckets: dict[str, list[RawResearchItem]] = {}
        for r in deduped:
            by_src_buckets.setdefault(r.source_name, []).append(r)
        interleaved: list[RawResearchItem] = []
        bucket_lists = list(by_src_buckets.values())
        idx_ptr = 0
        while True:
            added = False
            for bl in bucket_lists:
                if idx_ptr < len(bl):
                    interleaved.append(bl[idx_ptr])
                    added = True
            if not added:
                break
            idx_ptr += 1

        new_items: list[ResearchItem] = []
        updated_existing = 0
        chunks_to_index: list[ChunkRecord] = []
        unseen_raws: list[RawResearchItem] = []

        for raw in interleaved:
            existing = self.repo.get_item(raw.id)
            if existing:
                changed = False
                if raw.upvotes > existing.upvotes:
                    existing.upvotes = raw.upvotes
                    changed = True
                merged_gh = list(dict.fromkeys(existing.github_urls + raw.github_urls))
                if len(merged_gh) > len(existing.github_urls):
                    existing.github_urls = merged_gh
                    changed = True
                norm_existing = parse_and_normalize_date(existing.published_at)
                norm_raw = parse_and_normalize_date(raw.published_at)
                if not norm_existing and norm_raw:
                    existing.published_at = norm_raw
                    changed = True
                elif norm_existing and existing.published_at != norm_existing:
                    existing.published_at = norm_existing
                    changed = True
                if changed:
                    self.repo.upsert_item(existing)
                    updated_existing += 1
                continue

            unseen_raws.append(raw)

        # Gemini Semantic Content Filter BEFORE capping/scoring/inserting into DB
        screened_rejected_count = 0
        rejected_by_source: dict[str, int] = {}
        new_raws: list[RawResearchItem] = []

        if max_new_items is not None and max_new_items <= 0:
            new_raws = []
        elif (
            unseen_raws
            and self.semantic_filter is not None
            and self.settings.config.semantic_filter.enabled
        ):
            all_rejected = []
            if max_new_items is not None:
                chunk_size = max(1, int(self.settings.config.semantic_filter.batch_size or 10))
                accepted_buf: list[RawResearchItem] = []
                for start in range(0, len(unseen_raws), chunk_size):
                    if len(accepted_buf) >= max_new_items:
                        break
                    chunk = unseen_raws[start : start + chunk_size]
                    acc, rej = self.semantic_filter.filter_items(
                        chunk,
                        use_cache=True,
                        record_rejections=True,
                    )
                    accepted_buf.extend(acc)
                    all_rejected.extend(rej)
                new_raws = accepted_buf[:max_new_items]
            else:
                new_raws, all_rejected = self.semantic_filter.filter_items(
                    unseen_raws,
                    use_cache=True,
                    record_rejections=True,
                )
            screened_rejected_count = len(all_rejected)
            for rej in all_rejected:
                rejected_by_source[rej.source_name] = rejected_by_source.get(rej.source_name, 0) + 1
        else:
            new_raws = unseen_raws[:max_new_items] if max_new_items is not None else unseen_raws

        # Enrich accepted blogs/project pages with linked arXiv abstract & GitHub README before scoring
        enriched_new_raws: list[RawResearchItem] = []
        for raw in new_raws:
            if raw.source_type in ("blog", "tech_report") and (raw.arxiv_id or raw.github_urls):
                try:
                    raw = enrich_raw_item_from_linked_artifacts(raw)
                except Exception as exc:
                    logger.debug("Linked artifact enrichment skipped for %s: %s", raw.id, exc)
            enriched_new_raws.append(raw)
        new_raws = enriched_new_raws

        eval_map = self.llm.evaluate_tier1_batch(new_raws, batch_size=8)

        for raw in new_raws:
            eval_res = eval_map.get(raw.id) or self.llm.evaluate_tier1(raw)
            score_breakdown = {
                "tier": eval_res.tier,
                "auto_deep_read": eval_res.auto_deep_read,
                "confidence": eval_res.confidence,
                "one_line_rationale": eval_res.one_line_rationale,
                "input_completeness": eval_res.input_completeness,
                "cap_applied": eval_res.cap_applied,
                "sub_scores": eval_res.sub_scores,
                "red_flags": eval_res.red_flags,
                "evidence_audit": eval_res.evidence_audit,
                "enrichment_sources": raw.extra.get("enrichment_sources", []),
                "hf_urls": raw.extra.get("hf_urls", []),
            }
            persisted = ResearchItem(
                id=raw.id,
                source_type=raw.source_type,
                source_name=raw.source_name,
                title=raw.title,
                authors=raw.authors,
                abstract=raw.abstract,
                published_at=parse_and_normalize_date(raw.published_at),
                canonical_url=raw.canonical_url,
                arxiv_id=raw.arxiv_id,
                pdf_url=raw.pdf_url,
                related_pdf_url=raw.related_pdf_url,
                github_urls=raw.github_urls,
                categories=raw.categories,
                upvotes=raw.upvotes,
                relevance_score=eval_res.relevance_score,
                recommendation=eval_res.recommendation,
                tldr_zh=eval_res.tldr_zh,
                why_it_matters=eval_res.why_it_matters,
                tags=eval_res.tags,
                score_breakdown=score_breakdown,
            )

            folder = self.archive.write_item_bundle(
                persisted,
                parsed_md=raw.raw_content or None,
            )
            persisted.local_dir = str(folder)
            if (folder / "parsed.md").exists():
                persisted.parsed_text_path = str(folder / "parsed.md")

            self.repo.upsert_item(persisted)
            new_items.append(persisted)

            index_text = "\n\n".join(
                part
                for part in [persisted.tldr_zh, persisted.why_it_matters, persisted.abstract, raw.raw_content[:8000]]
                if part
            )
            chunks_to_index.extend(
                chunk_markdown(
                    item_id=persisted.id,
                    title=persisted.title,
                    source_name=persisted.source_name,
                    text=index_text,
                )
            )

        indexed_chunks = self.vector_store.index_chunks(chunks_to_index, rebuild_fts=True)

        # Tier-2 deep reading is on-demand by default; only enqueue if explicitly requested (auto_deep_read=True)
        deep_read_ids: list[str] = []
        queued_for_deep_read: list[str] = []
        if auto_deep_read and new_items:
            if self.auto_queue is not None:
                q_res = self.auto_queue.enqueue_new_items(new_items)
                queued_for_deep_read = q_res.get("enqueued_ids", [])
            elif self.llm.provider != "heuristic":
                threshold = self.settings.config.llm.auto_deep_read_score
                cap = self.settings.config.llm.max_auto_deep_reads_per_run
                candidates = sorted(
                    [i for i in new_items if i.relevance_score >= threshold],
                    key=lambda x: x.relevance_score,
                    reverse=True,
                )[:cap]
                for cand in candidates:
                    try:
                        self.deep_reader.summarize_item(cand.id)
                        deep_read_ids.append(cand.id)
                    except Exception as exc:
                        warnings.append(f"Auto deep-read failed for {cand.id}: {exc}")

        tz = ZoneInfo(self.settings.config.schedule.timezone)
        today = datetime.now(tz).strftime("%Y-%m-%d")
        ranked = sorted(new_items, key=lambda x: (x.relevance_score, x.upvotes), reverse=True)
        existing_digest = self.repo.get_digest(today)
        combined_ids = list(
            dict.fromkeys([i.id for i in ranked] + (existing_digest.item_ids if existing_digest else []))
        )

        digest_lines = [f"# PaperFlow Daily Digest ({today})", ""]
        for item in ranked[:15]:
            digest_lines.append(
                f"- **[{item.relevance_score:.1f}] [{item.source_name}]** [{item.title}]({item.canonical_url}) — {item.tldr_zh}"
            )

        by_src: dict[str, int] = {}
        for item in new_items:
            by_src[item.source_name] = by_src.get(item.source_name, 0) + 1

        digest = DailyDigest(
            date=today,
            summary_md="\n".join(digest_lines),
            item_ids=combined_ids,
            stats={
                "fetched_raw": len(raw_items),
                "deduped": len(deduped),
                "new_items": len(new_items),
                "updated_existing": updated_existing,
                "screened_rejected_count": screened_rejected_count,
                "rejected_by_source": rejected_by_source,
                "indexed_chunks": indexed_chunks,
                "deep_read_count": len(deep_read_ids),
                "queued_count": len(queued_for_deep_read),
                "by_source": by_src,
                "llm_provider": self.llm.provider,
            },
        )
        self.repo.save_digest(digest)

        return {
            "date": today,
            "fetched_raw": len(raw_items),
            "deduped": len(deduped),
            "new_items": len(new_items),
            "updated_existing": updated_existing,
            "screened_rejected_count": screened_rejected_count,
            "rejected_by_source": rejected_by_source,
            "indexed_chunks": indexed_chunks,
            "deep_read_ids": deep_read_ids,
            "queued_for_deep_read": queued_for_deep_read,
            "by_source": by_src,
            "llm_provider": self.llm.provider,
            "warnings": warnings,
        }

    def ingest_url(self, url: str, *, deep_read: bool = False) -> ResearchItem:
        """Manually add an arXiv paper URL or any research blog URL."""
        arxiv_id = normalize_arxiv_id(url)
        if arxiv_id:
            import xml.etree.ElementTree as ET
            import httpx
            from paperflow.adapters.arxiv import ATOM_NS
            from paperflow.adapters.base import BROWSER_HEADERS

            with httpx.Client(timeout=25.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
                resp = client.get("https://export.arxiv.org/api/query", params={"id_list": arxiv_id})
                resp.raise_for_status()
            root = ET.fromstring(resp.text)
            entry = root.find("atom:entry", ATOM_NS)
            if entry is None:
                raise ValueError(f"Could not find arXiv entry for {arxiv_id}")
            title = " ".join((entry.findtext("atom:title", "", ATOM_NS) or "").split())
            abstract = " ".join((entry.findtext("atom:summary", "", ATOM_NS) or "").split())
            authors = [(a.findtext("atom:name", "", ATOM_NS) or "").strip() for a in entry.findall("atom:author", ATOM_NS)]
            published = parse_and_normalize_date(
                (entry.findtext("atom:published", "", ATOM_NS) or entry.findtext("atom:updated", "", ATOM_NS) or "").strip()
            )
            cats = [c.attrib.get("term", "") for c in entry.findall("atom:category", ATOM_NS) if c.attrib.get("term")]
            raw = RawResearchItem(
                id=f"arxiv_{arxiv_id}",
                source_type="paper",
                source_name="arxiv",
                title=title,
                authors=[a for a in authors if a],
                abstract=abstract,
                published_at=published,
                canonical_url=f"https://arxiv.org/abs/{arxiv_id}",
                arxiv_id=arxiv_id,
                pdf_url=f"https://arxiv.org/pdf/{arxiv_id}.pdf",
                github_urls=extract_github_urls(abstract),
                categories=cats,
            )
        else:
            art = fetch_article_with_meta(url)
            md = art.markdown
            arxiv_ids = art.arxiv_ids
            pdfs = art.pdf_urls
            github_urls = art.github_urls
            first_line = art.page_title or next((ln.lstrip("# ").strip() for ln in md.splitlines() if ln.strip()), url)
            raw = RawResearchItem(
                id=make_blog_item_id("manual", url),
                source_type="blog",
                source_name="manual_blog",
                title=first_line[:180],
                abstract=md[:2400],
                raw_content=md,
                published_at=art.published_at,
                canonical_url=url,
                arxiv_id=arxiv_ids[0] if arxiv_ids else None,
                related_pdf_url=pdfs[0] if pdfs else (f"https://arxiv.org/pdf/{arxiv_ids[0]}.pdf" if arxiv_ids else None),
                github_urls=github_urls,
                extra={"hf_urls": art.hf_urls} if art.hf_urls else {},
            )
            raw = enrich_raw_item_from_linked_artifacts(raw)

        eval_res = self.llm.evaluate_tier1(raw)
        item = ResearchItem(
            id=raw.id,
            source_type=raw.source_type,
            source_name=raw.source_name,
            title=raw.title,
            authors=raw.authors,
            abstract=raw.abstract,
            published_at=parse_and_normalize_date(raw.published_at),
            canonical_url=raw.canonical_url,
            arxiv_id=raw.arxiv_id,
            pdf_url=raw.pdf_url,
            related_pdf_url=raw.related_pdf_url,
            github_urls=raw.github_urls,
            categories=raw.categories,
            relevance_score=eval_res.relevance_score,
            recommendation=eval_res.recommendation,
            tldr_zh=eval_res.tldr_zh,
            why_it_matters=eval_res.why_it_matters,
            tags=eval_res.tags,
            score_breakdown={
                "tier": eval_res.tier,
                "auto_deep_read": eval_res.auto_deep_read,
                "confidence": eval_res.confidence,
                "one_line_rationale": eval_res.one_line_rationale,
                "input_completeness": eval_res.input_completeness,
                "cap_applied": eval_res.cap_applied,
                "sub_scores": eval_res.sub_scores,
                "red_flags": eval_res.red_flags,
                "evidence_audit": eval_res.evidence_audit,
                "enrichment_sources": raw.extra.get("enrichment_sources", []),
                "hf_urls": raw.extra.get("hf_urls", []),
            },
        )
        folder = self.archive.write_item_bundle(item, parsed_md=raw.raw_content or None)
        item.local_dir = str(folder)
        if (folder / "parsed.md").exists():
            item.parsed_text_path = str(folder / "parsed.md")
        self.repo.upsert_item(item)

        chunks = chunk_markdown(
            item_id=item.id,
            title=item.title,
            source_name=item.source_name,
            text=f"{item.tldr_zh}\n\n{item.abstract}\n\n{raw.raw_content[:12000]}",
        )
        self.vector_store.index_chunks(chunks, rebuild_fts=True)

        if self.auto_queue is not None:
            from paperflow.pipeline.auto_queue import PRIORITY_MANUAL, PRIORITY_MANUAL_URL

            if deep_read:
                self.auto_queue.bump_priority(item.id, priority=PRIORITY_MANUAL, force=True)
            elif self.auto_queue.config.auto_enqueue_new:
                self.auto_queue.enqueue(item.id, priority=PRIORITY_MANUAL_URL)
        elif deep_read:
            item = self.deep_reader.summarize_item(item.id)
        return item
