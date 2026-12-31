"""Comprehensive unit, latency, and real stdio MCP protocol end-to-end tests."""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from danbooru_tags_mcp.db import (  # noqa: E402
    CN_MIRROR_PREFIXES,
    DEFAULT_GZ_URL,
    DanbooruTagDB,
    _build_candidate_urls,
    resolve_or_download_db,
)
from danbooru_tags_mcp.formatter import escape_bare_parens, format_single_tag  # noqa: E402


def test_formatter() -> None:
    assert escape_bare_parens("ganyu_(genshin_impact)") == r"ganyu_\(genshin_impact\)"
    assert escape_bare_parens(r"ganyu_\(genshin_impact\)") == r"ganyu_\(genshin_impact\)"
    assert escape_bare_parens("(^_^)") == r"\(^_^\)"

    assert format_single_tag("blue_eyes", target="novelai") == "blue eyes"
    assert format_single_tag("ganyu_(genshin_impact)", target="novelai") == "ganyu (genshin impact)"
    assert format_single_tag("ganyu_(genshin_impact)", target="sd_webui") == r"ganyu \(genshin impact\)"
    assert format_single_tag("^_^", target="novelai") == "^_^"
    assert format_single_tag("0_0", target="sd_webui") == "0_0"
    assert format_single_tag("3_3", target="comfyui") == "3_3"
    assert format_single_tag("s&w_m&p", target="novelai") == "s&w m&p"
    assert format_single_tag("(^_^)", target="comfyui") == r"\(^_^\)"
    print("[PASS] formatter tests")


def test_db_engine(db_path: pathlib.Path) -> None:
    db = DanbooruTagDB(db_path)
    try:
        stats = db.get_stats()
        assert stats["total_tags"] == 511_888, stats
        assert stats["l1_count"] == 20 and stats["l2_count"] == 72 and stats["l3_count"] == 661
        assert stats["total_post_marks"] == 495_154_635

        # 1. Short CJK query ("白发") -> white_hair exact first (NOT red_eyes!)
        t0 = time.perf_counter()
        res_bai = db.search_tags("白发", limit=5)
        ms_bai = (time.perf_counter() - t0) * 1000
        assert res_bai["items"][0]["tag"] == "white_hair" and res_bai["items"][0]["match_type"] == "exact", res_bai

        # 2. Space-separated English query ("long hair") -> long_hair exact first via FTS5 trigram
        t0 = time.perf_counter()
        res_lh = db.search_tags("long hair", limit=5)
        ms_lh = (time.perf_counter() - t0) * 1000
        assert res_lh["items"][0]["tag"] == "long_hair" and res_lh["items"][0]["match_type"] == "exact", res_lh

        # 3. 3+ char CJK character query ("雷电将军") via FTS5 trigram
        t0 = time.perf_counter()
        res_rd = db.search_tags("雷电将军", full=True, limit=5)
        ms_rd = (time.perf_counter() - t0) * 1000
        assert res_rd["items"][0]["tag"] == "raiden_shogun", res_rd

        # 4. Tail tag query with full=True (min_count defaults to 1!)
        res_tail = db.search_tags("1+2=paradise", full=True, limit=5)
        assert res_tail["items"] and res_tail["items"][0]["tag"] == "1+2=paradise", res_tail

        # 5. Empty / negative limit safety
        assert db.search_tags("")["items"] == []
        assert db.search_tags("hair", limit=-1)["items"] == []

        # 6. Exclude meta by default
        res_hr = db.search_tags("highres", exclude_meta=True, limit=5)
        assert all(x["tag"] != "highres" for x in res_hr["items"]), res_hr
        res_hr_inc = db.search_tags("highres", exclude_meta=False, limit=5)
        assert res_hr_inc["items"][0]["tag"] == "highres", res_hr_inc

        # 7. Kaomoji literal search ("^_^")
        res_kao = db.search_tags("^_^", limit=5)
        assert res_kao["items"][0]["tag"] == "^_^" and res_kao["items"][0]["is_kaomoji"], res_kao

        # 8. Multi-word Korean exact match ("소녀 1명")
        res_ko = db.search_tags("소녀 1명", limit=5)
        assert res_ko["items"][0]["tag"] == "1girl" and res_ko["items"][0]["match_type"] == "exact", res_ko

        # 9. Batch detail & taxonomy & browse
        det = db.get_tag_details(["collar", "blue eyes", r"ganyu \(genshin impact\)", "nonexistent_fake_tag_xyz"])
        found_tags = {x["tag"] for x in det["found"]}
        assert {"collar", "blue_eyes", "ganyu_(genshin_impact)"} <= found_tags, det
        assert det["not_found"] == ["nonexistent_fake_tag_xyz"], det

        l1 = db.list_taxonomy(level=1)
        l2 = db.list_taxonomy(level=2, level1="头发")
        l3 = db.list_taxonomy(level=3, level2="水手服")
        assert len(l1) == 20 and len(l2) == 2 and len(l3) >= 1

        b72 = db.browse_category(bucket_id=72, min_count=1, exclude_meta=False, limit=5)
        assert b72["total"] == 235_206 and len(b72["items"]) == 5, b72

        print(
            f"[PASS] db engine tests (白发={ms_bai:.1f}ms, long hair={ms_lh:.1f}ms, 雷电将军={ms_rd:.1f}ms)"
        )
    finally:
        db.close()


async def test_stdio_mcp_e2e(db_path: pathlib.Path) -> None:
    env = dict(os.environ)
    env["DANBOORU_TAGS_DB"] = str(db_path)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "danbooru_tags_mcp"],
        env=env,
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools_res = await session.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            expected = {
                "search_tags",
                "get_tag_detail",
                "list_taxonomy",
                "browse_category",
                "format_prompt",
                "get_dictionary_stats",
            }
            assert expected <= tool_names, f"Missing tools: {expected - tool_names}"

            # Call search_tags over real MCP stdio
            r_search = await session.call_tool("search_tags", {"query": "双马尾", "limit": 3})
            data_search = json.loads(r_search.content[0].text)
            assert data_search["items"][0]["tag"] == "twintails", data_search

            # Call format_prompt with validation + kaomoji + SD paren escaping + typo detection
            r_fmt = await session.call_tool(
                "format_prompt",
                {
                    "tags": ["1girl", "white hair", "ganyu_(genshin_impact)", "^_^", "highres", "fake_typo_999"],
                    "target": "comfyui",
                    "validate": True,
                },
            )
            data_fmt = json.loads(r_fmt.content[0].text)
            assert data_fmt["prompt"] == r"1girl, white hair, ganyu \(genshin impact\), ^_^, highres, fake typo 999", data_fmt
            assert data_fmt["unknown_tags"] == ["fake_typo_999"], data_fmt
            assert data_fmt["meta_tags"] == ["highres"], data_fmt

            # Call list_taxonomy (verify single structured JSON object)
            r_tax = await session.call_tool("list_taxonomy", {"level": 2, "level1": "头发"})
            assert len(r_tax.content) == 1, f"Expected single TextContent, got {len(r_tax.content)}"
            data_tax = json.loads(r_tax.content[0].text)
            assert data_tax["level"] == 2 and data_tax["count"] == 2, data_tax

            # Call get_dictionary_stats
            r_stats = await session.call_tool("get_dictionary_stats", {})
            data_stats = json.loads(r_stats.content[0].text)
            assert data_stats["total_tags"] == 511_888, data_stats

            # Read MCP resource
            res_guide = await session.read_resource("danbooru://guide")
            assert "search_tags" in res_guide.contents[0].text

            print(f"[PASS] real stdio MCP e2e tests (tools={len(tool_names)}, prompt={data_fmt['prompt']})")


def test_mirror_candidates() -> None:
    auto_c = _build_candidate_urls("auto")
    assert len(auto_c) == 1 + len(CN_MIRROR_PREFIXES) and auto_c[0][0] == "github-direct"
    cn_c = _build_candidate_urls("cn")
    assert cn_c[0][0] == CN_MIRROR_PREFIXES[0][0] and cn_c[-1][0] == "github-direct"
    direct_c = _build_candidate_urls("direct")
    assert direct_c == [("github-direct", DEFAULT_GZ_URL)]
    custom_c = _build_candidate_urls("https://my-proxy.example.com")
    assert custom_c[0][1] == "https://my-proxy.example.com/" + DEFAULT_GZ_URL
    print("[PASS] mirror candidate selection tests")


def main() -> None:
    db_path = resolve_or_download_db(auto_download=False)
    test_formatter()
    test_mirror_candidates()
    test_db_engine(db_path)
    asyncio.run(test_stdio_mcp_e2e(db_path))
    print("ALL_MCP_TESTS_PASSED")


if __name__ == "__main__":
    main()
