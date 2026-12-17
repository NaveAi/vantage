"""Self-contained case intelligence brief in Hebrew or English."""

from __future__ import annotations

import html

from backend.app.util import clip


def _esc(value) -> str:
    return html.escape("" if value is None else str(value))


def _status(locale: str, status: str) -> str:
    he = {
        "hypothesis": "השערה",
        "supported": "נתמך",
        "contradicted": "סותר",
        "manual": "מאומת ידנית",
    }
    en = {
        "hypothesis": "Hypothesis",
        "supported": "Supported",
        "contradicted": "Contradicted",
        "manual": "Manually verified",
    }
    table = he if locale == "he" else en
    return table.get(status, status)


def build_brief(case: dict, workspace: dict, graph: dict, locale: str = "he") -> dict:
    indications = workspace.get("indications") or []
    evidence = workspace.get("evidence") or []
    contradictions = workspace.get("contradictions") or []
    counts = workspace.get("counts") or {}
    entities = []
    seen = set()
    for ind in indications:
        for ent in ind.get("entities") or []:
            key = (ent.get("type"), ent.get("value"))
            if key in seen or not ent.get("value"):
                continue
            seen.add(key)
            entities.append(ent)
    timeline = graph.get("timeline") or []
    return {
        "case": case,
        "locale": locale,
        "counts": counts,
        "indications": indications,
        "evidence": evidence,
        "contradictions": contradictions,
        "entities": entities[:40],
        "timeline": timeline[:60],
    }


def render_markdown(payload: dict) -> str:
    locale = payload.get("locale") or "he"
    case = payload.get("case") or {}
    counts = payload.get("counts") or {}
    if locale == "he":
        lines = [
            f"# דוח חקירה — {case.get('title') or ''}",
            "",
            f"אינדיקציות: {counts.get('indications', 0)} · ישויות: {counts.get('entities', 0)} · ראיות: {counts.get('evidence', 0)} · סתירות: {counts.get('contradictions', 0)}",
            "",
            "## ראיות מזוקקות",
        ]
    else:
        lines = [
            f"# Intelligence brief — {case.get('title') or ''}",
            "",
            f"Indications: {counts.get('indications', 0)} · Entities: {counts.get('entities', 0)} · Evidence: {counts.get('evidence', 0)} · Contradictions: {counts.get('contradictions', 0)}",
            "",
            "## Distilled evidence",
        ]
    if not payload.get("evidence"):
        lines.append("_—_" if locale == "en" else "_אין ראיות מזוקקות עדיין._")
    for item in payload.get("evidence") or []:
        cred = item.get("credibility") or {}
        lines.append(
            f"- **{_status(locale, item.get('status') or '')}** ({int(round((item.get('confidence') or 0) * 100))}%) "
            f"{item.get('statement') or ''}"
        )
        if cred:
            lines.append(
                f"  - credibility {cred.get('score')} ({cred.get('label')}), independent domains {cred.get('independent_domains', 0)}"
            )
    lines.append("")
    lines.append("## ישויות מרכזיות" if locale == "he" else "## Key entities")
    for ent in payload.get("entities") or []:
        lines.append(f"- {ent.get('type')}: {ent.get('value')}")
    lines.append("")
    lines.append("## ציר זמן" if locale == "he" else "## Timeline")
    for item in payload.get("timeline") or []:
        lines.append(f"- {item.get('t')} · {item.get('kind')} · {item.get('label')}")
    lines.append("")
    lines.append("## סתירות" if locale == "he" else "## Contradictions")
    for item in payload.get("contradictions") or []:
        lines.append(f"- {item.get('reason') or item.get('kind')}")
    lines.append("")
    lines.append("## ביבליוגרפיה (SHA-256)" if locale == "he" else "## Source bibliography (SHA-256)")
    for ind in payload.get("indications") or []:
        lines.append(f"- `{ind.get('sha256')}`")
        lines.append(f"  - {ind.get('title')}")
        if ind.get("source_url"):
            lines.append(f"  - {ind.get('source_url')}")
        lines.append(f"  - {ind.get('collected_at')} · {ind.get('kind')}")
    lines.append("")
    return "\n".join(lines)


def render_html(payload: dict) -> str:
    locale = payload.get("locale") or "he"
    direction = "rtl" if locale == "he" else "ltr"
    case = payload.get("case") or {}
    title = _esc(case.get("title") or "Vantage")
    heading = "דוח חקירה" if locale == "he" else "Intelligence brief"
    parts = [
        "<!DOCTYPE html>",
        f'<html lang="{locale}" dir="{direction}">',
        "<head><meta charset=\"utf-8\" />",
        f"<title>{heading} — {title}</title>",
        "<style>",
        "html,body{max-width:100%;overflow-x:hidden;}",
        "body{margin:0;background:#0c1012;color:#f4efe6;font:16px/1.55 'Segoe UI',sans-serif;padding:32px;}",
        "main{max-width:860px;margin:0 auto;} h1{font-size:28px;margin:0 0 8px;} h2{margin:28px 0 8px;font-size:18px;color:#e2b15a;}",
        "main,article,li,p,a,code{overflow-wrap:anywhere;word-break:break-word;}",
        ".counts{color:#b7ab9d;} article{border:1px solid #314047;border-radius:12px;padding:12px 14px;margin:8px 0;background:#172023;}",
        ".badge{display:inline-block;border-radius:999px;padding:2px 8px;font-size:12px;background:#3a2e18;color:#e2b15a;}",
        ".badge.manual,.badge.supported{background:#1d3324;color:#9cba8e;} .badge.contradicted{background:#3a221c;color:#e47a5a;}",
        "code,a{color:#8ec4d4;} ul{padding-inline-start:18px;} .sha{font-family:ui-monospace,monospace;font-size:12px;word-break:break-all;direction:ltr;text-align:left;}",
        "</style></head><body><main>",
        f"<p class=\"counts\">Vantage</p><h1>{heading}</h1><p>{title}</p>",
    ]
    counts = payload.get("counts") or {}
    if locale == "he":
        parts.append(
            f"<p class=\"counts\">אינדיקציות {counts.get('indications', 0)} · ישויות {counts.get('entities', 0)} · ראיות {counts.get('evidence', 0)} · סתירות {counts.get('contradictions', 0)}</p>"
        )
        parts.append("<h2>ראיות מזוקקות</h2>")
    else:
        parts.append(
            f"<p class=\"counts\">Indications {counts.get('indications', 0)} · Entities {counts.get('entities', 0)} · Evidence {counts.get('evidence', 0)} · Contradictions {counts.get('contradictions', 0)}</p>"
        )
        parts.append("<h2>Distilled evidence</h2>")
    if not payload.get("evidence"):
        parts.append("<p class=\"counts\">—</p>")
    for item in payload.get("evidence") or []:
        cred = item.get("credibility") or {}
        parts.append("<article>")
        parts.append(f"<span class=\"badge { _esc(item.get('status')) }\">{_esc(_status(locale, item.get('status') or ''))}</span> ")
        parts.append(f"<strong>{int(round((item.get('confidence') or 0) * 100))}%</strong>")
        if cred:
            parts.append(f" <span class=\"counts\">· { _esc(cred.get('label')) } {cred.get('score')}</span>")
        parts.append(f"<p>{_esc(item.get('statement'))}</p>")
        if item.get("notes"):
            parts.append(f"<p class=\"counts\">{_esc(item.get('notes'))}</p>")
        parts.append("</article>")
    parts.append("<h2>ישויות מרכזיות</h2>" if locale == "he" else "<h2>Key entities</h2>")
    parts.append("<ul>")
    for ent in payload.get("entities") or []:
        parts.append(f"<li>{_esc(ent.get('type'))}: {_esc(ent.get('value'))}</li>")
    parts.append("</ul>")
    parts.append("<h2>ציר זמן</h2>" if locale == "he" else "<h2>Timeline</h2>")
    parts.append("<ul>")
    for item in payload.get("timeline") or []:
        parts.append(f"<li>{_esc(item.get('t'))} · {_esc(item.get('kind'))} · {_esc(clip(item.get('label') or '', 140))}</li>")
    parts.append("</ul>")
    parts.append("<h2>סתירות</h2>" if locale == "he" else "<h2>Contradictions</h2>")
    if payload.get("contradictions"):
        parts.append("<ul>")
        for item in payload["contradictions"]:
            parts.append(f"<li>{_esc(item.get('reason') or item.get('kind'))}</li>")
        parts.append("</ul>")
    else:
        parts.append("<p class=\"counts\">—</p>")
    parts.append("<h2>ביבליוגרפיה SHA-256</h2>" if locale == "he" else "<h2>SHA-256 bibliography</h2>")
    for ind in payload.get("indications") or []:
        parts.append("<article>")
        parts.append(f"<div class=\"sha\">{_esc(ind.get('sha256'))}</div>")
        parts.append(f"<p>{_esc(ind.get('title'))}</p>")
        if ind.get("source_url"):
            url = _esc(ind.get("source_url"))
            parts.append(f"<p><a href=\"{url}\">{url}</a></p>")
        card = ind.get("card") or {}
        if card.get("excerpt"):
            parts.append(f"<p class=\"counts\">{_esc(card.get('excerpt'))}</p>")
        parts.append(f"<p class=\"counts\">{_esc(ind.get('collected_at'))} · {_esc(ind.get('kind'))}</p>")
        parts.append("</article>")
    parts.append("</main></body></html>")
    return "".join(parts)
