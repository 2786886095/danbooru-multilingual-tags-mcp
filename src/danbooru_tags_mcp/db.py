"""SQLite + FTS5(trigram) query engine and automatic GitHub Release DB downloader/cache."""

from __future__ import annotations

import concurrent.futures
import gzip
import hashlib
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
from typing import Any

from . import __db_version__
from .formatter import DEFAULT_KAOMOJI_SET, normalize_canonical_tag

DEFAULT_RELEASE_TAG = "v2026.12.31"
DEFAULT_DB_FILENAME = f"danbooru-tags-mcp-db-{__db_version__}.sqlite"
DEFAULT_GZ_URL = (
    f"https://github.com/2786886095/danbooru-multilingual-tags-mcp/releases/download/"
    f"{DEFAULT_RELEASE_TAG}/{DEFAULT_DB_FILENAME}.gz"
)
# Expected SHA256 hashes of the 2026-12-31 database (strict cryptographic integrity check for mirrors)
EXPECTED_GZ_SHA256 = "505d4f68813317631f02ac320d3f8a03149c56a70a5410bc8f30213d764074cc"
EXPECTED_DB_SHA256 = "d8396033ca023c7d9b656eea70d384bcb948e8e2d57229d9ef1542f0b736b376"

# Live-verified China GitHub Release acceleration mirrors (all verified with SHA256 after download)
CN_MIRROR_PREFIXES: tuple[tuple[str, str], ...] = (
    ("cdn.gh-proxy.org", "https://cdn.gh-proxy.org/"),
    ("hk.gh-proxy.org", "https://hk.gh-proxy.org/"),
    ("edgeone.gh-proxy.org", "https://edgeone.gh-proxy.org/"),
    ("gh-proxy.org", "https://gh-proxy.org/"),
    ("gh-proxy.com", "https://gh-proxy.com/"),
    ("ghproxy.net", "https://ghproxy.net/"),
)

CATEGORY_LABELS = {
    0: "general",
    3: "copyright",
    4: "character",
    5: "meta",
}


def _norm_nfc_lower(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").lower()


def _sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _default_cache_dir() -> pathlib.Path:
    env_dir = os.environ.get("DANBOORU_TAGS_CACHE_DIR", "").strip()
    if env_dir:
        return pathlib.Path(env_dir).expanduser()
    return pathlib.Path.home() / ".danbooru-tags-mcp"


def _build_candidate_urls(mirror: str | None = None) -> list[tuple[str, str]]:
    """Build ordered `(label, url)` download candidates according to env/CLI mirror preference."""
    custom_url = os.environ.get("DANBOORU_TAGS_DB_URL", "").strip()
    if custom_url:
        return [("custom-url", custom_url)]

    mode = (mirror if mirror is not None else os.environ.get("DANBOORU_TAGS_MIRROR", "auto")).strip()
    mode_low = mode.lower()

    if mode_low == "direct":
        return [("github-direct", DEFAULT_GZ_URL)]

    if mode_low.startswith("http://") or mode_low.startswith("https://"):
        prefix = mode if mode.endswith("/") else mode + "/"
        return [("custom-mirror", prefix + DEFAULT_GZ_URL), ("github-direct", DEFAULT_GZ_URL)]

    cn_list = [(name, prefix + DEFAULT_GZ_URL) for name, prefix in CN_MIRROR_PREFIXES]
    if mode_low in ("cn", "china", "mirror"):
        return [*cn_list, ("github-direct", DEFAULT_GZ_URL)]

    # Default "auto": race all verified CN mirrors + GitHub direct
    return [("github-direct", DEFAULT_GZ_URL), *cn_list]


def probe_mirrors(mirror: str | None = None, timeout: float = 6.0) -> list[dict[str, Any]]:
    """Concurrently probe candidate download URLs with a 32-byte gzip Range check and sort by latency."""
    candidates = _build_candidate_urls(mirror)

    def _probe_one(item: tuple[str, str]) -> dict[str, Any]:
        name, url = item
        t0 = time.perf_counter()
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "danbooru-tags-mcp/0.1.0", "Range": "bytes=0-31"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                head = resp.read(32)
                ms = round((time.perf_counter() - t0) * 1000.0, 1)
                ok = len(head) >= 2 and head[:2] == b"\x1f\x8b"
                return {
                    "name": name,
                    "url": url,
                    "ok": ok,
                    "status": getattr(resp, "status", 200),
                    "latency_ms": ms,
                    "error": "" if ok else "non-gzip response",
                }
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return {
                "name": name,
                "url": url,
                "ok": False,
                "status": 0,
                "latency_ms": ms,
                "error": str(exc)[:120],
            }

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(candidates)))) as ex:
        results = list(ex.map(_probe_one, candidates))
    results.sort(key=lambda r: (not r["ok"], r["latency_ms"]))
    return results


def _download_with_resume(url: str, label: str, dest_gz: pathlib.Path, max_attempts: int = 4) -> None:
    """Download `.sqlite.gz` with gzip magic verification, HTTP Range resume, and stderr progress."""
    downloaded = 0
    total_expected = 0
    t_start = time.perf_counter()

    for attempt in range(1, max_attempts + 1):
        headers = {"User-Agent": "danbooru-tags-mcp/0.1.0"}
        if downloaded > 0:
            headers["Range"] = f"bytes={downloaded}-"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                status = getattr(resp, "status", 200)
                if downloaded > 0 and status != 206:
                    # Server ignored Range header; restart cleanly from 0
                    downloaded = 0
                content_len = int(resp.headers.get("Content-Length") or 0)
                if status == 206:
                    cr = resp.headers.get("Content-Range", "")
                    if "/" in cr and cr.rsplit("/", 1)[1].isdigit():
                        total_expected = int(cr.rsplit("/", 1)[1])
                    elif content_len > 0:
                        total_expected = downloaded + content_len
                elif content_len > 0:
                    total_expected = content_len

                mode = "ab" if (downloaded > 0 and status == 206) else "wb"
                last_pct = -10
                with dest_gz.open(mode) as out_f:
                    first_chunk = True
                    while True:
                        buf = resp.read(512 * 1024)
                        if not buf:
                            break
                        if first_chunk and downloaded == 0:
                            if len(buf) < 2 or buf[:2] != b"\x1f\x8b":
                                raise ValueError(f"Mirror {label} returned non-gzip content (magic={buf[:4]!r})")
                        first_chunk = False
                        out_f.write(buf)
                        downloaded += len(buf)
                        if total_expected > 0:
                            pct = int(downloaded * 100 / total_expected)
                            if pct >= last_pct + 20 or pct == 100:
                                last_pct = pct
                                elapsed = max(0.1, time.perf_counter() - t_start)
                                speed = (downloaded / 1048576.0) / elapsed
                                print(
                                    f"[danbooru-tags-mcp] [{label}] {pct}% "
                                    f"({downloaded / 1048576:.1f}/{total_expected / 1048576:.1f} MB, {speed:.2f} MB/s)",
                                    file=sys.stderr,
                                    flush=True,
                                )

            if total_expected > 0 and downloaded < total_expected:
                raise IOError(f"Incomplete download ({downloaded}/{total_expected} bytes)")
            return
        except Exception as exc:
            if attempt >= max_attempts:
                raise
            print(
                f"[danbooru-tags-mcp] [{label}] interrupted at {downloaded / 1048576:.1f} MB "
                f"(attempt {attempt}/{max_attempts}: {exc}); resuming...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(1.5 * attempt)


def resolve_or_download_db(
    explicit_db_path: str | pathlib.Path | None = None,
    *,
    auto_download: bool = True,
    mirror: str | None = None,
) -> pathlib.Path:
    """Resolve local SQLite DB path, or auto-download via fastest live mirror/GitHub Release into cache."""
    # 1. Explicit CLI argument
    if explicit_db_path:
        p = pathlib.Path(explicit_db_path).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Specified Danbooru tags database not found: {p}")
        return p

    # 2. Environment variable DANBOORU_TAGS_DB
    env_db = os.environ.get("DANBOORU_TAGS_DB", "").strip()
    if env_db:
        p = pathlib.Path(env_db).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"DANBOORU_TAGS_DB points to missing file: {p}")
        return p

    # 3. Local dev/repo checkout release_assets fallback (convenient during local testing)
    repo_local = pathlib.Path(__file__).resolve().parents[2] / "release_assets" / DEFAULT_DB_FILENAME
    if repo_local.is_file():
        return repo_local

    # 4. User cache directory
    cache_dir = _default_cache_dir()
    cached_db = cache_dir / DEFAULT_DB_FILENAME
    if cached_db.is_file() and cached_db.stat().st_size > 1_000_000:
        return cached_db

    if not auto_download:
        raise FileNotFoundError(
            f"Database not found at {cached_db}. Set DANBOORU_TAGS_DB or run with auto-download enabled."
        )

    # 5. Auto-download .sqlite.gz via mirror race + automatic fallback + strict SHA256 verification
    mode = (mirror if mirror is not None else os.environ.get("DANBOORU_TAGS_MIRROR", "auto")).strip().lower()
    raw_candidates = _build_candidate_urls(mirror)
    if len(raw_candidates) > 1 and mode in ("auto", "cn", "china", "mirror"):
        print("[danbooru-tags-mcp] Probing fastest download mirror (CN mirrors + GitHub)...", file=sys.stderr, flush=True)
        probed = probe_mirrors(mirror)
        live = [(r["name"], r["url"]) for r in probed if r["ok"]]
        if mode in ("cn", "china", "mirror"):
            # Keep CN mirrors ahead of github-direct when explicitly requested
            live.sort(key=lambda x: x[0] == "github-direct")
        candidates = live if live else raw_candidates
        if live:
            top = next(r for r in probed if r["name"] == live[0][0])
            print(
                f"[danbooru-tags-mcp] Fastest live source: {top['name']} ({top['latency_ms']:.0f} ms); "
                f"{len(live)}/{len(probed)} endpoints reachable.",
                file=sys.stderr,
                flush=True,
            )
    else:
        candidates = raw_candidates

    cache_dir.mkdir(parents=True, exist_ok=True)
    fd_gz, tmp_gz_str = tempfile.mkstemp(prefix="db_dl_", suffix=".sqlite.gz", dir=str(cache_dir))
    os.close(fd_gz)
    tmp_gz = pathlib.Path(tmp_gz_str)

    fd_db, tmp_db_str = tempfile.mkstemp(prefix="db_raw_", suffix=".sqlite", dir=str(cache_dir))
    os.close(fd_db)
    tmp_db = pathlib.Path(tmp_db_str)

    errors: list[str] = []
    try:
        downloaded_ok = False
        for label, url in candidates:
            try:
                if tmp_gz.exists():
                    tmp_gz.unlink()
                print(f"[danbooru-tags-mcp] Downloading database via [{label}]: {url}", file=sys.stderr, flush=True)
                _download_with_resume(url, label, tmp_gz)

                if EXPECTED_GZ_SHA256:
                    gz_sha = _sha256_file(tmp_gz)
                    if gz_sha.lower() != EXPECTED_GZ_SHA256.lower():
                        raise ValueError(
                            f"Mirror [{label}] gzip SHA256 mismatch! expected={EXPECTED_GZ_SHA256} actual={gz_sha}"
                        )
                downloaded_ok = True
                break
            except Exception as exc:
                errors.append(f"{label}: {exc}")
                print(f"[danbooru-tags-mcp] [{label}] failed ({exc}), trying next mirror...", file=sys.stderr, flush=True)

        if not downloaded_ok:
            raise RuntimeError("All download mirrors failed:\n  - " + "\n  - ".join(errors))

        print("[danbooru-tags-mcp] Verifying & decompressing SQLite database...", file=sys.stderr, flush=True)
        with gzip.open(tmp_gz, "rb") as f_in, tmp_db.open("wb") as f_out:
            shutil.copyfileobj(f_in, f_out, length=1024 * 1024)

        if EXPECTED_DB_SHA256:
            actual_sha = _sha256_file(tmp_db)
            if actual_sha.lower() != EXPECTED_DB_SHA256.lower():
                raise ValueError(
                    f"Downloaded DB SHA256 mismatch! expected={EXPECTED_DB_SHA256} actual={actual_sha}"
                )

        # Quick SQLite integrity check before atomic swap
        check_con = sqlite3.connect(f"file:{tmp_db}?mode=ro", uri=True)
        try:
            row = check_con.execute("SELECT value FROM meta WHERE key='total_tags'").fetchone()
            if not row or int(row[0]) < 100_000:
                raise ValueError("Downloaded SQLite database failed metadata check.")
        finally:
            check_con.close()

        os.replace(tmp_db, cached_db)
        print(f"[danbooru-tags-mcp] Database ready at {cached_db}", file=sys.stderr, flush=True)
        return cached_db
    finally:
        for p in (tmp_gz, tmp_db):
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass


def _row_to_dict(row: sqlite3.Row, match_type: str | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {
        "tag": row["tag"],
        "rank": row["rank"],
        "post_count": row["post_count"],
        "category": CATEGORY_LABELS.get(row["category"], str(row["category"])),
        "zh_cn": row["zh_cn"],
        "zh_tw": row["zh_tw"],
        "ja": row["ja"],
        "ko": row["ko"],
        "level1": row["level1"],
        "level2": row["level2"],
        "level3": row["level3"],
        "ai_effect": row["ai_effect"],
        "confidence": row["confidence"],
        "is_ai_stable": bool(row["is_ai_stable"]),
        "is_kaomoji": bool(row["is_kaomoji"]),
        "meaning_zh": row["meaning_zh"],
        "aliases": row["aliases"],
    }
    if match_type is not None:
        d["match_type"] = match_type
    return d


class DanbooruTagDB:
    """Thread-safe read-only query engine over the 511,888-tag SQLite+FTS5(trigram) database."""

    def __init__(self, db_path: pathlib.Path) -> None:
        self.db_path = db_path
        self._con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA query_only = ON")
        self._con.execute("PRAGMA temp_store = MEMORY")
        self._con.execute("PRAGMA cache_size = -65536")
        self._kaomoji_set = self._load_kaomoji_set()

    def close(self) -> None:
        self._con.close()

    @property
    def kaomoji_set(self) -> frozenset[str]:
        return self._kaomoji_set

    def _load_kaomoji_set(self) -> frozenset[str]:
        rows = self._con.execute("SELECT tag FROM tags WHERE is_kaomoji = 1").fetchall()
        return DEFAULT_KAOMOJI_SET | frozenset(r[0] for r in rows)

    def get_stats(self) -> dict[str, Any]:
        meta = {r["key"]: r["value"] for r in self._con.execute("SELECT key, value FROM meta").fetchall()}
        tiers = [dict(r) for r in self._con.execute("SELECT * FROM usage_tiers ORDER BY tier_id").fetchall()]
        return {
            "version": meta.get("version", __db_version__),
            "upstream_cutoff": meta.get("upstream_cutoff", __db_version__),
            "total_tags": int(meta.get("total_tags", "0")),
            "total_post_marks": int(meta.get("total_post_marks", "0")),
            "ai_stable_count": int(meta.get("ai_stable_count", "0")),
            "l1_count": int(meta.get("l1_count", "20")),
            "l2_count": int(meta.get("l2_count", "72")),
            "l3_count": int(meta.get("l3_count", "661")),
            "kaomoji_count": int(meta.get("kaomoji_count", "0")),
            "db_path": str(self.db_path),
            "usage_tiers": tiers,
        }

    def get_tag_details(self, raw_tags: list[str]) -> dict[str, Any]:
        cleaned: list[tuple[str, str]] = []
        for rt in raw_tags[:50]:
            if not isinstance(rt, str) or not rt.strip():
                continue
            norm = normalize_canonical_tag(rt, self._kaomoji_set)
            if norm:
                cleaned.append((rt.strip(), norm))
        if not cleaned:
            return {"found": [], "not_found": []}

        keys = list(dict.fromkeys(c[1] for c in cleaned))
        placeholders = ",".join("?" for _ in keys)
        rows = self._con.execute(f"SELECT * FROM tags WHERE tag IN ({placeholders})", keys).fetchall()
        by_tag = {r["tag"]: _row_to_dict(r) for r in rows}

        found: list[dict[str, Any]] = []
        not_found: list[str] = []
        seen_found: set[str] = set()
        for orig, norm in cleaned:
            if norm in by_tag:
                if norm not in seen_found:
                    seen_found.add(norm)
                    found.append(by_tag[norm])
            else:
                not_found.append(orig)
        return {"found": found, "not_found": not_found}

    def list_taxonomy(
        self,
        *,
        level: int = 1,
        level1: str = "",
        level2: str = "",
        keyword: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 700))
        kw = keyword.strip()
        l1 = level1.strip()
        l2 = level2.strip()

        if level == 1:
            sql = "SELECT * FROM taxonomy_l1"
            params: list[Any] = []
            if kw:
                sql += " WHERE level1 LIKE ? OR top_tags LIKE ?"
                params.extend([f"%{kw}%", f"%{kw}%"])
            sql += " ORDER BY l1_id LIMIT ?"
            params.append(limit)
            return [dict(r) for r in self._con.execute(sql, params).fetchall()]

        if level == 2:
            where = []
            params = []
            if l1:
                where.append("level1 LIKE ?")
                params.append(f"%{l1}%")
            if kw:
                where.append("(level2 LIKE ? OR level1 LIKE ? OR top_tags LIKE ?)")
                params.extend([f"%{kw}%", f"%{kw}%", f"%{kw}%"])
            sql = "SELECT * FROM taxonomy_l2"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY bucket_id LIMIT ?"
            params.append(limit)
            return [dict(r) for r in self._con.execute(sql, params).fetchall()]

        # level == 3
        where = []
        params = []
        if l1:
            where.append("level1 LIKE ?")
            params.append(f"%{l1}%")
        if l2:
            where.append("level2 LIKE ?")
            params.append(f"%{l2}%")
        if kw:
            where.append("(level3 LIKE ? OR level2 LIKE ? OR top_tags LIKE ?)")
            params.extend([f"%{kw}%", f"%{kw}%", f"%{kw}%"])
        sql = "SELECT l1_id, level1, bucket_id, level2, level3, tag_count, stable_count, post_marks, top_tags FROM taxonomy_l3"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY bucket_id, tag_count DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self._con.execute(sql, params).fetchall()]

    def browse_category(
        self,
        *,
        level1: str = "",
        level2: str = "",
        level3: str = "",
        bucket_id: int | None = None,
        min_count: int = 100,
        exclude_meta: bool = True,
        offset: int = 0,
        limit: int = 30,
    ) -> dict[str, Any]:
        limit = max(1, min(limit, 100))
        offset = max(0, offset)
        where = ["post_count >= ?"]
        params: list[Any] = [max(1, min_count)]
        if exclude_meta:
            where.append("category != 5")
        if bucket_id is not None:
            where.append("bucket_id = ?")
            params.append(bucket_id)
        if level1.strip():
            where.append("level1 LIKE ?")
            params.append(f"%{level1.strip()}%")
        if level2.strip():
            where.append("level2 LIKE ?")
            params.append(f"%{level2.strip()}%")
        if level3.strip():
            where.append("level3 LIKE ?")
            params.append(f"%{level3.strip()}%")

        w_sql = " AND ".join(where)
        total = self._con.execute(f"SELECT COUNT(*) FROM tags WHERE {w_sql}", params).fetchone()[0]
        rows = self._con.execute(
            f"SELECT * FROM tags WHERE {w_sql} ORDER BY post_count DESC, rank ASC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "items": [_row_to_dict(r) for r in rows],
        }

    def search_tags(
        self,
        query: str,
        *,
        full: bool = False,
        min_count: int | None = None,
        exclude_meta: bool = True,
        level1: str = "",
        level2: str = "",
        level3: str = "",
        category: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        q_norm = _norm_nfc_lower(query).strip()
        if not q_norm or limit <= 0:
            return {"query": query, "min_count": min_count or (1 if full else 100), "count": 0, "items": []}

        limit = min(limit, 100)
        eff_min = (1 if full else 100) if min_count is None else max(1, min_count)
        terms = list(dict.fromkeys(q_norm.split()))

        # Build shared SQL filter clauses
        cat_map = {"general": 0, "copyright": 3, "character": 4, "meta": 5}
        cat_int: int | None = None
        if category is not None and str(category).strip() != "":
            c_low = str(category).strip().lower()
            if c_low in cat_map:
                cat_int = cat_map[c_low]
            elif c_low.isdigit():
                cat_int = int(c_low)

        filter_clauses = ["t.post_count >= ?"]
        filter_params: list[Any] = [eff_min]
        if exclude_meta and cat_int != 5:
            filter_clauses.append("t.category != 5")
        if cat_int is not None:
            filter_clauses.append("t.category = ?")
            filter_params.append(cat_int)
        if level1.strip():
            filter_clauses.append("t.level1 LIKE ?")
            filter_params.append(f"%{level1.strip()}%")
        if level2.strip():
            filter_clauses.append("t.level2 LIKE ?")
            filter_params.append(f"%{level2.strip()}%")
        if level3.strip():
            filter_clauses.append("t.level3 LIKE ?")
            filter_params.append(f"%{level3.strip()}%")
        filter_sql = " AND ".join(filter_clauses)

        candidates: dict[str, sqlite3.Row] = {}

        # Step 1: Ultra-fast indexed exact lookups on tag / zh_cn / zh_tw / ja / ko
        q_us = q_norm.replace(" ", "_")
        exact_rows = self._con.execute(
            f"""
            SELECT t.* FROM tags t
            WHERE {filter_sql}
              AND (t.tag = ? OR t.tag = ? OR t.zh_cn = ? COLLATE NOCASE OR t.zh_tw = ? COLLATE NOCASE OR t.ja = ? COLLATE NOCASE OR t.ko = ? COLLATE NOCASE)
            ORDER BY t.post_count DESC
            LIMIT ?
            """,
            [*filter_params, q_norm, q_us, q_norm, q_norm, q_norm, q_norm, limit],
        ).fetchall()
        for r in exact_rows:
            candidates[r["tag"]] = r

        # Step 2: FTS5 trigram search if any token has >= 3 chars; otherwise fast filtered LIKE scan
        fts_terms = [t for t in terms if len(t) >= 3]
        scan_cap = max(limit * 25, 500)

        if fts_terms:
            fts_expr = " ".join('"' + t.replace('"', '""') + '"' for t in fts_terms)
            fts_rows = self._con.execute(
                f"""
                SELECT t.* FROM tags_fts f
                JOIN tags t ON t.rank = f.rowid
                WHERE tags_fts MATCH ? AND {filter_sql}
                ORDER BY t.post_count DESC
                LIMIT ?
                """,
                [fts_expr, *filter_params, scan_cap],
            ).fetchall()
            for r in fts_rows:
                candidates.setdefault(r["tag"], r)
        else:
            # 1-2 char CJK/symbol query (e.g. "白发", "猫耳", "^_^")
            like_clauses = []
            like_params: list[Any] = []
            for t in terms:
                esc_t = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                pat = f"%{esc_t}%"
                like_clauses.append(
                    "(t.tag LIKE ? ESCAPE '\\' OR t.zh_cn LIKE ? ESCAPE '\\' OR t.zh_tw LIKE ? ESCAPE '\\' "
                    "OR t.ja LIKE ? ESCAPE '\\' OR t.ko LIKE ? ESCAPE '\\' OR t.meaning_zh LIKE ? ESCAPE '\\' OR t.aliases LIKE ? ESCAPE '\\')"
                )
                like_params.extend([pat] * 7)
            like_sql = " AND ".join(like_clauses)
            like_rows = self._con.execute(
                f"""
                SELECT t.* FROM tags t
                WHERE {filter_sql} AND {like_sql}
                ORDER BY t.post_count DESC
                LIMIT ?
                """,
                [*filter_params, *like_params, scan_cap],
            ).fetchall()
            for r in like_rows:
                candidates.setdefault(r["tag"], r)

        # Step 3: Strict client-side ranking: exact > (primary_all & prefix) > primary_contains > meaning_or_alias
        tier0: list[dict[str, Any]] = []
        tier1: list[dict[str, Any]] = []
        tier2: list[dict[str, Any]] = []
        tier3: list[dict[str, Any]] = []

        first_term = terms[0]
        sorted_cands = sorted(candidates.values(), key=lambda r: (-r["post_count"], r["rank"]))

        for r in sorted_cands:
            p0 = _norm_nfc_lower(r["tag"])
            p1 = _norm_nfc_lower(r["zh_cn"])
            p2 = _norm_nfc_lower(r["zh_tw"])
            p3 = _norm_nfc_lower(r["ja"])
            p4 = _norm_nfc_lower(r["ko"])
            primary_fields = (p0, p1, p2, p3, p4)
            primary_hay = "\t".join(primary_fields)
            clean_alias = _norm_nfc_lower(r["aliases"].replace(" / ", " "))
            extra_hay = _norm_nfc_lower(r["meaning_zh"]) + "\t" + clean_alias
            all_hay = primary_hay + "\t" + extra_hay

            if not all(t in all_hay for t in terms):
                continue

            if q_norm in primary_fields or q_us == p0:
                if len(tier0) < limit:
                    tier0.append(_row_to_dict(r, "exact"))
                continue

            if all(t in primary_hay for t in terms):
                if any(f.startswith(first_term) for f in primary_fields):
                    if len(tier1) < limit:
                        tier1.append(_row_to_dict(r, "prefix"))
                else:
                    if len(tier2) < limit:
                        tier2.append(_row_to_dict(r, "primary_contains"))
            else:
                if len(tier3) < limit:
                    tier3.append(_row_to_dict(r, "meaning_or_alias"))

        items = (tier0 + tier1 + tier2 + tier3)[:limit]
        return {
            "query": query,
            "min_count": eff_min,
            "exclude_meta": exclude_meta,
            "count": len(items),
            "items": items,
        }
