"""Pure model-family version parsing and same-family freshness matching (0-token, stdlib-only)."""

from __future__ import annotations

import re

_FAMILY_MODEL_RE = re.compile(
    r"^(?:(?P<gpt>gpt)-(?P<gv>[0-9]+(?:\.[0-9]+)*)(?P<gs>-astra)"
    r"|(?P<claude>claude-(?:sonnet|opus|haiku))-(?P<cv>[0-9]{1,2}(?:[.-][0-9]{1,2})*)"
    r"|(?P<gemini>gemini)-(?P<mv>[0-9]+(?:\.[0-9]+)*)(?P<ms>-(?:pro|flash)(?:-preview)?))$",
    re.I,
)


def model_family_parts(name: str) -> tuple[str, str, tuple[int, ...], str, bool, str, str] | None:
    """Parse whitelisted versioned model IDs; returns None for unversioned, date-pinned, or step-* IDs."""
    body, sep, tag = str(name or "").strip().partition("@")
    provider, slash, bare = body.partition("/") if "/" in body else ("", "", body)
    if slash and (not provider or not bare or "/" in bare):
        return None
    match = _FAMILY_MODEL_RE.fullmatch(bare)
    if not match:
        return None
    if match.group("gpt"):
        fam, vraw, suf = "gpt", match.group("gv"), match.group("gs").lower()
    elif match.group("claude"):
        fam, vraw, suf = match.group("claude").lower(), match.group("cv"), ""
    else:
        fam, vraw, suf = "gemini", match.group("mv"), match.group("ms").lower()
    ver = tuple(int(part) for part in re.split(r"[.-]", vraw))
    while len(ver) > 1 and ver[-1] == 0:
        ver = ver[:-1]
    return fam, suf, ver, bare, bool(slash), provider, sep + tag


def resolve_latest_in_family(model: str, online_models: set[str] | None) -> str:
    """Return the highest strictly-newer online version in the same whitelisted model family."""
    base = model_family_parts(model)
    if base is None or not online_models:
        return model
    fam, suf, ver, _, qual, prov, tag = base
    best: tuple[tuple[int, ...], str] | None = None
    chosen = ""
    for cand in online_models:
        parts = model_family_parts(cand)
        if not parts or (parts[0], parts[1]) != (fam, suf) or parts[4] != qual:
            continue
        if parts[6] and parts[6] != tag:
            continue
        if (qual and parts[5].lower() != prov.lower()) or parts[2] <= ver:
            continue
        key = (parts[2], parts[3])
        if best is None or key > best:
            best, chosen = key, parts[3]
    if not chosen:
        return model
    return f"{prov}/{chosen}{tag}" if qual else f"{chosen}{tag}"


def is_excluded_model(model: str, excluded: set[str], provider_fn) -> bool:
    """Return True if full ID, tagless ID, bare model name, or inferred provider is excluded."""
    low = model.strip().lower()
    if not low:
        return False
    body = low.partition("@")[0]
    prov = provider_fn(low)
    return low in excluded or body in excluded or body.split("/", 1)[-1] in excluded or (bool(prov) and prov in excluded)


def is_alias_token(token: str, role_aliases: frozenset[str]) -> bool:
    low = token.strip().lower()
    return low in role_aliases or low == "auto" or low.startswith("auto:")
