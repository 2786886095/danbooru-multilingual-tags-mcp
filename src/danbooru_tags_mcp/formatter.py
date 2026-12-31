"""Prompt formatting and normalization helpers for NovelAI, SD WebUI, Forge, and ComfyUI."""

from __future__ import annotations

import re
from typing import Iterable

# Verified Danbooru underscore-containing kaomoji / emoticon tags (must never turn `_` into space)
DEFAULT_KAOMOJI_SET: frozenset[str] = frozenset(
    {
        "^_^",
        ">_<",
        "@_@",
        "+_+",
        "=_=",
        "o_o",
        "|_|",
        "0_0",
        "u_u",
        ">_o",
        "._.",
        "x_x",
        "<|>_<|>",
        "<o>_<o>",
        "t_t",
        "3_3",
        "6_9",
        "o_x",
        "+_-",
        "d_d",
        ">_@",
        "+_@",
        "o_+",
        "q_q",
        "d_b",
        "v_v",
        "w_w",
        "-_-",
        ";_;",
        "(^_^)",
        "(>_<)",
    }
)

_PAREN_RE = re.compile(r"(\\*)([()])")
_UNESCAPED_BACKSLASH_PAREN_RE = re.compile(r"\\([()])")


def escape_bare_parens(text: str) -> str:
    """Idempotently escape unescaped ASCII parentheses `(` / `)` without double-escaping."""
    return _PAREN_RE.sub(lambda m: m.group(1) + ("" if len(m.group(1)) % 2 == 1 else "\\") + m.group(2), text)


def normalize_canonical_tag(raw: str, kaomoji_set: frozenset[str] = DEFAULT_KAOMOJI_SET) -> str:
    """Normalize user-supplied tag (e.g. 'blue eyes' or 'ganyu \\(genshin impact\\)') to Danbooru canonical key."""
    s = raw.strip()
    if not s:
        return ""
    # Strip trailing/leading commas if pasted from prompt
    s = s.strip(",").strip()
    if s in kaomoji_set:
        return s
    # Unescape `\( \)` before lookup
    unesc = _UNESCAPED_BACKSLASH_PAREN_RE.sub(r"\1", s)
    if unesc in kaomoji_set:
        return unesc
    return re.sub(r"\s+", "_", unesc.lower())


def format_single_tag(
    canonical_tag: str,
    *,
    target: str = "novelai",
    use_spaces: bool | None = None,
    escape_parens: bool | None = None,
    is_kaomoji: bool = False,
    kaomoji_set: frozenset[str] = DEFAULT_KAOMOJI_SET,
) -> str:
    """Format a single canonical Danbooru tag for the chosen target frontend."""
    t = canonical_tag.strip()
    if not t:
        return ""
    tgt = (target or "novelai").strip().lower()
    if tgt == "raw":
        eff_spaces = False if use_spaces is None else use_spaces
        eff_parens = False if escape_parens is None else escape_parens
    elif tgt in ("sd", "sd_webui", "a1111", "forge", "comfyui", "comfy"):
        eff_spaces = True if use_spaces is None else use_spaces
        eff_parens = True if escape_parens is None else escape_parens
    else:  # novelai / default
        eff_spaces = True if use_spaces is None else use_spaces
        eff_parens = False if escape_parens is None else escape_parens

    kao = is_kaomoji or (t in kaomoji_set)
    out = t
    if eff_spaces and not kao:
        out = out.replace("_", " ")
    if eff_parens:
        out = escape_bare_parens(out)
    return out


def dedupe_preserve_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out
