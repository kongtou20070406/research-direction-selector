"""Stdlib-only SSOT for parsing, validating, loading, and matching human-invoked RDS slash commands (`commands/*.md`)."""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import os
import re
import stat
import sys
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[1]
COMMANDS_DIR = REPO_ROOT / "commands"
COMMAND_MAX_LINES = 30
COMMAND_MAX_BYTES = 1_800

# Per-client built-in slash commands that RDS must never shadow.
RESERVED_ANTIGRAVITY_COMMANDS: frozenset[str] = frozenset(
    "automation boost browser compact goal grill-me learn plan plugin schedule science-overview swarm teamwork".split()
)
RESERVED_CLAUDE_COMMANDS: frozenset[str] = frozenset(
    "add-dir agents bug clear compact config context cost diff doctor exit export help init login logout "
    "mcp memory model permissions plan plugin quit rename resume review rewind skills status vim".split()
)
RESERVED_CODEX_COMMANDS: frozenset[str] = frozenset(
    "approvals clear compact diff exit fork help init mcp mention model new permissions quit resume review skills status".split()
)
RESERVED_HOST_COMMANDS: frozenset[str] = (
    RESERVED_ANTIGRAVITY_COMMANDS | RESERVED_CLAUDE_COMMANDS | RESERVED_CODEX_COMMANDS
)
_YAML_RESERVED_STEMS: frozenset[str] = frozenset("true false null yes no on off y n".split())
_WINDOWS_RESERVED_STEMS: frozenset[str] = frozenset(
    ["con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))]
)

_ALLOWED_FM_KEYS: frozenset[str] = frozenset({"name", "description", "disable-model-invocation"})
_CMD_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
# ASCII punctuation delimiters (:,; !?) require trailing whitespace or EOL so POSIX paths like /story:/tmp/file never match.
_LEADING_CMD_RE = re.compile(r"^/([a-z][a-z0-9-]{0,31})(?:(?:\s+|[，。！？：]|[:,;!?](?=\s|$))(.*)|$)", re.I | re.S)
_FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n(.*)$", re.S)
_LINE_SPLIT_RE = re.compile(r"\r?\n")
_YAML_SPECIAL_LITERALS: frozenset[str] = frozenset("null ~ true false yes no on off = <<".split())
_YAML_PLAIN_NUM_OR_DATE_RE = re.compile(
    r"^(?:[-+]?(?:0b[01_]+|0o?[0-7_]+|0x[0-9a-fA-F_]+|[0-9][0-9_]*(?:\.[0-9_]*)?(?:[eE][-+]?[0-9]+)?|"
    r"\.[0-9_]+(?:[eE][-+]?[0-9]+)?|\.(?:inf|nan))|[0-9]{4}-[0-9]{2}-[0-9]{2})$",
    re.I,
)
_YAML_BAD_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ufffe\uffff]")
_YAML_PLAIN_COMMENT_RE = re.compile(r"\s#")


def _norm_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _sha256_lf(text: str) -> str:
    return hashlib.sha256(_norm_lf(text).encode("utf-8")).hexdigest()


def _count_lines(text: str) -> int:
    """Count lines strictly on LF/CRLF boundaries (never splitting on Unicode line separators)."""
    return 0 if not text else len(_LINE_SPLIT_RE.split(text)) - (1 if text.endswith("\n") else 0)


def _is_valid_utf8_str(s: str) -> bool:
    try:
        s.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (OSError, ValueError):
        return False


def _decode_scalar(raw_val: str, key: str) -> tuple[str | None, str | None]:
    """Parse a restricted single-line YAML scalar (strict subset of PyYAML string semantics)."""
    v = raw_val.strip(" ")
    if not v:
        return "", None
    if _YAML_BAD_CTRL_RE.search(v):
        return None, f"unsupported control character in `{key}`"
    if v[0] in (">", "|", "[", "{", "]", "}", ",", "&", "*", "!", "%", "@", "`", "#", ":"):
        return None, f"unsupported YAML construct for `{key}`"
    if v[0] == '"':
        if len(v) < 2 or not v.endswith('"'):
            return None, f"unterminated double-quoted value for `{key}`"
        try:
            decoded = json.loads(v)
        except ValueError:
            return None, f"invalid double-quoted string for `{key}`"
        if not isinstance(decoded, str):
            return None, f"non-string value for `{key}`"
    elif v[0] == "'":
        if len(v) < 2 or not v.endswith("'"):
            return None, f"unterminated single-quoted value for `{key}`"
        inner = v[1:-1]
        if "'" in inner.replace("''", ""):
            return None, f"unescaped single quote for `{key}`"
        decoded = inner.replace("''", "'")
    else:
        if (
            ":" in v or _YAML_PLAIN_COMMENT_RE.search(v) or v in ("-", "?")
            or v.startswith(("- ", "-\t", "? ", "?\t")) or v.lower() in _YAML_SPECIAL_LITERALS
            or _YAML_PLAIN_NUM_OR_DATE_RE.fullmatch(v)
        ):
            return None, f"unsupported YAML plain scalar for `{key}`"
        decoded = v
    if _YAML_BAD_CTRL_RE.search(decoded):
        return None, f"unsupported control character in `{key}`"
    if not _is_valid_utf8_str(decoded):
        return None, f"invalid UTF-8 surrogate in `{key}`"
    return decoded, None


def _parse_strict_frontmatter(raw: str) -> tuple[dict[str, object] | None, str, list[str]]:
    """Parse restricted YAML frontmatter with exact case-sensitive keys and zero duplicate/alias bypasses."""
    m = _FRONTMATTER_RE.match(raw)
    if not m:
        return None, "", ["Missing or malformed YAML frontmatter"]
    fm_text, body = m.group(1), _norm_lf(m.group(2)).strip()
    errors, seen_exact, seen_lower, values = [], set(), set(), {}
    for lineno, line in enumerate(_LINE_SPLIT_RE.split(fm_text), 2):
        if _YAML_BAD_CTRL_RE.search(line):
            errors.append(f"Unsupported control character or tab in YAML at line {lineno}")
        elif not line.strip(" "):
            continue
        elif line[0] == " ":
            errors.append(f"Unsupported indented/multiline YAML at line {lineno}")
        elif line.startswith("#") or ":" not in line:
            errors.append(f"Unsupported YAML syntax at line {lineno}")
        else:
            key, raw_val = line.split(":", 1)
            low = key.lower()
            if key != key.strip(" ") or not key or (raw_val and raw_val[0] != " "):
                errors.append(f"Invalid YAML key at line {lineno}")
            elif key in seen_exact or low in seen_lower:
                errors.append(f"Duplicate or case-alias YAML key `{key}` at line {lineno}")
            else:
                seen_exact.add(key)
                seen_lower.add(low)
                if key not in _ALLOWED_FM_KEYS:
                    errors.append(f"Disallowed or wrong-case YAML key `{key}` at line {lineno}")
                else:
                    values[key] = raw_val.strip(" ")
    if errors:
        return None, body, errors
    name_val, name_err = _decode_scalar(values.get("name", ""), "name")
    desc_val, desc_err = _decode_scalar(values.get("description", ""), "description")
    errors.extend(e for e in (name_err, desc_err) if e)
    if values.get("disable-model-invocation", "") != "true":
        errors.append("must set exact unquoted `disable-model-invocation: true`")
    if errors or name_val is None or desc_val is None:
        return None, body, errors
    return {"name": name_val, "description": desc_val, "disable_model_invocation": True}, body, []


def render_canonical_command(cmd: dict[str, object]) -> str:
    """Regenerate canonical frontmatter + body strictly from validated fields (never copies raw YAML)."""
    desc = json.dumps(str(cmd["description"]), ensure_ascii=False)
    body = _norm_lf(str(cmd["body"])).strip()
    return f"---\nname: {cmd['name']}\ndescription: {desc}\ndisable-model-invocation: true\n---\n\n{body}\n"


def _scan_skill_names(repo_root: Path | None) -> set[str] | None:
    """Return lowercased directory names under `<repo_root>/skills`, empty set if absent, or None on OSError."""
    if repo_root is None:
        return set()
    skills_dir = repo_root / "skills"
    try:
        if not skills_dir.is_dir():
            return set()
        with os.scandir(skills_dir) as it:
            return {e.name.lower() for e in it if e.is_dir()}
    except OSError:
        return None


def _skill_collides(stem: str, *, repo_root: Path | None, skill_names: set[str] | None) -> bool:
    target = stem.lower()
    if skill_names is not None:
        return any(s.lower() == target for s in skill_names)
    scanned = _scan_skill_names(repo_root)
    return True if scanned is None else (target in scanned)


def _check_budget(text: str, label: str, prefix: str = "Command", raw_byte_len: int = 0) -> list[str]:
    errs: list[str] = []
    n_lines, n_bytes = _count_lines(text), max(len(text.encode("utf-8")), raw_byte_len)
    if n_lines > COMMAND_MAX_LINES:
        errs.append(f"{prefix} line budget exceeded for {label}: {n_lines} > {COMMAND_MAX_LINES}")
    if n_bytes > COMMAND_MAX_BYTES:
        errs.append(f"{prefix} byte budget exceeded for {label}: {n_bytes} > {COMMAND_MAX_BYTES}")
    return errs


def validate_command_text(
    stem: str, raw: str, *, label: str, path: Path | None = None,
    repo_root: Path | None = None, skill_names: set[str] | None = None,
    _check_canonical: bool = True, _raw_byte_len: int = 0,
) -> tuple[dict[str, object] | None, list[str]]:
    """Single canonical gate enforcing all command invariants, canonical budget, and `V(R(c))` round-trip closure."""
    if not _is_valid_utf8_str(raw):
        return None, [f"Invalid UTF-8 surrogate in {label}"]
    if not _CMD_NAME_RE.fullmatch(stem):
        return None, [f"Invalid command filename stem in {label}: must match ^[a-z][a-z0-9-]{{0,31}}$"]
    errors: list[str] = []
    if stem in _YAML_RESERVED_STEMS:
        errors.append(f"Command {label} uses reserved YAML boolean/null literal stem `{stem}`")
    if stem in _WINDOWS_RESERVED_STEMS:
        errors.append(f"Command {label} uses Windows reserved device stem `{stem}`")
    if stem in RESERVED_HOST_COMMANDS:
        errors.append(f"Command {label} collides with reserved host slash command /{stem}")
    if _skill_collides(stem, repo_root=repo_root, skill_names=skill_names):
        errors.append(f"Command {label} collides with skills/{stem}")
    errors.extend(_check_budget(raw, label, raw_byte_len=_raw_byte_len))
    meta, body, fm_errs = _parse_strict_frontmatter(raw)
    errors.extend(f"{fe} in {label}" for fe in fm_errs)
    if meta is not None:
        if meta["name"] != stem:
            errors.append(f"Frontmatter name mismatch in {label}: {meta['name']!r} != {stem!r}")
        if not str(meta["description"]).strip():
            errors.append(f"Missing frontmatter description in {label}")
    if not body:
        errors.append(f"Command {label} has an empty body")
    if errors or meta is None:
        return None, errors
    cmd: dict[str, object] = {
        "name": str(meta["name"]), "description": str(meta["description"]),
        "disable_model_invocation": True, "body": body, "raw": raw, "path": path,
    }
    if _check_canonical:
        canonical = render_canonical_command(cmd)
        errors.extend(_check_budget(canonical, label, prefix="Canonical command"))
        if not errors:
            rt_cmd, rt_errs = validate_command_text(
                stem, canonical, label=f"{label} (canonical)", path=path,
                repo_root=repo_root, skill_names=skill_names, _check_canonical=False,
            )
            if rt_errs or rt_cmd is None:
                errors.extend(rt_errs or [f"Canonical round-trip failed for {label}"])
            elif any(rt_cmd[k] != cmd[k] for k in ("name", "description", "body")):
                errors.append(f"Canonical round-trip mismatch in {label}")
        if errors:
            return None, errors
    return cmd, []


def validate_command_file(
    path: Path, *, repo_root: Path | None = None, skill_names: set[str] | None = None,
) -> tuple[dict[str, object] | None, list[str]]:
    """Validate a single `commands/<name>.md` file through the single canonical gate."""
    label = path.relative_to(repo_root).as_posix() if repo_root and _is_within(path, repo_root) else path.name
    if path.suffix != ".md":
        return None, [f"Invalid command file suffix in {label}: must use lowercase `.md`"]
    if not path.is_file():
        return None, [f"Missing command file: {label}"]
    try:
        if not path.is_symlink() and path.resolve().name != path.name:
            return None, [f"Invalid command filename case in {label}: disk name `{path.resolve().name}` != `{path.name}`"]
        raw_bytes = path.read_bytes()
        raw = raw_bytes.decode("utf-8-sig")
    except (OSError, UnicodeError) as exc:
        return None, [f"Unreadable or invalid UTF-8 command file {label}: {exc}"]
    return validate_command_text(
        path.stem, raw, label=label, path=path, repo_root=repo_root, skill_names=skill_names, _raw_byte_len=len(raw_bytes),
    )


def _infer_repo_root(commands_dir: Path) -> Path | None:
    parent = commands_dir.parent
    try:
        return parent if (parent / "skills").is_dir() else None
    except OSError:
        return parent


def _packaged_commands_root():
    try:
        return importlib.resources.files("commands")
    except (ImportError, ModuleNotFoundError, AttributeError):
        return None


def _resolve_commands_source(commands_dir: Path | None) -> tuple[Path | None, object | None]:
    if commands_dir is not None:
        try:
            return (commands_dir if commands_dir.is_dir() else None), None
        except OSError:
            return None, None
    try:
        if COMMANDS_DIR.is_dir():
            return COMMANDS_DIR, None
    except OSError:
        pass
    return None, _packaged_commands_root()


def _scan_source_commands(repo_root: Path) -> tuple[str, dict[str, dict[str, object]], list[str]]:
    """Single strict `os.scandir()` pass returning `(state, validated_cmds, errors)` with zero double-reads."""
    cdir = repo_root / "commands"
    try:
        cst = os.lstat(cdir)
    except FileNotFoundError:
        return "missing", {}, [f"Missing commands directory: {cdir}"]
    except OSError as exc:
        return "invalid", {}, [f"Unreadable commands directory {cdir}: {exc}"]
    if not stat.S_ISDIR(cst.st_mode):
        return "invalid", {}, [f"Commands path is not a directory: {cdir}"]
    skill_names = _scan_skill_names(repo_root)
    if skill_names is None:
        return "invalid", {}, [f"Unreadable skills directory {repo_root / 'skills'}"]
    try:
        with os.scandir(cdir) as it:
            entries = sorted(list(it), key=lambda e: e.name)
    except OSError as exc:
        return "invalid", {}, [f"Failed to scan commands directory {cdir}: {exc}"]
    cmds, errors = {}, []
    for ent in entries:
        if not ent.name.lower().endswith(".md") or ent.name.lower() == "readme.md":
            continue
        p = Path(ent.path)
        cmd, errs = validate_command_file(p, repo_root=repo_root, skill_names=skill_names)
        if errs:
            errors.extend(errs)
        elif cmd is not None:
            cname = str(cmd["name"])
            if cname in cmds:
                errors.append(f"Duplicate command `{cname}` in {p.name}")
            else:
                cmds[cname] = cmd
    return ("invalid", {}, errors) if errors else ("ok", cmds, [])


def list_commands(commands_dir: Path | None = None) -> dict[str, dict[str, object]]:
    """Return `{name: validated_command}` for all commands passing the canonical gate."""
    cdir, pkg = _resolve_commands_source(commands_dir)
    out: dict[str, dict[str, object]] = {}
    if cdir is not None:
        repo_root = _infer_repo_root(cdir)
        skill_names = _scan_skill_names(repo_root)
        if skill_names is None:
            return out
        try:
            with os.scandir(cdir) as it:
                entries = sorted(list(it), key=lambda e: e.name)
        except OSError:
            return out
        for ent in entries:
            if ent.name.endswith(".md") and ent.name.lower() != "readme.md":
                cmd, errs = validate_command_file(Path(ent.path), repo_root=repo_root, skill_names=skill_names)
                if cmd and not errs:
                    out[str(cmd["name"])] = cmd
        return out
    if pkg is not None:
        skill_names = _scan_skill_names(REPO_ROOT)
        if skill_names is None:
            return out
        try:
            entries = sorted(pkg.iterdir(), key=lambda x: x.name)
        except OSError:
            return out
        for ent in entries:
            if ent.is_file() and ent.name.endswith(".md") and ent.name.lower() != "readme.md":
                try:
                    raw = ent.read_text(encoding="utf-8-sig")
                except (OSError, UnicodeError):
                    continue
                cmd, errs = validate_command_text(ent.name[:-3], raw, label=f"commands/{ent.name}", skill_names=skill_names)
                if cmd and not errs:
                    out[str(cmd["name"])] = cmd
    return out


def load_command(name: str, commands_dir: Path | None = None) -> dict[str, object] | None:
    """O(1) single-file lookup & full canonical validation for a slash command."""
    norm = (name or "").strip().lower()
    if (
        not _CMD_NAME_RE.fullmatch(norm) or norm in RESERVED_HOST_COMMANDS
        or norm in _YAML_RESERVED_STEMS or norm in _WINDOWS_RESERVED_STEMS or norm == "readme"
    ):
        return None
    cdir, pkg = _resolve_commands_source(commands_dir)
    if cdir is not None:
        cand = cdir / f"{norm}.md"
        try:
            if not cand.is_file() or (not cand.is_symlink() and cand.resolve().name != f"{norm}.md"):
                return None
        except OSError:
            return None
        cmd, errs = validate_command_file(cand, repo_root=_infer_repo_root(cdir))
        return cmd if (cmd and not errs) else None
    if pkg is not None:
        skill_names = _scan_skill_names(REPO_ROOT)
        if skill_names is None:
            return None
        try:
            ent = pkg.joinpath(f"{norm}.md")
            raw = ent.read_text(encoding="utf-8-sig") if ent.is_file() else None
        except (OSError, UnicodeError):
            return None
        if raw is None:
            return None
        cmd, errs = validate_command_text(norm, raw, label=f"commands/{norm}.md", skill_names=skill_names)
        return cmd if (cmd and not errs) else None
    return None


def match_leading_command(prompt: str, commands_dir: Path | None = None) -> tuple[dict[str, object], str] | None:
    """Match an explicit leading `/<cmd>` prompt against validated commands (0 disk I/O if not leading `/`)."""
    s = (prompt or "").lstrip()
    m = _LEADING_CMD_RE.match(s) if s.startswith("/") else None
    cmd = load_command(m.group(1).lower(), commands_dir=commands_dir) if m else None
    return (cmd, (m.group(2) or "").lstrip(" \t\r\n，。！？：:,;!?").strip()) if (cmd and m) else None


def format_command_block(cmd: dict[str, object], args: str = "") -> str:
    """Render compact hook injection block for a matched slash command."""
    _ = args
    return f"[Slash Command: /{cmd['name']}]\n{str(cmd['body']).strip()}"


def validate_commands(repo_root: Path = REPO_ROOT) -> list[str]:
    """Validate every non-README `commands/*.md` under `repo_root` through the single canonical gate."""
    return _scan_source_commands(repo_root)[2]


_SYNC_REEXPORTS: frozenset[str] = frozenset({
    "SYNC_CLIENT_TARGETS", "SYNC_SKILL_DIR_TARGETS", "MANIFEST_FILENAME", "LOCK_FILENAME", "MANIFEST_SCHEMA_VERSION",
    "plan_command_sync", "sync_commands", "commands_status",
    "_exclusive_write_new", "_write_temp_atomic_replace", "_verify_live_target",
    "_atomic_replace_checked", "_checked_unlink", "_scan_target_index", "_read_manifest",
    "_is_reparse_or_link", "_lstat_id_nlink", "_file_identity",
})


def __getattr__(name: str):
    if name in _SYNC_REEXPORTS:
        if __package__:
            from . import rds_command_sync as _sync
        else:
            import rds_command_sync as _sync  # type: ignore[no-redef]
        return getattr(_sync, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
