"""vibefs 도구 — 마운트된 자료를 돌아다니는 데 필요한 목록 · 검색 · 목차 · 링크 · 동일본 · 읽은 범위.

원문 읽기는 agy 내장 `read_file(Path, StartLine, EndLine)` 이 맡는다. 이 도구들은 "어디를 읽을지" 를 알려 준다.
결과는 agy 가 바로 돌려주는 10KB 안쪽으로 자른다 (넘으면 agy 가 파일로 저장해 한 단계가 더 든다).
"""
from __future__ import annotations

import difflib
import math
import os
import re
from collections import Counter
from typing import Any, Callable, Optional

from harness_kit import packs

from .index import FileEntry, WorkspaceIndex
from .mapper import build_map, collect
from .store import coverage as compute_coverage

MAX_CHARS = 9000
MAX_BYTES = 9000

ARG_ALIASES: dict[str, dict[str, str]] = {
    "ws_grep": {"query": "pattern", "keyword": "pattern", "text": "pattern", "file": "path"},
    "ws_glob": {"query": "pattern", "file": "pattern", "name": "pattern", "glob": "pattern"},
    "ws_outline": {"file": "path", "target": "path"},
    "ws_links": {"file": "path", "target": "path"},
    "ws_tree": {"folder": "path", "dir": "path", "directory": "path"},
    "ws_coverage": {"path": "folder", "dir": "folder"},
    "ws_collect": {"target": "query", "name": "query", "cluster": "query", "pattern": "query"},
    "ws_read_pdf": {
        "file": "path",
        "target": "path",
        "keyword": "query",
        "search": "query",
        "withBoxes": "with_boxes",
        "boxes": "with_boxes",
        "layout": "with_boxes",
    },
}

#: ws_* 도구 명세 — 하네스 resource 팩
TOOL_SPECS: list[dict[str, Any]] = packs.tool_specs("resource", "tools.json")


#: PDF 쪽을 하나씩 차례로 넘겨 읽는 것이 이만큼 이어지면 도구 결과 머리에 "찾아서 읽기"를 알린다
PDF_PAGE_WALK_NOTICE = 5


class WorkspaceTools:
    def __init__(self, index: WorkspaceIndex, reads: Callable[[], list[dict[str, Any]]] = lambda: [],
                 pdf_trail: Optional[dict[str, list[int]]] = None) -> None:
        self.index = index
        self._reads = reads
        #: 대화별로 이어지는 PDF 쪽 읽기 흔적 {경로: [쪽, …]} — 서버가 호출 사이에 들고 있다
        self._pdf_trail = pdf_trail if pdf_trail is not None else {}

    def call(self, name: str, args: dict[str, Any]) -> str:
        fn = getattr(self, name, None)
        if not name.startswith("ws_") or fn is None:
            raise ValueError(f"알 수 없는 도구: {name}")
        # 흔한 인자 별칭 자동 정규화
        aliases = ARG_ALIASES.get(name, {})
        normalized_args = {aliases.get(k, k): v for k, v in args.items()}
        known = set(next((s["inputSchema"].get("properties", {}) for s in TOOL_SPECS if s["name"] == name), {}))
        unknown = sorted(set(normalized_args) - known)
        if unknown:
            raise ValueError(f"{name} 에 없는 인자: {', '.join(unknown)} (쓸 수 있는 인자: {', '.join(sorted(known)) or '없음'})")
        return _clip(fn(**normalized_args))

    # --- 도구 ---------------------------------------------------------------------

    def ws_overview(self) -> str:
        ix = self.index
        if not ix.files:
            return "마운트된 자료가 없다. 사용자에게 Resource Manager 에서 자료를 체크해 달라고 해라."
        return build_map(ix)

    def ws_collect(self, query: str = "", offset: int = 0) -> str:
        return collect(self.index, query, offset=offset)

    def ws_tree(self, path: str = "", depth: int = 2) -> str:
        ix = self.index
        base = _clean(path)
        depth = max(1, min(int(depth or 2), 6))
        rows = [f"루트: {_root_line(ix)}", f"[{base or '/'}] (depth {depth})"]
        folders: Counter = Counter()
        shown: list[FileEntry] = []
        for entry in ix.files:
            rel = entry.rel
            if base and not (rel == base or rel.startswith(base + "/")):
                continue
            rest = rel[len(base) + 1:] if base else rel
            parts = rest.split("/")
            if len(parts) <= depth:
                shown.append(entry)
            else:
                folders["/".join(parts[:depth])] += 1
        if not shown and not folders:
            return f"'{base}' 아래에 마운트된 파일이 없다. ws_tree() 로 루트부터 보라."
        for folder, n in sorted(folders.items()):
            rows.append(f"📁 {folder}/  (파일 {n}개 더 — ws_tree(path=\"{(base + '/' if base else '') + folder}\"))")
        for entry in shown:
            rows.append(_file_row(entry, base))
        return "\n".join(rows)

    def ws_glob(self, pattern: str) -> str:
        hits = self.index.glob(pattern)
        if not hits:
            if not self.index.roots:
                # 마운트가 비어 있으면 어떤 패턴도 맞지 않는다 — 말을 바꿔 가며 다시 찾지 않게 분명히 알린다.
                return (f"'{pattern}' 에 맞는 파일이 없다 — 마운트된 리소스 폴더가 없다. 다른 말로 다시 찾지 말고, "
                        "볼트 안 자료는 사용자가 리소스 폴더를 고르거나 @폴더 로 붙여야 읽을 수 있다고 알린다.")
            return f"'{pattern}' 에 맞는 파일이 없다 (루트: {_root_line(self.index)}). ws_overview 로 실제 파일 목록을 보고 고른다."
        return "\n".join([f"루트: {_root_line(self.index)}", f"{len(hits)}개"] + [_file_row(e) for e in hits[:120]]
                         + ([f"… 외 {len(hits) - 120}개"] if len(hits) > 120 else []))

    def ws_grep(self, pattern: str, regex: bool = False, path: str = "", glob: str = "", context: int = 0, offset: int = 0) -> str:
        try:
            rx = re.compile(pattern if regex else re.escape(pattern), re.I)
        except re.error as exc:
            return f"정규식 오류: {exc}"
        base = _clean(path)
        context = max(0, min(int(context or 0), 5))
        offset = max(0, int(offset or 0))
        globbed = {e.key for e in self.index.glob(glob)} if glob else None
        hits: list[tuple[FileEntry, int]] = []
        per_file: Counter = Counter()
        for entry in self.index.text_files():
            if base and not (entry.rel == base or entry.rel.startswith(base + "/")):
                continue
            if globbed is not None and entry.key not in globbed:
                continue
            for no, line in enumerate(entry.text_lines, 1):
                if rx.search(line):
                    hits.append((entry, no))
                    per_file[entry.key] += 1
        if not hits:
            return f"'{pattern}' 없음 (텍스트 파일 {len(self.index.text_files())}개 검색)."
        header = f"'{pattern}': {len(hits)}줄 · 파일 {len(per_file)}개"
        out = [header]
        reserved_for_more = 300
        budget = MAX_BYTES - len(header.encode("utf-8")) - reserved_for_more
        shown = 0
        last_file = None
        for entry, no in hits[offset:]:
            if last_file is not entry:
                block = [f"\n{entry.abs_path}  [{per_file[entry.key]}건{_rid(entry)}]"]
                last_file = entry
            else:
                block = []
            lo, hi = max(1, no - context), min(entry.lines, no + context)
            for ln in range(lo, hi + 1):
                mark = ":" if ln == no else "-"
                block.append(f"{ln}{mark} {entry.text_lines[ln - 1].strip()[:220]}")
            text = "\n".join(block)
            block_bytes = len(text.encode("utf-8")) + 1
            if budget - block_bytes < 0:
                break
            budget -= block_bytes
            out.append(text)
            shown += 1
        rest = len(hits) - offset - shown
        if rest > 0:
            out.append(f"\n… {rest}줄 더 있다 — ws_grep(pattern=\"{pattern}\", offset={offset + shown}) 또는 path/glob 로 좁혀라.")
        return "\n".join(out)

    def ws_plan(self, sections: Any = None, per: int = 2) -> str:
        """설계한 절마다 찾을 말 → 절마다 후보 원천 파일과 읽을 줄 범위. 흔한 말은 가볍게(IDF), 여러 말이 함께 맞을수록 위로."""
        items = _plan_items(sections)
        msg = "resource:messages.json"
        if not items:
            return packs.message(msg, "plan.empty")
        per = max(1, min(int(per or 2), 5))
        files = self.index.text_files()
        n = max(1, len(files))
        lowered = [(e, [ln.lower() for ln in e.text_lines],
                    " ".join([e.rel, e.title or "", *(h.text for h in e.headings)]).lower()) for e in files]
        rows = [packs.message(msg, "plan.head", sections=len(items), files=len(files))]
        for title, terms in items:
            df = {t: sum(1 for _, lines, meta in lowered if t in meta or any(t in ln for ln in lines)) for t in terms}
            scored = []
            for entry, lines, meta in lowered:
                hits = {t: [i for i, ln in enumerate(lines, 1) if t in ln] for t in terms}
                matched = [t for t in terms if hits[t] or t in meta]
                if not matched:
                    continue
                score = len(matched) * sum(math.log(1 + n / (1 + df[t])) * (math.log(1 + len(hits[t])) + (2 if t in meta else 0))
                                           for t in matched)
                scored.append((score, entry, hits, matched))
            scored.sort(key=lambda x: -x[0])
            rows.append(packs.message(msg, "plan.section", title=title, terms=" · ".join(terms)))
            if not scored:
                rows.append(packs.message(msg, "plan.none"))
                continue
            for _, entry, hits, matched in scored[:per]:
                lo, hi = _best_range(entry, hits)
                first = next((entry.text_lines[i - 1].strip() for i in range(lo, hi + 1)
                              if any(i in v for v in hits.values())), "")
                rows.append(packs.message(msg, "plan.row", path=entry.abs_path, start=lo, end=hi, rid=_rid(entry),
                                          matched=len(matched), total=len(terms), snippet=first[:60]))
        rows.append(packs.message(msg, "plan.tail"))
        return "\n".join(rows)

    def ws_outline(self, path: str) -> str:
        entry = self._file(path)
        rows = [f"{entry.abs_path}", f"{entry.lines}줄 · {entry.size:,}바이트{_rid(entry)} · 링크 {len(entry.links)}개 · 백링크 {len(self.index.backlinks.get(entry.key, []))}개"]
        if not entry.is_text:
            rows.append("텍스트가 아닌 파일이다 (PDF · 이미지 등). RM 에서 섹터를 만들면 resources.read(sectorId) 로 발췌를 읽을 수 있다.")
            return "\n".join(rows)
        if entry.frontmatter:
            rows.append(f"frontmatter (1~{entry.fm_end}줄):")
            for key, value in entry.frontmatter.items():
                if value in ("", [], None):
                    continue
                shown = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
                rows.append(f"  {key}: {shown[:200]}")
        if entry.headings:
            rows.append("제목 (줄: 제목):")
            for i, h in enumerate(entry.headings):
                end = (entry.headings[i + 1].line - 1) if i + 1 < len(entry.headings) else entry.lines
                rows.append(f"  {h.line}-{end}: {'#' * h.level} {h.text[:120]}")
        else:
            rows.append("제목 없음 — read_file 로 앞에서부터 읽는다.")
        if entry.lines > 800:
            rows.append("긴 파일: read_file 은 한 번에 800줄까지 보여 준다. 필요한 구간을 StartLine/EndLine 으로 나눠 읽어라.")
        return "\n".join(rows)

    def ws_links(self, path: str) -> str:
        entry = self._file(path)
        ix = self.index
        rows = [f"{entry.abs_path}{_rid(entry)}", f"나가는 링크 {len(entry.links)}개:"]
        seen: set[tuple[str, str]] = set()
        for link in entry.links:
            key = (link.target, link.resolved or link.outside or "")
            if key in seen:
                continue
            seen.add(key)
            if link.resolved:
                target = ix.by_key[link.resolved]
                rows.append(f"- L{link.line} [[{link.target}]] → {target.abs_path} ({target.lines}줄{_rid(target)})")
            elif link.outside:
                rows.append(f"- L{link.line} [[{link.target}]] → 마운트 밖: {link.outside} (읽으려면 사용자가 RM 에서 체크해야 한다)")
            else:
                rows.append(f"- L{link.line} [[{link.target}]] → 찾을 수 없음")
        back = ix.backlinks.get(entry.key, [])
        rows.append(f"들어오는 백링크 {len(back)}개:")
        for src_key, line in back[:60]:
            src = ix.by_key[src_key]
            rows.append(f"- {src.abs_path} L{line}{_rid(src)}")
        if len(back) > 60:
            rows.append(f"- … 외 {len(back) - 60}개")
        return "\n".join(rows)

    def ws_images(self, query: str = "", folder: str = "", offset: int = 0) -> str:
        """사진 · 그림 목록 — resource:<id> · 크기 · 이 사진을 붙여 쓴 노트의 줄(맥락)."""
        ix = self.index
        exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
        folder_n = folder.strip().strip("/").replace("\\", "/").lower()
        rx = None
        if query.strip():
            try:
                rx = re.compile(query.strip(), re.I)
            except re.error:
                rx = re.compile(re.escape(query.strip()), re.I)
        rows: list[str] = []
        for entry in ix.files:
            if os.path.splitext(entry.abs_path)[1].lower() not in exts:
                continue
            if folder_n and not entry.rel.lower().startswith(folder_n):
                continue
            contexts: list[str] = []
            for src_key, line in ix.backlinks.get(entry.key, [])[:3]:
                src = ix.by_key.get(src_key)
                if src is None:
                    continue
                around = [t for t in src.text_lines[max(0, line - 3):line + 2] if t.strip() and "![[" not in t and "](" not in t]
                note = " / ".join(" ".join(t.split())[:90] for t in around[-3:])
                head = next((h.text for h in reversed(src.headings) if h.line <= line), "")
                contexts.append(f"{src.rel} L{line}{f' §{head[:40]}' if head else ''}: {note}")
            blob = entry.rel + " " + " ".join(contexts)
            if rx is not None and not rx.search(blob):
                continue
            size = _image_size(entry.abs_path)
            rid = f"resource:{entry.resource_id}" if entry.resource_id else "(resourceId 없음 — 문서에 못 넣음)"
            rows.append(f"- {rid} · {entry.rel} · {entry.size // 1024}KB{f' · {size[0]}×{size[1]}' if size else ''}")
            rows.extend(f"    ↳ {c}" for c in contexts)
            if not contexts:
                rows.append("    ↳ (이 사진을 붙여 쓴 노트가 마운트 안에 없다 — 이름 · 폴더로만 짐작)")
        if not rows:
            has_vclips = any(e.rel.lower().endswith(".vclip/content.md") for e in ix.files)
            if has_vclips:
                return (
                    "로컬 이미지 파일은 없지만 마운트된 `.vclip` 스크랩 번들이 있다 — "
                    "`rs_clip_images` 로 스크랩 기사 안의 사진·캡처를 조회하고 `rs_image_edit` 로 볼트에 추출·크롭·리사이즈·하이라이트할 수 있다."
                )
            return "사진이 없다 (조건을 넓히거나 RM 에서 사진 폴더를 체크해 달라고 한다)."
        start = max(0, int(offset or 0))
        page = rows[start:start + 120]
        tail = f"\n… {len(rows) - start - 120}줄 더 — ws_images(offset={start + 120})" if start + 120 < len(rows) else ""
        vclip_hint = (
            "\n💡 `.vclip` 웹 스크랩 안의 원격/로컬 사진 조회는 `rs_clip_images`, 추출·크롭·리사이즈·하이라이트·합성은 `rs_image_edit` / `rs_image_compose` 를 사용한다."
            if any(e.rel.lower().endswith(".vclip/content.md") for e in ix.files)
            else ""
        )
        count = sum(1 for r in rows if r.startswith("- "))
        return f"[사진 {count}장 — 문서에는 resource:<id> 로 넣는다 · 맥락 줄은 그 사진이 무엇인지의 근거]\n" + "\n".join(page) + tail + vclip_hint

    def ws_find(self, field: str, value: str = "") -> str:
        field_l = field.strip().lower()
        counts: Counter = Counter()
        hits: list[FileEntry] = []
        for entry in self.index.files:
            for key, raw in entry.frontmatter.items():
                if key.lower() != field_l:
                    continue
                values = raw if isinstance(raw, list) else [raw]
                values = [str(v) for v in values if str(v).strip()]
                for v in values:
                    counts[v] += 1
                if value and any(value.lower() in v.lower() for v in values):
                    hits.append(entry)
        if not value:
            if not counts:
                return f"frontmatter 에 '{field}' 필드가 있는 파일이 없다."
            return "\n".join([f"'{field}' 값별 파일 수:"] + [f"- {v}: {n}" for v, n in counts.most_common(80)])
        if not hits:
            return f"{field}='{value}' 인 파일이 없다."
        return "\n".join([f"{field} ⊇ '{value}': {len(hits)}개"] + [_file_row(e) for e in hits[:120]])

    def ws_duplicates(self) -> str:
        groups = self.index.duplicates()
        if not groups:
            return "내용이 똑같은 파일이 없다."
        rows = [f"동일본 묶음 {len(groups)}개 (중복 파일 {sum(len(g) - 1 for g in groups)}개):"]
        for group in groups:
            first = group[0]
            rows.append(f"■ {os.path.basename(first.abs_path)} ×{len(group)} ({first.lines}줄) — 하나만 읽으면 된다: {first.abs_path}")
            rows += [f"   = {e.rel}" for e in group[1:8]]
            if len(group) > 8:
                rows.append(f"   = … 외 {len(group) - 8}개")
        return "\n".join(rows)

    def ws_diff(self, a: str, b: str) -> str:
        fa, fb = self._file(a), self._file(b)
        if fa.md5 == fb.md5:
            return f"두 파일은 내용이 똑같다.\n{fa.abs_path}\n{fb.abs_path}"
        diff = list(difflib.unified_diff(fa.text_lines, fb.text_lines, fromfile=fa.rel, tofile=fb.rel, lineterm="", n=1))
        return "\n".join(diff[:400]) + ("\n… (차이가 더 있다)" if len(diff) > 400 else "")

    def ws_coverage(self, folder: str = "") -> str:
        cov = compute_coverage(self.index, self._reads())
        if folder:
            base = _clean(folder)
            keep = lambda rel: rel == base or rel.startswith(base + "/")  # noqa: E731
            cov.full = [r for r in cov.full if keep(r)]
            cov.partial = [p for p in cov.partial if keep(p[0])]
            cov.unread = [r for r in cov.unread if keep(r)]
        return f"루트: {_root_line(self.index)}\n" + cov.render()

    def _page_walk(self, rel: str, pages: list[int], total: int = 0) -> str:
        """쪽을 차례로 넘기거나 같은 쪽을 반복 호출하고 있으면 알림 한 줄을 붙인다."""
        trail = self._pdf_trail.setdefault(rel, [])
        trail.extend(pages)
        del trail[:-40]
        if len(trail) >= 2 and trail[-1] == trail[-2]:
            same_run = 1
            for prev in reversed(trail[:-1]):
                if prev != trail[-1]:
                    break
                same_run += 1
            total_note = f" (총 {total}쪽)" if total else ""
            return (
                f"⚠ 이미 방금 읽은 같은 페이지(p.{trail[-1]}){total_note}를 {same_run}회 연속 반복 호출하고 있다. "
                "같은 페이지를 다시 읽지 말고 이미 확보한 본문으로 작업을 진행하라."
            )
        run = 1
        for a, b in zip(reversed(trail[:-1]), reversed(trail[1:])):
            if abs(b - a) > 2 or a == b:
                break
            run += 1
        if run < PDF_PAGE_WALK_NOTICE:
            return ""
        return (f"⚠ 이 PDF 를 쪽마다 차례로 넘기며 읽고 있다 (연속 {run}쪽). 찾는 내용이 있으면 ws_read_pdf(path, query='키워드') 로 "
                "쪽을 먼저 찾거나, 지식 덱이 첨부돼 있으면 knowledge.grep · knowledge.lookup 으로 위치부터 찾는다. "
                "사용자가 보고 있는 쪽 · 찍어 둔 마크는 작업대에 있다.")

    def ws_read_pdf(
        self,
        path: str,
        page: Optional[int] = None,
        pages: str = "",
        query: str = "",
        with_boxes: bool = False,
    ) -> str:
        """마운트된 PDF 파일의 페이지 목차 · 지정 페이지 원문(선택적으로 0..1000 bbox 포함) · 키워드 검색 결과를 반환한다."""
        entry = self._file(path)
        if not entry.abs_path.lower().endswith(".pdf"):
            return f"PDF 파일이 아닙니다: {entry.rel} (텍스트 파일은 read_file 로 읽으세요)"
        try:
            import pymupdf  # type: ignore
        except ImportError:
            try:
                import fitz as pymupdf  # type: ignore
            except ImportError:
                return "PDF 파싱 라이브러리(pymupdf)가 설치되어 있지 않습니다."

        def _bbox_1000(rect: Any, w: float, h: float) -> tuple[int, int, int, int]:
            x0, y0, x1, y1 = float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])
            pw, ph = max(w, 1.0), max(h, 1.0)
            clamp = lambda v: max(0, min(1000, int(round(v))))  # noqa: E731
            return (clamp(y0 / ph * 1000), clamp(x0 / pw * 1000), clamp(y1 / ph * 1000), clamp(x1 / pw * 1000))

        def _format_page_with_boxes(pg: Any, p_num: int, total_pages: int) -> str:
            w, h = float(pg.rect.width), float(pg.rect.height)
            parts: list[str] = [f"\n=== p.{p_num} / {total_pages} (좌표계: 0..1000 [ymin,xmin,ymax,xmax]) ==="]
            # 표 영역 먼저 추출
            table_rects: list[tuple[float, float, float, float]] = []
            try:
                found_tables = list(pg.find_tables().tables)
            except Exception:
                found_tables = []
            for t_idx, tbl in enumerate(found_tables, start=1):
                try:
                    t_bbox = tuple(tbl.bbox)
                    rows = [["" if c is None else str(c).replace("\n", " ").strip() for c in r] for r in tbl.extract()]
                    rows = [r for r in rows if any(r)]
                    if not rows:
                        continue
                    table_rects.append(t_bbox)
                    b = _bbox_1000(t_bbox, w, h)
                    preview_rows = [" | ".join(r)[:180] for r in rows[:8]]
                    more = f"\n  … 외 {len(rows) - 8}행" if len(rows) > 8 else ""
                    parts.append(
                        f"[table #{t_idx} @bbox({b[0]},{b[1]},{b[2]},{b[3]})]\n  "
                        + "\n  ".join(preview_rows)
                        + more
                    )
                except Exception:
                    continue

            # 텍스트 블록 (좌표 포함)
            raw_blocks = pg.get_text("blocks") or []
            raw_blocks.sort(key=lambda blk: (round(float(blk[1]), 1), round(float(blk[0]), 1)))
            blk_idx = 0
            for blk in raw_blocks:
                if len(blk) < 5:
                    continue
                txt = re.sub(r"\s+", " ", str(blk[4] or "")).strip()
                if not txt:
                    continue
                blk_idx += 1
                b = _bbox_1000((blk[0], blk[1], blk[2], blk[3]), w, h)
                parts.append(f"[blk #{blk_idx} @bbox({b[0]},{b[1]},{b[2]},{b[3]})] {txt[:260]}")
            if blk_idx == 0 and not table_rects:
                parts.append("(추출된 텍스트/표 없음 — 스캔본일 수 있음)")
            return "\n".join(parts)

        doc = pymupdf.open(entry.abs_path)
        try:
            total = len(doc)
            fname = os.path.basename(entry.rel)
            if total == 0:
                return f"{entry.rel}: 빈 PDF (0페이지)"

            # 1) 키워드 검색 모드 (정규화 bbox 함께 제공)
            if query and query.strip():
                needle = query.strip().lower()
                compact_needle = re.sub(r"\s+", "", needle)
                hits: list[str] = []
                for idx in range(total):
                    pg = doc[idx]
                    txt = pg.get_text("text") or ""
                    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                    matched_lines = [
                        ln for ln in lines
                        if needle in ln.lower() or (len(compact_needle) >= 3 and compact_needle in re.sub(r"\s+", "", ln.lower()))
                    ]
                    if matched_lines:
                        snippet = matched_lines[0][:160]
                        bbox_tag = ""
                        try:
                            w, h = float(pg.rect.width), float(pg.rect.height)
                            rects = pg.search_for(query.strip())
                            if rects:
                                b = _bbox_1000((rects[0].x0, rects[0].y0, rects[0].x1, rects[0].y1), w, h)
                                bbox_tag = f"@bbox({b[0]},{b[1]},{b[2]},{b[3]})"
                            else:
                                for blk in pg.get_text("blocks") or []:
                                    if len(blk) >= 5:
                                        btxt = re.sub(r"\s+", " ", str(blk[4] or "")).lower()
                                        if needle in btxt or (len(compact_needle) >= 3 and compact_needle in re.sub(r"\s+", "", btxt)):
                                            b = _bbox_1000((blk[0], blk[1], blk[2], blk[3]), w, h)
                                            bbox_tag = f"@bbox({b[0]},{b[1]},{b[2]},{b[3]})"
                                            break
                        except Exception:
                            bbox_tag = ""
                        hits.append(
                            f"- p.{idx + 1}{f' {bbox_tag}' if bbox_tag else ''}: {snippet}\n"
                            f"  → 인용 예시: <<resource: [[{fname}]] #p{idx + 1}{bbox_tag} | {snippet[:80]}>>"
                        )
                if not hits:
                    return f"{entry.rel} (총 {total}쪽): '{query}' 일치 구간 없음"
                return "\n".join([f"{entry.rel} (총 {total}쪽) · '{query}' 검색 결과 {len(hits)}페이지:"] + hits)

            # 2) 특정 페이지 / 범위 읽기 모드 (범위 초과는 1쪽 클램핑 대신 명시적 오류로 루프 차단)
            target_pages: list[int] = []
            if page is not None:
                req_page = int(page)
                if req_page < 1 or req_page > total:
                    return (
                        f"오류: 요청한 페이지(p.{req_page})가 문서 범위(1~{total}쪽)를 벗어났습니다. "
                        f"`{entry.rel}` 은(는) 총 {total}쪽이 전부이므로 더 이상 다음 페이지를 호출하지 마세요."
                    )
                target_pages.append(req_page)
            elif pages and pages.strip():
                for part in pages.split(","):
                    part = part.strip()
                    if "-" in part:
                        a_s, _, b_s = part.partition("-")
                        try:
                            a_raw, b_raw = int(a_s), int(b_s)
                            if a_raw > total or b_raw < 1 or a_raw > b_raw:
                                continue
                            a, b = max(1, a_raw), min(total, b_raw)
                            target_pages.extend(range(a, b + 1))
                        except ValueError:
                            continue
                    else:
                        try:
                            p_num = int(part)
                            if 1 <= p_num <= total:
                                target_pages.append(p_num)
                        except ValueError:
                            continue
                target_pages = sorted(dict.fromkeys(target_pages))[:10]
                if not target_pages:
                    return (
                        f"오류: 요청한 페이지 범위('{pages}')에 유효한 페이지가 없습니다. "
                        f"`{entry.rel}` 은(는) 총 {total}쪽(1~{total})입니다."
                    )

            if target_pages:
                out = [f"{entry.rel} (총 {total}쪽 · 절대경로: {entry.abs_path})"]
                walk = self._page_walk(entry.rel, target_pages, total=total)
                if walk:
                    out.append(walk)
                for p_num in target_pages:
                    pg = doc[p_num - 1]
                    if with_boxes:
                        out.append(_format_page_with_boxes(pg, p_num, total))
                    else:
                        raw_text = (pg.get_text("text") or "").strip()
                        out.append(f"\n=== p.{p_num} / {total} ===\n{raw_text or '(추출된 텍스트 없음 — 스캔본일 수 있음)'}")
                if total in target_pages:
                    out.append(f"\n[문서 끝: p.{total}/{total} — 더 이상 다음 페이지 없음]")
                return "\n".join(out)

            # 3) 개요/목차 모드 (60p+ 대응)
            out = [f"{entry.rel} (총 {total}쪽 · 절대경로: {entry.abs_path})"]
            toc = doc.get_toc() or []
            if toc:
                out.append("목차(TOC):")
                for lvl, title, p_num in toc[:40]:
                    out.append(f"{'  ' * max(0, int(lvl) - 1)}- p.{p_num} {title}")
            out.append("페이지별 첫 줄 미리보기:")
            for idx in range(min(total, 80)):
                txt = (doc[idx].get_text("text") or "").strip()
                first_lines = [ln.strip() for ln in txt.splitlines() if ln.strip()][:2]
                preview = " / ".join(first_lines)[:140] if first_lines else "(텍스트 없음)"
                out.append(f"- p.{idx + 1}: {preview}")
            if total > 80:
                out.append(f"… 외 {total - 80}페이지 (ws_read_pdf(path, query=...) 또는 page=N 으로 조회)")
            return "\n".join(out)
        finally:
            doc.close()

    # --- 내부 --------------------------------------------------------------------

    def _file(self, path: str) -> FileEntry:
        entry = self.index.get(path)
        if entry is None:
            near = [e.rel for e in self.index.files if os.path.basename(path).lower() in e.rel.lower()][:5]
            hint = f" 비슷한 파일: {', '.join(near)}" if near else " ws_glob 이나 ws_tree 로 경로를 확인하라."
            raise ValueError(f"마운트 안에 없는 파일: {path}.{hint}")
        return entry

    def _coverage_line(self) -> str:
        try:
            cov = compute_coverage(self.index, self._reads())
        except Exception:
            return ""
        s = cov.summary()
        return f"읽은 범위: 전부 {s['fullyRead']} · 일부 {s['partiallyRead']} · 안 읽음 {s['unread']} (텍스트 {s['files']}개)"


def overview_text(ix: WorkspaceIndex, coverage_line: str = "", *, folder_limit: int = 60) -> str:
    texts = ix.text_files()
    total_lines = sum(e.lines for e in texts)
    links = sum(len(e.links) for e in ix.files)
    resolved = sum(1 for e in ix.files for link in e.links if link.resolved)
    outside = sum(1 for e in ix.files for link in e.links if link.outside)
    dups = ix.duplicates()
    rows = [
        f"루트: {_root_line(ix)}",
        f"파일 {len(ix.files)}개 (텍스트 {len(texts)} · 그 밖 {len(ix.files) - len(texts)}) · {total_lines:,}줄"
        f" · 동일본 묶음 {len(dups)}개(중복 {sum(len(g) - 1 for g in dups)}개)"
        f" · 위키링크 {links:,}개(마운트 안 {resolved:,} · 마운트 밖 {outside:,})",
    ]
    if ix.missing:
        rows.append(f"디스크에 없는 자료 {len(ix.missing)}개: " + ", ".join(os.path.basename(m) for m in ix.missing[:5]))
    if coverage_line:
        rows.append(coverage_line)
    folders: Counter = Counter()
    for entry in ix.files:
        parts = entry.rel.split("/")
        folders["/".join(parts[:-1][:3]) or "."] += 1
    rows.append("폴더 (상대 경로 · 파일 수):")
    for folder, n in sorted(folders.items())[:folder_limit]:
        rows.append(f"- {folder}/ ({n})")
    if len(folders) > folder_limit:
        rows.append(f"- … 외 폴더 {len(folders) - folder_limit}개 (ws_tree 로)")
    hubs = sorted(ix.backlinks.items(), key=lambda kv: -len(kv[1]))[:8]
    if hubs:
        rows.append("링크가 많이 모이는 파일 (백링크 수):")
        rows += [f"- {ix.by_key[k].rel} ({len(v)})" for k, v in hubs]
    kinds: Counter = Counter()
    for entry in ix.files:
        kind = entry.frontmatter.get("유형") or entry.frontmatter.get("type")
        if isinstance(kind, str) and kind:
            kinds[kind] += 1
    if kinds:
        rows.append("frontmatter 유형: " + ", ".join(f"{k} {n}" for k, n in kinds.most_common(10)))
    return "\n".join(rows)


def _root_line(ix: WorkspaceIndex) -> str:
    if len(ix.roots) == 1:
        return ix.roots[0]
    return " · ".join(f"R{i + 1}={r}" for i, r in enumerate(ix.roots)) or "(없음)"


_PLAN_SPLIT = re.compile(r"[\s,·|/]+")


def _plan_items(sections: Any) -> list[tuple[str, list[str]]]:
    """[{title, query}] · ["제목: 말 말"] · 줄바꿈으로 나눈 글 → (절 제목, 찾을 말 목록). 말은 2자 이상 · 절마다 8개까지."""
    raw = sections
    if isinstance(raw, str):
        raw = [ln for ln in raw.splitlines() if ln.strip()]
    out: list[tuple[str, list[str]]] = []
    for item in raw or []:
        if isinstance(item, dict):
            title, query = str(item.get("title") or "").strip(), str(item.get("query") or "").strip()
        else:
            title, _, query = str(item).partition(":")
            title, query = title.strip(), query.strip()
        words = [w.lower() for w in _PLAN_SPLIT.split(query or title) if len(w) >= 2]
        terms = list(dict.fromkeys(words))[:8]
        if title or terms:
            out.append((title or " ".join(terms), terms))
    return out[:20]


def _best_range(entry: FileEntry, hits: dict[str, list[int]]) -> tuple[int, int]:
    """맞은 줄이 가장 많은 제목 구간(없으면 가장 빽빽한 곳 앞뒤 15줄) — 한 번에 읽기 좋게 120줄까지."""
    lines = sorted({i for v in hits.values() for i in v})
    if not lines:
        return 1, min(entry.lines or 1, 60)
    spans = [(h.line, (entry.headings[k + 1].line - 1) if k + 1 < len(entry.headings) else entry.lines)
             for k, h in enumerate(entry.headings)]
    if spans:
        lo, hi = max(spans, key=lambda s: (sum(1 for i in lines if s[0] <= i <= s[1]), -(s[1] - s[0])))
        if any(lo <= i <= hi for i in lines):
            return lo, min(hi, lo + 119)
    center = max(lines, key=lambda c: sum(1 for i in lines if abs(i - c) <= 15))
    return max(1, center - 15), min(entry.lines, center + 15)


def _rid(entry: FileEntry) -> str:
    return f" · resourceId={entry.resource_id}" if entry.resource_id else ""


def _file_row(entry: FileEntry, base: str = "") -> str:
    rel = entry.rel[len(base) + 1:] if base and entry.rel.startswith(base + "/") else entry.rel
    size = f"{entry.lines}줄" if entry.is_text else f"{entry.size:,}B 텍스트 아님"
    summary = entry.summary.strip().replace("\n", " ")
    return f"- {rel} ({size}{_rid(entry)})" + (f" — {summary[:70]}" if summary else "")


def _clean(path: Optional[str]) -> str:
    return (path or "").replace("\\", "/").strip().strip("/").lstrip("./")


def _clip(text: str) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= MAX_BYTES:
        return text
    cut = raw[: MAX_BYTES - 150].decode("utf-8", errors="ignore")
    return cut + "\n… (결과가 길어 잘랐다 — path · glob · offset 으로 좁혀 다시 불러라)"


def _image_size(path: str) -> Optional[tuple[int, int]]:
    """사진 가로×세로 (Pillow 가 있으면 · 없거나 못 읽으면 None). SVG 는 viewBox 에서."""
    if path.lower().endswith(".svg"):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                head = fh.read(4000)
            m = re.search(r'viewBox="[\d.\-]+\s+[\d.\-]+\s+([\d.]+)\s+([\d.]+)"', head)
            return (int(float(m.group(1))), int(float(m.group(2)))) if m else None
        except OSError:
            return None
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception:  # noqa: BLE001
        return None
