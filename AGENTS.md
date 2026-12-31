# AGENTS.md — Danbooru Multilingual Tags MCP

This repository provides a Python MCP server (`danbooru-tags-mcp`) backed by a 511,888-tag read-only SQLite+FTS5(trigram) database covering non-artist Danbooru tags in English, Simplified Chinese, Traditional Chinese, Japanese, and Korean.

## Key Files
- `src/danbooru_tags_mcp/server.py`: FastMCP server exposing 6 tools (`search_tags`, `get_tag_detail`, `list_taxonomy`, `browse_category`, `format_prompt`, `get_dictionary_stats`) and 2 resources.
- `src/danbooru_tags_mcp/db.py`: Read-only SQLite+FTS5(trigram) query engine and atomic GitHub Release downloader/cache.
- `src/danbooru_tags_mcp/formatter.py`: Prompt formatting for NovelAI / SD WebUI / ComfyUI with verified kaomoji protection and idempotent parenthesis escaping.
- `tests/test_mcp_server.py`: End-to-end unit + real stdio MCP JSON-RPC tests.

## Critical Conventions
- **Never write to `stdout`** outside the MCP stdio protocol (all startup/download logs go strictly to `sys.stderr`).
- **Keep large binary databases out of Git**: `.sqlite`, `.sqlite.gz`, and `.zip` live only under GitHub Releases (`release_assets/` is gitignored).
- **Run tests** via `uv run python tests/test_mcp_server.py`.
