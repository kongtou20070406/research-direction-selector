"""Behavioral revision trajectory monitor, lab-report register diagnostics, and polish-stage diff guard (`rds.doc.audit_behavior`).

Zero LLM tokens. Unifies:
  1. Paragraph-level revision trajectory tracking (`BEHAV-LOSSY-SQUEEZE`, `BEHAV-PATCH-STACKING`,
     `BEHAV-REBUTTAL-BLEED`, `BEHAV-REVISION-CHURN`, `BEHAV-SENTENCE-DELETED`), lab-report register
     detection (`LAB-REPORT-REGISTER`), and L5->L1 prose experience telemetry (`audit_prose_experience`).
  2. Stage-separated polish diff guard (`science|story|language|visual`) preventing silent fact, table,
     math, citation, or Page-1 creep drift (`compare_texts`, `compare_git_ref`, `save_polish_snapshot`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.doc.audit_prefix as audit_prefix
import rds.doc.audit_theory as audit_theory
import rds.doc.tex_parse as tex_parse
import rds.kernel.fs as kfs

_PR = tex_parse.load_doc_data("prose_rules")
_TERM = tex_parse.load_doc_data("terminology")
_BR = _PR["behavior_register"]
_BRP = _BR["patterns"]

_raw_psp = _BR["page_squeeze_priority"]
PAGE_SQUEEZE_PRIORITY: str = "".join(_raw_psp) if isinstance(_raw_psp, list) else str(_raw_psp)
MAX_TRAJECTORY_SNAPSHOTS: int = int(_BR.get("max_trajectory_snapshots") or 16)
STAGES: tuple[str, ...] = ("science", "story", "language", "visual")

_GENERIC_CLOSURE_STOP: frozenset[str] = frozenset(_TERM["generic_closure_stop"])
_DOMAIN_NOMINAL_EXEMPT: frozenset[str] = frozenset(_TERM["domain_nominal_exempt"])

# ── Behavior & Experience Regexes ────────────────────────────────────────────

_APPENDIX_RE = re.compile(r"(?<!\\)(?:\\appendix\b|\\begin\{appendices\}|\\section\*?\{Appendix)", re.I)
_SEC_HEAD_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_ABS_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S)
_FLOAT_RE = re.compile(r"\\begin\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}.*?\\end\{(?:table|figure|algorithm|algorithmic|verbatim|lstlisting|minted)\*?\}", re.S)
_TAB_RE = re.compile(r"\\begin\{(?:tabular\*?|tabularx|tabulary|longtable)\}.*?\\end\{(?:tabular\*?|tabularx|tabulary|longtable)\}", re.S)
_DISP_MATH_RE = re.compile(r"\\begin\{(equation\*?|align\*?|gather\*?|multline\*?|flalign\*?|eqnarray\*?)\}.*?\\end\{\1\}|(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|\$\$[\s\S]*?\$\$", re.S)
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)([^$\n]{1,120})(?<!\\)\$")
_BENIGN_MATH_RE = re.compile(r"^\s*(?:\d+\s*\\times\s*\d+|\d+(?:\.\d+)?\s*(?:\\times|%|\\\%))\s*$")
_PAREN_RE = re.compile(r"\(([^()]{18,})\)")
_BENIGN_PAREN_RE = re.compile(r"^(?:e\.g\.|i\.e\.|see\b|cf\.|Fig(?:ure)?\.?|Tab(?:le)?\.?|Sec(?:tion)?\.?|Eq\.?|Appendix\b|seq\.\s*length\b)", re.I)
_BIGO_RE = re.compile(r"(?<!\\)\$[^$\n]{0,24}(?:\\mathcal\{O\}|(?<![A-Za-z\\])O)\s*\(([^()$\n]{1,40})\)[^$\n]{0,24}(?<!\\)\$|\\mathcal\{O\}\s*\(([^()\n]{1,36})\)|\bO\s*\(([A-Za-z][^()\n]{0,28})\)")
_BIGO_CMD_RE = re.compile(r"\\(?:text|mathrm|mathit|mathsf|mathbf)\{[^}]*\}|\\[A-Za-z]+")
_IMPLICIT_LEN_RE = re.compile(r"\b(?:sequence|input|context|token|pixel|image|spatial|patch|sample|layer|node|edge|length|size)s?\b", re.I)
_SYM_DEF_RE = re.compile(r"\b(?:into|with|over|using|of|across|to|as|where|denote[sd]?|let|set|choose|number\s+of|length|size|width|depth|dimension|count|steps?|chunks?|regions?|blocks?|heads?|layers?|tokens?|patches?|cells?)\s+\$?([A-Za-z])\$?(?:\s*(?:=|coarse|spatial|local|global|hidden|inner|outer|distinct|random|regions?|chunks?|blocks?|steps?|layers?|heads?|tokens?|dimensions?|units?|bins?|groups?|patches?|cells?|clusters?|buckets?|windows?|is\b|are\b|be\b|denotes?\b|represents?\b))", re.I)
_SYM_DEF_POST_RE = re.compile(r"\$?([A-Za-z])\$?\s+(?:coarse|spatial|local|global|distinct|hidden)?\s*(?:regions?|chunks?|blocks?|steps?|layers?|heads?|tokens?|dimensions?|units?|bins?|groups?|patches?|cells?|clusters?|buckets?|windows?)\b", re.I)
_MULTISTEP_DEF_RE = re.compile(r"\b(?:multi-?step|iterative(?:ly)?|recurrent(?:ly)?|sequence\s+of\b[^.]{0,70}\b(?:updates?|steps?|iterations?)|(?:few|several|multiple|repeated)\s+(?:local\s+|synchronous\s+)?(?:updates?|steps?|iterations?)|\$?[KT]\$?\s+(?:local\s+|synchronous\s+)?(?:updates?|steps?|iterations?))\b", re.I)
_FINAL_STEP_DEP_RE = re.compile(r"\b(?:before\s+the\s+final\s+(?:step|update|iteration)|at\s+the\s+final\s+step|prior\s+to\s+the\s+last\s+step)\b", re.I)
_REBUTTAL_BLEED_RE = re.compile(_BRP["rebuttal_bleed"], re.I)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]{1,}")
_STAT_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+±]?\d+(?:\.\d+)?(?:\s*(?:\\%|%|pp|x|×|ms|GiB|MiB|GB|MB))?(?![A-Za-z0-9_.])")
_BENIGN_NUM_RE = re.compile(r"\b(?:19|20)\d{2}\b|\b(?:Table|Tab\.|Figure|Fig\.|Section|Sec\.|Appendix|Eq\.|Insight|Remark|Stage|Step)\s*[~.\-]?\s*\d+(?:\.\d+)*\b|\b[A-Za-z][A-Za-z0-9]*[-_]\d+[A-Za-z]?\b|\b[1234]D\b|\b(?:FP|BF|INT)\d+\b|\b\d+[MBLK]\b", re.I)
_LOG_OPENER_RE = re.compile(_BRP["log_opener"], re.I)
_AUDIT_CONFIG_DUMP_RE = re.compile(_BRP["audit_config_dump"], re.I)
_SD_CI_CHAIN_RE = re.compile(r"\(\s*(?:SD|std|min|max|95\s*(?:\\%|%)\s*CI|p\s*[<>=])\s*[^()]{2,50}\)", re.I)
_ACHIEVES_RECITE_RE = re.compile(_BRP["achieves_recite"], re.I)
_RUBBER_STAMP_RE = re.compile(_BRP["rubber_stamp"], re.I)
_INQUIRY_VOICE_RE = re.compile(_BRP["inquiry_voice"], re.I)
_SENT_TOK_RE = re.compile(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)*")
_ABBREV_DOT_RE = re.compile(r"\b(?:et\s+al|Fig|Figs|Tab|Sec|Secs|Eq|Eqs|Ref|Refs|vs|cf|etc|No|Vol|pp|seq|resp|approx|Dr|Prof)\.", re.I)
_ACRONYM_ENTITY_RE = re.compile(r"\b(?:[A-Z]{2,}[A-Za-z0-9-]*|[A-Z][a-z]+[A-Z][A-Za-z0-9-]*)\b")
_FUTURE_OUTLOOK_RE = re.compile(_BRP["future_outlook"], re.I)
_PURE_FLUFF_CLOSURE_RE = re.compile(_BRP["pure_fluff_closure"], re.I)
_HOLLOW_CLOSURE_RE = re.compile(_BRP["hollow_closure"], re.I)
_FORMULAIC_OPENER_RE = re.compile(_BRP["formulaic_opener"], re.I)
_BARE_DEMON_OPENER_RE = re.compile(_BRP["bare_demon_opener"], re.I)
_PARTICIPIAL_TAIL_RE = re.compile(_BRP["participial_tail"], re.I)
_NOMINAL_RE = re.compile(r"\b([A-Za-z]{6,}(?:tion|tions|ment|ments|ity|ities|ness))\b", re.I)
_PASSIVE_WEAK_RE = re.compile(_BRP["passive_weak"], re.I)

# ── Polish-Diff Regexes ──────────────────────────────────────────────────────

_FILE_BOUNDARY = "\n% --- RDS_FILE_BOUNDARY ---\n"
_MATH_ENV_RE = re.compile(r"\\begin\{(equation\*?|align\*?|gather\*?|multline\*?|flalign\*?|eqnarray\*?)\}(.*?)\\end\{\1\}", re.S)
_BRACKET_MATH_RE = re.compile(r"(?<!\\)\\\[(.*?)(?<!\\)\\\]", re.S)
_TAB_ENV_CAP_RE = re.compile(r"\\begin\{(tabular\*?|tabularx|tabulary|longtable)\}(.*?)\\end\{\1\}", re.S)
_RULE_ONLY_RE = re.compile(r"^(?:\\[a-z]*rule(?:\[[^\]]*\])?(?:\([^)]*\))?(?:\{[^}]*\})?|\\hline|\\cline\{[^}]*\}|\s)*$")
_LAYOUT_CMD_RE = re.compile(
    r"\\(?:vspace|hspace|vskip|hskip|linespread|arraystretch|scalebox)\*?(?:\[[^\]]*\])?\{[^{}]*\}"
    r"|\\(?:setlength|addtolength|resizebox|fontsize)\{[^{}]*\}\{[^{}]*\}"
    r"|\\renewcommand\*?\{\\arraystretch\}\{[^{}]*\}|\\includegraphics(?:\[[^\]]*\])*\{[^{}]*\}"
    r"|\\(?:tabcolsep|columnsep|textfloatsep|abovecaptionskip|belowcaptionskip)\s*=?\s*[-+]?\d*(?:\.\d+)?\s*(?:pt|em|ex|cm|mm|in)\b", re.I,
)
_TEX_DIM_RE = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d+(?:\.\d+)?\s*(?:pt|bp|pc|dd|cc|sp|em|ex|cm|mm|in|\\linewidth|\\textwidth|\\columnwidth|\\baselineskip)\b", re.I)
_NON_STAT_DESIG_RE = re.compile(r"\b(?:Top-[15]|[1234]PL|v[0-9]+(?:\.[0-9]+)?|fp(?:8|16|32|64)|bf16|int[48]|float(?:16|32|64)|2D|3D|16-?D|GPT-?[0-9a-zA-Z.]+|Llama-?[0-9.]+|Qwen[0-9.]*|ResNet-?\d+|CIFAR-?\d+|A100|H100|L4|T4|RTX\s*\d+|Stage\s*[0-9]+|Phase\s*[0-9]+|Table\s*\d+|Fig(?:ure)?\.?\s*\d+|Eq\.?\s*\(?\d+\)?|Sec(?:tion)?\.?\s*\d+(?:\.\d+)*|§\s*\d+(?:\.\d+)*)\b", re.I)
_PD_STAT_NUM_RE = re.compile(r"(?<![A-Za-z0-9_\\\-])[+\-\u2212]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s*\\%|%)?|(?<![A-Za-z0-9_\\\-])[+\-\u2212]?\.\d+(?:\s*\\%|%)?")
_NUM_RANGE_SEP_RE = re.compile(r"(?<=\d)\s*(?:--+|[\u2013\u2014])\s*(?=\d)")
_HEDGE_EN_RE = re.compile(r"\b(?:caveat|to\s+some\s+extent|to\s+a\s+limited\s+extent|within\s+the\s+scope\s+of\s+(?:this|our)|in\s+our\s+(?:tested|experimental)\s+setting|we\s+(?:acknowledge|caution|do\s+not\s+claim)\b|it\s+should\s+be\s+noted\s+that|may\s+not\s+(?:generali[sz]e|hold|transfer)|this\s+does\s+not\s+(?:imply|establish)|for\s+all\s+uniformly\s+Lipschitz|or\s+more\s+generally|under\s+the\s+regularity\s+condition)\b", re.I)
_HEDGE_ZH_RE = re.compile(r"尽管如此|虽然如此|仅在本文(?:设置|实验)下|并不声称|我们不声称|需要指出的是|可能无法泛化|在一定程度上|仅作为初步探索")
_LIMITATIONS_SEC_RE = re.compile(r"\\(?:sub)?section\*?\{[^}]*(?:Limitations?|局限性?)[^}]*\}(.*?)(?=\\(?:section|appendix|bibliography|end\{document\})\b|\Z)", re.S | re.I)
_MAX_PAIR_POOL = 200


# ── Part 1: Behavior Trajectory, Register & Prose Experience ─────────────────

def _plain_prose(tex: str) -> str:
    s = _TAB_RE.sub(" ", _FLOAT_RE.sub(" ", _DISP_MATH_RE.sub(" ", tex)))
    s = re.sub(r"\\(?:cite[a-z]*|ref|cref|Cref|autoref|eqref|label|url|href)\*?(?:\[[^\]]*\])*\{[^}]*\}", " ", s)
    s = re.sub(r"\\(?:textbf|textit|emph|texttt|mathrm|text|textsc)\{([^{}]*)\}", r"\1", s)
    return re.sub(r"\s+", " ", re.sub(r"[{}$~]", " ", re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", s))).strip()


def _classify_section(title: str) -> str:
    low = (title or "").strip().lower()
    for role, keys in (("intro", ("intro", "overview", "引言", "导言")), ("method", ("method", "approach", "model", "architecture", "prelim", "design", "方法")),
                       ("experiments", ("experiment", "evaluation", "result", "empirical", "benchmark", "ablation", "实验")), ("conclusion", ("conclu", "limit", "discuss", "总结", "结论"))):
        if any(k in low for k in keys):
            return role
    return "other"


def _extract_def_dep_symbols(raw_para: str) -> tuple[list[str], list[str]]:
    defs = {m.group(1) for pat in (_SYM_DEF_RE, _SYM_DEF_POST_RE) for m in pat.finditer(raw_para) if m.group(1) not in ("a", "A", "I")}
    deps: set[str] = set()
    for m in _BIGO_RE.finditer(raw_para):
        inner = _BIGO_CMD_RE.sub(" ", m.group(1) or m.group(2) or m.group(3) or "")
        win = raw_para[max(0, m.start() - 120) : m.end() + 90]
        for v in re.findall(r"(?<![A-Za-z])([A-Za-z])(?![A-Za-z])", inner):
            if v not in ("a", "I", "e", "i", "o", "O") and not (v in ("n", "N", "L") and _IMPLICIT_LEN_RE.search(win)):
                deps.add(v)
    return sorted(defs), sorted(deps)


def _extract_raw_paragraphs(raw_tex: str) -> list[tuple[str, str, int, str]]:
    clean = tex_parse.strip_tex_comments(raw_tex or "")
    if "\\begin{document}" in clean:
        clean = clean.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    main = clean[: app_m.start()] if (app_m := _APPENDIX_RE.search(clean)) else clean
    out: list[tuple[str, str, int, str]] = []
    if abs_m := _ABS_RE.search(main):
        for i, rp in enumerate(re.split(r"\n\s*\n", abs_m.group(1).strip()), 1):
            if len(rp := rp.strip()) >= 35:
                out.append((f"abstract:P{i}", "abstract", i, rp))
    secs = list(_SEC_HEAD_RE.finditer(main))
    if not secs:
        for i, rp in enumerate(re.split(r"\n\s*\n", _FLOAT_RE.sub("\n\n", _ABS_RE.sub(" ", main))), 1):
            if len(rp := rp.strip()) >= 35 and not rp.startswith("\\begin{"):
                out.append((f"other:P{i}", "other", i, rp))
        return out
    role_counts: dict[str, int] = {}
    for s_idx, sm in enumerate(secs):
        sec_role = _classify_section(sm.group(1))
        role_counts[sec_role] = role_counts.get(sec_role, 0) + 1
        sec_id = sec_role if role_counts[sec_role] == 1 else f"{sec_role}_{role_counts[sec_role]}"
        end = secs[s_idx + 1].start() if s_idx + 1 < len(secs) else len(main)
        chunk = re.sub(r"\\(?:sub)*section\*?(?:\[[^\]]*\])?\{[^}]*\}", "\n\n", _FLOAT_RE.sub("\n\n", _TAB_RE.sub("\n\n", main[sm.end() : end])))
        p_idx = 0
        for rp in re.split(r"\n\s*\n", chunk):
            if len(rp := rp.strip()) >= 35 and not rp.startswith("\\begin{"):
                p_idx += 1
                out.append((f"{sec_id}:P{p_idx}", sec_role, p_idx, rp))
    return out


def extract_manuscript_paragraphs(raw_tex: str) -> list[dict[str, Any]]:
    """Extract ordered main-body paragraphs with section roles and causal symbol footprints."""
    out: list[dict[str, Any]] = []
    for pid, sec, idx, raw_p in _extract_raw_paragraphs(raw_tex):
        plain = _plain_prose(raw_p)
        words_list = _WORD_RE.findall(plain)
        m_cnt = sum(1 for m in _INLINE_MATH_RE.finditer(raw_p) if not _BENIGN_MATH_RE.fullmatch(m.group(1)))
        p_no_ref = re.sub(r"\\(?:ref|cref|Cref|autoref|eqref|cite[a-z]*)\{[^}]+\}", "REF", raw_p)
        parens = [m.group(1).strip() for m in _PAREN_RE.finditer(p_no_ref) if not _BENIGN_PAREN_RE.search(m.group(1).strip())]
        defs, deps = _extract_def_dep_symbols(raw_p)
        out.append({
            "pid": pid, "section": sec, "index": idx, "words": len(words_list), "math_spans": m_cnt, "parens": len(parens),
            "rebuttal_hits": sorted({m.group(0).lower() for m in _REBUTTAL_BLEED_RE.finditer(raw_p)}),
            "def_symbols": defs, "dep_symbols": deps,
            "has_multistep_def": bool(_MULTISTEP_DEF_RE.search(raw_p) or _MULTISTEP_DEF_RE.search(plain)),
            "has_final_step_dep": bool(_FINAL_STEP_DEP_RE.search(plain)),
            "tokens": sorted({w.lower() for w in words_list if len(w) >= 4})[:60],
            "preview": plain[:110], "sha": hashlib.sha256(plain.encode("utf-8")).hexdigest()[:12],
        })
    return out


def check_lab_report_register(raw_tex: str, *, rel: str = "main.tex") -> list[dict[str, Any]]:
    """0-token detector for experiment-log / benchmark-dump prose (0% FP on classics & exemplars)."""
    paras = extract_manuscript_paragraphs(raw_tex)
    if not paras:
        return []
    eval_pool = [p for p in paras if p["section"] == "experiments"] or paras
    clean = tex_parse.strip_tex_comments(raw_tex or "")
    if "\\begin{document}" in clean:
        clean = clean.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    main = clean[: app_m.start()] if (app_m := _APPENDIX_RE.search(clean)) else clean
    prose_all = _plain_prose(main)
    log_openers = [p["pid"] for p in eval_pool if _LOG_OPENER_RE.search(p["preview"])]
    audit_hits = sorted({m.group(0) for m in _AUDIT_CONFIG_DUMP_RE.finditer(_TAB_RE.sub(" ", _FLOAT_RE.sub(" ", main)))})
    sd_ci_hits, ach_hits, stamp_hits = _SD_CI_CHAIN_RE.findall(prose_all), _ACHIEVES_RECITE_RE.findall(prose_all), _RUBBER_STAMP_RE.findall(prose_all)
    n_words = max(1, len(_WORD_RE.findall(prose_all)))
    nums_per_100w = round(len(_STAT_NUM_RE.findall(_BENIGN_NUM_RE.sub(" ", prose_all))) * 100.0 / n_words, 1)
    inquiry_per_1k = round(len(_INQUIRY_VOICE_RE.findall(prose_all)) * 1000.0 / n_words, 1)
    signals: list[str] = []
    if len(log_openers) >= 2:
        signals.append(f"{len(log_openers)} chronological log openers ({', '.join(log_openers[:3])})")
    if len(audit_hits) >= 2:
        signals.append(f"engineering/audit config dumps in prose ({', '.join(audit_hits[:3])})")
    if (nums_per_100w >= 12.0 and (len(sd_ci_hits) >= 2 or len(ach_hits) >= 3)) or (nums_per_100w >= 9.0 and len(sd_ci_hits) >= 3 and len(ach_hits) >= 3):
        signals.append(f"metric-dump register ({nums_per_100w} nums/100w, {len(sd_ci_hits)} SD/CI parens, {len(ach_hits)} metric-recitation verbs)")
    if stamp_hits:
        signals.append("rubber-stamp lab-report sign-off cliche")
    if len(signals) < 2:
        return []
    return [{
        "code": "LAB-REPORT-REGISTER", "severity": "warning", "location": rel,
        "nums_per_100w": nums_per_100w, "inquiry_per_1k": inquiry_per_1k, "signals": signals,
        "message": f"LAB-REPORT-REGISTER {rel}: prose reads like an experiment/benchmark log ({'; '.join(signals)}). Lead each subsection with a scientific question or insight.",
    }]


def _split_sents(plain: str) -> list[str]:
    s = _ABBREV_DOT_RE.sub(lambda m: m.group(0)[:-1] + "\x00", re.sub(r"\bi\.e\.", "i\x00e\x00", re.sub(r"\be\.g\.", "e\x00g\x00", plain, flags=re.I), flags=re.I))
    return [p.replace("\x00", ".").strip() for p in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])", s) if len(_SENT_TOK_RE.findall(p)) >= 3]


def _concrete_entities(text: str) -> set[str]:
    ents = {m.group(0).lower() for m in _ACRONYM_ENTITY_RE.finditer(text)}
    for w in _SENT_TOK_RE.findall(text):
        low = w.lower()
        if any(ch.isdigit() for ch in low) or (len(low) >= 4 and low not in _GENERIC_CLOSURE_STOP):
            ents.add(low)
    return ents


def _is_domain_nominal(word: str) -> bool:
    low = word.lower()
    return low in _DOMAIN_NOMINAL_EXEMPT or (low.endswith("ies") and (low[:-3] + "y") in _DOMAIN_NOMINAL_EXEMPT) or (low.endswith("s") and low[:-1] in _DOMAIN_NOMINAL_EXEMPT)


def audit_prose_experience(raw_tex: str, *, rel: str = "main.tex") -> dict[str, Any]:
    """0-token formal L5->L1 prose style & reader-experience audit (always advisory; 0% FP on classics)."""
    raw_ps = _extract_raw_paragraphs(raw_tex)
    clean = tex_parse.strip_tex_comments(raw_tex or "")
    if "\\begin{document}" in clean:
        clean = clean.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    prose_all = _plain_prose(clean[: app_m.start()] if (app_m := _APPENDIX_RE.search(clean)) else clean)
    n_words = max(1, len(_WORD_RE.findall(prose_all)))
    nums_per_100w = round(len(_STAT_NUM_RE.findall(_BENIGN_NUM_RE.sub(" ", prose_all))) * 100.0 / n_words, 1)
    inquiry_per_1k = round(len(_INQUIRY_VOICE_RE.findall(prose_all)) * 1000.0 / n_words, 1)
    lab_hits = check_lab_report_register(raw_tex, rel=rel)
    all_lens: list[int] = []
    hollow_cnt = weak_bridge_cnt = flat_cnt = mono3_cnt = nom_pass_cnt = 0
    warnings, prescriptions = [], []

    for pid, sec, _idx, raw_p in raw_ps:
        plain = _plain_prose(raw_p)
        if not (sents := _split_sents(plain)):
            continue
        w_lens = [len(_SENT_TOK_RE.findall(s)) for s in sents]
        all_lens.extend(w_lens)
        if len(sents) >= 3 and _HOLLOW_CLOSURE_RE.search(sents[-1]):
            prior_ents, last_ents = _concrete_entities(" ".join(sents[:-1])), _concrete_entities(sents[-1])
            concrete_outlook = sec == "conclusion" and bool(_FUTURE_OUTLOOK_RE.search(sents[-1])) and not _PURE_FLUFF_CLOSURE_RE.search(sents[-1]) and len(last_ents) >= 3
            if not concrete_outlook and not (prior_ents & last_ents):
                hollow_cnt += 1
                warnings.append(f"EXP-HOLLOW-CLOSURE {pid}: closing sentence is generic commentary with 0 concrete entity overlap; end on a concrete finding or boundary.")
                prescriptions.append({"level": "L3", "pid": pid, "code": "EXP-HOLLOW-CLOSURE", "metric": "entity_overlap=0", "fix": "Replace generic sign-off with a concrete finding naming a paragraph entity."})
        if len(sents) >= 3:
            f_hits, d_hits = sum(1 for s in sents if _FORMULAIC_OPENER_RE.search(s)), sum(1 for s in sents[1:] if _BARE_DEMON_OPENER_RE.search(s))
            if f_hits + d_hits >= 2:
                weak_bridge_cnt += 1
                met = f"formulaic={f_hits},bare_demon={d_hits}"
                warnings.append(f"EXP-WEAK-BRIDGE {pid} ({met}): stacked connector or bare demonstrative openers blur cohesion.")
                prescriptions.append({"level": "L3", "pid": pid, "code": "EXP-WEAK-BRIDGE", "metric": met, "fix": "Anchor sentence openings on concrete domain nouns."})
        cur_run = max_run = 0
        for wl in w_lens:
            cur_run = cur_run + 1 if 20 <= wl <= 34 else 0
            max_run = max(max_run, cur_run)
        if max_run >= 3:
            mono3_cnt += 1
        crisp_p = sum(1 for wl in w_lens if wl <= 16)
        mu_p = sum(w_lens) / len(w_lens)
        std_p = math.sqrt(sum((wl - mu_p) ** 2 for wl in w_lens) / len(w_lens))
        tail_hits = sum(1 for s in sents if _PARTICIPIAL_TAIL_RE.search(s))
        if (len(w_lens) >= 4 and crisp_p == 0 and (std_p < 4.0 or (max_run >= 3 and std_p < 5.2))) or tail_hits >= 2:
            flat_cnt += 1
            met = f"crisp={crisp_p},std={std_p:.1f}w,run3={max_run},tails={tail_hits}"
            warnings.append(f"EXP-FLAT-CADENCE {pid} ({met}): uniform sentence cadence or repeated participial tails flatten emphasis.")
            prescriptions.append({"level": "L2", "pid": pid, "code": "EXP-FLAT-CADENCE", "metric": met, "fix": "Add a crisp <=16w anchor sentence and split trailing participial clauses."})
        if len(sents) >= 3:
            noms = [m.group(1).lower() for m in _NOMINAL_RE.finditer(plain) if not _is_domain_nominal(m.group(1))]
            pws = _PASSIVE_WEAK_RE.findall(plain)
            if len(noms) >= 4 and len(pws) >= 2:
                nom_pass_cnt += 1
                met = f"nominals={len(noms)},passive_weak={len(pws)}"
                warnings.append(f"EXP-NOMINAL-PASSIVE {pid} ({met}): dense non-domain nominalizations paired with passive/weak verbs.")
                prescriptions.append({"level": "L1", "pid": pid, "code": "EXP-NOMINAL-PASSIVE", "metric": met, "fix": "Use concrete actors and active verbs."})

    crisp_ratio = round(sum(1 for w in all_lens if w <= 16) / max(1, len(all_lens)), 3)
    mu_all = sum(all_lens) / max(1, len(all_lens))
    std_all = round(math.sqrt(sum((w - mu_all) ** 2 for w in all_lens) / max(1, len(all_lens))), 2) if all_lens else 0.0
    has_front = any(sec in ("abstract", "intro") for _, sec, _, _ in raw_ps)
    levels = {
        "L5_funnel": {"status": "ok" if (has_front and not lab_hits) else ("advisory" if lab_hits else "partial"), "front_present": has_front},
        "L4_inquiry": {"status": "advisory" if lab_hits else "ok", "nums_per_100w": nums_per_100w, "inquiry_per_1k": inquiry_per_1k, "lab_report_flag": bool(lab_hits)},
        "L3_paragraph": {"status": "advisory" if (hollow_cnt or weak_bridge_cnt) else "ok", "hollow_ending_count": hollow_cnt, "weak_bridge_count": weak_bridge_cnt},
        "L2_sentence": {"status": "advisory" if flat_cnt else "ok", "flat_cadence_count": flat_cnt, "crisp_anchor_ratio": crisp_ratio, "sent_len_std": std_all, "monotone_run3_count": mono3_cnt},
        "L1_lexical": {"status": "advisory" if nom_pass_cnt else "ok", "nominal_passive_count": nom_pass_cnt},
    }
    telemetry = {
        "crisp_anchor_ratio": crisp_ratio, "sent_len_std": std_all, "monotone_run3_count": mono3_cnt, "hollow_ending_count": hollow_cnt,
        "weak_bridge_count": weak_bridge_cnt, "nominal_passive_count": nom_pass_cnt, "nums_per_100w": nums_per_100w,
        "flat_cadence_count": flat_cnt, "paragraph_count": len(raw_ps), "sentence_count": len(all_lens),
    }
    return {"ok": True, "advisory_only": True, "location": rel, "levels": levels, "telemetry": telemetry, "warnings": warnings, "prescriptions": prescriptions}


def _sent_toks(sent: str) -> set[str]:
    return {w.lower() for w in _SENT_TOK_RE.findall(sent) if len(w) >= 4 or any(c.isdigit() for c in w)}


def detect_deleted_sentences(old_text: str, new_text: str) -> list[dict[str, Any]]:
    """Detect main-body sentences deleted (not relocated or paraphrased) between old and new drafts."""
    if not old_text or old_text == new_text:
        return []
    new_clean = tex_parse.strip_tex_comments(new_text)
    if "\\begin{document}" in new_clean:
        new_clean = new_clean.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    new_plain = _plain_prose(new_clean)
    new_sent_toks = [_sent_toks(s) for s in _split_sents(new_plain)]
    new_all_toks = _sent_toks(new_plain)
    deleted: list[dict[str, Any]] = []
    for pid, sec, _, raw_p in _extract_raw_paragraphs(old_text):
        for s in _split_sents(_plain_prose(raw_p)):
            if len(_SENT_TOK_RE.findall(s)) < 6 or len(stoks := _sent_toks(s)) < 3:
                continue
            if max((len(stoks & nt) / len(stoks) for nt in new_sent_toks), default=0.0) < 0.40 and (len(stoks & new_all_toks) / len(stoks)) < 0.55:
                deleted.append({"pid": pid, "section": sec, "sentence": s[:180], "words": len(s.split())})
    return deleted


def analyze_edit_pair(
    old_text: str, new_text: str, *, history_snapshots: list[dict[str, Any]] | None = None, rel: str = "main.tex",
) -> dict[str, Any]:
    """Compare old vs new manuscript text + optional trajectory history at 0 LLM tokens."""
    old_ps, new_ps = extract_manuscript_paragraphs(old_text), extract_manuscript_paragraphs(new_text)
    pairs, used_old = [], set()
    for np_ in new_ps:
        best, best_sc = None, 0.0
        sb = set(np_.get("tokens") or [])
        for op in old_ps:
            if op["section"] != np_["section"] or op["pid"] in used_old:
                continue
            sa = set(op.get("tokens") or [])
            inter = len(sa & sb) if (sa and sb) else 0
            sc = (max(inter / max(1, len(sa | sb)), 0.45 * inter / max(1, min(len(sa), len(sb)))) if inter else 0.0) + (0.15 if op["index"] == np_["index"] else 0.0)
            if sc > best_sc:
                best, best_sc = op, sc
        if best is not None and best_sc >= 0.22:
            used_old.add(best["pid"])
            pairs.append((best, np_))

    errors, warnings, events = [], [], []
    new_front_defs_by_pos, multistep_before, running_defs, running_multi = {}, {}, set(), False
    for p in new_ps:
        new_front_defs_by_pos[p["pid"]], multistep_before[p["pid"]] = set(running_defs), running_multi
        running_defs.update(p["def_symbols"])
        running_multi = running_multi or bool(p["has_multistep_def"])

    for op, np_ in pairs:
        shrunk = np_["words"] < op["words"]
        lost = sorted(set(op["def_symbols"]) - set(np_["def_symbols"]) - new_front_defs_by_pos.get(np_["pid"], set()))
        if shrunk and (dangling := [v for v in lost if v in (np_["dep_symbols"] or [])]):
            errors.append(f"BEHAV-LOSSY-SQUEEZE {np_['pid']} ({op['words']}w->{np_['words']}w): squeeze deleted definition of {', '.join(dangling)} while dependent expression survived. Apply page-squeeze priority: {PAGE_SQUEEZE_PRIORITY}")
            events.append({"code": "BEHAV-LOSSY-SQUEEZE", "pid": np_["pid"], "severity": "error", "symbols": dangling})
        if shrunk and op.get("has_multistep_def") and not np_.get("has_multistep_def") and not multistep_before.get(np_["pid"], False) and np_.get("has_final_step_dep"):
            errors.append(f"BEHAV-LOSSY-SQUEEZE {np_['pid']} ({op['words']}w->{np_['words']}w): squeeze deleted multi-step loop antecedent while 'before the final step' survived.")
            events.append({"code": "BEHAV-LOSSY-SQUEEZE", "pid": np_["pid"], "severity": "error", "symbols": ["multi-step"]})
        if np_["section"] in ("abstract", "intro") and (added_reb := sorted(set(np_["rebuttal_hits"]) - set(op["rebuttal_hits"]))):
            warnings.append(f"BEHAV-REBUTTAL-BLEED {np_['pid']}: revision grafted reviewer-defense/audit terms ({', '.join(added_reb[:4])}) into Page 1; route to §Method/§Ablation/Appendix.")
            events.append({"code": "BEHAV-REBUTTAL-BLEED", "pid": np_["pid"], "severity": "warning", "terms": added_reb})

    snaps = list(history_snapshots or [])
    if len(snaps) >= 2:
        by_pid: dict[str, list[dict[str, Any]]] = {}
        for snap in snaps[-6:]:
            for p in snap.get("paragraphs") or []:
                if isinstance(p, dict) and p.get("pid"):
                    by_pid.setdefault(str(p["pid"]), []).append(p)
        for np_ in new_ps:
            if not (hist := list(by_pid.get(np_["pid"]) or [])):
                continue
            dedup = [hist[0]]
            for item in [*hist[1:], np_]:
                if item.get("sha") != dedup[-1].get("sha"):
                    dedup.append(item)
            if np_["section"] in ("abstract", "intro") and len(dedup) >= 3:
                dens = [int(x.get("math_spans") or 0) + int(x.get("parens") or 0) + len(x.get("rebuttal_hits") or []) for x in dedup[-3:]]
                if dens[0] < dens[1] < dens[2] and dens[2] >= 3:
                    warnings.append(f"BEHAV-PATCH-STACKING {np_['pid']}: consecutive edits stacked math/paren/rebuttal load ({dens[0]}->{dens[1]}->{dens[2]}); do a clean-room rewrite.")
                    events.append({"code": "BEHAV-PATCH-STACKING", "pid": np_["pid"], "severity": "warning", "load": dens})
            if len(dedup) >= 4:
                ws = [int(x.get("words") or 0) for x in dedup[-4:]]
                deltas = [ws[i + 1] - ws[i] for i in range(3)]
                if sum(1 for i in range(2) if deltas[i] * deltas[i + 1] < 0 and abs(deltas[i]) >= 8 and abs(deltas[i + 1]) >= 8) >= 2:
                    warnings.append(f"BEHAV-REVISION-CHURN {np_['pid']}: paragraph oscillated in length across 4 edits ({ws}).")
                    events.append({"code": "BEHAV-REVISION-CHURN", "pid": np_["pid"], "severity": "warning", "words": ws})

    for lh in check_lab_report_register(new_text, rel=rel):
        warnings.append(lh["message"])
        events.append({"code": lh["code"], "severity": "warning", "signals": lh["signals"]})
    if deleted_sents := detect_deleted_sentences(old_text, new_text):
        sample = f"[{deleted_sents[0]['pid']}] \"{deleted_sents[0]['sentence'][:90]}\""
        warnings.append(f"BEHAV-SENTENCE-DELETED {rel}: {len(deleted_sents)} sentence(s) deleted without explicit human decision (e.g. {sample}).")
        events.append({"code": "BEHAV-SENTENCE-DELETED", "severity": "warning", "count": len(deleted_sents), "sentences": deleted_sents[:8]})
    return {"ok": not errors, "errors": errors, "warnings": warnings, "events": events, "deleted_sentences": deleted_sents, "paragraph_count": len(new_ps), "squeeze_priority": PAGE_SQUEEZE_PRIORITY}


def _collect_paper_text(target: Path) -> tuple[Path, str]:
    tgt = target.expanduser().resolve()
    if tgt.is_file():
        return tgt.parent, (tex_parse.expand_tex_inputs(tgt, strip_comments=True, mask_macros=True, strip_comment_envs=True, exclude_zh=True) if tgt.suffix.lower() == ".tex" else tgt.read_text(encoding="utf-8-sig", errors="replace"))
    if (root_tex := tex_parse.resolve_main_tex(tgt, require_doc_root=True)) is not None:
        return tgt, tex_parse.expand_tex_inputs(root_tex, strip_comments=True, mask_macros=True, strip_comment_envs=True, exclude_zh=True)
    excl = tex_parse.EXCLUDED_TEX_DIRS
    files = sorted(p for p in tgt.rglob("*.tex") if p.is_file() and not (excl & set(p.relative_to(tgt).parts[:-1])) and not tex_parse.is_zh_tex(p.relative_to(tgt)))
    if not files:
        files = sorted(p for p in tgt.rglob("*.md") if p.is_file() and not (excl & set(p.relative_to(tgt).parts[:-1])))
    return tgt, "\n\n".join(p.read_text(encoding="utf-8-sig", errors="replace") for p in files)


def _trajectory_path(paper_dir: Path) -> Path:
    return paper_dir.expanduser().resolve() / ".rds" / "edit_trajectory.json"


def _load_trajectory(paper_dir: Path) -> dict[str, Any]:
    obj = kfs.read_json_safe(_trajectory_path(paper_dir))
    return obj if isinstance(obj, dict) and isinstance(obj.get("snapshots"), list) else {"schema": "rds-edit-trajectory/v1", "snapshots": []}


def record_snapshot(target: Path, *, intent: str = "manual", text: str | None = None) -> dict[str, Any]:
    pdir, raw = (target.expanduser().resolve(), text) if text is not None else _collect_paper_text(target)
    pdir = pdir.parent if pdir.is_file() else pdir
    paras, doc_sha = extract_manuscript_paragraphs(raw), hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    traj = _load_trajectory(pdir)
    snaps = traj.setdefault("snapshots", [])
    if not snaps or snaps[-1].get("doc_sha") != doc_sha:
        snaps.append({"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "intent": str(intent or "manual").strip(), "doc_sha": doc_sha, "raw_text": raw[:120_000], "paragraphs": paras})
    tp = _trajectory_path(pdir)
    kfs.atomic_write_json(tp, {"schema": "rds-edit-trajectory/v1", "snapshots": snaps[-MAX_TRAJECTORY_SNAPSHOTS:]})
    return {"ok": True, "path": str(tp), "snapshot_count": len(snaps), "paragraph_count": len(paras), "doc_sha": doc_sha}


def reset_trajectory(target: Path) -> dict[str, Any]:
    pdir = target.expanduser().resolve()
    tp = _trajectory_path(pdir.parent if pdir.is_file() else pdir)
    if tp.is_file():
        tp.unlink()
    return {"ok": True, "path": str(tp), "reset": True}


def check_manuscript_behavior(target: Path, *, record: bool = False, intent: str = "verify", since_text: str | None = None) -> dict[str, Any]:
    """Run 0-token behavioral trajectory + lab-report diagnostics on a manuscript directory or file."""
    pdir, new_text = _collect_paper_text(target)
    snaps = list(_load_trajectory(pdir).get("snapshots") or [])
    if since_text is not None:
        old_text = since_text
    elif snaps:
        cur_sha = hashlib.sha256(new_text.encode("utf-8")).hexdigest()[:16]
        prev = next((s for s in reversed(snaps) if s.get("doc_sha") != cur_sha), snaps[-1])
        old_text = str(prev.get("raw_text") or new_text)
    else:
        old_text = new_text
    res = analyze_edit_pair(old_text, new_text, history_snapshots=snaps, rel=pdir.name)
    exp = audit_prose_experience(new_text, rel=pdir.name)
    res["experience"] = exp
    for w in exp["warnings"]:
        if w not in res["warnings"]:
            res["warnings"].append(w)
    p1_warns: list[str] = []
    audit_prefix.check_front_door_readability(new_text, lambda c, m: p1_warns.append(f"{c} {pdir.name}: {m}"), latex_to_text_fn=_plain_prose)
    for pw in p1_warns:
        if pw.startswith(("PAGE1-SUBJECT-ELLIPSIS", "PAGE1-ORPHAN-CONTRAST")) and pw not in res["warnings"]:
            res["warnings"].append(pw)
    res["snapshot_count"] = record_snapshot(pdir, intent=intent, text=new_text)["snapshot_count"] if record else len(snaps)
    res["trajectory_path"] = str(_trajectory_path(pdir))
    return res


# ── Part 2: Polish-Stage Fact-Lock Diff Guard ────────────────────────────────

def classify_changed_files(paths: list[str] | None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"results": [], "code": [], "figures": [], "tex": [], "bib": [], "other": []}
    for p in paths or []:
        low = p.replace("\\", "/").lower()
        parts = [x for x in low.split("/") if x]
        name = parts[-1] if parts else low
        if "results" in parts or low.endswith((".json", ".csv", ".tsv", ".npz", ".pkl", ".pt")):
            (out["tex"] if name in ("number_provenance.json", "polish_snapshot.json", "prose_snapshot.json") else out["results"]).append(p)
        elif low.endswith((".tex", ".sty", ".cls", ".md")):
            out["tex"].append(p)
        elif low.endswith(".bib"):
            out["bib"].append(p)
        elif "figures" in parts or low.endswith((".pdf", ".png", ".svg", ".html", ".jpg")):
            out["figures"].append(p)
        elif low.endswith((".py", ".sh", ".ipynb", ".yaml", ".yml", ".toml")):
            out["code"].append(p)
        else:
            out["other"].append(p)
    return out


def _parse_num_token(tok: str) -> tuple[float, int, bool] | None:
    s = tok.strip().replace("\\", "").replace(" ", "").replace(",", "").replace("\u2212", "-")
    is_pct = s.endswith("%")
    if is_pct:
        s = s[:-1]
    if not s:
        return None
    try:
        return float(s), (len(s.split(".", 1)[1]) if "." in s else 0), is_pct
    except ValueError:
        return None


def number_explained_by_old(tok: str, old_tokens: set[str]) -> bool:
    """Return True if `tok` matches an old number verbatim or via rounding / ratio<->percent conversion."""
    _nn = lambda x: x.strip().replace("\\", "").replace(" ", "").replace(",", "").replace("\u2212", "-")
    norm_new = _nn(tok)
    if norm_new in {_nn(t) for t in old_tokens}:
        return True
    if (parsed := _parse_num_token(tok)) is None:
        return True
    v_new, dec_new, is_pct_new = parsed
    if dec_new == 0 and not is_pct_new and not norm_new.startswith(("+", "-")) and 0 <= v_new < 10:
        return True
    tol, old_vals = 0.55 * (10.0 ** (-dec_new)) + 1e-9, []
    for ot in old_tokens:
        if (op := _parse_num_token(ot)) is None:
            continue
        v_old, _, is_pct_old = op
        old_vals.append(v_old)
        scales = [1.0, 100.0] if (is_pct_new and not is_pct_old) else ([1.0, 0.01] if (is_pct_old and not is_pct_new) else ([1.0, 100.0, 0.01] if (not is_pct_new and not is_pct_old) else [1.0]))
        if any(abs(v_old * sc - v_new) <= tol for sc in scales):
            return True
    uniq = sorted(set(old_vals))[:_MAX_PAIR_POOL]
    for i, a in enumerate(uniq):
        for b in uniq[i + 1 :]:
            cands = [b - a] + ([b / a, (b - a) / abs(a) * 100.0] if abs(a) > 1e-12 else []) + ([(b - a) / abs(b) * 100.0] if abs(b) > 1e-12 else [])
            if any(abs(c - v_new) <= tol or abs(c * 100.0 - v_new) <= tol for c in cands):
                return True
    return False


def _split_top_level_rows(body: str) -> list[str]:
    rows, depth, start, i, n = [], 0, 0, 0, len(body)
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n:
            if body[i + 1] == "\\" and depth == 0:
                rows.append(body[start:i])
                i += 2
                start = i
                continue
            i += 2
            continue
        depth += 1 if ch == "{" else (-1 if ch == "}" and depth > 0 else 0)
        i += 1
    rows.append(body[start:])
    return rows


def extract_facts(raw_text: str) -> dict[str, Any]:
    chunks = raw_text.split(_FILE_BOUNDARY) if _FILE_BOUNDARY in raw_text else [raw_text]
    def _body(c: str) -> str:
        t = tex_parse.strip_tex_comments(c)
        return t.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0] if "\\begin{document}" in t else t
    text = "\n\n".join(_body(c) for c in chunks)
    _nw = lambda s: re.sub(r"\s+", " ", s).strip()
    math_blocks: Counter[str] = Counter(_nw(m.group(2)) for m in _MATH_ENV_RE.finditer(text))
    math_blocks.update(_nw(m.group(1)) for m in _BRACKET_MATH_RE.finditer(text))
    table_rows: Counter[str] = Counter()
    for m in _TAB_ENV_CAP_RE.finditer(text):
        n_tab = 2 if m.group(1) in ("tabular*", "tabularx", "tabulary") else 1
        start = tex_parse._skip_options(m.group(2), tex_parse._skip_args(m.group(2), tex_parse._skip_options(m.group(2), 0), n_tab))
        for row in _split_top_level_rows(m.group(2)[start:]):
            if (nr := _nw(row)) and not _RULE_ONLY_RE.fullmatch(nr):
                table_rows[nr] += 1
    cites = set(tex_parse.cite_keys(text))
    no_env = _TAB_ENV_CAP_RE.sub(" ", _BRACKET_MATH_RE.sub(" ", _MATH_ENV_RE.sub(" ", text)))
    prose = re.sub(r"\\(?:[cC]ref|ref|eqref|autoref|label|url|href|input|include)\*?(?:\[[^\]]*\])*\{[^}]*\}", " ", _LAYOUT_CMD_RE.sub(" ", tex_parse.strip_cites(no_env, " ")))
    prose_scan = _NUM_RANGE_SEP_RE.sub(" ", re.sub(r"[A-Za-z\\][_^]\{?[0-9]+\}?", " ", _NON_STAT_DESIG_RE.sub(" ", _TEX_DIM_RE.sub(" ", prose))))
    prose_nums = [m.group(0) for m in _PD_STAT_NUM_RE.finditer(prose_scan)]
    table_nums = [m.group(0) for row in table_rows for m in _PD_STAT_NUM_RE.finditer(_NUM_RANGE_SEP_RE.sub(" ", row))]
    p1_math, p1_parens = audit_prefix.page1_density(text, strip_cites_fn=tex_parse.strip_cites)
    abs_g = audit_theory.measure_abstract(raw_text)
    _units = lambda s: len(re.findall(r"[A-Za-z]{2,}", c := re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", s))) + len(re.findall(r"[\u4e00-\u9fff]", c))
    return {
        "table_rows": table_rows, "math_blocks": math_blocks, "cites": cites, "prose_nums": prose_nums,
        "all_nums": set(prose_nums) | set(table_nums), "hedges": len(_HEDGE_EN_RE.findall(prose)) + len(_HEDGE_ZH_RE.findall(prose)),
        "limitations_units": sum(_units(m.group(1)) for m in _LIMITATIONS_SEC_RE.finditer(text)),
        "page1_math": p1_math, "page1_parens": p1_parens,
        "abstract_words": int(abs_g.get("words") or 0), "abstract_chars": int(abs_g.get("arxiv_chars") or 0), "abstract_max_sent": int(abs_g.get("max_sent_words") or 0),
    }


def compare_texts(
    old_text: str, new_text: str, *, stage: str = "language", scope_allowance: int = 0,
    changed_files: list[str] | None = None, allow_cite_changes: bool = False, allow_math_changes: bool = False,
    require_delete_approval: bool = False, max_hedge_delta: int = 2, max_limitations_delta: int = 80,
) -> dict[str, Any]:
    """Compare old vs. new manuscript text under stage-separated edit discipline (science|story|language|visual)."""
    eff_stage = (stage or "language").strip().lower()
    if eff_stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; expected one of {STAGES}")
    old_f, new_f, file_cls = extract_facts(old_text), extract_facts(new_text), classify_changed_files(changed_files)
    evidence_files, errors, warnings = file_cls["results"] + file_cls["code"], [], []
    added_rows, removed_rows = list((new_f["table_rows"] - old_f["table_rows"]).elements()), list((old_f["table_rows"] - new_f["table_rows"]).elements())
    table_changed = bool(added_rows or removed_rows)
    added_m, removed_m = list((new_f["math_blocks"] - old_f["math_blocks"]).elements()), list((old_f["math_blocks"] - new_f["math_blocks"]).elements())
    added_c, removed_c = sorted(new_f["cites"] - old_f["cites"]), sorted(old_f["cites"] - new_f["cites"])
    unexplained = sorted({tok for tok in new_f["prose_nums"] if not number_explained_by_old(tok, old_f["all_nums"])})
    hedge_delta, lim_delta = int(new_f["hedges"]) - int(old_f["hedges"]), int(new_f["limitations_units"]) - int(old_f["limitations_units"])

    if eff_stage == "science":
        if hedge_delta > scope_allowance and not (evidence_files or added_m or table_changed):
            errors.append(f"SCOPE-SCI-DISCLAIMER: science edit added +{hedge_delta} hedge clause(s) without changing code/results/tables/equations (allowed={scope_allowance})")
        elif hedge_delta > max(1, scope_allowance):
            warnings.append(f"SCOPE-SCI-HEDGE: science edit added +{hedge_delta} hedge clauses alongside evidence changes")
    elif eff_stage == "story":
        if evidence_files: errors.append(f"SCOPE-STORY-EVIDENCE: story edit touched code/results ({', '.join(evidence_files[:4])})")
        if unexplained: errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: story edit introduced untraceable numbers: {', '.join(unexplained[:10])}")
        if not allow_math_changes and added_m: errors.append(f"MATH_CHANGED: story edit added +{len(added_m)} new display equation(s)")
        if table_changed and unexplained: errors.append("TABLE_ROW_CHANGED: story edit modified table contents with unexplained new values")
        if hedge_delta > 0: errors.append(f"SCOPE-STORY-HEDGE: story edit increased hedges by +{hedge_delta}")
        if not allow_cite_changes and (added_c or removed_c): warnings.append(f"CITE_CHANGED: story edit altered citations (added={added_c[:6]}, removed={removed_c[:6]})")
    elif eff_stage == "visual":
        if evidence_files: errors.append(f"SCOPE-VIS-EVIDENCE: visual edit touched code/results ({', '.join(evidence_files[:4])})")
        if table_changed: errors.append(f"TABLE_ROW_CHANGED: +{len(added_rows)}/-{len(removed_rows)} table row(s) changed during visual pass")
        if not allow_math_changes and (added_m or removed_m): errors.append(f"MATH_CHANGED: +{len(added_m)}/-{len(removed_m)} display equation(s) changed during visual pass")
        if unexplained: errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: visual pass introduced unexplained numbers: {', '.join(unexplained[:10])}")
        if hedge_delta > 0: errors.append(f"SCOPE-VIS-HEDGE: visual pass added +{hedge_delta} hedge clause(s)")
    else:
        if evidence_files or file_cls["figures"]: errors.append(f"SCOPE-LANG-FILES: language pass touched non-prose files ({', '.join((evidence_files + file_cls['figures'])[:4])})")
        if table_changed: errors.append(f"TABLE_ROW_CHANGED: +{len(added_rows)}/-{len(removed_rows)} table row(s) changed during polish")
        if not allow_math_changes and (added_m or removed_m): errors.append(f"MATH_CHANGED: +{len(added_m)}/-{len(removed_m)} display equation(s) changed during polish")
        if not allow_cite_changes and (added_c or removed_c): errors.append(f"CITE_CHANGED: citation keys drifted during polish (added={added_c[:6]}, removed={removed_c[:6]})")
        if unexplained: errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: polish introduced untraceable numbers: {', '.join(unexplained[:10])}")
        if hedge_delta > max_hedge_delta: warnings.append(f"HEDGE_INCREASE: defensive hedges increased by +{hedge_delta} ({old_f['hedges']} -> {new_f['hedges']})")

    if lim_delta > max_limitations_delta:
        warnings.append(f"LIMITATIONS_BLOAT: Limitations grew by +{lim_delta} units ({old_f['limitations_units']} -> {new_f['limitations_units']})")
    old_aw, new_aw, old_ac, new_ac, old_ams, new_ams = old_f["abstract_words"], new_f["abstract_words"], old_f["abstract_chars"], new_f["abstract_chars"], old_f["abstract_max_sent"], new_f["abstract_max_sent"]
    if (new_aw > 200 and new_aw > old_aw) or (new_ac > 1_920 and new_ac > old_ac) or (new_ams >= 50 and new_ams > old_ams) or (old_aw >= 180 and new_aw - old_aw >= 15):
        warnings.append(f"ABSTRACT_BLOAT: Abstract grew ({old_aw}w/{old_ac}c -> {new_aw}w/{new_ac}c, max_sent={new_ams}w)")
    p1_dm, p1_dp = int(new_f["page1_math"]) - int(old_f["page1_math"]), int(new_f["page1_parens"]) - int(old_f["page1_parens"])
    if eff_stage in ("story", "language", "visual") and (p1_dm >= 2 or p1_dp >= 2 or (p1_dm > 0 and p1_dp > 0 and p1_dm + p1_dp >= 3)):
        warnings.append(f"PAGE1-CREEP: revision added +{p1_dm} inline math & +{p1_dp} explanatory paren(s) to Abstract/Intro")
    old_ee = {c for c, _ in audit_theory.scan_edge_erosion(old_text)}
    warnings.extend(f"{ec}: {em}" for ec, em in audit_theory.scan_edge_erosion(new_text) if ec not in old_ee)
    deleted_sents: list[dict[str, Any]] = []
    if eff_stage in ("story", "language", "visual"):
        beh = analyze_edit_pair(old_text, new_text)
        errors.extend(e for e in (beh.get("errors") or []) if "BEHAV-LOSSY-SQUEEZE" in str(e))
        warnings.extend(w for w in (beh.get("warnings") or []) if "BEHAV-REBUTTAL-BLEED" in str(w))
        deleted_sents = list(beh.get("deleted_sentences") or [])
        for w in beh.get("warnings") or []:
            if "BEHAV-SENTENCE-DELETED" in str(w):
                (errors if require_delete_approval else warnings).append(w)
    return {
        "passed": not errors, "stage": eff_stage, "errors": errors, "warnings": warnings,
        "metrics": {
            "table_rows_old": sum(old_f["table_rows"].values()), "table_rows_new": sum(new_f["table_rows"].values()),
            "math_blocks_old": sum(old_f["math_blocks"].values()), "math_blocks_new": sum(new_f["math_blocks"].values()),
            "cites_old": len(old_f["cites"]), "cites_new": len(new_f["cites"]), "unexplained_new_nums": unexplained,
            "hedge_delta": hedge_delta, "limitations_delta": lim_delta, "page1_math_delta": p1_dm, "page1_parens_delta": p1_dp,
            "abstract_words_old": old_aw, "abstract_words_new": new_aw, "deleted_sentences": deleted_sents,
            "changed_files": {k: v for k, v in file_cls.items() if v},
        },
    }


def _collect_file_map(path: Path) -> dict[str, str]:
    if path.is_file():
        return {path.name: path.read_text(encoding="utf-8-sig", errors="replace")}
    files = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in {".tex", ".md"} and ".gate_" not in p.as_posix())
    return {p.relative_to(path).as_posix(): p.read_text(encoding="utf-8-sig", errors="replace") for p in files}


def compare_git_ref(
    target: Path, since_ref: str, *, head_ref: str | None = None, stage: str = "language", scope_allowance: int = 0,
    allow_cite_changes: bool = False, allow_math_changes: bool = False, require_delete_approval: bool = False,
) -> dict[str, Any]:
    """Compare manuscript `.tex`/`.md` files under `target` against `since_ref`."""
    tgt = target.expanduser().resolve()
    cwd = tgt if tgt.is_dir() else tgt.parent
    _git = lambda args: subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **({"creationflags": kfs.WIN_NO_WINDOW} if os.name == "nt" else {}))
    rp = _git(["rev-parse", "--show-toplevel"])
    if rp.returncode != 0 or not rp.stdout.strip():
        raise RuntimeError(f"not inside a git repository: {cwd}")
    root = Path(rp.stdout.strip()).resolve()
    rel = tgt.relative_to(root).as_posix()
    def _tree(ref: str) -> str:
        ls = subprocess.run(["git", "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", ref, *([] if rel in ("", ".") else ["--", rel])], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **({"creationflags": kfs.WIN_NO_WINDOW} if os.name == "nt" else {}))
        if ls.returncode != 0:
            raise RuntimeError(f"git ls-tree {ref} failed: {ls.stderr.strip()}")
        chunks = []
        for f in sorted(ln for ln in ls.stdout.splitlines() if ln.lower().endswith((".tex", ".md"))):
            p = subprocess.run(["git", "-c", "core.quotepath=false", "show", f"{ref}:{f}"], cwd=root, capture_output=True, check=False, **({"creationflags": kfs.WIN_NO_WINDOW} if os.name == "nt" else {}))
            if p.returncode == 0:
                chunks.append(p.stdout.decode("utf-8-sig", errors="replace"))
        return _FILE_BOUNDARY.join(chunks)
    p_diff = subprocess.run(["git", "-c", "core.quotepath=false", "diff", "--name-only", f"{since_ref}..{head_ref}" if head_ref else since_ref], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **({"creationflags": kfs.WIN_NO_WINDOW} if os.name == "nt" else {}))
    changed = [ln.strip() for ln in (p_diff.stdout or "").splitlines() if ln.strip()] if p_diff.returncode == 0 else []
    res = compare_texts(
        _tree(since_ref), _tree(head_ref) if head_ref else _FILE_BOUNDARY.join(_collect_file_map(tgt).values()),
        stage=stage, scope_allowance=scope_allowance, changed_files=changed,
        allow_cite_changes=allow_cite_changes, allow_math_changes=allow_math_changes, require_delete_approval=require_delete_approval,
    )
    res["since"], res["head"] = since_ref, head_ref or "WORKTREE"
    return res


def save_polish_snapshot(target: Path, out_path: Path) -> Path:
    tgt = target.expanduser().resolve()
    fmap = _collect_file_map(tgt)
    raw = _FILE_BOUNDARY.join(fmap.values())
    facts, out = extract_facts(raw), out_path.expanduser().resolve()
    kfs.atomic_write_json(out, {
        "target": str(tgt), "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "raw_text": raw,
        "files": {k: hashlib.sha256(v.encode("utf-8")).hexdigest()[:16] for k, v in fmap.items()},
        "summary": {"table_rows": sum(facts["table_rows"].values()), "math_blocks": sum(facts["math_blocks"].values()), "cites": len(facts["cites"]), "hedges": facts["hedges"], "limitations_units": facts["limitations_units"]},
    })
    return out


def check_polish_snapshot(
    target: Path, snap_path: Path, *, stage: str = "language", scope_allowance: int = 0,
    allow_cite_changes: bool = False, allow_math_changes: bool = False, require_delete_approval: bool = False,
) -> dict[str, Any]:
    sp = snap_path.expanduser().resolve()
    if not sp.is_file():
        raise FileNotFoundError(f"polish snapshot not found: {sp}")
    snap, new_fmap = json.loads(sp.read_text(encoding="utf-8-sig")), _collect_file_map(target.expanduser().resolve())
    of = snap.get("files")
    nh = {k: hashlib.sha256(v.encode("utf-8")).hexdigest()[:16] for k, v in new_fmap.items()} if isinstance(of, dict) else {}
    changed_files = sorted(k for k in (set(of) | set(nh)) if of.get(k) != nh.get(k)) if isinstance(of, dict) else None
    res = compare_texts(
        str(snap.get("raw_text") or ""), _FILE_BOUNDARY.join(new_fmap.values()), stage=stage, scope_allowance=scope_allowance,
        changed_files=changed_files, allow_cite_changes=allow_cite_changes, allow_math_changes=allow_math_changes, require_delete_approval=require_delete_approval,
    )
    res["snapshot"], res["snapshot_created_at"] = str(sp), snap.get("created_at")
    return res
