"""Deterministic 0-token visual eye-flow geometry audit for multi-panel figure manifests."""

from __future__ import annotations

import math
import re
from typing import Any

VALID_EYE_FLOWS = ("ltr", "ttb", "z_pattern", "hero_left_stack_right")
_LABEL_RE = re.compile(r"^([A-Za-z]+)(\d*)$")
_EPS = 1e-9


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _label_key(label: str) -> tuple[str, int] | None:
    m = _LABEL_RE.fullmatch(label)
    return (m.group(1).casefold(), int(m.group(2) or 0)) if m else None


def _extract_bbox(panel: dict[str, Any]) -> tuple[float, float, float, float] | None:
    raw = panel.get("bbox", panel.get("box"))
    if isinstance(raw, dict):
        vals = [raw.get("x"), raw.get("y"), raw.get("w", raw.get("width")), raw.get("h", raw.get("height"))]
    elif isinstance(raw, (list, tuple)) and len(raw) == 4:
        vals = list(raw)
    elif all(k in panel for k in ("x", "y", "w", "h")):
        vals = [panel["x"], panel["y"], panel["w"], panel["h"]]
    else:
        return None
    if len(vals) != 4 or not all(_is_num(v) for v in vals):
        return None
    x, y, w, h = map(float, vals)
    return (x, y, w, h) if (w > 0 and h > 0) else None


def _geometry(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    raw_panels = manifest.get("panels")
    if not isinstance(raw_panels, list):
        return []
    panels: list[dict[str, Any]] = []
    seen: set[str] = set()
    for panel in raw_panels:
        if not isinstance(panel, dict):
            continue
        label = str(panel.get("label") or panel.get("id") or "").strip()
        if not label or label.casefold() in seen or _label_key(label) is None:
            continue
        box = _extract_bbox(panel)
        if box is None:
            continue
        x, y, w, h = box
        seen.add(label.casefold())
        panels.append({"label": label, "cx": x + w / 2.0, "cy": y + h / 2.0, "w": w, "h": h})
    return sorted(panels, key=lambda p: _label_key(p["label"]) or ("", 0))


def _clusters(panels: list[dict[str, Any]], axis: str, size_key: str) -> list[list[dict[str, Any]]]:
    median_sz = sorted(p[size_key] for p in panels)[len(panels) // 2]
    tol = max(1e-6, 0.20 * median_sz)
    groups: list[list[dict[str, Any]]] = []
    for p in sorted(panels, key=lambda item: item[axis]):
        if not groups or abs(p[axis] - groups[-1][-1][axis]) > tol:
            groups.append([p])
        else:
            groups[-1].append(p)
    return groups


def _labels(panels: list[dict[str, Any]]) -> list[str]:
    return [p["label"] for p in panels]


def _violation(flow: str, earlier: dict[str, Any], later: dict[str, Any], axis: str, reason: str) -> dict[str, Any] | None:
    if later[axis] > earlier[axis] + _EPS:
        return None
    direction = "x" if axis == "cx" else "y"
    relation = "to the right of" if axis == "cx" else "below"
    return {
        "flow": flow,
        "earlier": earlier["label"],
        "later": later["label"],
        "axis": direction,
        "reason": reason,
        "rewrite": (
            f"Move panel {later['label']} {relation} panel {earlier['label']}, "
            f"or re-index the existing layout by swapping {earlier['label']} and {later['label']}."
        ),
        "observed_values": (
            f"panel {later['label']} center {direction}={later[axis]:.3g}; "
            f"panel {earlier['label']} center {direction}={earlier[axis]:.3g}"
        ),
    }


def _check_flow(panels: list[dict[str, Any]], flow: str) -> dict[str, Any] | None:
    labels = _labels(panels)
    if flow == "ltr":
        for a, b in zip(panels, panels[1:]):
            if hit := _violation(flow, a, b, "cx", "left-to-right order"):
                return hit
        return None

    if flow == "ttb":
        cols = _clusters(panels, "cx", "w")
        if not any(len(c) >= 2 for c in cols):
            return _violation(flow, panels[0], panels[-1], "cy", "top-to-bottom order")
        flattened = [p for col in cols for p in sorted(col, key=lambda item: item["cy"])]
        if _labels(flattened) != labels:
            return {
                "flow": flow, "earlier": labels[0], "later": labels[-1], "axis": "xy",
                "reason": "column-first order",
                "rewrite": "Reorder columns left-to-right and panels within each column top-to-bottom, or re-index panels to match that sequence.",
                "observed_values": f"label sequence {' -> '.join(labels)}",
            }
        for col in cols:
            ordered = sorted(col, key=lambda p: p["cy"])
            for a, b in zip(ordered, ordered[1:]):
                if hit := _violation(flow, a, b, "cy", "top-to-bottom order"):
                    return hit
        return None

    if flow == "z_pattern":
        rows = _clusters(panels, "cy", "h")
        cols = _clusters(panels, "cx", "w")
        if len(rows) < 2 or len(cols) < 2 or not any(len(r) >= 2 for r in rows) or not any(len(c) >= 2 for c in cols):
            return {
                "flow": flow, "earlier": labels[0], "later": labels[-1], "axis": "xy",
                "reason": "row-major order",
                "rewrite": "Arrange panels in at least two populated rows and two aligned columns in row-major order, or re-index the existing row-major layout.",
                "observed_values": f"label sequence {' -> '.join(labels)}",
            }
        flattened = [p for row in rows for p in sorted(row, key=lambda item: item["cx"])]
        if _labels(flattened) != labels:
            return {
                "flow": flow, "earlier": labels[0], "later": labels[-1], "axis": "xy",
                "reason": "row-major order",
                "rewrite": "Read each row left-to-right, then move downward; reorder or re-index panels to that row-major sequence.",
                "observed_values": f"label sequence {' -> '.join(labels)}",
            }
        for row in rows:
            ordered = sorted(row, key=lambda p: p["cx"])
            for a, b in zip(ordered, ordered[1:]):
                if hit := _violation(flow, a, b, "cx", "row-major order"):
                    return hit
        return None

    if flow == "hero_left_stack_right":
        hero, supporting = panels[0], panels[1:]
        if len(supporting) < 2:
            return {
                "flow": flow, "earlier": hero["label"], "later": supporting[-1]["label"], "axis": "xy",
                "reason": "right-stack count",
                "rewrite": "Use 'ltr' for a 2-panel side-by-side layout, or provide >=2 stacked supporting panels on the right for 'hero_left_stack_right'.",
                "observed_values": f"only {len(supporting)} supporting panel(s)",
            }
        for p in supporting:
            if hit := _violation(flow, hero, p, "cx", "hero-left placement"):
                return hit
        right_x = sorted(p["cx"] for p in supporting)
        med_w = sorted(p["w"] for p in supporting)[len(supporting) // 2]
        tol = max(1e-6, 0.25 * med_w)
        if right_x[-1] - right_x[0] > tol:
            return {
                "flow": flow, "earlier": supporting[0]["label"], "later": supporting[-1]["label"], "axis": "x",
                "reason": "right-column alignment",
                "rewrite": "Align supporting panel centers in one right-hand column, then keep their top-to-bottom label order.",
                "observed_values": f"supporting center x range {right_x[0]:.3g}..{right_x[-1]:.3g}",
            }
        for a, b in zip(supporting, supporting[1:]):
            if hit := _violation(flow, a, b, "cy", "right-stack order"):
                return hit
        return None
    return None


def _diagnostic(code: str, observed: str, rewrite_move: str, guardrail: str, location: str) -> dict[str, str]:
    return {
        "code": code,
        "severity": "warning",
        "observed": observed,
        "move_to": "in_place",
        "rewrite_move": rewrite_move,
        "guardrail": guardrail,
        "location": location,
    }


def check_manifest_eye_flow(manifest: dict[str, Any], *, location: str = "figure_manifest.json:panels") -> list[dict[str, str]]:
    """Return non-blocking eye-flow warning diagnostics without loading images or calling a model."""
    panels = _geometry(manifest)
    if len(panels) < 2:
        return []
    declared = str(manifest.get("eye_flow") or "").strip().lower()
    diagnostics: list[dict[str, str]] = []
    flow = declared if declared in VALID_EYE_FLOWS else ""

    if not flow:
        inferred = next(
            (cand for cand in ("hero_left_stack_right", "z_pattern", "ltr", "ttb") if _check_flow(panels, cand) is None),
            "",
        )
        observed = (
            f"{len(panels)} labeled panels omit eye_flow; inferred {inferred!r} from panel centers."
            if inferred
            else f"{len(panels)} labeled panels omit eye_flow; no valid human reading order matches the panel centers."
        )
        diagnostics.append(_diagnostic(
            "FIG-EYEFLOW-UNDECLARED",
            observed,
            (
                f"Set eye_flow to {inferred!r} and add reading_path in entry -> mechanism -> payoff order."
                if inferred
                else "Re-index or reposition panels into a supported eye flow, then declare eye_flow and reading_path."
            ),
            "Keep panel labels, reading_path, caption references, and primary arrows synchronized.",
            location,
        ))
        if not inferred:
            diagnostics.append(_diagnostic(
                "FIG-EYEFLOW-ORDER",
                f"undeclared eye_flow: panel label sequence {' -> '.join(_labels(panels))} violates all supported reading orders ({', '.join(VALID_EYE_FLOWS)}).",
                "Re-index panels to match a left-to-right, top-to-bottom, Z-pattern, or hero-left-stack-right reading order, or reposition panels accordingly.",
                "Preserve the declared narrative sequence; do not reverse primary arrows to hide a panel-order defect.",
                location,
            ))
            return diagnostics
        flow = inferred

    if flow:
        hit = _check_flow(panels, flow)
        if hit:
            diagnostics.append(_diagnostic(
                "FIG-EYEFLOW-ORDER",
                f"eye_flow={flow!r}: {hit['reason']} violation ({hit['earlier']} -> {hit['later']}); {hit['observed_values']}.",
                hit["rewrite"],
                "Preserve the declared narrative sequence; do not reverse primary arrows to hide a panel-order defect.",
                location,
            ))
    return diagnostics
