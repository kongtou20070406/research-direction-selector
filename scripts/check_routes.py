"""Zero-token CI verification for the 3-layer skill routing & SSOT hygiene."""

import os
import re
import subprocess
import sys
from pathlib import Path

SKILLS_ROOT = Path.home() / ".gemini" / "config" / "skills"
SHARED_SKILLS_ROOT = Path.home() / ".agents" / "skills"
# Project root that holds AGENTS.md: $RDS_ROOT, else the repo this script lives in.
REPO_ROOT = Path(os.environ.get("RDS_ROOT") or Path(__file__).resolve().parents[1])

REPO_SKILLS = (
    "paper-write",
    "research-gate",
    "research-lead",
    "paper-figure-craft",
    "latex-typeset",
)

ACTIVE_L1_SKILLS = (
    "paper-write",
    "research-gate",
    "research-lead",
    "paper-figure-craft",
    "latex-typeset",
    "paper_search",
    "perf-ruler",
    "obelisk",
)

RETIRED_SKILL_NAMES = (
    "legacy-research-workflow",
    "plain-clear-writing",
    "paper-framing-editor",
    "academic-research-suite",
    "research-utility-taste-gate",
    "research-direction-selector",
)
RETIRED_REPO_DIRS = (Path(".agents") / "skills" / "frontier-arch-taste",)
RETIRED_COUNT = len(RETIRED_SKILL_NAMES) + len(RETIRED_REPO_DIRS)


def _retired_dirs(skills_root: Path, repo_root: Path) -> list[Path]:
    return [skills_root / n for n in RETIRED_SKILL_NAMES] + [repo_root / d for d in RETIRED_REPO_DIRS]


def _line_budgets(skills_root: Path, repo_root: Path) -> list[tuple[Path, int]]:
    return [
        (repo_root / "AGENTS.md", 60),
        (skills_root / "paper-write" / "SKILL.md", 80),
        (skills_root / "research-gate" / "SKILL.md", 80),
        (skills_root / "research-lead" / "SKILL.md", 80),
        (skills_root / "paper-figure-craft" / "SKILL.md", 80),
        (skills_root / "latex-typeset" / "SKILL.md", 80),
    ]


# Semantic neighbours that a lexical router cannot separate on its own. Each pair needs at least one
# side to name the other in its negative clause (confusability drives selection errors, arXiv:2601.04748).
NEIGHBOR_CLUSTERS: tuple[tuple[str, ...], ...] = (
    ("paper_search", "deep-research"),
    ("math-research-solve", "obelisk"),
    ("paper-figure-craft", "nn-svg-diagram"),
    ("paper-write", "latex-typeset"),
    ("paper-figure-craft", "latex-typeset"),
    ("research-lead", "research-gate"),
    ("research-lead", "obelisk"),
    ("codex-autoresearch", "codexhost-delegation", "workflow-design"),
)
CACHE_NAMES = ("__pycache__", ".hypothesis", ".pytest_cache")

NEG_TRIGGER_MARKERS = ("Do NOT use", "不用于", "无需")

# Bilingual deterministic routing fixtures verified strictly against parsed SKILL.md frontmatter.
ROUTING_FIXTURES: list[tuple[str, str]] = [
    ("Draft the ICML introduction and abstract in English for our paper.", "paper-write"),
    ("起草并润色顶会论文摘要和引言，准备审稿回复。", "paper-write"),
    ("Vet this new model architecture and loss function before coding or burning GPU.", "research-gate"),
    ("立项评审一下这套新架构设计、损失函数和训练配方。", "research-gate"),
    ("Render a publication-grade conference figure via Matplotlib and audit figure taste.", "paper-figure-craft"),
    ("用 TikZ 绘制顶会论文图表并做审计。", "paper-figure-craft"),
    ("Search academic papers across arXiv and OpenReview on recurrent world models.", "paper_search"),
    ("跨 arXiv 和 DBLP 做文献检索，按会议范围搜索论文。", "paper_search"),
    ("Estimate theoretical latency and compute or memory bottlenecks for this PyTorch module.", "perf-ruler"),
    ("在不训练也不用 GPU 的前提下，评估这个 PyTorch 算子的理论最低时延与约束诊断。", "perf-ruler"),
    ("继续按之前方案推进，先恢复任务上下文并查询过去决定与失败经验。", "obelisk"),
    ("把长程预测项目的实验交接打包归档", "research-gate"),
    ("Draft the rebuttal replies to reviewers.", "paper-write"),
    ("Fix overfull hbox warnings, two-column equation overflow, and booktabs table layout in ICML LaTeX.", "latex-typeset"),
    ("帮我修一下论文双栏公式溢出、三线表排版和顶会压页问题。", "latex-typeset"),
    ("Run a main-session project supervision plain-language progress check-in and cross-track prioritization.", "research-lead"),
    ("用主会话项目主管对话机制做大白话汇报并排查机器坏习惯。", "research-lead"),
    ("刚跑完第一组对照结果，你想先看走势还是换个学习率？", "NONE"),
]

# Cross-skill trigger fixtures for repo skills/*/triggers.json: (prompt, required_skills, forbidden_skills).
TRIGGER_NON_COLLISION_FIXTURES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "Revise the abstract discussing Figure 1 and baseline comparisons.",
        ("paper-write",),
        ("paper-figure-craft", "research-gate", "latex-typeset"),
    ),
    (
        "Explain the model architecture section of our paper draft clearly.",
        ("paper-write",),
        ("research-gate", "paper-figure-craft", "latex-typeset"),
    ),
    (
        "润色一下 main_zh.tex 的引言段落，说明 Figure 1 与基线模型的差异。",
        ("paper-write",),
        ("latex-typeset", "paper-figure-craft", "research-gate"),
    ),
    (
        "Describe the plot of the story and the parity of the bitmask in plain prose.",
        (),
        ("paper-figure-craft", "research-gate", "latex-typeset", "paper-write"),
    ),
    (
        "最新版本论文怎么没有被同步到obelisk里",
        (),
        ("paper-write", "paper-figure-craft", "latex-typeset", "research-gate"),
    ),
    (
        "读一下这篇新出的ICML论文，帮我总结核心方法",
        (),
        ("paper-write", "paper-figure-craft", "latex-typeset", "research-gate"),
    ),
    (
        "帮我搜一下2025年关于世界模型的论文",
        (),
        ("paper-write", "paper-figure-craft", "latex-typeset", "research-gate"),
    ),
    (
        "把README润色一下，顺一下措辞",
        (),
        ("paper-write", "paper-figure-craft", "latex-typeset", "research-gate"),
    ),
    (
        "把代码打磨一下准备提交，别把这段代码冻结了",
        (),
        ("paper-write", "paper-figure-craft", "latex-typeset", "research-gate"),
    ),
    (
        "训练时梯度溢出NaN和显存溢出怎么排查",
        (),
        ("latex-typeset", "paper-write", "paper-figure-craft"),
    ),
    (
        "这个网页双栏布局有点怪",
        (),
        ("latex-typeset", "paper-write", "paper-figure-craft", "research-gate"),
    ),
    (
        "把前面画的辅助线删掉，再把图2的caption改一下",
        ("paper-write",),
        ("paper-figure-craft", "latex-typeset", "research-gate"),
    ),
    (
        "把Card 081交接给新窗口，画一下数据流图",
        ("research-gate",),
        ("paper-figure-craft", "paper-write", "latex-typeset"),
    ),
    (
        "用matlab画一下loss对比曲线图",
        ("paper-figure-craft",),
        ("paper-write", "latex-typeset", "research-gate"),
    ),
    (
        "帮我做个5分钟最小反例探针验证零残差假设",
        ("research-gate",),
        ("paper-write", "paper-figure-craft", "latex-typeset"),
    ),
    (
        "帮我用triton融合这个算子加速",
        ("research-gate",),
        ("paper-write", "paper-figure-craft", "latex-typeset", "research-lead"),
    ),
    (
        "用主管模式用大白话全局盘点一下进度，别写报告腔，帮我排一下优先级",
        ("research-lead",),
        ("research-gate", "paper-write", "paper-figure-craft", "latex-typeset"),
    ),
    (
        "Explain it plainly: give me a plain-language summary and cross-track sync.",
        ("research-lead",),
        ("research-gate", "paper-write", "paper-figure-craft", "latex-typeset"),
    ),
    (
        "刚跑完第一组对照结果，你想先看走势还是换个学习率？",
        (),
        ("research-lead", "research-gate", "paper-write", "paper-figure-craft", "latex-typeset"),
    ),
    (
        "请润色论文中建立理论框架的段落",
        ("paper-write",),
        ("research-gate", "paper-figure-craft", "latex-typeset"),
    ),
    (
        "用 LaTeX 排版定理的形式化证明",
        ("latex-typeset",),
        ("research-gate", "paper-write", "paper-figure-craft"),
    ),
    (
        "画一张建立理论框架的流程图",
        ("paper-figure-craft",),
        ("research-gate", "paper-write", "latex-typeset"),
    ),
    (
        "Please proofread the theory construction section.",
        (),
        ("research-gate", "paper-figure-craft", "latex-typeset"),
    ),
    (
        "What does dual pricing mean?",
        (),
        ("research-gate", "paper-write", "paper-figure-craft", "latex-typeset"),
    ),
    (
        "帮我立项推演这套新的数学理论，先做最小反例再定判错线",
        ("research-gate",),
        ("paper-write", "paper-figure-craft", "latex-typeset"),
    ),
)

_STOP_EN = {
    "a", "an", "and", "or", "for", "of", "the", "to", "in", "on", "at", "by", "via",
    "with", "before", "while", "this", "our", "do", "not", "use", "only", "across",
}


def _parse_frontmatter(skill_md: Path) -> tuple[dict[str, str], str]:
    text = skill_md.read_text(encoding="utf-8-sig")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n(.*)$", text, flags=re.DOTALL)
    if not m:
        raise ValueError(f"Missing YAML frontmatter in {skill_md}")
    fm_text, body = m.group(1), m.group(2)
    meta: dict[str, str] = {}
    current_key = ""
    for line in fm_text.splitlines():
        if re.match(r"^[A-Za-z0-9_-]+:\s*", line):
            k, v = line.split(":", 1)
            current_key = k.strip()
            meta[current_key] = v.strip()
        elif current_key and line.startswith((" ", "\t")):
            meta[current_key] = (meta[current_key] + " " + line.strip()).strip()
    return meta, body


# Function-word bigrams that carry no routing intent (they made casual chat tie with unrelated skills).
_STOP_ZH = {"还是", "结果", "或者", "以及", "一下", "是否", "可以", "这个", "什么", "如何", "怎么"}


def _extract_cues(text: str) -> tuple[set[str], set[str]]:
    en_tokens = {
        w.lower()
        for w in re.findall(r"[A-Za-z][A-Za-z0-9_+-]{2,}", text)
        if w.lower() not in _STOP_EN
    }
    zh_chunks = re.findall(r"[\u4e00-\u9fff]{2,}", text)
    zh_grams: set[str] = set()
    for ch in zh_chunks:
        for n in (2, 3, 4):
            for i in range(len(ch) - n + 1):
                zh_grams.add(ch[i : i + n])
    return en_tokens, zh_grams - _STOP_ZH


def _split_pos_neg(desc: str) -> tuple[str, str]:
    low = desc.lower()  # "Do not use" and "Do NOT use" both open the negative clause
    hits = [i for i in (low.find("do not use"), desc.find("不用于")) if i != -1]
    if hits:
        idx = min(hits)
        return desc[:idx].strip(), desc[idx:].strip()
    return desc, ""


def _route_prompt(prompt: str, skill_descs: dict[str, str]) -> str:
    p_en, p_zh = _extract_cues(prompt)
    best_skill = "NONE"
    best_score = 0
    scores: dict[str, int] = {}

    for name, desc in skill_descs.items():
        pos_txt, neg_txt = _split_pos_neg(desc)
        pos_en, pos_zh = _extract_cues(pos_txt)
        # Exclude `-> target-skill` hints inside the negative clause when scoring vetoes
        neg_clean = re.sub(r"\(->[^)]+\)", "", neg_txt)
        neg_en, neg_zh = _extract_cues(neg_clean)
        neg_en.discard("not")

        pos_hits = len(p_en & pos_en) * 2 + len(p_zh & pos_zh)
        neg_hits = len(p_en & neg_en) * 2 + len(p_zh & neg_zh)
        # Apply veto penalty only if negative cues match strictly outside positive cues
        net_pos = pos_hits - (neg_hits * 2 if neg_hits > 0 and pos_hits <= neg_hits else 0)
        scores[name] = net_pos
        if net_pos > best_score:
            best_score = net_pos
            best_skill = name

    if best_score <= 0:
        return "NONE"
    tied = [k for k, v in scores.items() if v == best_score]
    return best_skill if len(tied) == 1 else f"TIE:{','.join(sorted(tied))}"


def _resolve_skill_dir(name: str, skills_root: Path) -> Path:
    cand = skills_root / name
    if cand.is_dir() or skills_root != SKILLS_ROOT:
        return cand
    shared = SHARED_SKILLS_ROOT / name
    return shared if shared.is_dir() else cand


def run_checks(skills_root: Path = SKILLS_ROOT, repo_root: Path = REPO_ROOT) -> list[str]:
    errors: list[str] = []
    skill_descs: dict[str, str] = {}

    # 1. Active L1 skills exist + frontmatter + negative trigger checks
    for name in ACTIVE_L1_SKILLS:
        sdir = _resolve_skill_dir(name, skills_root)
        sfile = sdir / "SKILL.md"
        if not sfile.is_file():
            errors.append(f"Missing active L1 skill file: {sfile}")
            continue
        meta, _ = _parse_frontmatter(sfile)
        if not meta.get("name"):
            errors.append(f"Missing YAML name in {sfile}")
        desc = meta.get("description", "")
        if not desc:
            errors.append(f"Missing YAML description in {sfile}")
        elif not any(tok in desc for tok in NEG_TRIGGER_MARKERS):
            errors.append(f"Missing negative trigger marker in {sfile} description")
        skill_descs[name] = desc

    # 2. Retired top-level skills are absent
    for rdir in _retired_dirs(skills_root, repo_root):
        if rdir.exists():
            errors.append(f"Retired skill still exists: {rdir}")

    # 3. Line budgets
    for path, limit in _line_budgets(skills_root, repo_root):
        if path.name == "AGENTS.md" and not path.is_file():
            continue  # a skills-only repo has no AGENTS.md; a full project repo does
        if not path.is_file():
            errors.append(f"Missing budgeted file: {path}")
            continue
        count = len(path.read_text(encoding="utf-8-sig").splitlines())
        if count > limit:
            errors.append(f"Line budget exceeded for {path}: {count} > {limit}")

    # 4. Zero nested SKILL.md inside L2 references
    for name in REPO_SKILLS:
        ref_dir = skills_root / name / "references"
        if not ref_dir.is_dir():
            errors.append(f"Missing L2 references dir: {ref_dir}")
            continue
        nested = list(ref_dir.rglob("SKILL.md"))
        if nested:
            errors.append(f"Nested SKILL.md found under {ref_dir}: {nested}")

    # 5. All relative links (references/... or scripts/...) resolve on disk
    link_re = re.compile(r"\]\(((?:references|scripts)/[^)#\s]+)\)")
    for name in REPO_SKILLS:
        sdir = skills_root / name
        sfile = sdir / "SKILL.md"
        if not sfile.is_file():
            continue
        text = sfile.read_text(encoding="utf-8-sig")
        for rel in sorted(set(link_re.findall(text))):
            target = sdir / rel
            if not target.is_file():
                errors.append(f"Broken L2/script link in {sfile}: {rel} -> {target}")

    # 6. Deterministic routing fixtures
    if len(skill_descs) == len(ACTIVE_L1_SKILLS):
        for prompt, expected in ROUTING_FIXTURES:
            got = _route_prompt(prompt, skill_descs)
            if got != expected:
                errors.append(f"Routing mismatch for {prompt!r}: expected {expected}, got {got}")

    return errors


def load_installed_descriptions(skills_root: Path) -> dict[str, str]:
    """Every installed skill the live router can see, not only the active L1 set."""
    descs: dict[str, str] = {}
    roots = [skills_root]
    if skills_root == SKILLS_ROOT and SHARED_SKILLS_ROOT.is_dir():
        roots.append(SHARED_SKILLS_ROOT)
    for root in roots:
        if not root.is_dir():
            continue
        for sdir in sorted(p for p in root.iterdir() if (p / "SKILL.md").is_file()):
            if sdir.name not in descs:
                meta, _ = _parse_frontmatter(sdir / "SKILL.md")
                descs[sdir.name] = meta.get("description", "")
    return descs


def neighbor_warnings(descs: dict[str, str]) -> list[str]:
    warnings: list[str] = []
    for cluster in NEIGHBOR_CLUSTERS:
        present = [n for n in cluster if n in descs]
        for i, a in enumerate(present):
            for b in present[i + 1 :]:
                neg_a, neg_b = _split_pos_neg(descs[a])[1], _split_pos_neg(descs[b])[1]
                if b not in neg_a and a not in neg_b:
                    warnings.append(f"Neighbours {a} <-> {b}: neither negative clause names the other")
    return warnings


def full_set_fixture_warnings(descs: dict[str, str]) -> list[str]:
    """Re-run the fixtures against all installed skills; the 6-skill check hides neighbour collisions."""
    out = []
    for prompt, expected in ROUTING_FIXTURES:
        got = _route_prompt(prompt, descs)
        if got != expected:
            out.append(f"Full-set routing for {prompt!r}: expected {expected}, got {got}")
    return out


def check_mirror(repo_skills: Path, skills_root: Path) -> tuple[list[str], list[str]]:
    """Repo copies must match the installed copies byte-for-byte, modulo line endings."""
    errors: list[str] = []
    infos: list[str] = []

    def _is_cache(p: Path, base: Path) -> bool:
        return p.suffix == ".pyc" or any(part in CACHE_NAMES for part in p.relative_to(base).parts)

    for sdir in sorted(p for p in repo_skills.iterdir() if (p / "SKILL.md").is_file()):
        inst = skills_root / sdir.name
        if not inst.is_dir():
            errors.append(f"Mirrored skill not installed: {sdir.name}")
            continue
        for f in sorted(sdir.rglob("*")):
            if not f.is_file() or _is_cache(f, sdir):
                continue
            rel = f.relative_to(sdir).as_posix()
            g = inst / rel
            if not g.is_file():
                errors.append(f"Repo file missing from install: {sdir.name}/{rel}")
            elif f.read_bytes().replace(b"\r\n", b"\n") != g.read_bytes().replace(b"\r\n", b"\n"):
                errors.append(f"Drift between repo and install: {sdir.name}/{rel}")
        extra = [
            g for g in inst.rglob("*")
            if g.is_file() and not _is_cache(g, inst) and not (sdir / g.relative_to(inst)).exists()
        ]
        if extra:
            infos.append(f"{sdir.name}: {len(extra)} install-only files are not mirrored in the repo")
        residue = sorted({
            g.relative_to(inst).as_posix() for g in inst.rglob("*")
            if (g.is_dir() and g.name in CACHE_NAMES) or g.suffix == ".pyc"
        })
        if residue:
            errors.append(f"Cache residue in installed skill {sdir.name}: {residue[:3]}")
    return errors, infos


# Release hygiene adapted from CCFA-Skills (ccf-common/scripts/check_path_privacy.py and
# check_markdown_links.py, MIT). Home-dir names are split so this file does not match itself.
_WIN_HOME, _NIX_HOME = "Us" + "ers", "ho" + "me"
PRIVACY_PATTERNS = (
    ("windows-user-home", re.compile(rf"[A-Za-z]:[\\/]+{_WIN_HOME}[\\/]+[^\\/\s\"'<>`]+", re.IGNORECASE)),
    ("macos-user-home", re.compile(rf"/{_WIN_HOME}/[^/\s\"'<>`]+/")),
    ("linux-user-home", re.compile(rf"/{_NIX_HOME}/[^/\s\"'<>`]+/")),
)
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".7z", ".exe", ".dll", ".pyc"}
_MD_LINK = re.compile(r"\]\(([^)\s]+)\)")
_FENCE = re.compile(r"```.*?```", re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")


def _publishable_files(repo: Path) -> list[Path]:
    """Tracked plus non-ignored untracked files: what a push would publish."""
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True, check=True,
    ).stdout
    return [repo / os.fsdecode(n) for n in sorted(set(out.split(b"\x00"))) if n]


def check_path_privacy(repo: Path) -> list[str]:
    errors = []
    for f in _publishable_files(repo):
        if f.suffix.lower() in BINARY_SUFFIXES or not f.is_file():
            continue
        data = f.read_bytes()
        if b"\x00" in data:
            continue
        for lineno, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            for label, pat in PRIVACY_PATTERNS:
                if pat.search(line):
                    errors.append(f"Local path leak ({label}) in {f.relative_to(repo).as_posix()}:{lineno}")
    return errors


def _github_slug(heading: str) -> str:
    h = re.sub(r"`([^`]*)`", r"\1", heading)
    h = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", h)
    h = re.sub(r"[^\w\u4e00-\u9fff\s-]", "", h.strip().lower())
    return re.sub(r"\s+", "-", h)


def _heading_slugs(md_path: Path) -> set[str]:
    txt = _FENCE.sub("", md_path.read_text(encoding="utf-8-sig", errors="replace"))
    return {_github_slug(m.group(1)) for m in re.finditer(r"^#{1,6}\s+(.+?)\s*$", txt, flags=re.M)}


def check_trigger_non_collisions(repo_skills: Path) -> list[str]:
    """Verify repo skills/*/triggers.json satisfy cross-skill non-collision fixtures."""
    import json

    triggers: dict[str, dict] = {}
    for name in REPO_SKILLS:
        trig = repo_skills / name / "triggers.json"
        if not trig.is_file():
            return []  # synthetic single-skill fixture dirs skip full-repo trigger matrix
        triggers[name] = json.loads(trig.read_text(encoding="utf-8-sig"))

    import skill_router as _sr

    errors: list[str] = []
    for prompt, required, forbidden in TRIGGER_NON_COLLISION_FIXTURES:
        fired: set[str] = set()
        for name, cfg in triggers.items():
            if _sr.match_trigger_patterns(cfg.get("exclude", []), prompt):
                continue
            if _sr.match_trigger_patterns(cfg.get("keywords", []), prompt) or _sr.match_trigger_patterns(cfg.get("paths", []), prompt):
                fired.add(name)
        missing = [s for s in required if s not in fired]
        collided = [s for s in forbidden if s in fired]
        if missing or collided:
            errors.append(
                f"Trigger collision for {prompt!r}: fired={sorted(fired)}, missing={missing}, forbidden={collided}"
            )
    return errors


MAX_MUST_READ_FILES = 2
SUBROUTE_REQUIRED_KEYS = ("id", "label", "keywords", "ref", "then")


def validate_trigger_subroutes(sdir: Path, trig: Path, cfg: dict) -> list[str]:
    """Validate optional declarative subroutes entries in triggers.json."""
    raw = cfg.get("subroutes")
    if raw is None:
        return []
    if not isinstance(raw, list):
        return [f"Invalid subroutes (expected list) in {trig}"]

    errors: list[str] = []
    seen_ids: set[str] = set()
    slug_cache: dict[Path, set[str]] = {}
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            errors.append(f"Invalid subroute[{idx}] (expected object) in {trig}")
            continue
        sid = entry.get("id")
        tag = sid if isinstance(sid, str) and sid.strip() else f"#{idx}"
        missing = [k for k in SUBROUTE_REQUIRED_KEYS if k not in entry]
        if missing:
            errors.append(f"Subroute {tag} in {trig} missing required keys: {', '.join(missing)}")
        for key in ("id", "label", "ref", "then"):
            if key in entry and (not isinstance(entry[key], str) or not entry[key].strip()):
                errors.append(f"Subroute {tag} in {trig} has invalid {key} (expected non-empty string)")
        if isinstance(sid, str) and sid.strip():
            if sid in seen_ids:
                errors.append(f"Duplicate subroute id {sid!r} in {trig}")
            seen_ids.add(sid)

        state_trigger = entry.get("state_trigger")
        if state_trigger is not None and (not isinstance(state_trigger, str) or not state_trigger.strip()):
            errors.append(f"Subroute {tag} in {trig} has invalid state_trigger (expected non-empty string)")
        cooldown = entry.get("cooldown_turns")
        if cooldown is not None and (isinstance(cooldown, bool) or not isinstance(cooldown, int) or cooldown < 0):
            errors.append(f"Subroute {tag} in {trig} has invalid cooldown_turns: {cooldown!r}")
        req_skill = entry.get("require_skill")
        if req_skill is not None and not isinstance(req_skill, bool):
            errors.append(f"Subroute {tag} in {trig} has invalid require_skill (expected bool)")
        sub_excl = entry.get("exclude")
        if sub_excl is not None:
            if not isinstance(sub_excl, list):
                errors.append(f"Subroute {tag} in {trig} has invalid exclude (expected list)")
            else:
                for pat in sub_excl:
                    if not isinstance(pat, str) or not pat.strip():
                        errors.append(f"Subroute {tag} in {trig} has empty/non-string exclude regex: {pat!r}")
                        continue
                    try:
                        re.compile(pat, re.I)
                    except re.error as exc:
                        errors.append(f"Subroute {tag} in {trig} has invalid exclude regex {pat!r}: {exc}")

        if "keywords" in entry:
            kws = entry["keywords"]
            if not isinstance(kws, list):
                errors.append(f"Subroute {tag} in {trig} has invalid keywords (expected list)")
            else:
                if not kws and not (isinstance(state_trigger, str) and state_trigger.strip()):
                    errors.append(f"Subroute {tag} in {trig} has empty keywords without state_trigger")
                for pat in kws:
                    if not isinstance(pat, str) or not pat.strip():
                        errors.append(f"Subroute {tag} in {trig} has empty/non-string keyword regex: {pat!r}")
                        continue
                    try:
                        re.compile(pat, re.I)
                    except re.error as exc:
                        errors.append(f"Subroute {tag} in {trig} has invalid regex {pat!r}: {exc}")

        ref = entry.get("ref")
        if isinstance(ref, str) and ref.strip():
            rel_target, sep, frag = ref.partition("#")
            target = (sdir / rel_target) if rel_target else None
            if target is None or not target.is_file():
                errors.append(f"Missing subroute ref target in {trig} ({tag}): {ref}")
            elif sep:
                if not frag.strip():
                    errors.append(f"Empty subroute anchor in {trig} ({tag}): {ref}")
                elif target.suffix.lower() == ".md":
                    rpath = target.resolve()
                    if rpath not in slug_cache:
                        slug_cache[rpath] = _heading_slugs(rpath)
                    if frag.lower() not in slug_cache[rpath]:
                        errors.append(f"Broken subroute anchor in {trig} ({tag}): {ref}")
    return errors


def check_repo_skill_contracts(repo_skills: Path, repo_root: Path) -> list[str]:
    """Verify repo-local AGENTS.md/SKILL.md line budgets, frontmatter, nested SKILL.md, must_read, and subroutes."""
    import json

    errors: list[str] = []
    agents_md = repo_root / "AGENTS.md"
    if agents_md.is_file():
        n = len(agents_md.read_text(encoding="utf-8-sig").splitlines())
        if n > 60:
            errors.append(f"Line budget exceeded for {agents_md}: {n} > 60")
    if not repo_skills.is_dir():
        return errors
    for sdir in sorted(p for p in repo_skills.iterdir() if (p / "SKILL.md").is_file()):
        sfile = sdir / "SKILL.md"
        n = len(sfile.read_text(encoding="utf-8-sig").splitlines())
        if n > 80:
            errors.append(f"Line budget exceeded for {sfile}: {n} > 80")
        meta, _ = _parse_frontmatter(sfile)
        if not meta.get("name"):
            errors.append(f"Missing YAML name in {sfile}")
        desc = meta.get("description", "")
        if not desc:
            errors.append(f"Missing YAML description in {sfile}")
        elif not any(tok in desc for tok in NEG_TRIGGER_MARKERS):
            errors.append(f"Missing negative trigger marker in {sfile} description")
        ref_dir = sdir / "references"
        if ref_dir.is_dir():
            nested = list(ref_dir.rglob("SKILL.md"))
            if nested:
                errors.append(f"Nested SKILL.md found under {ref_dir}: {nested}")
        trig = sdir / "triggers.json"
        if trig.is_file():
            cfg = json.loads(trig.read_text(encoding="utf-8-sig"))
            must_read = cfg.get("must_read", [])
            if not isinstance(must_read, list):
                errors.append(f"Invalid must_read (expected list) in {trig}")
            else:
                if len(must_read) > MAX_MUST_READ_FILES:
                    errors.append(
                        f"must_read file budget exceeded in {trig}: {len(must_read)} > {MAX_MUST_READ_FILES}"
                    )
                for rel in must_read:
                    if not isinstance(rel, str) or not (sdir / rel).is_file():
                        errors.append(f"Missing must_read target in {trig}: {rel}")
            errors += validate_trigger_subroutes(sdir, trig, cfg)
    errors += check_trigger_non_collisions(repo_skills)
    return errors


def check_markdown_links(root: Path) -> tuple[list[str], list[str]]:
    """Relative Markdown links and #heading-slug anchors under ``root`` must resolve.
    Inside a folder with VENDORED.md, links to upstream files not vendored are reported as INFO."""
    errors: list[str] = []
    vendored: dict[str, int] = {}
    slug_cache: dict[Path, set[str]] = {}
    for md in sorted(root.rglob("*.md")):
        if any(part in CACHE_NAMES or part == "papers" for part in md.relative_to(root).parts):
            continue  # papers/ holds extracted third-party text, not maintained docs
        text = md.read_text(encoding="utf-8-sig", errors="replace")
        text = _INLINE_CODE.sub("", _FENCE.sub("", text))
        owner = next((d for d in md.parents if (d == root or root in d.parents) and (d / "VENDORED.md").is_file()), None)
        for raw_target in _MD_LINK.findall(text):
            target, sep, frag = raw_target.partition("#")
            if re.match(r"^[A-Za-z][\w+.-]*:", raw_target) or raw_target.startswith(("<", "/")):
                continue
            if not target and sep and frag:
                resolved = md
            else:
                if not target or ("/" not in target and "." not in target):
                    continue  # template placeholders such as [text](url)
                resolved = md.parent / target
            if not resolved.exists():
                if owner is not None:
                    key = owner.relative_to(root).as_posix()
                    vendored[key] = vendored.get(key, 0) + 1
                else:
                    errors.append(f"Broken link in {md.relative_to(root).as_posix()}: {target}")
                continue
            if frag and resolved.is_file() and resolved.suffix.lower() == ".md" and owner is None:
                rpath = resolved.resolve()
                if rpath not in slug_cache:
                    slug_cache[rpath] = _heading_slugs(rpath)
                if frag.lower() not in slug_cache[rpath]:
                    errors.append(f"Broken anchor in {md.relative_to(root).as_posix()}: {raw_target}")
    infos = [f"{k}: {v} links to upstream files not vendored (see VENDORED.md)" for k, v in sorted(vendored.items())]
    return errors, infos


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skills-root", type=Path, default=SKILLS_ROOT)
    ap.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Project root that holds AGENTS.md.")
    ap.add_argument(
        "--mirror",
        default=str(Path(__file__).resolve().parents[1] / "skills"),
        help="Repo skills dir to diff against the install; pass '' to skip.",
    )
    ap.add_argument("--strict-neighbors", action="store_true", help="Fail on neighbour and full-set warnings.")
    ap.add_argument(
        "--source-repo",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="RDS source repository root whose `commands/*.md` contract is validated.",
    )
    ap.add_argument(
        "--repo-only",
        action="store_true",
        help="CI mode: only link and path-privacy checks on this repo; needs no installed skills.",
    )
    args = ap.parse_args(argv)

    this_repo = Path(__file__).resolve().parents[1]
    errors: list[str] = []
    infos: list[str] = []
    scripts_dir = str(this_repo / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import rds_commands

    errors += rds_commands.validate_commands(args.source_repo)
    if args.mirror and Path(args.mirror).is_dir():
        l_err, l_info = check_markdown_links(Path(args.mirror))
        errors += l_err
        infos += l_info
        errors += check_repo_skill_contracts(Path(args.mirror), args.repo_root)
        if (this_repo / ".git").exists():
            errors += check_path_privacy(this_repo)  # only where a skills repo is published
    if args.repo_only:
        for line in infos:
            print(f"INFO {line}")
        for e in errors:
            print(f"  - {e}")
        print("REPO CHECK FAILED" if errors else "REPO CHECK PASS: links resolve, no local home paths.")
        return 1 if errors else 0

    errors += run_checks(args.skills_root, args.repo_root)
    if args.mirror and Path(args.mirror).is_dir():
        m_err, m_info = check_mirror(Path(args.mirror), args.skills_root)
        errors += m_err
        infos += m_info
    descs = load_installed_descriptions(args.skills_root) if args.skills_root.is_dir() else {}
    warnings = neighbor_warnings(descs) + full_set_fixture_warnings(descs)

    for line in infos:
        print(f"INFO {line}")
    for w in warnings:
        print(f"WARN {w}")
    if args.strict_neighbors:
        errors += warnings
    if errors:
        print(f"ROUTING CHECK FAILED ({len(errors)} errors):")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(
        f"ROUTING CHECK PASS: {len(ACTIVE_L1_SKILLS)} active L1 skills, {RETIRED_COUNT} retired absent, "
        f"{len(ROUTING_FIXTURES)} fixtures matched, {len(descs)} installed skills scanned, {len(warnings)} warnings."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
