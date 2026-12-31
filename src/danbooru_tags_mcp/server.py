"""Official MCP server exposing 511,888 multilingual non-artist Danbooru tags."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # pragma: no cover - compatibility with mcp 1.x
    from mcp.server.fastmcp import FastMCP as _MCPServer

from .db import DanbooruTagDB, probe_mirrors, resolve_or_download_db
from .formatter import dedupe_preserve_order, format_single_tag, normalize_canonical_tag

mcp = _MCPServer(
    "danbooru-tags-mcp",
    instructions=(
        "Danbooru 511,888 non-artist multilingual tag dictionary (EN / ZH-CN / ZH-TW / JA / KO) "
        "with 20 L1 / 72 L2 / 661 L3 taxonomy. "
        "Use `search_tags` to translate concepts or characters into verified Danbooru tags; "
        "use `get_tag_detail` to double-check polysemous tags (like collar/cuffs/bangs); "
        "use `list_taxonomy` + `browse_category` to explore categories; "
        "use `format_prompt` to format & validate final NovelAI / SD WebUI / ComfyUI prompt strings."
    ),
)

_DB_INSTANCE: DanbooruTagDB | None = None
_EXPLICIT_DB_PATH: str | None = None
_MIRROR_MODE: str | None = None


def get_db() -> DanbooruTagDB:
    global _DB_INSTANCE
    if _DB_INSTANCE is None:
        db_path = resolve_or_download_db(_EXPLICIT_DB_PATH, auto_download=True, mirror=_MIRROR_MODE)
        _DB_INSTANCE = DanbooruTagDB(db_path)
    return _DB_INSTANCE


@mcp.tool()
def search_tags(
    query: str,
    min_count: int | None = None,
    full: bool = False,
    exclude_meta: bool = True,
    level1: str = "",
    level2: str = "",
    level3: str = "",
    category: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search 511,888 non-artist Danbooru tags in English, Simplified/Traditional Chinese, Japanese, or Korean.

    - Supports multi-word space-separated queries (e.g. "long hair", "白发 红瞳", "雷电将军", "고양이귀").
    - Ranked by exact match > prefix match > primary-name match > meaning/alias match, then popularity DESC.
    - By default searches high-frequency tags (`min_count=100`, covering 99% of Danbooru usage) and excludes meta tags.
    - Set `full=True` (automatically lowers default `min_count` to `1`) when searching niche/long-tail characters or works.
    - `category` optionally filters by `general`, `copyright`, `character`, or `meta`.
    """
    return get_db().search_tags(
        query,
        full=full,
        min_count=min_count,
        exclude_meta=exclude_meta,
        level1=level1,
        level2=level2,
        level3=level3,
        category=category,
        limit=limit,
    )


@mcp.tool()
def get_tag_detail(tags: list[str]) -> dict[str, Any]:
    """Look up exact multilingual metadata, usage meanings (polysemy check), popularity rank, and 3-level taxonomy for up to 50 Danbooru English tags.

    Accepts canonical underscore tags (`blue_eyes`, `raiden_shogun`) or space/escaped prompt forms (`blue eyes`, `ganyu \\(genshin impact\\)`).
    Always use this to verify Danbooru-specific meanings (e.g. `collar`=neck collar, `cuffs`=handcuffs, `bangs`=hair fringe).
    """
    return get_db().get_tag_details(tags)


@mcp.tool()
def list_taxonomy(
    level: int = 1,
    level1: str = "",
    level2: str = "",
    keyword: str = "",
    limit: int = 100,
) -> dict[str, Any]:
    """List or filter the 3-level MECE taxonomy (20 Level-1 domains, 72 Level-2 buckets, 661 Level-3 subcategories).

    - `level=1`: list all 20 Level-1 domains.
    - `level=2`: list Level-2 buckets (optionally filtered by `level1` or `keyword`).
    - `level=3`: list Level-3 subcategories (optionally filtered by `level1`, `level2`, or `keyword`).
    """
    items = get_db().list_taxonomy(level=level, level1=level1, level2=level2, keyword=keyword, limit=limit)
    return {"level": level, "count": len(items), "items": items}


@mcp.tool()
def browse_category(
    level1: str = "",
    level2: str = "",
    level3: str = "",
    bucket_id: int | None = None,
    min_count: int = 100,
    exclude_meta: bool = True,
    offset: int = 0,
    limit: int = 30,
) -> dict[str, Any]:
    """Browse top Danbooru tags inside a Level-1, Level-2, or Level-3 category ordered by popularity DESC.

    Ideal for brainstorming verified outfits, hair styles, eye types, poses, lighting effects, or characters.
    """
    return get_db().browse_category(
        level1=level1,
        level2=level2,
        level3=level3,
        bucket_id=bucket_id,
        min_count=min_count,
        exclude_meta=exclude_meta,
        offset=offset,
        limit=limit,
    )


@mcp.tool()
def format_prompt(
    tags: list[str],
    target: str = "novelai",
    use_spaces: bool | None = None,
    escape_parens: bool | None = None,
    validate: bool = True,
) -> dict[str, Any]:
    """Format a list of Danbooru tags into a ready-to-use AI image prompt string and optionally validate every tag against the 511,888-tag database.

    - `target`:
      - `"novelai"`: spaces enabled, kaomoji (`^_^`, `>_<`, `0_0`, `3_3`, etc.) protected, parentheses kept unescaped.
      - `"sd_webui"` / `"comfyui"`: spaces enabled, kaomoji protected, literal parentheses idempotently escaped (`\\(` `\\)`).
      - `"raw"`: canonical underscore tags without escaping.
    - When `validate=True`, flags `unknown_tags` (possible typos/hallucinated tags), `meta_tags`, `low_freq_tags` (<100 posts), and provides `meanings` for verified tags.
    """
    db = get_db()
    kaomoji_set = db.kaomoji_set

    norm_pairs: list[tuple[str, str]] = []
    for raw in tags:
        if not isinstance(raw, str) or not raw.strip():
            continue
        norm = normalize_canonical_tag(raw, kaomoji_set)
        if norm:
            norm_pairs.append((raw.strip(), norm))

    canonical_list = dedupe_preserve_order(n for _, n in norm_pairs)
    details_map: dict[str, dict[str, Any]] = {}
    if validate and canonical_list:
        res = db.get_tag_details(canonical_list)
        details_map = {item["tag"]: item for item in res["found"]}

    formatted_tags: list[str] = []
    unknown_tags: list[str] = []
    meta_tags: list[str] = []
    low_freq_tags: list[dict[str, Any]] = []
    meanings: dict[str, str] = {}

    for ctag in canonical_list:
        info = details_map.get(ctag)
        is_kao = bool(info["is_kaomoji"]) if info else (ctag in kaomoji_set)
        formatted_tags.append(
            format_single_tag(
                ctag,
                target=target,
                use_spaces=use_spaces,
                escape_parens=escape_parens,
                is_kaomoji=is_kao,
                kaomoji_set=kaomoji_set,
            )
        )
        if validate:
            if info is None:
                unknown_tags.append(ctag)
            else:
                if info["category"] == "meta":
                    meta_tags.append(ctag)
                elif info["post_count"] < 100:
                    low_freq_tags.append({"tag": ctag, "post_count": info["post_count"], "zh_cn": info["zh_cn"]})
                if info["meaning_zh"]:
                    meanings[ctag] = f"{info['zh_cn']}：{info['meaning_zh']}"

    return {
        "target": target,
        "prompt": ", ".join(formatted_tags),
        "tag_count": len(formatted_tags),
        "formatted_tags": formatted_tags,
        "unknown_tags": unknown_tags,
        "meta_tags": meta_tags,
        "low_freq_tags": low_freq_tags,
        "meanings": meanings,
    }


@mcp.tool()
def get_dictionary_stats() -> dict[str, Any]:
    """Return dictionary snapshot version, total 511,888 tag counts, 7-tier usage pyramid, and active database path."""
    return get_db().get_stats()


@mcp.resource("danbooru://stats")
def resource_stats() -> str:
    """Dictionary metadata and 7-tier usage pyramid in JSON."""
    return json.dumps(get_db().get_stats(), ensure_ascii=False, indent=2)


@mcp.resource("danbooru://guide")
def resource_guide() -> str:
    """Concise prompt-building & polysemy best-practices guide for AI agents."""
    return (
        "# Danbooru Tags MCP Quick Guide\n\n"
        "1. Translate Chinese/Japanese/Korean concepts via `search_tags(query, exclude_meta=True)`.\n"
        "2. For niche characters or works (<100 posts), pass `full=True` to `search_tags`.\n"
        "3. Always check Danbooru polysemous tags via `get_tag_detail` (`collar`=neck collar, `cuffs`=handcuffs, `bangs`=hair fringe, `ahoge`=cowlick).\n"
        "4. Use `list_taxonomy` + `browse_category` to brainstorm outfits, hairstyles, poses, lighting, and camera angles.\n"
        "5. Pass final tags through `format_prompt(tags, target='novelai' | 'sd_webui' | 'comfyui')` to protect kaomoji, escape parentheses idempotently, and catch typos/hallucinated tags.\n"
    )


def main() -> None:
    global _EXPLICIT_DB_PATH, _MIRROR_MODE
    parser = argparse.ArgumentParser(
        prog="danbooru-tags-mcp",
        description="MCP server for 511,888 multilingual non-artist Danbooru tags.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Path to local danbooru-tags-mcp-db-*.sqlite file (overrides DANBOORU_TAGS_DB).",
    )
    parser.add_argument(
        "--mirror",
        default=None,
        help="Download mirror mode: auto (default, race CN mirrors + GitHub), cn (China mirrors first), direct (GitHub only), or custom proxy prefix URL.",
    )
    parser.add_argument(
        "--probe-mirrors",
        action="store_true",
        help="Probe built-in China download mirrors & GitHub direct latency and exit.",
    )
    parser.add_argument(
        "--download-only",
        action="store_true",
        help="Ensure the SQLite database is downloaded/verified in cache and exit.",
    )
    args = parser.parse_args()
    _EXPLICIT_DB_PATH = args.db
    _MIRROR_MODE = args.mirror

    if args.probe_mirrors:
        results = probe_mirrors(_MIRROR_MODE)
        for r in results:
            flag = "OK  " if r["ok"] else "FAIL"
            detail = f"{r['latency_ms']:6.1f} ms" if r["ok"] else f"{r['latency_ms']:6.1f} ms ({r['error']})"
            print(f"[{flag}] {r['name']:<22s} {detail}", file=sys.stderr)
        return

    if args.download_only:
        path = resolve_or_download_db(_EXPLICIT_DB_PATH, auto_download=True, mirror=_MIRROR_MODE)
        print(f"Database ready: {path}", file=sys.stderr)
        return

    # Warm up DB connection before entering stdio event loop (all logs go strictly to stderr)
    get_db()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
