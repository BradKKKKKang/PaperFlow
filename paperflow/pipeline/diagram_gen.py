from __future__ import annotations

import hashlib
import html
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from paperflow.models import ResearchItem, utc_now_iso

if TYPE_CHECKING:
    from paperflow.config import Settings
    from paperflow.llm.client import LLMClient
    from paperflow.storage.gdrive_sync import ArchiveManager
    from paperflow.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)

DiagramStyle = Literal["paper-figure", "sketchnote"]
DiagramStatus = Literal["none", "pending", "done", "failed"]

SUPPORTED_STYLES: tuple[DiagramStyle, ...] = ("paper-figure", "sketchnote")
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
VIEWBOX_W = 960
VIEWBOX_H = 540
MAX_SVG_BYTES = 260_000
MAX_PDF_BYTES_FOR_DIAGRAM = 12 * 1024 * 1024  # 12 MB cap to keep diagram calls snappy

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

# Safe static SVG 1.1 / 2 element allowlist (excludes script, foreignObject, iframe, image, animate*)
ALLOWED_SVG_TAGS: frozenset[str] = frozenset(
    {
        "svg",
        "g",
        "defs",
        "title",
        "desc",
        "style",
        "linearGradient",
        "radialGradient",
        "stop",
        "pattern",
        "clipPath",
        "mask",
        "marker",
        "filter",
        "feDropShadow",
        "feGaussianBlur",
        "feOffset",
        "feMerge",
        "feMergeNode",
        "feColorMatrix",
        "feBlend",
        "feFlood",
        "feComposite",
        "rect",
        "circle",
        "ellipse",
        "line",
        "polyline",
        "polygon",
        "path",
        "text",
        "tspan",
        "textPath",
        "use",
        "symbol",
    }
)

DRAWABLE_SHAPE_TAGS: frozenset[str] = frozenset(
    {"rect", "circle", "ellipse", "line", "polyline", "polygon", "path"}
)

# ---------------------------------------------------------------------------
# Embedded fallback specs derived from zsyggg/paper-craft-skills (paper-comic)
# Used automatically if skills/external/paper-craft-skills is not cloned yet.
# ---------------------------------------------------------------------------

EMBEDDED_SKILL_PRINCIPLES = """\
# paper-comic Core Methodology (Embedded Fallback)
- Distill ONLY the core technical signal of the paper: Problem/Input -> Core Mechanism/Architecture -> Output & Key Results.
- Skip generic background fluff; make the diagram clearer and more intuitive than dense paper prose.
- Organize into explicit visual zones with numbered sequential steps (01, 02, 03) and clear directional hierarchy:
  bold primary dataflow arrows vs. thin dashed auxiliary / conditioning / loss arrows.
- Strict source grounding: include ONLY metrics, model names, datasets, and modules explicitly present in the paper text. Never fabricate numbers.
- Keep labels concise and scannable so every module can be understood in under 15 seconds.
"""

EMBEDDED_STYLE_SPECS: dict[DiagramStyle, str] = {
    "paper-figure": """\
# Style: paper-figure (Publication-Grade NeurIPS / ICLR / Nature Architecture Diagram)
- Canvas: Clean 16:9 white / ultra-light gray backdrop (#FFFFFF / #F8FAFC) with crisp framing.
- Geometry: Rounded rectangular vector modules (rx="10"), subtle grouped container zones with light dashed or solid thin borders (#CBD5E1 / #E2E8F0), numbered circular step badges (1, 2, 3).
- Arrows: Bold dark primary dataflow arrows (stroke="#1E293B", stroke-width="2.2") with sharp arrowheads; thin dashed auxiliary/loss/feedback arrows (stroke="#64748B", stroke-width="1.4", stroke-dasharray="5 4").
- Palette: Predominantly dark slate (#0F172A / #334155) + 1–2 restrained professional accent colors (Primary Blue #0071E3 / #EFF6FF tint; Secondary Violet #6D28D9 / #F5F3FF tint or Emerald #059669 / #ECFDF5 tint for results).
- Typography: Clean geometric sans-serif, crisp hierarchy (Title 18px bold, Zone header 12px uppercase/bold, Node title 13px semibold, Node detail 11px regular).
- Strict anti-fluff rule: Zero 3D effects, zero decorative clip-art, zero heavy gradients, zero text clipping.
""",
    "sketchnote": """\
# Style: sketchnote (Warm Hand-Drawn Study-Note Visual Style)
- Canvas: Bright, clean warm study-note paper (#FFFDF7 or #FAF4E6) with subtle dot-grid or notebook-rule accent (never dark parchment or muddy texture).
- Line & Ink: Dark charcoal ink (#1F2937) strokes with approachable sketch character (slightly organic curved connectors, double-lined or hand-framed callout boxes, underlined section titles, gentle highlighter bands in soft yellow #FEF08A / peach #FFEDD5).
- Accent Palette: Restrained marker/colored-pencil trio — Deep Blue (#1D4ED8 / #DBEAFE), Coral Red (#E11D48 / #FFE4E6), Olive Green (#4D7C0F / #ECFCCB).
- Annotations: Warm study-note visual cues (circled numbers, curved hand-drawn arrows, starred key insights, compact margin callouts) that break down complex mechanisms into intuitive mental models.
- Typography: High-legibility clean sans/hand-note hierarchy with generous whitespace and clear visual breathing room.
""",
}

STYLE_PALETTES: dict[DiagramStyle, dict[str, str]] = {
    "paper-figure": {
        "bg": "#FFFFFF",
        "bg_alt": "#F8FAFC",
        "panel": "#F8FAFC",
        "panel_border": "#CBD5E1",
        "node": "#FFFFFF",
        "node_border": "#94A3B8",
        "accent": "#0071E3",
        "accent_soft": "#EFF6FF",
        "accent2": "#6D28D9",
        "accent2_soft": "#F5F3FF",
        "result": "#059669",
        "result_soft": "#ECFDF5",
        "ink": "#0F172A",
        "sub": "#475569",
        "muted": "#64748B",
        "edge": "#1E293B",
        "edge_aux": "#64748B",
    },
    "sketchnote": {
        "bg": "#FFFDF7",
        "bg_alt": "#FAF4E6",
        "panel": "#FAF4E6",
        "panel_border": "#D6CBB8",
        "node": "#FFFFFF",
        "node_border": "#374151",
        "accent": "#1D4ED8",
        "accent_soft": "#DBEAFE",
        "accent2": "#E11D48",
        "accent2_soft": "#FFE4E6",
        "result": "#4D7C0F",
        "result_soft": "#ECFCCB",
        "ink": "#1F2937",
        "sub": "#4B5563",
        "muted": "#6B7280",
        "edge": "#1F2937",
        "edge_aux": "#9A3412",
    },
}


@dataclass(slots=True)
class DiagramResult:
    """Output of a single diagram generation run."""

    svg: str
    style: DiagramStyle
    source: Literal["llm", "cache", "fallback"]
    skill_loaded: bool = False
    model_tier: str = "tier2"
    warnings: list[str] = field(default_factory=list)
    generated_at: str = field(default_factory=utc_now_iso)


class PaperCraftSkillLoader:
    """Loads style specs & methodology from cloned `zsyggg/paper-craft-skills` with safe fallbacks."""

    def __init__(self, root_dir: Path, custom_skills_dir: Path | None = None) -> None:
        self.root_dir = root_dir
        self.skills_root = (
            custom_skills_dir
            if custom_skills_dir is not None
            else (root_dir / "skills" / "external" / "paper-craft-skills")
        )
        self.comic_dir = self.skills_root / "skills" / "paper-comic"

    def _read_optional(self, path: Path, max_chars: int = 8000) -> str:
        if path.is_file():
            try:
                return path.read_text(encoding="utf-8").strip()[:max_chars]
            except OSError as exc:
                logger.warning("Failed reading skill file %s: %s", path, exc)
        return ""

    def load_bundle(self, style: DiagramStyle) -> tuple[str, bool]:
        """Return (combined_markdown_spec, loaded_from_disk)."""
        if style not in SUPPORTED_STYLES:
            style = "paper-figure"

        skill_md = self._read_optional(self.comic_dir / "SKILL.md", max_chars=5500)
        base_prompt_md = self._read_optional(
            self.comic_dir / "references" / "base-prompt.md", max_chars=4500
        )
        style_md = self._read_optional(
            self.comic_dir / "references" / "styles" / f"{style}.md", max_chars=5500
        )

        loaded_from_disk = bool(style_md or skill_md)
        sections: list[str] = []

        if skill_md:
            sections.append(f"## Upstream paper-comic/SKILL.md\n{skill_md}")
        else:
            sections.append(EMBEDDED_SKILL_PRINCIPLES)

        if base_prompt_md:
            sections.append(f"## Upstream references/base-prompt.md\n{base_prompt_md}")

        if style_md:
            sections.append(f"## Upstream references/styles/{style}.md\n{style_md}")
        else:
            sections.append(EMBEDDED_STYLE_SPECS[style])

        return "\n\n---\n\n".join(sections), loaded_from_disk


# ---------------------------------------------------------------------------
# SVG Extraction, XML Repair, Security Sanitization & Validation
# ---------------------------------------------------------------------------

_FENCE_SVG_RE = re.compile(r"```(?:svg|xml|html)?\s*(<svg\b[\s\S]*?</svg>)\s*```", re.IGNORECASE)
_RAW_SVG_RE = re.compile(r"(<svg\b[\s\S]*?</svg>)", re.IGNORECASE)
_BARE_AMP_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")
_TEXT_ELEM_RES = (
    re.compile(r"(<text\b[^>]*>)([\s\S]*?)(</text>)", re.IGNORECASE),
    re.compile(r"(<title\b[^>]*>)([\s\S]*?)(</title>)", re.IGNORECASE),
    re.compile(r"(<desc\b[^>]*>)([\s\S]*?)(</desc>)", re.IGNORECASE),
)
_SAFE_INNER_TAG_RE = re.compile(r"</?(?:tspan|textPath|title|desc)\b", re.IGNORECASE)
_DANGEROUS_CSS_RE = re.compile(
    r"(@import\b|expression\s*\(|javascript\s*:|vbscript\s*:|url\s*\(\s*['\"]?\s*(?:https?:|//|data:))",
    re.IGNORECASE,
)


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _escape_lt_in_text_segment(segment: str) -> str:
    """Escape bare `<` inside SVG text nodes (e.g. `latency < 10ms`) while keeping `<tspan>`."""
    out: list[str] = []
    i = 0
    n = len(segment)
    while i < n:
        ch = segment[i]
        if ch == "<":
            if _SAFE_INNER_TAG_RE.match(segment, i):
                end = segment.find(">", i)
                if end != -1:
                    out.append(segment[i : end + 1])
                    i = end + 1
                    continue
            out.append("&lt;")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _extract_and_repair_svg_text(raw: str) -> str:
    """Extract the <svg>...</svg> block and fix common LLM XML quirks before parsing."""
    text = raw.strip()
    m = _FENCE_SVG_RE.search(text) or _RAW_SVG_RE.search(text)
    if not m:
        raise ValueError("No <svg>...</svg> element found in model output.")
    svg = m.group(1).strip()

    # Replace accidental HTML line breaks
    svg = re.sub(r"<br\s*/?>", " ", svg, flags=re.IGNORECASE)
    # Strip XML comments that might contain invalid `--`
    svg = re.sub(r"<!--[\s\S]*?-->", "", svg)
    # Escape bare ampersands
    svg = _BARE_AMP_RE.sub("&amp;", svg)
    # Escape unescaped `<` inside text/title/desc elements (e.g., "< 10ms", "O(N < M)")
    for elem_re in _TEXT_ELEM_RES:
        svg = elem_re.sub(
            lambda mt: f"{mt.group(1)}{_escape_lt_in_text_segment(mt.group(2))}{mt.group(3)}",
            svg,
        )
    return svg


def _sanitize_css_text(css: str) -> str:
    """Drop dangerous CSS rules (@import, external url(), javascript:, expression())."""
    cleaned_lines: list[str] = []
    for line in css.splitlines():
        if _DANGEROUS_CSS_RE.search(line):
            continue
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def _sanitize_element_tree(elem: ET.Element, warnings: list[str]) -> None:
    """Recursively strip disallowed tags, event handlers, and external/script URIs."""
    # Filter children in-place
    for child in list(elem):
        local = _strip_ns(child.tag)
        if local not in ALLOWED_SVG_TAGS:
            warnings.append(f"Stripped disallowed SVG tag <{local}>")
            elem.remove(child)
            continue

        # Clean attributes on allowed child
        for attr_key in list(child.attrib.keys()):
            attr_local = _strip_ns(attr_key)
            attr_lower = attr_local.lower()
            val = child.attrib[attr_key]

            if attr_lower.startswith("on"):
                warnings.append(f"Stripped event handler {attr_local}")
                del child.attrib[attr_key]
                continue

            if attr_lower in ("href", "src"):
                v_strip = val.strip()
                if not v_strip.startswith("#"):
                    warnings.append(f"Stripped non-local {attr_local} URI")
                    del child.attrib[attr_key]
                    continue

            if attr_lower == "style":
                if _DANGEROUS_CSS_RE.search(val):
                    warnings.append("Stripped unsafe inline style")
                    del child.attrib[attr_key]
                    continue

            if "javascript:" in val.lower() or "vbscript:" in val.lower():
                warnings.append(f"Stripped unsafe URI in {attr_local}")
                del child.attrib[attr_key]
                continue

        if local == "style" and child.text:
            child.text = _sanitize_css_text(child.text)

        _sanitize_element_tree(child, warnings)


def _namespace_svg_ids(root: ET.Element, prefix: str) -> None:
    """Prefix all id attributes and internal #id references to prevent DOM collisions."""
    id_map: dict[str, str] = {}
    for el in root.iter():
        old_id = el.attrib.get("id")
        if old_id and not old_id.startswith(prefix):
            new_id = f"{prefix}{old_id}"
            id_map[old_id] = new_id
            el.attrib["id"] = new_id

    if not id_map:
        return

    url_ref_re = re.compile(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)")

    def _replace_url(match: re.Match[str]) -> str:
        ref = match.group(1)
        mapped = id_map.get(ref, ref)
        return f"url(#{mapped})"

    for el in root.iter():
        for k, v in list(el.attrib.items()):
            local_k = _strip_ns(k).lower()
            if local_k == "href" and v.startswith("#"):
                ref = v[1:]
                if ref in id_map:
                    el.attrib[k] = f"#{id_map[ref]}"
            elif "url(#" in v or "url('#" in v or 'url("#' in v:
                el.attrib[k] = url_ref_re.sub(_replace_url, v)
        if _strip_ns(el.tag) == "style" and el.text and "#" in el.text:
            el.text = url_ref_re.sub(_replace_url, el.text)


def _ensure_background_rect(root: ET.Element, style: DiagramStyle) -> None:
    """Ensure the SVG has a clean 960x540 base background rect with semantic class `pf-svg-bg`."""
    palette = STYLE_PALETTES[style]
    for child in list(root)[:4]:
        if _strip_ns(child.tag) == "rect":
            w = child.attrib.get("width", "")
            h = child.attrib.get("height", "")
            if w in ("960", "100%") and h in ("540", "100%"):
                cls = child.attrib.get("class", "")
                if "pf-svg-bg" not in cls:
                    child.attrib["class"] = f"pf-svg-bg {cls}".strip()
                return

    bg_rect = ET.Element(
        f"{{{SVG_NS}}}rect",
        {
            "class": "pf-svg-bg",
            "x": "0",
            "y": "0",
            "width": str(VIEWBOX_W),
            "height": str(VIEWBOX_H),
            "rx": "14",
            "fill": palette["bg"],
        },
    )
    # Insert after <defs>/<title>/<desc>/<style> if present
    insert_idx = 0
    for idx, child in enumerate(list(root)):
        if _strip_ns(child.tag) in ("defs", "title", "desc", "style"):
            insert_idx = idx + 1
        else:
            break
    root.insert(insert_idx, bg_rect)


def _normalize_semantic_classes(root: ET.Element, style: DiagramStyle) -> None:
    """Attach missing semantic classes & explicit fills on markers/edges for clean theming."""
    palette = STYLE_PALETTES[style]
    for el in root.iter():
        tag = _strip_ns(el.tag)
        if tag == "marker":
            for child in el.iter():
                c_tag = _strip_ns(child.tag)
                if c_tag in ("path", "polygon", "circle", "rect"):
                    cls = child.attrib.get("class", "")
                    if "pf-svg-marker" not in cls:
                        child.attrib["class"] = f"{cls} pf-svg-marker".strip()
                    if "fill" not in child.attrib and "style" not in child.attrib:
                        child.attrib["fill"] = palette["edge"]
        elif tag in ("line", "polyline") or (
            tag == "path" and (el.attrib.get("fill") or "").strip().lower() == "none"
        ):
            has_marker = bool(el.attrib.get("marker-end") or el.attrib.get("marker-start"))
            if has_marker or tag == "line":
                cls = el.attrib.get("class", "")
                if "pf-svg-edge" not in cls and "pf-svg-divider" not in cls:
                    el.attrib["class"] = f"{cls} pf-svg-edge".strip()


def _normalize_viewbox(root: ET.Element) -> None:
    """Enforce crisp 16:9 viewBox and standalone pixel dimensions."""
    vb = (root.attrib.get("viewBox") or "").strip()
    parts = re.split(r"[\s,]+", vb) if vb else []
    valid_vb = False
    if len(parts) == 4:
        try:
            nums = [float(p) for p in parts]
            if nums[2] >= 320 and nums[3] >= 180:
                valid_vb = True
        except ValueError:
            valid_vb = False

    if not valid_vb:
        root.attrib["viewBox"] = f"0 0 {VIEWBOX_W} {VIEWBOX_H}"
    root.attrib["width"] = str(VIEWBOX_W)
    root.attrib["height"] = str(VIEWBOX_H)
    root.attrib.setdefault("preserveAspectRatio", "xMidYMid meet")


def sanitize_and_validate_svg(
    raw_output: str,
    *,
    style: DiagramStyle = "paper-figure",
    item_id: str = "",
) -> tuple[str, list[str]]:
    """Extract, repair, security-sanitize, normalize, and validate an SVG diagram."""
    warnings: list[str] = []
    svg_text = _extract_and_repair_svg_text(raw_output)

    if len(svg_text.encode("utf-8")) > MAX_SVG_BYTES:
        raise ValueError(f"SVG exceeds size limit ({MAX_SVG_BYTES} bytes).")

    root = ET.fromstring(svg_text)
    if _strip_ns(root.tag) != "svg":
        raise ValueError(f"Root element is <{_strip_ns(root.tag)}>, expected <svg>.")

    # Ensure root tag uses SVG namespace cleanly
    if not root.tag.startswith("{"):
        root.tag = f"{{{SVG_NS}}}svg"
        for el in root.iter():
            if not el.tag.startswith("{"):
                el.tag = f"{{{SVG_NS}}}{el.tag}"

    # Strip root-level unsafe attributes
    for attr_key in list(root.attrib.keys()):
        if _strip_ns(attr_key).lower().startswith("on"):
            warnings.append(f"Stripped root event handler {attr_key}")
            del root.attrib[attr_key]

    _sanitize_element_tree(root, warnings)
    _normalize_viewbox(root)
    _ensure_background_rect(root, style)
    _normalize_semantic_classes(root, style)

    # Structural richness validation (reject empty/stub SVGs)
    shape_count = sum(1 for el in root.iter() if _strip_ns(el.tag) in DRAWABLE_SHAPE_TAGS)
    text_count = sum(
        1
        for el in root.iter()
        if _strip_ns(el.tag) in ("text", "tspan") and (el.text or "").strip()
    )
    if shape_count < 4:
        raise ValueError(f"SVG has too few visual shapes ({shape_count} < 4).")
    if text_count < 2:
        raise ValueError(f"SVG has too few text labels ({text_count} < 2).")

    # Namespace <defs> IDs deterministically so inline card & lightbox never collide
    id_seed = f"{item_id}:{style}".encode("utf-8")
    id_prefix = f"pf{hashlib.sha1(id_seed).hexdigest()[:6]}_"
    _namespace_svg_ids(root, id_prefix)

    # Metadata attributes for UI theming & debugging
    root.attrib["data-paperflow-style"] = style
    if item_id:
        root.attrib["data-paperflow-item"] = item_id
    root.attrib["role"] = "img"

    serialized = ET.tostring(root, encoding="unicode", xml_declaration=False)
    # Guarantee clean xmlns declaration on root
    if not re.match(r'^<svg\b[^>]*\bxmlns="http://www\.w3\.org/2000/svg"', serialized):
        serialized = serialized.replace("<svg ", f'<svg xmlns="{SVG_NS}" ', 1)
    return serialized, warnings


# ---------------------------------------------------------------------------
# Deterministic Publication-Grade Fallback SVG (Heuristic / Offline Mode)
# ---------------------------------------------------------------------------


def _visual_len(text: str) -> float:
    """Approximate visual character width (CJK ≈ 1.85, ASCII ≈ 1.0)."""
    total = 0.0
    for ch in text:
        total += 1.85 if ord(ch) > 127 else 1.0
    return total


def _wrap_text(text: str, max_units: float, max_lines: int) -> list[str]:
    """Word/CJK-aware greedy line wrapper so fallback SVG labels never clip."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return []
    lines: list[str] = []
    cur = ""
    cur_w = 0.0
    i = 0
    while i < len(cleaned):
        ch = cleaned[i]
        # Grab ASCII word chunk if possible
        if ord(ch) <= 127 and not ch.isspace():
            j = i
            while j < len(cleaned) and ord(cleaned[j]) <= 127 and not cleaned[j].isspace():
                j += 1
            token = cleaned[i:j]
            i = j
        else:
            token = ch
            i += 1

        tok_w = _visual_len(token)
        if cur and cur_w + tok_w > max_units:
            lines.append(cur.strip())
            if len(lines) >= max_lines:
                break
            cur = token.lstrip()
            cur_w = _visual_len(cur)
        else:
            cur += token
            cur_w += tok_w

    if cur.strip() and len(lines) < max_lines:
        lines.append(cur.strip())

    # Truncate final line cleanly if source was longer
    if i < len(cleaned) and lines:
        last = lines[-1]
        if len(last) > 3:
            lines[-1] = last[:-1].rstrip(" ,.;:，。；：") + "…"
    return lines


def _svg_tspans(lines: list[str], x: int, y: int, line_h: int = 18) -> str:
    parts = []
    for idx, ln in enumerate(lines):
        dy = "0" if idx == 0 else str(line_h)
        parts.append(f'<tspan x="{x}" dy="{dy}">{html.escape(ln)}</tspan>')
    return "".join(parts)


def build_fallback_svg(item: ResearchItem, *, style: DiagramStyle = "paper-figure") -> str:
    """Build a crisp, non-broken 16:9 fallback SVG card from item metadata & TL;DR."""
    p = STYLE_PALETTES[style]
    is_sketch = style == "sketchnote"
    prefix = f"pffb{hashlib.sha1(f'{item.id}:{style}'.encode()).hexdigest()[:5]}_"

    clean_tldr = re.sub(r"^\[待配置[^\]]+\]\s*", "", item.tldr_zh or "").strip()
    source_label = item.source_name.replace("_", " ").upper()
    date_label = (item.published_at or "")[:10]
    tags = (item.tags or item.categories)[:4] or ["Research"]

    title_lines = _wrap_text(item.title, max_units=56, max_lines=2)
    input_text = item.why_it_matters or (item.abstract[:220] if item.abstract else "Problem setup & context")
    method_text = clean_tldr or (item.abstract[:320] if item.abstract else "Core methodology overview")
    result_text = (
        f"Relevance {item.relevance_score:.1f}/10 · {item.recommendation.replace('_', ' ').title()}"
        + (f" · ▲ {item.upvotes}" if item.upvotes else "")
    )

    input_lines = _wrap_text(input_text, max_units=24, max_lines=6)
    method_lines = _wrap_text(method_text, max_units=34, max_lines=7)
    tag_pills = []
    tx = 40
    for tg in tags:
        pill_w = min(140, max(66, int(_visual_len(tg) * 7.5) + 22))
        tag_pills.append(
            f'<rect x="{tx}" y="486" width="{pill_w}" height="26" rx="13" '
            f'fill="{p["accent_soft"]}" stroke="{p["accent"]}" stroke-opacity="0.28" stroke-width="1"/>'
            f'<text x="{tx + pill_w // 2}" y="503" text-anchor="middle" font-size="11.5" '
            f'font-weight="600" fill="{p["accent"]}">{html.escape(tg[:18])}</text>'
        )
        tx += pill_w + 8

    dash = ' stroke-dasharray="6 3"' if is_sketch else ""
    highlight_bar = (
        f'<rect x="36" y="42" width="220" height="12" rx="4" fill="#FEF08A" fill-opacity="0.72"/>'
        if is_sketch
        else ""
    )

    svg = f"""<svg xmlns="{SVG_NS}" viewBox="0 0 {VIEWBOX_W} {VIEWBOX_H}" width="{VIEWBOX_W}" height="{VIEWBOX_H}" preserveAspectRatio="xMidYMid meet" data-paperflow-style="{style}" data-paperflow-item="{html.escape(item.id)}" role="img">
  <title>{html.escape(item.title)}</title>
  <defs>
    <marker id="{prefix}arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path class="pf-svg-marker" d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="{p['edge']}"/>
    </marker>
  </defs>
  <rect class="pf-svg-bg" x="0" y="0" width="{VIEWBOX_W}" height="{VIEWBOX_H}" rx="14" fill="{p['bg']}"/>
  <rect class="pf-svg-frame" x="16" y="16" width="928" height="508" rx="12" fill="none" stroke="{p['panel_border']}" stroke-width="1.2"{dash}/>
  {highlight_bar}
  <g font-family="-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'PingFang SC', 'Noto Sans CJK SC', system-ui, sans-serif">
    <text class="pf-svg-text" x="40" y="48" font-size="18" font-weight="700" fill="{p['ink']}">{_svg_tspans(title_lines, 40, 48, 22)}</text>
    <text class="pf-svg-muted" x="920" y="44" text-anchor="end" font-size="11.5" font-weight="600" fill="{p['muted']}">{html.escape(source_label)}{(' · ' + date_label) if date_label else ''}</text>
    <line class="pf-svg-divider" x1="36" y1="88" x2="924" y2="88" stroke="{p['panel_border']}" stroke-width="1"/>

    <!-- Stage 1: Context / Problem -->
    <rect class="pf-svg-panel" x="36" y="110" width="248" height="340" rx="12" fill="{p['panel']}" stroke="{p['panel_border']}" stroke-width="1.4"{dash}/>
    <circle cx="62" cy="138" r="12" fill="{p['accent']}"/>
    <text x="62" y="142" text-anchor="middle" font-size="12" font-weight="700" fill="#FFFFFF">1</text>
    <text class="pf-svg-text" x="84" y="143" font-size="13.5" font-weight="700" fill="{p['ink']}">背景与动机 (Context)</text>
    <rect class="pf-svg-node" x="52" y="164" width="216" height="266" rx="10" fill="{p['node']}" stroke="{p['node_border']}" stroke-width="1.1"/>
    <text class="pf-svg-subtext" x="66" y="192" font-size="12.5" fill="{p['sub']}">{_svg_tspans(input_lines, 66, 192, 22)}</text>

    <!-- Arrow 1 -> 2 -->
    <path class="pf-svg-edge" d="M 288 280 L 322 280" stroke="{p['edge']}" stroke-width="2.4" fill="none" marker-end="url(#{prefix}arr)"/>

    <!-- Stage 2: Core Method -->
    <rect class="pf-svg-panel" x="330" y="110" width="332" height="340" rx="12" fill="{p['accent_soft']}" stroke="{p['accent']}" stroke-opacity="0.45" stroke-width="1.6"{dash}/>
    <circle cx="356" cy="138" r="12" fill="{p['accent']}"/>
    <text x="356" y="142" text-anchor="middle" font-size="12" font-weight="700" fill="#FFFFFF">2</text>
    <text class="pf-svg-text" x="378" y="143" font-size="13.5" font-weight="700" fill="{p['ink']}">核心方法与洞察 (Core Method)</text>
    <rect class="pf-svg-node" x="346" y="164" width="300" height="266" rx="10" fill="{p['node']}" stroke="{p['accent']}" stroke-opacity="0.4" stroke-width="1.2"/>
    <text class="pf-svg-text" x="362" y="192" font-size="13" fill="{p['ink']}">{_svg_tspans(method_lines, 362, 192, 23)}</text>

    <!-- Arrow 2 -> 3 -->
    <path class="pf-svg-edge" d="M 666 280 L 700 280" stroke="{p['edge']}" stroke-width="2.4" fill="none" marker-end="url(#{prefix}arr)"/>

    <!-- Stage 3: Key Takeaway & Signals -->
    <rect class="pf-svg-panel" x="708" y="110" width="216" height="340" rx="12" fill="{p['result_soft']}" stroke="{p['result']}" stroke-opacity="0.45" stroke-width="1.4"{dash}/>
    <circle cx="734" cy="138" r="12" fill="{p['result']}"/>
    <text x="734" y="142" text-anchor="middle" font-size="12" font-weight="700" fill="#FFFFFF">3</text>
    <text class="pf-svg-text" x="756" y="143" font-size="13.5" font-weight="700" fill="{p['ink']}">关键信号 (Signals)</text>
    <rect class="pf-svg-node" x="722" y="164" width="188" height="92" rx="10" fill="{p['node']}" stroke="{p['result']}" stroke-opacity="0.4" stroke-width="1.1"/>
    <text class="pf-svg-muted" x="736" y="188" font-size="11" font-weight="600" fill="{p['muted']}">PAPERFLOW TRIAGE</text>
    <text class="pf-svg-text" x="736" y="212" font-size="12.5" font-weight="600" fill="{p['ink']}">{_svg_tspans(_wrap_text(result_text, 18, 2), 736, 212, 19)}</text>
    <rect class="pf-svg-node" x="722" y="272" width="188" height="158" rx="10" fill="{p['node']}" stroke="{p['panel_border']}" stroke-width="1.1"/>
    <text class="pf-svg-muted" x="736" y="296" font-size="11" font-weight="600" fill="{p['muted']}">NEXT ACTION</text>
    <text class="pf-svg-subtext" x="736" y="320" font-size="12" fill="{p['sub']}">{_svg_tspans(_wrap_text('点击右上角「重新生成」以调用已接入的 AI 模型绘制完整架构图解。', 17, 4), 736, 320, 20)}</text>

    <!-- Footer Tags & Watermark -->
    {"".join(tag_pills)}
    <text class="pf-svg-muted" x="920" y="503" text-anchor="end" font-size="11" fill="{p['muted']}">PaperFlow · paper-craft-skills ({style} · fallback)</text>
  </g>
</svg>"""
    return svg


# ---------------------------------------------------------------------------
# Main Automated Diagram Generator
# ---------------------------------------------------------------------------


class DiagramGenerator:
    """Automated 16:9 SVG method diagram generator governed by paper-craft-skills and the active AI model."""

    def __init__(
        self,
        settings: Settings,
        llm: LLMClient,
        repo: SQLiteRepository | None = None,
        archive: ArchiveManager | None = None,
        skills_dir: Path | None = None,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.repo = repo
        self.archive = archive
        resolved_skills_dir = skills_dir or getattr(settings, "paper_craft_dir", None)
        self.skill_loader = PaperCraftSkillLoader(
            root_dir=settings.root_dir,
            custom_skills_dir=resolved_skills_dir,
        )

    # --- Disk cache helpers ---

    def _style_cache_path(self, item: ResearchItem, style: DiagramStyle) -> Path | None:
        if item.local_dir:
            return Path(item.local_dir) / f"diagram_{style}.svg"
        if self.archive is not None:
            return self.archive.item_dir(item) / f"diagram_{style}.svg"
        return None

    def get_cached_svg(self, item: ResearchItem, style: str | None = None) -> str | None:
        """Return cached SVG for a specific style if present on disk."""
        target_style: DiagramStyle = style if style in SUPPORTED_STYLES else "paper-figure"  # type: ignore[assignment]
        cache_path = self._style_cache_path(item, target_style)
        if cache_path and cache_path.is_file():
            try:
                content = cache_path.read_text(encoding="utf-8").strip()
                if content.startswith("<svg"):
                    return content
            except OSError:
                pass
        if getattr(item, "diagram_style", None) == target_style and getattr(item, "diagram_svg", ""):
            return item.diagram_svg
        return None

    def _persist_svg_files(
        self, item: ResearchItem, svg: str, style: DiagramStyle
    ) -> Path | None:
        folder: Path | None = None
        if item.local_dir:
            folder = Path(item.local_dir)
        elif self.archive is not None:
            folder = self.archive.item_dir(item)
        if folder is None:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "diagram.svg").write_text(svg, encoding="utf-8")
        (folder / f"diagram_{style}.svg").write_text(svg, encoding="utf-8")
        return folder

    # --- Prompt builders ---

    def _build_system_instruction(self, style: DiagramStyle, skill_spec: str) -> str:
        p = STYLE_PALETTES[style]
        style_notes = (
            "Publication-grade NeurIPS/ICLR/Nature vector schematic: clean rounded boxes (rx=10), "
            "numbered stages, bold dark primary arrows vs thin dashed auxiliary/loss arrows, crisp white/light-gray canvas, "
            "dark slate ink + restrained blue/violet/emerald accents, zero 3D or decorative fluff."
            if style == "paper-figure"
            else "Warm hand-drawn study-note sketchnote vector diagram: bright warm cream paper (#FFFDF7/#FAF4E6), "
            "dark charcoal ink (#1F2937), subtle curved connectors, soft yellow highlighter bands (#FEF08A), "
            "restrained deep blue (#1D4ED8), coral red (#E11D48), and olive green (#4D7C0F) markers, approachable visual annotations."
        )

        return f"""You are an expert scientific illustrator and AI/Robotics researcher integrating `zsyggg/paper-craft-skills` into PaperFlow.

Below is the upstream `paper-comic` skill specification and style profile. Apply ALL of its conceptual decomposition, information hierarchy, visual clarity, and aesthetic guidelines — EXCEPT:
- Do NOT ask the user for confirmation (this is an automated headless pipeline).
- Do NOT invoke an external raster image generator; render the figure directly as ONE self-contained, crisp 16:9 vector `<svg>` (`viewBox="0 0 960 540"`).

=== UPSTREAM SKILL & STYLE SPECIFICATION ===
{skill_spec}
=============================================

=== STRICT VECTOR SVG ENGINEERING CONTRACT ===
1. Output ONLY raw `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 540" width="960" height="540">...</svg>` with NO markdown commentary before or after.
2. Style execution ({style}): {style_notes}
3. Semantic classes & dark-mode-safe palette hygiene (CRITICAL — ensures seamless Light & Dark rendering):
   - Always use explicit `fill` and `stroke` hex attributes directly on elements (NEVER rely on implicit default black fill, NEVER use `!important` in `<style>` blocks, NEVER mix conflicting `<style>` classes and inline `style="..."` overrides on the same element).
   - Canvas background: `<rect class="pf-svg-bg" x="0" y="0" width="960" height="540" rx="14" fill="{p['bg']}"/>` as the first shape.
   - Outer frames & dividers: `class="pf-svg-frame"` / `class="pf-svg-divider"` with `fill="none" stroke="{p['panel_border']}"`.
   - Neutral zone containers: `class="pf-svg-panel"` with `fill="{p['panel']}" stroke="{p['panel_border']}"`.
   - Neutral module cards: `class="pf-svg-node"` with `fill="{p['node']}" stroke="{p['node_border']}"`.
   - Tinted accent module cards: omit `.pf-svg-node` and use clean paired light tint fill + matching pastel border (`{p['accent_soft']}` + `#BFDBFE`, `{p['accent2_soft']}` + `#DDD6FE`, or `{p['result_soft']}` + `#A7F3D0`).
   - Solid saturated step badges/ribbons (`{p['accent']}`, `{p['accent2']}`, `{p['result']}`): omit `.pf-svg-node` and pair ONLY with explicit `fill="#FFFFFF"` text (omit `.pf-svg-text` on white badge labels).
   - Connectors & arrowheads: use `class="pf-svg-edge"` with `fill="none" stroke="{p['edge']}" stroke-width="2.2"` for primary dataflow and `stroke="{p['edge_aux']}" stroke-width="1.4" stroke-dasharray="5 4"` for auxiliary/loss edges; give every `<marker>` arrowhead shape `class="pf-svg-marker"` and an explicit `fill` matching its edge stroke.
   - Typography classes: primary labels `class="pf-svg-text" fill="{p['ink']}"`, secondary detail `class="pf-svg-subtext" fill="{p['sub']}"`, metadata/captions `class="pf-svg-muted" fill="{p['muted']}"`.
4. Layout grid (NEVER overflow `x ∈ [24, 936]`, `y ∈ [18, 522]`):
   - Header (`y: 18..80`): Concise paper title (max 52 chars) + 1-line core insight subtitle + source/year pill.
   - 3-Column Visual Narrative (`y: 94..468`):
     * Zone 1 Left (`x: 28..244`): ① Input / Problem Bottleneck (modalities, observation/task input, or pain point).
     * Zone 2 Center (`x: 268..692`): ② Core Mechanism / Architecture Pipeline (3–5 concrete named modules from THIS paper, numbered sub-steps, internal routing arrows, loss/conditioning dashed arrows, compact tensor/equation symbols if relevant).
     * Zone 3 Right (`x: 716..932`): ③ Output & Key Evidence (output representation + 2–3 key quantitative gains or verified mechanism benefits).
   - Footer (`y: 482..520`): 3–4 compact technical keyword chips + subtle right-aligned label `PaperFlow · paper-craft-skills`.
5. Anti-overlap & Typography hygiene:
   - Use system font stack: `-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'PingFang SC', 'Noto Sans CJK SC', sans-serif`.
   - Keep every `<text>` line SHORT so it fits comfortably inside its box with ≥12px horizontal padding. Break multi-line text explicitly with `<tspan x="..." dy="16">`.
   - Never overlap arrows across text labels; route arrows along clean gaps between boxes using `<defs>` `<marker>` arrowheads.
   - Bilingual precision: concise Simplified Chinese labels paired with canonical English terms (e.g., `VLA`, `Flow Matching`, `Action Chunk`, `World Model`, `Cross-Attention`).
6. Strict Grounding & Safety:
   - NEVER fabricate benchmark numbers or percentages. Only display metrics explicitly present in the provided paper text; otherwise summarize verified architectural capabilities.
   - FORBIDDEN tags/features: `<script>`, `<foreignObject>`, `<image>`, `<iframe>`, `@import`, external URLs, event handlers (`on*`), `rgba()` (use `fill-opacity` / `stroke-opacity` instead).
   - Escape XML special characters (`&amp;`, `&lt;`, `&gt;`) inside text nodes.
"""

    def _build_user_prompt(
        self,
        item: ResearchItem,
        *,
        style: DiagramStyle,
        full_text: str = "",
        has_pdf: bool = False,
    ) -> str:
        sections: list[str] = [
            f"请为以下论文/研究博客生成一张 16:9 (`960×540`) 的 `{style}` 风格核心方法架构图解（严格输出完整 `<svg>` XML）。",
            "",
            "## 文献元数据",
            f"- 标题: {item.title}",
            f"- 来源: {item.source_name} ({item.source_type})",
            f"- 发布时间: {(item.published_at or '')[:10] or '未知'}",
            f"- 标签: {', '.join(item.tags or item.categories) or 'AI Research'}",
        ]
        if item.tldr_zh and not item.tldr_zh.startswith("[待配置"):
            sections.extend(["", "## 中文速览 (TL;DR)", item.tldr_zh])
        if item.why_it_matters:
            sections.extend(["", "## 研究价值", item.why_it_matters])
        if item.deep_summary_md:
            sections.extend(["", "## Tier-2 深度精读笔记（高可信提炼）", item.deep_summary_md[:12000]])
        if full_text:
            sections.extend(["", "## 正文节选", full_text[:14000]])
        elif item.abstract:
            sections.extend(["", "## 摘要", item.abstract[:4000]])
        if has_pdf:
            sections.append(
                "\n（已附原始 PDF 文件，可参考论文原图与方法章节提炼真实模块名称与关键实验数值，重新编排为更清晰易懂的矢量架构图。）"
            )
        return "\n".join(sections)

    def _build_repair_prompt(self, broken_output: str, error_msg: str, style: DiagramStyle) -> str:
        return f"""上一次生成的 `{style}` 风格 `<svg>` 未通过 XML/结构校验，错误信息：
{error_msg}

请修复以下 SVG，确保：
1. 严格合法的 XML（转义文本中的 `&` 为 `&amp;`，`<` 为 `&lt;`，关闭所有标签）。
2. 根节点为 `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 540" width="960" height="540">`。
3. 不包含 `<script>`、`<foreignObject>`、`<image>`、外链或事件属性，且保留完整的三段式方法图解。
4. 仅输出修复后的纯 `<svg>...</svg>` 代码，不要输出任何额外说明。

待修复内容：
{broken_output[:24000]}
"""

    # --- Generation entrypoints ---

    def generate_svg(
        self,
        item: ResearchItem,
        *,
        style: DiagramStyle = "paper-figure",
        full_text: str = "",
        pdf_bytes: bytes | None = None,
        tier: str = "tier2",
    ) -> DiagramResult:
        """Generate and validate a self-contained 16:9 SVG diagram for `item`."""
        if style not in SUPPORTED_STYLES:
            style = "paper-figure"

        skill_spec, skill_loaded = self.skill_loader.load_bundle(style)

        if self.llm.provider == "heuristic":
            return DiagramResult(
                svg=build_fallback_svg(item, style=style),
                style=style,
                source="fallback",
                skill_loaded=skill_loaded,
                model_tier="heuristic",
                warnings=["LLM provider is in heuristic mode; generated deterministic fallback SVG."],
            )

        usable_pdf = (
            pdf_bytes
            if (
                pdf_bytes
                and self.llm.provider == "gemini_api"
                and len(pdf_bytes) <= MAX_PDF_BYTES_FOR_DIAGRAM
            )
            else None
        )
        system_instruction = self._build_system_instruction(style, skill_spec)
        user_prompt = self._build_user_prompt(
            item,
            style=style,
            full_text=full_text,
            has_pdf=usable_pdf is not None,
        )

        last_raw = ""
        last_err = ""
        warnings: list[str] = []

        # Attempt 1: Primary generation
        try:
            last_raw = self.llm.generate_text(
                user_prompt,
                tier=tier,
                system_instruction=system_instruction,
                pdf_bytes=usable_pdf,
            )
            svg, sanitize_warnings = sanitize_and_validate_svg(
                last_raw, style=style, item_id=item.id
            )
            return DiagramResult(
                svg=svg,
                style=style,
                source="llm",
                skill_loaded=skill_loaded,
                model_tier=tier,
                warnings=sanitize_warnings,
            )
        except Exception as exc:
            last_err = str(exc)
            warnings.append(f"Attempt 1 failed: {last_err}")
            logger.warning("Diagram attempt 1 failed for %s (%s): %s", item.id, style, last_err)

        # Attempt 2: Targeted XML repair if model returned partial SVG, otherwise clean retry on tier1
        try:
            if "<svg" in last_raw.lower():
                repair_prompt = self._build_repair_prompt(last_raw, last_err, style)
                repaired_raw = self.llm.generate_text(
                    repair_prompt,
                    tier="tier1",
                    system_instruction="You fix broken SVG XML into clean, valid 960x540 static SVG. Output ONLY <svg>...</svg>.",
                )
            else:
                repaired_raw = self.llm.generate_text(
                    user_prompt,
                    tier="tier1",
                    system_instruction=system_instruction,
                )
            svg, sanitize_warnings = sanitize_and_validate_svg(
                repaired_raw, style=style, item_id=item.id
            )
            warnings.extend(sanitize_warnings)
            return DiagramResult(
                svg=svg,
                style=style,
                source="llm",
                skill_loaded=skill_loaded,
                model_tier=f"{tier}->repair",
                warnings=warnings,
            )
        except Exception as exc:
            warnings.append(f"Attempt 2 failed: {exc}")
            logger.warning("Diagram attempt 2 failed for %s (%s): %s; using fallback SVG.", item.id, style, exc)

        return DiagramResult(
            svg=build_fallback_svg(item, style=style),
            style=style,
            source="fallback",
            skill_loaded=skill_loaded,
            model_tier=tier,
            warnings=warnings,
        )

    def generate_for_item(
        self,
        item_id: str,
        *,
        style: DiagramStyle = "paper-figure",
        full_text: str = "",
        pdf_bytes: bytes | None = None,
        tier: str = "tier2",
        force: bool = False,
    ) -> ResearchItem:
        """Load item from SQLite, reuse disk cache unless `force=True`, generate SVG, and persist."""
        if self.repo is None:
            raise RuntimeError("DiagramGenerator requires a SQLiteRepository for generate_for_item().")

        item = self.repo.get_item(item_id)
        if not item:
            raise ValueError(f"Item not found: {item_id}")

        if style not in SUPPORTED_STYLES:
            style = "paper-figure"

        # Fast path: serve cached style SVG immediately when switching styles
        if not force:
            cached = self.get_cached_svg(item, style=style)
            if cached:
                now = utc_now_iso()
                self._persist_svg_files(item, cached, style)
                return self._save_diagram_fields(
                    item,
                    svg=cached,
                    style=style,
                    status="done",
                    updated_at=now,
                )

        # Mark pending if column is present
        self._try_update_status(item_id, "pending")

        # Load local parsed full-text / PDF if not supplied by caller
        resolved_text = full_text
        if not resolved_text and item.parsed_text_path:
            p_path = Path(item.parsed_text_path)
            if p_path.is_file():
                try:
                    resolved_text = p_path.read_text(encoding="utf-8")
                except OSError:
                    pass

        resolved_pdf = pdf_bytes
        if resolved_pdf is None and self.llm.provider == "gemini_api" and item.local_dir:
            pdf_file = Path(item.local_dir) / "paper.pdf"
            if pdf_file.is_file() and pdf_file.stat().st_size <= MAX_PDF_BYTES_FOR_DIAGRAM:
                try:
                    resolved_pdf = pdf_file.read_bytes()
                except OSError:
                    pass

        try:
            res = self.generate_svg(
                item,
                style=style,
                full_text=resolved_text,
                pdf_bytes=resolved_pdf,
                tier=tier,
            )
            folder = self._persist_svg_files(item, res.svg, style)
            local_dir = str(folder) if folder else item.local_dir
            status: DiagramStatus = "done" if res.svg else "failed"
            return self._save_diagram_fields(
                item,
                svg=res.svg,
                style=style,
                status=status,
                updated_at=res.generated_at,
                local_dir=local_dir,
            )
        except Exception:
            self._try_update_status(item_id, "failed")
            raise

    def _try_update_status(self, item_id: str, status: DiagramStatus) -> None:
        if self.repo is None:
            return
        if hasattr(ResearchItem, "model_fields") and "diagram_status" in ResearchItem.model_fields:
            try:
                self.repo.update_fields(item_id, diagram_status=status)
            except Exception as exc:
                logger.debug("Skipped diagram_status=%s update for %s: %s", status, item_id, exc)

    def _save_diagram_fields(
        self,
        item: ResearchItem,
        *,
        svg: str,
        style: DiagramStyle,
        status: DiagramStatus,
        updated_at: str,
        local_dir: str | None = None,
    ) -> ResearchItem:
        assert self.repo is not None
        updates: dict[str, object] = {}
        model_fields = getattr(ResearchItem, "model_fields", {})
        if "diagram_svg" in model_fields:
            updates["diagram_svg"] = svg
        if "diagram_style" in model_fields:
            updates["diagram_style"] = style
        if "diagram_status" in model_fields:
            updates["diagram_status"] = status
        if "diagram_updated_at" in model_fields:
            updates["diagram_updated_at"] = updated_at
        if local_dir and local_dir != item.local_dir:
            updates["local_dir"] = local_dir

        if not updates:
            return item
        updated = self.repo.update_fields(item.id, **updates)
        return updated or item
