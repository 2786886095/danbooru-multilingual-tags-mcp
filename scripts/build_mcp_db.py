#!/usr/bin/env python3
"""Build the ultra-fast MCP SQLite+FTS5(trigram) database and GitHub Release archive."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import pathlib
import re
import shutil
import sqlite3
import sys
import time
import zipfile
from collections import Counter

import pandas as pd

import os

MCP_REPO = pathlib.Path(__file__).resolve().parents[1]
SRC_PROJECT = pathlib.Path(
    os.environ.get("DANBOORU_SRC_PROJECT", str(MCP_REPO.parent / "danbooru-multilingual-tags"))
)
HUMAN_PKG_DIR = pathlib.Path(
    os.environ.get("DANBOORU_HUMAN_PKG_DIR", str(SRC_PROJECT / "D站全量标签四语词典（中文整理版）"))
)
OUT_DIR = MCP_REPO / "release_assets"

VERSION_DATE = "2026-12-31"
DB_NAME = f"danbooru-tags-mcp-db-{VERSION_DATE}.sqlite"
GZ_NAME = f"{DB_NAME}.gz"
ZIP_NAME = f"D站全量标签四语词典_中文整理版_{VERSION_DATE}.zip"


def load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def get_tier_id(pc: int) -> int:
    if pc >= 1_000_000:
        return 1
    if pc >= 100_000:
        return 2
    if pc >= 10_000:
        return 3
    if pc >= 1_000:
        return 4
    if pc >= 100:
        return 5
    if pc >= 10:
        return 6
    return 7


def build_sqlite_db(db_path: pathlib.Path) -> dict:
    t0 = time.time()
    sys.path.insert(0, str(SRC_PROJECT / "scripts"))
    tax = load_module("taxonomy_ultra", SRC_PROJECT / "scripts" / "taxonomy_ultra.py")
    pkg = load_module("pkg09", SRC_PROJECT / "scripts" / "09_build_human_friendly_package.py")

    full_pq = pkg.FULL_PARQUET
    mex_pq = pkg.MEX_PARQUET

    print(f"[build_mcp_db] Loading {full_pq} ...")
    df_full = pd.read_parquet(full_pq)
    df_mex = pd.read_parquet(mex_pq, columns=["tag", "category", "subcategory"])

    print(f"[build_mcp_db] Classifying {len(df_full):,} tags into 20 L1 / 72 L2 / 661 L3 ...")
    bucket_ids, l1_names, l2_names, l3_names = tax.classify_all_tags(df_full, df_mex, pkg.BUCKETS)

    if db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    con = sqlite3.connect(str(db_path))
    con.execute("PRAGMA journal_mode = OFF")
    con.execute("PRAGMA synchronous = OFF")
    con.execute("PRAGMA temp_store = MEMORY")
    con.execute("PRAGMA cache_size = -131072")
    con.execute("PRAGMA page_size = 4096")

    con.executescript(
        """
        CREATE TABLE meta (
            key TEXT PRIMARY KEY NOT NULL,
            value TEXT NOT NULL
        );

        CREATE TABLE tags (
            rank INTEGER PRIMARY KEY NOT NULL,
            tag TEXT UNIQUE NOT NULL,
            post_count INTEGER NOT NULL,
            tier_id INTEGER NOT NULL,
            category INTEGER NOT NULL,
            l1_id INTEGER NOT NULL,
            level1 TEXT NOT NULL,
            bucket_id INTEGER NOT NULL,
            level2 TEXT NOT NULL,
            level3 TEXT NOT NULL,
            zh_cn TEXT NOT NULL,
            zh_tw TEXT NOT NULL,
            ja TEXT NOT NULL,
            ko TEXT NOT NULL,
            meaning_zh TEXT NOT NULL,
            aliases TEXT NOT NULL,
            is_ai_stable INTEGER NOT NULL,
            ai_effect TEXT NOT NULL,
            confidence TEXT NOT NULL,
            is_kaomoji INTEGER NOT NULL
        );

        CREATE TABLE taxonomy_l1 (
            l1_id INTEGER PRIMARY KEY NOT NULL,
            level1 TEXT NOT NULL,
            emoji TEXT NOT NULL,
            bucket_count INTEGER NOT NULL,
            l3_count INTEGER NOT NULL,
            tag_count INTEGER NOT NULL,
            stable_count INTEGER NOT NULL,
            post_marks INTEGER NOT NULL,
            top_tags TEXT NOT NULL
        );

        CREATE TABLE taxonomy_l2 (
            bucket_id INTEGER PRIMARY KEY NOT NULL,
            l1_id INTEGER NOT NULL,
            level1 TEXT NOT NULL,
            level2 TEXT NOT NULL,
            emoji TEXT NOT NULL,
            l3_count INTEGER NOT NULL,
            tag_count INTEGER NOT NULL,
            stable_count INTEGER NOT NULL,
            min_post_count INTEGER NOT NULL,
            max_post_count INTEGER NOT NULL,
            post_marks INTEGER NOT NULL,
            top_tags TEXT NOT NULL
        );

        CREATE TABLE taxonomy_l3 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            l1_id INTEGER NOT NULL,
            level1 TEXT NOT NULL,
            bucket_id INTEGER NOT NULL,
            level2 TEXT NOT NULL,
            level3 TEXT NOT NULL,
            tag_count INTEGER NOT NULL,
            stable_count INTEGER NOT NULL,
            post_marks INTEGER NOT NULL,
            top_tags TEXT NOT NULL
        );

        CREATE TABLE usage_tiers (
            tier_id INTEGER PRIMARY KEY NOT NULL,
            label TEXT NOT NULL,
            short_label TEXT NOT NULL,
            range_text TEXT NOT NULL,
            tag_count INTEGER NOT NULL,
            pct REAL NOT NULL,
            post_marks INTEGER NOT NULL,
            post_marks_pct REAL NOT NULL,
            top_tags TEXT NOT NULL
        );
        """
    )

    kaomoji_re = re.compile(r"^[^a-zA-Z0-9]*[a-zA-Z0-9]?_[a-zA-Z0-9]?[^a-zA-Z0-9]*$")

    tags = df_full["tag"].astype(str).tolist()
    cats = df_full["category"].astype(int).tolist()
    pcs = df_full["post_count"].astype(int).tolist()
    zhs = df_full["zh_cn"].astype(str).tolist()
    tws = df_full["zh_tw"].astype(str).tolist()
    jas = df_full["ja"].astype(str).tolist()
    kos = df_full["ko"].astype(str).tolist()
    meanings = df_full["meaning_zh"].fillna("").astype(str).tolist()
    aliases_raw = df_full["aliases"].fillna("").astype(str).tolist()
    conf_tiers = df_full["confidence_tier"].fillna("curated").astype(str).tolist()

    l1_stats = {d[0]: {"count": 0, "stable": 0, "marks": 0, "l3s": set(), "top": []} for d in pkg.LEVEL1_DOMAINS}
    l2_stats = {
        bid: {"count": 0, "stable": 0, "marks": 0, "min_pc": None, "max_pc": 0, "l3s": set(), "top": []}
        for bid in pkg.BUCKETS
    }
    l3_stats: dict[tuple[int, str], dict] = {}
    tier_stats = {tid: {"count": 0, "marks": 0, "top": []} for tid in range(1, 8)}

    rows_batch = []
    total_post_marks = 0
    kaomoji_count = 0

    for rank, (t, c, pc, z, tw, ja, ko, mzh, al_raw, ctier, bid, l1, l2, l3) in enumerate(
        zip(tags, cats, pcs, zhs, tws, jas, kos, meanings, aliases_raw, conf_tiers, bucket_ids, l1_names, l2_names, l3_names),
        start=1,
    ):
        tid = get_tier_id(pc)
        l1_id = pkg.BUCKET_TO_L1_ID[bid]
        is_stable = 1 if (pc >= 100 and c != 5) else 0
        eff_code, _ = pkg.get_ai_effect_eval(pc, c)
        ai_effect = pkg.AI_EFFECT_SHORT_LABELS[eff_code]
        conf_code, _ = pkg.get_conf_label(ctier)
        confidence = ("高置信", "中高置信", "长尾补全")[conf_code]
        al_short = pkg.format_aliases(al_raw, limit=8)
        is_kao = 1 if ("_" in t and c in (0, 4) and (kaomoji_re.match(t) or t == "<o>_<o>")) else 0
        if is_kao:
            kaomoji_count += 1

        total_post_marks += pc

        s1 = l1_stats[l1_id]
        s1["count"] += 1
        s1["stable"] += is_stable
        s1["marks"] += pc
        s1["l3s"].add(l3)
        if len(s1["top"]) < 5:
            s1["top"].append(f"{t}({z})")

        s2 = l2_stats[bid]
        s2["count"] += 1
        s2["stable"] += is_stable
        s2["marks"] += pc
        s2["l3s"].add(l3)
        if s2["min_pc"] is None or pc < s2["min_pc"]:
            s2["min_pc"] = pc
        if pc > s2["max_pc"]:
            s2["max_pc"] = pc
        if len(s2["top"]) < 5:
            s2["top"].append(f"{t}({z})")

        k3 = (bid, l3)
        s3 = l3_stats.get(k3)
        if s3 is None:
            s3 = {"l1_id": l1_id, "l1": l1, "bid": bid, "l2": l2, "l3": l3, "count": 0, "stable": 0, "marks": 0, "top": []}
            l3_stats[k3] = s3
        s3["count"] += 1
        s3["stable"] += is_stable
        s3["marks"] += pc
        if len(s3["top"]) < 5:
            s3["top"].append(f"{t}({z})")

        st = tier_stats[tid]
        st["count"] += 1
        st["marks"] += pc
        if len(st["top"]) < 5:
            st["top"].append(f"{t}({z})")

        rows_batch.append(
            (rank, t, pc, tid, c, l1_id, l1, bid, l2, l3, z, tw, ja, ko, mzh, al_short, is_stable, ai_effect, confidence, is_kao)
        )

    print(f"[build_mcp_db] Inserting {len(rows_batch):,} rows into tags table ...")
    con.executemany(
        """
        INSERT INTO tags (
            rank, tag, post_count, tier_id, category,
            l1_id, level1, bucket_id, level2, level3,
            zh_cn, zh_tw, ja, ko, meaning_zh, aliases,
            is_ai_stable, ai_effect, confidence, is_kaomoji
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        rows_batch,
    )

    # Populate taxonomy tables
    for l1_id, l1_name, l1_emoji, b_list in pkg.LEVEL1_DOMAINS:
        s1 = l1_stats[l1_id]
        con.execute(
            "INSERT INTO taxonomy_l1 VALUES (?,?,?,?,?,?,?,?,?)",
            (l1_id, l1_name, l1_emoji, len(b_list), len(s1["l3s"]), s1["count"], s1["stable"], s1["marks"], " / ".join(s1["top"])),
        )

    for bid in sorted(pkg.BUCKETS):
        _, l1_name, l2_name, emoji = pkg.BUCKETS[bid]
        s2 = l2_stats[bid]
        con.execute(
            "INSERT INTO taxonomy_l2 VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                bid,
                pkg.BUCKET_TO_L1_ID[bid],
                l1_name,
                l2_name,
                emoji,
                len(s2["l3s"]),
                s2["count"],
                s2["stable"],
                s2["min_pc"] or 0,
                s2["max_pc"],
                s2["marks"],
                " / ".join(s2["top"]),
            ),
        )

    for s3 in sorted(l3_stats.values(), key=lambda x: (x["bid"], -x["count"], x["l3"])):
        con.execute(
            "INSERT INTO taxonomy_l3 (l1_id, level1, bucket_id, level2, level3, tag_count, stable_count, post_marks, top_tags) VALUES (?,?,?,?,?,?,?,?,?)",
            (s3["l1_id"], s3["l1"], s3["bid"], s3["l2"], s3["l3"], s3["count"], s3["stable"], s3["marks"], " / ".join(s3["top"])),
        )

    tier_defs = [
        (1, "100万次以上(殿堂级)", "100万+ 殿堂级", "1,000,000+"),
        (2, "10万~99.9万(超高频)", "10万~99.9万 超高频", "100,000 ~ 999,999"),
        (3, "1万~9.9万(高频热门)", "1万~9.9万 高频", "10,000 ~ 99,999"),
        (4, "1千~9999(中高频常用)", "1千~9999 常用", "1,000 ~ 9,999"),
        (5, "100~999(中频细分)", "100~999 中频", "100 ~ 999"),
        (6, "10~99(低频小众)", "10~99 低频", "10 ~ 99"),
        (7, "1~9(长尾冷门)", "1~9 长尾冷门", "1 ~ 9"),
    ]
    total_n = len(rows_batch)
    for tid, label, short_lbl, rng in tier_defs:
        st = tier_stats[tid]
        con.execute(
            "INSERT INTO usage_tiers VALUES (?,?,?,?,?,?,?,?,?)",
            (
                tid,
                label,
                short_lbl,
                rng,
                st["count"],
                round(st["count"] * 100.0 / total_n, 4),
                st["marks"],
                round(st["marks"] * 100.0 / total_post_marks, 4),
                " / ".join(st["top"]),
            ),
        )

    meta_items = {
        "schema_version": "1",
        "version": VERSION_DATE,
        "upstream_cutoff": VERSION_DATE,
        "total_tags": str(total_n),
        "total_post_marks": str(total_post_marks),
        "ai_stable_count": str(sum(s["stable"] for s in l1_stats.values())),
        "l1_count": str(len(pkg.LEVEL1_DOMAINS)),
        "l2_count": str(len(pkg.BUCKETS)),
        "l3_count": str(len(set(l3_names))),
        "kaomoji_count": str(kaomoji_count),
    }
    con.executemany("INSERT INTO meta VALUES (?,?)", list(meta_items.items()))

    print("[build_mcp_db] Building B-Tree indexes ...")
    con.executescript(
        """
        CREATE INDEX idx_tags_pc ON tags(post_count DESC);
        CREATE INDEX idx_tags_l1_pc ON tags(l1_id, post_count DESC);
        CREATE INDEX idx_tags_b_pc ON tags(bucket_id, post_count DESC);
        CREATE INDEX idx_tags_l3_pc ON tags(bucket_id, level3, post_count DESC);
        CREATE INDEX idx_tags_stable_pc ON tags(is_ai_stable, post_count DESC);
        CREATE INDEX idx_tags_cat_pc ON tags(category, post_count DESC);
        CREATE INDEX idx_tags_zh_cn ON tags(zh_cn COLLATE NOCASE);
        CREATE INDEX idx_tags_zh_tw ON tags(zh_tw COLLATE NOCASE);
        CREATE INDEX idx_tags_ja ON tags(ja COLLATE NOCASE);
        CREATE INDEX idx_tags_ko ON tags(ko COLLATE NOCASE);
        CREATE INDEX idx_tax_l3_b ON taxonomy_l3(bucket_id, tag_count DESC);
        """
    )

    print("[build_mcp_db] Building FTS5 trigram index for millisecond CJK + EN substring search ...")
    con.executescript(
        """
        CREATE VIRTUAL TABLE tags_fts USING fts5(
            tag,
            zh_cn,
            zh_tw,
            ja,
            ko,
            meaning_zh,
            aliases,
            content='tags',
            content_rowid='rank',
            tokenize='trigram'
        );
        INSERT INTO tags_fts(tags_fts) VALUES('rebuild');
        INSERT INTO tags_fts(tags_fts) VALUES('optimize');
        """
    )
    con.commit()
    con.execute("ANALYZE")
    con.execute("VACUUM")
    con.close()

    db_mb = db_path.stat().st_size / (1024 * 1024)
    print(f"[build_mcp_db] SQLite built in {time.time() - t0:.1f}s -> {db_path} ({db_mb:.2f} MB)")
    return meta_items


def compress_db(db_path: pathlib.Path, gz_path: pathlib.Path) -> tuple[float, str, str]:
    t0 = time.time()
    print(f"[build_mcp_db] Compressing {db_path.name} -> {gz_path.name} (gzip level 6) ...")
    with db_path.open("rb") as f_in, gzip.open(gz_path, "wb", compresslevel=6) as f_out:
        shutil.copyfileobj(f_in, f_out, length=1024 * 1024)
    gz_mb = gz_path.stat().st_size / (1024 * 1024)
    db_sha = sha256_file(db_path)
    gz_sha = sha256_file(gz_path)
    print(f"[build_mcp_db] Compressed in {time.time() - t0:.1f}s -> {gz_mb:.2f} MB | db_sha256={db_sha[:16]}... | gz_sha256={gz_sha[:16]}...")
    return gz_mb, db_sha, gz_sha


def build_human_zip(zip_path: pathlib.Path) -> tuple[float, str]:
    t0 = time.time()
    print(f"[build_mcp_db] Packaging {HUMAN_PKG_DIR} -> {zip_path.name} ...")
    if zip_path.exists():
        zip_path.unlink()
    root_name = HUMAN_PKG_DIR.name
    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fp in sorted(HUMAN_PKG_DIR.rglob("*")):
            if fp.is_file():
                arcname = f"{root_name}/{fp.relative_to(HUMAN_PKG_DIR).as_posix()}"
                zf.write(fp, arcname=arcname)
                file_count += 1
    zip_mb = zip_path.stat().st_size / (1024 * 1024)
    zip_sha = sha256_file(zip_path)
    print(f"[build_mcp_db] Packaged {file_count} files in {time.time() - t0:.1f}s -> {zip_mb:.2f} MB | sha256={zip_sha[:16]}...")
    return zip_mb, zip_sha


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    db_path = OUT_DIR / DB_NAME
    gz_path = OUT_DIR / GZ_NAME
    zip_path = OUT_DIR / ZIP_NAME

    meta = build_sqlite_db(db_path)
    gz_mb, db_sha, gz_sha = compress_db(db_path, gz_path)
    zip_mb, zip_sha = build_human_zip(zip_path)

    manifest = {
        "version": VERSION_DATE,
        "db_file": DB_NAME,
        "db_size_bytes": db_path.stat().st_size,
        "db_sha256": db_sha,
        "gz_file": GZ_NAME,
        "gz_size_bytes": gz_path.stat().st_size,
        "gz_sha256": gz_sha,
        "zip_file": ZIP_NAME,
        "zip_size_bytes": zip_path.stat().st_size,
        "zip_sha256": zip_sha,
        "meta": meta,
    }
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT_DIR / "SHA256SUMS.txt").write_text(
        f"{gz_sha}  {GZ_NAME}\n{zip_sha}  {ZIP_NAME}\n",
        encoding="utf-8",
    )
    print(f"[build_mcp_db] ALL DONE -> {OUT_DIR} | gz={gz_mb:.2f}MB zip={zip_mb:.2f}MB")


if __name__ == "__main__":
    main()
