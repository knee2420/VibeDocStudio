"""영속 리소스 마크 · 이름 붙은 읽기 렌즈(`.vibe/resource-marks.json`) 및 PyMuPDF 헤드리스 검증기.

브라우저를 열지 않고도 AI/사용자 마크의 좌표 정합성을 2중으로 검증한다:
  1) `clip` 원문 대조 — `[ymin, xmin, ymax, xmax]`(0..1000) 영역의 실제 PDF 텍스트와 인용(`quote`/`label`)을 비교해
     `MATCH` / `PARTIAL` / `MISALIGNED` 로 판정한다.
  2) 헤드리스 오버레이 PNG 렌더링 — 마킹된 PDF 페이지 위에 반투명 색상 박스 · 번호 배지 · 라벨을 그려
     `<vault>/.vibe/mark-previews/` 에 PNG 로 저장한다 (시각 검증 · 리포트 첨부용).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .adapters import normalize_rel_path

MARKS_VERSION = 2
_MARKS_REL = ".vibe/resource-marks.json"
_MARKS_LOG_REL = ".vibe/marks.jsonl"
_PREVIEWS_REL = ".vibe/mark-previews"

# 톤별 RGB (0..1) — (테두리색, 채우기색)
_TONE_COLORS: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "evidence": ((0.09, 0.55, 0.36), (0.16, 0.78, 0.52)),
    "warning": ((0.85, 0.22, 0.18), (0.96, 0.35, 0.28)),
    "question": ((0.16, 0.44, 0.85), (0.28, 0.58, 0.96)),
    "highlight": ((0.82, 0.58, 0.05), (0.98, 0.78, 0.16)),
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in re.findall(r"[A-Za-z0-9]{2,}|[가-힣]{2,}", text or "")}


def _set_key(target_path: str, mark_set_id: str) -> str:
    norm = normalize_rel_path(target_path) if target_path else ""
    sid = (mark_set_id or "default").strip() or "default"
    return f"{norm}::{sid}"


def _read_store(vault_root: Path) -> dict[str, Any]:
    path = vault_root / _MARKS_REL
    if not path.is_file():
        return {"version": MARKS_VERSION, "sets": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("sets"), dict):
            return raw
    except Exception:
        pass
    return {"version": MARKS_VERSION, "sets": {}}


def _write_store(vault_root: Path, data: dict[str, Any]) -> None:
    path = vault_root / _MARKS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _append_log(vault_root: Path, record: dict[str, Any]) -> None:
    log_path = vault_root / _MARKS_LOG_REL
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def load_mark_sets(
    vault_root: Path,
    *,
    target_path: Optional[str] = None,
    mark_set_id: Optional[str] = None,
) -> dict[str, Any]:
    """볼트에 영속 저장된 리소스 마크 세트(읽기 렌즈 포함) 목록을 조회한다."""
    store = _read_store(vault_root)
    norm_target = normalize_rel_path(target_path) if target_path else None
    sets_out: list[dict[str, Any]] = []
    for entry in store.get("sets", {}).values():
        if not isinstance(entry, dict):
            continue
        if norm_target and normalize_rel_path(str(entry.get("targetPath") or "")) != norm_target:
            continue
        if mark_set_id and str(entry.get("markSetId") or "") != mark_set_id:
            continue
        sets_out.append(entry)
    sets_out.sort(key=lambda s: (str(s.get("targetPath") or ""), str(s.get("markSetId") or "")))
    return {"version": MARKS_VERSION, "sets": sets_out}


def save_mark_set(
    vault_root: Path,
    *,
    target_path: str,
    mark_set_id: str = "default",
    title: str = "",
    marks: list[dict[str, Any]] | None = None,
    mode: str = "replace_set",
) -> dict[str, Any]:
    """리소스 마크 세트를 `.vibe/resource-marks.json` 에 영속 저장/병합/삭제한다."""
    store = _read_store(vault_root)
    sets: dict[str, Any] = store.setdefault("sets", {})
    norm_target = normalize_rel_path(target_path) if target_path else ""
    sid = (mark_set_id or "default").strip() or "default"
    key = _set_key(norm_target, sid)
    now = _now_iso()
    incoming = [dict(m) for m in (marks or []) if isinstance(m, dict)]

    if mode == "delete":
        removed = sets.pop(key, None)
        _write_store(vault_root, store)
        _append_log(vault_root, {"ts": now, "action": "delete", "targetPath": norm_target, "markSetId": sid, "removed": bool(removed)})
        return {"version": MARKS_VERSION, "deleted": bool(removed), "markSetId": sid, "targetPath": norm_target, "sets": list(sets.values())}

    if mode == "replace":
        # 동일 파일의 기본 AI 세트 교체 (명시적 lens:* 세트는 보존)
        for k in list(sets.keys()):
            ent = sets.get(k)
            if isinstance(ent, dict) and normalize_rel_path(str(ent.get("targetPath") or "")) == norm_target:
                esid = str(ent.get("markSetId") or "")
                if not esid.startswith("lens:") or esid == sid:
                    sets.pop(k, None)

    prev = sets.get(key) if isinstance(sets.get(key), dict) else None
    if mode == "append" and prev is not None:
        merged_marks = [*list(prev.get("marks") or []), *incoming]
        created_at = str(prev.get("createdAt") or now)
        final_title = title or str(prev.get("title") or sid)
    else:
        merged_marks = incoming
        created_at = str(prev.get("createdAt") or now) if prev else now
        final_title = title or (str(prev.get("title") or "") if prev else "") or sid

    entry = {
        "markSetId": sid,
        "title": final_title,
        "targetPath": norm_target,
        "createdAt": created_at,
        "updatedAt": now,
        "marks": merged_marks,
    }
    sets[key] = entry
    _write_store(vault_root, store)
    _append_log(vault_root, {
        "ts": now,
        "action": mode,
        "targetPath": norm_target,
        "markSetId": sid,
        "title": final_title,
        "count": len(merged_marks),
    })
    return {"version": MARKS_VERSION, "saved": entry, "sets": list(sets.values())}


def _find_cjk_font() -> Optional[str]:
    candidates = [
        Path("C:/Windows/Fonts/malgun.ttf"),
        Path("C:/Windows/Fonts/malgunbd.ttf"),
        Path("C:/Windows/Fonts/gulim.ttc"),
        Path("/usr/share/fonts/truetype/nanum/NanumGothic.ttf"),
        Path("/System/Library/Fonts/AppleSDGothicNeo.ttc"),
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return None


def verify_pdf_marks(
    pdf_path: Path,
    marks: list[dict[str, Any]],
    *,
    preview_dir: Optional[Path] = None,
    dpi: int = 135,
    max_preview_pages: int = 12,
) -> dict[str, Any]:
    """PDF 위의 마크 목록을 PyMuPDF `clip` 원문 대조 + (선택) 헤드리스 오버레이 PNG 렌더링으로 검증한다."""
    import pymupdf

    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF 파일을 찾을 수 없습니다: {pdf_path}")

    results: list[dict[str, Any]] = []
    marks_by_page: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    counts = {"MATCH": 0, "PARTIAL": 0, "MISALIGNED": 0, "SKIPPED": 0}

    with pymupdf.open(pdf_path) as doc:
        total_pages = len(doc)
        for idx, mark in enumerate(marks, start=1):
            page_no = mark.get("page")
            bbox = mark.get("bbox")
            label = str(mark.get("label") or "")
            quote = str(mark.get("quote") or "")
            if not isinstance(page_no, int) or page_no < 1 or page_no > total_pages:
                counts["SKIPPED"] += 1
                results.append({"index": idx, "page": page_no, "label": label, "status": "SKIPPED", "reason": "invalid_page"})
                continue
            if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
                counts["SKIPPED"] += 1
                results.append({"index": idx, "page": page_no, "label": label, "status": "SKIPPED", "reason": "missing_bbox"})
                continue

            page = doc[page_no - 1]
            pw, ph = float(page.rect.width or 1.0), float(page.rect.height or 1.0)
            y0, x0, y1, x1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
            rect = pymupdf.Rect(
                max(0.0, (x0 / 1000.0) * pw - 3.0),
                max(0.0, (y0 / 1000.0) * ph - 3.0),
                min(pw, (x1 / 1000.0) * pw + 3.0),
                min(ph, (y1 / 1000.0) * ph + 3.0),
            )
            clip_text = re.sub(r"\s+", " ", (page.get_text("text", clip=rect) or "")).strip()
            ref_text = quote or label
            ref_toks = _tokens(ref_text)
            clip_toks = _tokens(clip_text)

            if ref_toks and clip_toks:
                overlap = len(ref_toks & clip_toks) / len(ref_toks)
                if overlap >= 0.45:
                    status = "MATCH"
                elif overlap >= 0.20:
                    status = "PARTIAL"
                else:
                    status = "MISALIGNED"
            elif not clip_toks:
                # 이미지(그림) 영역은 텍스트가 비어 있을 수 있으므로 이미지/벡터 교차 여부 확인
                has_visual = any(
                    pymupdf.Rect(img.get("bbox")).intersects(rect)
                    for img in page.get_image_info()
                    if img.get("bbox")
                )
                overlap = 1.0 if has_visual else 0.0
                status = "MATCH" if has_visual else "MISALIGNED"
            else:
                overlap = 1.0
                status = "MATCH"

            counts[status] += 1
            marks_by_page.setdefault(page_no, []).append((idx, mark))
            results.append({
                "index": idx,
                "page": page_no,
                "bbox": [int(round(v)) for v in bbox[:4]],
                "label": label,
                "group": str(mark.get("group") or ""),
                "tone": str(mark.get("tone") or "evidence"),
                "status": status,
                "overlap": round(overlap, 3),
                "clipText": clip_text[:200],
            })

        previews: list[dict[str, Any]] = []
        if preview_dir is not None and marks_by_page:
            preview_dir.mkdir(parents=True, exist_ok=True)
            cjk_font = _find_cjk_font()
            safe_stem = re.sub(r"[^\w가-힣\-]+", "_", pdf_path.stem)[:40]

            for page_no in sorted(marks_by_page.keys())[:max_preview_pages]:
                # 원본 PDF 는 절대 수정하지 않고 임시 1페이지 사본 위에 오버레이를 그려 PNG 로 저장한다
                temp_doc = pymupdf.open()
                temp_doc.insert_pdf(doc, from_page=page_no - 1, to_page=page_no - 1)
                tpage = temp_doc[0]
                pw, ph = float(tpage.rect.width or 1.0), float(tpage.rect.height or 1.0)
                font_name = "kfont" if cjk_font else "helv"
                if cjk_font:
                    tpage.insert_font(fontname=font_name, fontfile=cjk_font)

                for idx, mk in marks_by_page[page_no]:
                    bb = mk["bbox"]
                    y0, x0, y1, x1 = (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
                    r = pymupdf.Rect(
                        max(2.0, (x0 / 1000.0) * pw),
                        max(2.0, (y0 / 1000.0) * ph),
                        min(pw - 2.0, (x1 / 1000.0) * pw),
                        min(ph - 2.0, (y1 / 1000.0) * ph),
                    )
                    tone = str(mk.get("tone") or "evidence")
                    stroke, fill = _TONE_COLORS.get(tone, _TONE_COLORS["evidence"])
                    shape = tpage.new_shape()
                    shape.draw_rect(r)
                    shape.finish(color=stroke, fill=fill, fill_opacity=0.14, width=1.8)
                    # 좌상단 번호 + 라벨 배지
                    badge_text = f"[{idx}] {str(mk.get('label') or '')[:26]}"
                    bw = min(pw - r.x0 - 4, max(46.0, len(badge_text) * 6.8 + 10.0))
                    by0 = max(2.0, r.y0 - 15.0)
                    badge_rect = pymupdf.Rect(r.x0, by0, r.x0 + bw, by0 + 14.0)
                    shape.draw_rect(badge_rect)
                    shape.finish(color=stroke, fill=stroke, fill_opacity=0.92, width=0.5)
                    shape.commit()
                    tpage.insert_text(
                        pymupdf.Point(badge_rect.x0 + 3.0, badge_rect.y1 - 3.2),
                        badge_text,
                        fontsize=7.8,
                        fontname=font_name,
                        color=(1, 1, 1),
                    )

                out_png = preview_dir / f"{safe_stem}_p{page_no:04d}.png"
                pix = tpage.get_pixmap(dpi=dpi)
                pix.save(str(out_png))
                temp_doc.close()
                previews.append({
                    "page": page_no,
                    "path": out_png.as_posix(),
                    "markCount": len(marks_by_page[page_no]),
                })

    evaluated = counts["MATCH"] + counts["PARTIAL"] + counts["MISALIGNED"]
    match_rate = round((counts["MATCH"] + 0.5 * counts["PARTIAL"]) / max(evaluated, 1), 3) if evaluated else 1.0
    return {
        "pdfPath": pdf_path.as_posix(),
        "totalMarks": len(marks),
        "summary": {
            "match": counts["MATCH"],
            "partial": counts["PARTIAL"],
            "misaligned": counts["MISALIGNED"],
            "skipped": counts["SKIPPED"],
            "matchRate": match_rate,
        },
        "results": results,
        "previews": previews,
    }
