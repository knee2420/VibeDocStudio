"""Spec-Kit Feature 002 드라이버: mcp-vault-fs + mcp-resource (ws_* 14종 + res_mark_* 2종)."""
from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Optional

from ..contracts import KernelEffect, SessionStateStore, ToolDualOutput

_TEXT_EXTS = {".md", ".txt", ".csv", ".json", ".yaml", ".yml", ".outline", ".py", ".ts", ".tsx"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".avif"}
_SKIP_DIRS = {".git", ".vibe", "node_modules", "__pycache__", ".venv", ".obsidian"}

# --- intents.ko 정규식 (Spec-Kit 002 Contract) --------------------------------
_CASUAL_EXCLUSION_RE = re.compile(r"전체적|전반적|모든\s*면|모든\s*각도|모든\s*관점")
_FULL_READ_EXPLICIT_RE = re.compile(
    r"(?:전수\s*(?:조사|검사|확인)|(?:모든|전체|전부)\s*(?:파일|문서|자료)|"
    r"(?:빠짐없이|빠짐\s*없이|하나도\s*빠짐없이|샅샅이|통째로?)\s*(?:다\s*)?(?:읽|확인|검토|비교)|"
    r"(?:파일|문서|자료)(?:들을?|를?)\s*(?:모두|전부|다)\s*(?:읽|확인|검토))"
)
_CATEGORY_PLURAL_RE = re.compile(
    r"(?P<target>[a-zA-Z0-9가-힣_-]+)\s?들(?:을|를|의|에서|이|은|는)?\s*(?:다|전부|모두|싹)?\s*(?:을\s*)?"
    r"(?:읽|확인|검토|비교|분석|정리|요약|종합|모아|훑|살펴|추려|표로|묶어|대조)"
)
_ALL_OF_TARGET_RE = re.compile(r"(?:모든|전체)\s+(?P<target>[a-zA-Z0-9가-힣_-]{2,})")
_NOT_TARGETS = frozenset({
    "것", "그", "그것", "내용", "너희", "문서", "분", "사람", "여러분",
    "우리", "이", "이것", "자료", "저", "저희", "파일",
})

# --- lexicon.ko 분류 정규식 ---------------------------------------------------
_SCAFFOLD_DIR_RE = re.compile(r"(^|/)_?(templates?|examples?|samples?|양식|템플릿|예시)/", re.I)
_SCAFFOLD_NAME_RE = re.compile(
    r"^(template|템플릿|양식|sample|example|예시)([_\s.-]|$)|[_\s.-](template|템플릿|양식|sample|example|예시)$|!\(Template\)",
    re.I,
)
_DRAFT_RE = re.compile(r"검토\s*중|초안|작성\s*중|미확정|draft|wip", re.I)
_WIKILINK_RE = re.compile(r"\[\[([^\[\]\n]+)\]\]")
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)


def detect_full_read_intent(text: str) -> tuple[bool, Optional[str]]:
    if not text:
        return False, None
    clean = re.sub(r"\[.*?\]", "", text)
    if _CASUAL_EXCLUSION_RE.search(clean) and not _FULL_READ_EXPLICIT_RE.search(clean):
        return False, None
    for rx in (_CATEGORY_PLURAL_RE, _ALL_OF_TARGET_RE):
        for m in rx.finditer(clean):
            target = m.group("target")
            if len(target) > 2:
                target = re.sub(r"(에서|으로|에게|로|을|를|은|는|이|가|의|과|와)$", "", target)
            if target not in _NOT_TARGETS:
                return True, target
    if _FULL_READ_EXPLICIT_RE.search(clean):
        return True, None
    return False, None


def _parse_frontmatter(text: str) -> dict[str, str]:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}
    fm: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.lstrip().startswith("-"):
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip().strip('"').strip("'")
    return fm


def _is_scaffold(rel: str, fm: dict[str, str]) -> bool:
    name = Path(rel).stem
    return bool(
        _SCAFFOLD_DIR_RE.search(rel)
        or _SCAFFOLD_NAME_RE.search(name)
        or "템플릿" in fm.get("유형", "")
    )


def _is_draft(rel: str, fm: dict[str, str]) -> bool:
    return bool(
        _DRAFT_RE.search(rel)
        or _DRAFT_RE.search(fm.get("상태", ""))
        or _DRAFT_RE.search(fm.get("status", ""))
    )


def _match_cluster(rel: str, fm: dict[str, str]) -> list[str]:
    rel_l = rel.lower()
    name = Path(rel).name
    name_l = name.lower()
    clusters: list[str] = []
    if (
        re.search(r"\bD\d+_", rel, re.I)
        or "/decisions/" in rel_l
        or rel_l.startswith("decisions/")
        or "결정" in name
        or "decision" in name_l
        or "결정" in fm.get("유형", "")
        or "결정" in fm.get("상태", "")
    ):
        if not _is_scaffold(rel, fm):
            clusters.append("결정 카드")
    if re.search(r"\bagenda\b|회의록|minutes", name, re.I) or "회의" in fm.get("유형", ""):
        clusters.append("회의록")
    if (
        re.search(r"template|템플릿|!\(Template\)", rel, re.I)
        or "templates" in rel_l.split("/")
        or "템플릿" in fm.get("유형", "")
    ):
        clusters.append("템플릿")
    if re.search(r"/outputs/|산출물", rel, re.I) or rel_l.startswith("outputs/") or re.match(r"^\d+\.\d+_", name):
        clusters.append("산출물")
    fm_type = fm.get("유형") or fm.get("type")
    if fm_type and fm_type not in clusters:
        clusters.append(fm_type)
    return clusters


def resolve_vault_resource(
    vault_root: Path,
    raw_target: str,
    active_path: Optional[str] = None,
) -> Optional[Path]:
    """Spec-Kit Feature 001 공용 경로 해석 + 마운트 탈출 차단."""
    root = vault_root.resolve()
    cleaned = (raw_target or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("[[") and cleaned.endswith("]]"):
        cleaned = cleaned[2:-2].split("|", 1)[0].split("#", 1)[0].strip()
    for prefix in ("vault://", "vault:"):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix):]
    cleaned = cleaned.replace("\\", "/").strip("/")
    if not cleaned:
        return None

    # 경로 탈출 방지
    candidates: list[Path] = []
    active_dir = Path(active_path).parent if active_path else Path(".")
    for base in (root, root / active_dir, root / active_dir / "sources", root / active_dir / "resources"):
        cand = (base / cleaned).resolve()
        if cand == root or root in cand.parents:
            candidates.append(cand)
        else:
            return None  # MOUNT_DENIED

    for cand in candidates:
        if cand.exists():
            return cand

    # 옵시디언식 볼트 전체 탐색 (상대경로 · 파일명 · stem · .vclip 번들)
    target_l = cleaned.lower()
    target_name_l = Path(cleaned).name.lower()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for d in dirnames:
            if d.lower().endswith(".vclip") and (d.lower() == target_name_l or d[:-6].lower() == target_name_l):
                return (Path(dirpath) / d).resolve()
        for fn in filenames:
            p = (Path(dirpath) / fn).resolve()
            rel = p.relative_to(root).as_posix().lower()
            if rel == target_l or fn.lower() == target_name_l or Path(fn).stem.lower() == target_name_l:
                return p
    return None


class ResourceDriver:
    """볼트 탐색 · PDF bbox 읽기 · 비파괴 마킹 드라이버."""

    def __init__(self, store: SessionStateStore, session_id: str) -> None:
        self.store = store
        self.session_id = session_id

    def _vault_root(self) -> Path:
        st = self.store.load(self.session_id)
        vr = st.get("vaultRoot")
        if not vr or not Path(vr).is_dir():
            raise ValueError(f"MOUNT_DENIED: 유효한 볼트 루트가 설정되지 않았습니다 ({vr})")
        return Path(vr).resolve()

    def _active_path(self) -> Optional[str]:
        return self.store.load(self.session_id).get("activePath")

    def _scan_files(self) -> list[dict[str, Any]]:
        root = self._vault_root()
        items: list[dict[str, Any]] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.endswith(".vclip")]
            for fn in sorted(filenames):
                p = Path(dirpath) / fn
                rel = p.relative_to(root).as_posix()
                ext = p.suffix.lower()
                fm: dict[str, str] = {}
                lines = 0
                digest = ""
                if ext in _TEXT_EXTS and p.stat().st_size < 2_000_000:
                    try:
                        txt = p.read_text(encoding="utf-8", errors="replace")
                        lines = txt.count("\n") + 1
                        fm = _parse_frontmatter(txt) if ext == ".md" else {}
                        digest = hashlib.sha256(txt.encode("utf-8", errors="ignore")).hexdigest()[:16]
                    except OSError:
                        pass
                items.append({
                    "path": p,
                    "rel": rel,
                    "ext": ext,
                    "size": p.stat().st_size,
                    "lines": lines,
                    "fm": fm,
                    "scaffold": _is_scaffold(rel, fm),
                    "draft": _is_draft(rel, fm),
                    "clusters": _match_cluster(rel, fm),
                    "hash": digest,
                })
        return items

    def _ensure_inside(self, raw_path: str) -> tuple[Path, str]:
        root = self._vault_root()
        if Path(raw_path).is_absolute():
            p = Path(raw_path).resolve()
            if p != root and root not in p.parents:
                raise ValueError(f"MOUNT_DENIED: 마운트 밖 경로 접근 차단 ({raw_path})")
            if not p.exists():
                raise ValueError(f"파일을 찾을 수 없습니다: {raw_path}")
            return p, p.relative_to(root).as_posix()
        resolved = resolve_vault_resource(root, raw_path, self._active_path())
        if resolved is None:
            raise ValueError(f"MOUNT_DENIED 또는 미존재 경로: {raw_path}")
        return resolved, resolved.relative_to(root).as_posix()

    # --- mcp-vault-fs ---------------------------------------------------------

    def read_file(self, path: str, start_line: int = 1, end_line: Optional[int] = None) -> ToolDualOutput:
        p, rel = self._ensure_inside(path)
        if p.is_dir():
            return ToolDualOutput(for_llm=f"디렉터리입니다: {rel}", ok=False, error_code="IS_DIRECTORY")
        if p.suffix.lower() == ".pdf":
            return self.ws_read_pdf(rel)
        text = p.read_text(encoding="utf-8", errors="replace")
        all_lines = text.splitlines()
        s = max(1, int(start_line or 1))
        e = min(len(all_lines), int(end_line)) if end_line else min(len(all_lines), s + 299)
        body = "\n".join(f"{i}: {all_lines[i - 1]}" for i in range(s, e + 1))
        delta = self.store.record_read(self.session_id, rel, f"L{s}-L{e}")
        return ToolDualOutput(
            for_llm=f"[{rel} L{s}-L{e} / 총 {len(all_lines)}줄]\n{body[:8000]}",
            read_paths_delta=delta,
            data={"path": rel, "startLine": s, "endLine": e, "totalLines": len(all_lines)},
        )

    def vf_stat(self, path: str = "") -> ToolDualOutput:
        root = self._vault_root()
        target = root if not path else self._ensure_inside(path)[0]
        if target.is_file():
            st = target.stat()
            rel = target.relative_to(root).as_posix()
            return ToolDualOutput(for_llm=f"[파일] {rel} · {st.st_size}B")
        files = [f for f in self._scan_files() if not path or f["rel"].startswith(path.strip("/") + "/")]
        ext_counts = Counter(f["ext"] or "(none)" for f in files)
        summary = ", ".join(f"{k}:{v}" for k, v in ext_counts.most_common(8))
        return ToolDualOutput(for_llm=f"[폴더] {path or '/'} · 파일 {len(files)}개 ({summary})")

    def vf_list(self, path: str = "") -> ToolDualOutput:
        return self.ws_tree(path=path, depth=2)

    # --- mcp-resource (ws_* 14종) --------------------------------------------

    def ws_overview(self) -> ToolDualOutput:
        files = self._scan_files()
        if not files:
            return ToolDualOutput(for_llm="마운트된 볼트에 파일이 없습니다.")
        cluster_counts: Counter[str] = Counter()
        draft_counts: Counter[str] = Counter()
        for f in files:
            for c in f["clusters"]:
                if f["draft"]:
                    draft_counts[c] += 1
                else:
                    cluster_counts[c] += 1
        lines = [f"[자료 지도] 루트: {self._vault_root().name} · 총 파일 {len(files)}개"]
        for cname, cnt in cluster_counts.most_common(8):
            d = draft_counts.get(cname, 0)
            lines.append(f"- 군집 '{cname}': 확정 {cnt}개" + (f" / 초안 {d}개" if d else ""))
        top_files = [f["rel"] for f in files[:15]]
        lines.append("주요 파일:\n" + "\n".join(f"  - {r}" for r in top_files))
        return ToolDualOutput(for_llm="\n".join(lines), data={"totalFiles": len(files)})

    def ws_collect(self, query: str, offset: int = 0) -> ToolDualOutput:
        q = (query or "").strip()
        files = self._scan_files()
        matched: list[dict[str, Any]] = []
        if "=" in q:
            k, v = [x.strip() for x in q.split("=", 1)]
            matched = [f for f in files if v.lower() in f["fm"].get(k, "").lower()]
        elif any(ch in q for ch in "*?[]"):
            matched = [f for f in files if fnmatch.fnmatch(f["rel"].lower(), q.lower()) or fnmatch.fnmatch(Path(f["rel"]).name.lower(), q.lower())]
        else:
            ql = q.lower()
            matched = [
                f for f in files
                if any(ql in c.lower() for c in f["clusters"]) or ql in f["rel"].lower()
            ]
        primary = [f for f in matched if not f["draft"] and not f["scaffold"]]
        drafts = [f for f in matched if f["draft"]]
        scaffolds = [f for f in matched if f["scaffold"]]
        seen_hash: set[str] = set()
        unique_primary: list[dict[str, Any]] = []
        for f in primary:
            h = f["hash"] or f["rel"]
            if h not in seen_hash:
                seen_hash.add(h)
                unique_primary.append(f)
        page = unique_primary[offset : offset + 40]
        rows = [f"[ws_collect '{q}'] 본 대상 {len(primary)}개 (고유 {len(unique_primary)}개) · 초안 {len(drafts)}개 · 서식 {len(scaffolds)}개"]
        for f in page:
            rows.append(f"  - {f['rel']} ({f['lines']}줄)")
        if drafts:
            rows.append("  [초안 · 미확정]: " + ", ".join(f["rel"] for f in drafts[:10]))
        if scaffolds:
            rows.append("  [서식 · 예시]: " + ", ".join(f["rel"] for f in scaffolds[:10]))
        return ToolDualOutput(
            for_llm="\n".join(rows),
            data={
                "primaryUnique": [f["rel"] for f in unique_primary],
                "drafts": [f["rel"] for f in drafts],
                "scaffolds": [f["rel"] for f in scaffolds],
            },
        )

    def ws_tree(self, path: str = "", depth: int = 2) -> ToolDualOutput:
        base = path.replace("\\", "/").strip("/")
        depth = max(1, min(int(depth or 2), 6))
        files = self._scan_files()
        shown: list[str] = []
        for f in files:
            rel = f["rel"]
            if base and not (rel == base or rel.startswith(base + "/")):
                continue
            rest = rel[len(base) + 1 :] if base else rel
            if len(rest.split("/")) <= depth:
                shown.append(f"- {rel} ({f['lines']}줄)")
        return ToolDualOutput(for_llm=f"[트리 /{base}] (depth={depth}, {len(shown)}건)\n" + "\n".join(shown[:80]))

    def ws_glob(self, pattern: str) -> ToolDualOutput:
        pat = pattern.lower()
        hits = [f["rel"] for f in self._scan_files() if fnmatch.fnmatch(f["rel"].lower(), pat) or fnmatch.fnmatch(Path(f["rel"]).name.lower(), pat)]
        return ToolDualOutput(for_llm=f"[ws_glob '{pattern}'] {len(hits)}건\n" + "\n".join(f"- {h}" for h in hits[:80]))

    def ws_grep(self, pattern: str, regex: bool = False, path: str = "", glob: str = "", context: int = 0, offset: int = 0) -> ToolDualOutput:
        rx = re.compile(pattern, re.I) if regex else re.compile(re.escape(pattern), re.I)
        base = path.replace("\\", "/").strip("/")
        hits: list[str] = []
        for f in self._scan_files():
            if f["ext"] not in _TEXT_EXTS:
                continue
            if base and not (f["rel"] == base or f["rel"].startswith(base + "/")):
                continue
            if glob and not fnmatch.fnmatch(Path(f["rel"]).name.lower(), glob.lower()):
                continue
            try:
                lines = f["path"].read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for idx, line in enumerate(lines, 1):
                if rx.search(line):
                    hits.append(f"{f['rel']}:{idx}: {line.strip()[:160]}")
        page = hits[offset : offset + 40]
        return ToolDualOutput(
            for_llm=f"[ws_grep '{pattern}'] 총 {len(hits)}건 (표시 {len(page)}건)\n" + "\n".join(page)
            + ("\n(후보 탐색 결과입니다. 근거 인용 전 반드시 read_file 로 원문을 확인하세요.)" if page else "")
        )

    def ws_outline(self, path: str) -> ToolDualOutput:
        p, rel = self._ensure_inside(path)
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        headings = [f"L{i}: {ln.strip()}" for i, ln in enumerate(lines, 1) if ln.lstrip().startswith("#")]
        links = _WIKILINK_RE.findall("\n".join(lines))
        return ToolDualOutput(
            for_llm=f"[ws_outline] {rel} · 총 {len(lines)}줄 · 링크 {len(links)}개\n" + "\n".join(headings[:60])
        )

    def ws_links(self, path: str) -> ToolDualOutput:
        p, rel = self._ensure_inside(path)
        text = p.read_text(encoding="utf-8", errors="replace")
        outgoing = sorted(set(m.split("|", 1)[0].split("#", 1)[0].strip() for m in _WIKILINK_RE.findall(text)))
        stem = p.stem.lower()
        incoming: list[str] = []
        for f in self._scan_files():
            if f["rel"] == rel or f["ext"] != ".md":
                continue
            txt = f["path"].read_text(encoding="utf-8", errors="replace").lower()
            if f"[[{stem}" in txt or f"[[{rel.lower()}" in txt:
                incoming.append(f["rel"])
        return ToolDualOutput(
            for_llm=f"[ws_links] {rel}\n- 나가는 링크({len(outgoing)}): {', '.join(outgoing[:25])}\n- 백링크({len(incoming)}): {', '.join(incoming[:25])}"
        )

    def ws_find(self, field: str, value: Optional[str] = None) -> ToolDualOutput:
        files = self._scan_files()
        if not value:
            counts = Counter(f["fm"].get(field, "(없음)") for f in files if f["ext"] == ".md")
            return ToolDualOutput(for_llm=f"[ws_find {field}] " + ", ".join(f"{k}:{v}" for k, v in counts.most_common(15)))
        hits = [f["rel"] for f in files if value.lower() in f["fm"].get(field, "").lower()]
        return ToolDualOutput(for_llm=f"[ws_find {field}={value}] {len(hits)}건\n" + "\n".join(f"- {h}" for h in hits[:60]))

    def ws_duplicates(self) -> ToolDualOutput:
        by_hash: dict[str, list[str]] = {}
        for f in self._scan_files():
            if f["hash"]:
                by_hash.setdefault(f["hash"], []).append(f["rel"])
        dups = [grp for grp in by_hash.values() if len(grp) > 1]
        if not dups:
            return ToolDualOutput(for_llm="[ws_duplicates] 중복 파일 없음")
        return ToolDualOutput(for_llm="[ws_duplicates]\n" + "\n".join(f"- 동일본({len(g)}): {', '.join(g)}" for g in dups[:20]))

    def ws_diff(self, a: str, b: str) -> ToolDualOutput:
        pa, ra = self._ensure_inside(a)
        pb, rb = self._ensure_inside(b)
        la = pa.read_text(encoding="utf-8", errors="replace").splitlines()
        lb = pb.read_text(encoding="utf-8", errors="replace").splitlines()
        diff = list(difflib.unified_diff(la, lb, fromfile=ra, tofile=rb, lineterm=""))
        return ToolDualOutput(for_llm="\n".join(diff[:120]) or f"[ws_diff] {ra} 와 {rb} 내용 동일")

    def ws_plan(self, sections: list[dict[str, Any]], per: int = 2) -> ToolDualOutput:
        if not sections:
            return ToolDualOutput(for_llm='sections 가 비었다 — [{"title": "절 제목", "query": "키워드"}] 형식으로 전달하세요.', ok=False)
        files = [f for f in self._scan_files() if f["ext"] in _TEXT_EXTS]
        per = max(1, min(int(per or 2), 5))
        out = [f"[원천 계획] 절 {len(sections)}개 · 텍스트 파일 {len(files)}개 탐색"]
        for sec in sections:
            title = str(sec.get("title") or "")
            q = str(sec.get("query") or title)
            terms = [t for t in re.split(r"\s+", q.strip()) if len(t) >= 2]
            scored: list[tuple[int, str, int, str]] = []
            for f in files:
                try:
                    lines = f["path"].read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                for idx, ln in enumerate(lines, 1):
                    hits = sum(1 for t in terms if t.lower() in ln.lower())
                    if hits > 0:
                        scored.append((hits, f["rel"], idx, ln.strip()[:100]))
                        break
            scored.sort(key=lambda x: -x[0])
            out.append(f"§ {title} — 찾은 말: {' '.join(terms)}")
            if not scored:
                out.append("  (맞는 원천 없음 — '[확인 필요]')")
            for hits, rel, idx, snippet in scored[:per]:
                out.append(f'  {rel}:L{max(1, idx - 2)}-L{idx + 8} · 맞은 말 {hits}/{len(terms)} · "{snippet}"')
        return ToolDualOutput(for_llm="\n".join(out))

    def ws_coverage(self, folder: str = "") -> ToolDualOutput:
        base = folder.replace("\\", "/").strip("/")
        files = [
            f for f in self._scan_files()
            if (not base or f["rel"].startswith(base + "/")) and not f["scaffold"] and not f["draft"]
            and (f["ext"] in _TEXT_EXTS or f["ext"] == ".pdf")
        ]
        read_set = set(self.store.get_read_paths(self.session_id))
        read_hashes = {f["hash"] for f in files if f["rel"] in read_set and f["hash"]}
        read_list: list[str] = []
        unread_list: list[str] = []
        for f in files:
            if f["rel"] in read_set or (f["hash"] and f["hash"] in read_hashes):
                read_list.append(f["rel"])
            else:
                unread_list.append(f["rel"])
        return ToolDualOutput(
            for_llm=(
                f"[ws_coverage /{base}] 읽은 파일 {len(read_list)}/{len(files)}개 · 미열람 {len(unread_list)}개\n"
                + ("미열람 목록:\n" + "\n".join(f"  - {u}" for u in unread_list[:30]) if unread_list else "모두 열람 완료!")
            ),
            data={"read": read_list, "unread": unread_list, "total": len(files)},
        )

    def ws_images(self, query: str = "", folder: str = "", offset: int = 0) -> ToolDualOutput:
        base = folder.replace("\\", "/").strip("/")
        ql = (query or "").lower()
        imgs = [
            f["rel"] for f in self._scan_files()
            if f["ext"] in _IMAGE_EXTS
            and (not base or f["rel"].startswith(base + "/"))
            and (not ql or ql in f["rel"].lower())
        ]
        page = imgs[offset : offset + 40]
        return ToolDualOutput(for_llm=f"[ws_images] {len(imgs)}개\n" + "\n".join(f"- {r}" for r in page))

    def ws_read_pdf(
        self,
        path: str,
        page: Optional[int] = None,
        pages: Optional[str] = None,
        query: Optional[str] = None,
        with_boxes: bool = False,
    ) -> ToolDualOutput:
        import fitz  # PyMuPDF

        p, rel = self._ensure_inside(path)
        doc = fitz.open(str(p))
        try:
            total = len(doc)
            if query:
                hits: list[str] = []
                for idx in range(total):
                    pg = doc[idx]
                    w, h = pg.rect.width or 1.0, pg.rect.height or 1.0
                    rects = pg.search_for(query)
                    if rects:
                        r = rects[0]
                        bbox = [int(r.y0 / h * 1000), int(r.x0 / w * 1000), int(r.y1 / h * 1000), int(r.x1 / w * 1000)]
                        txt = pg.get_text("text").strip().replace("\n", " ")[:220]
                        hits.append(f"- p.{idx + 1} @bbox({bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]}): {txt}")
                delta = self.store.record_read(self.session_id, rel, f"query:{query}")
                return ToolDualOutput(
                    for_llm=f"[PDF 검색 '{query}' in {rel} ({total}쪽)] {len(hits)}쪽 일치\n" + "\n".join(hits[:20]),
                    read_paths_delta=delta,
                )

            target_pages: list[int] = []
            if page is not None:
                target_pages = [int(page)]
            elif pages:
                for tok in str(pages).split(","):
                    tok = tok.strip()
                    if "-" in tok:
                        a, b = tok.split("-", 1)
                        target_pages.extend(range(int(a), int(b) + 1))
                    elif tok.isdigit():
                        target_pages.append(int(tok))

            if not target_pages:
                toc_lines = [f"[PDF 목차] {rel} · 총 {total}쪽"]
                for idx in range(min(total, 20)):
                    first = (doc[idx].get_text("text").strip().splitlines() or ["(빈 페이지)"])[0][:100]
                    toc_lines.append(f"  p.{idx + 1}: {first}")
                delta = self.store.record_read(self.session_id, rel, "toc")
                return ToolDualOutput(for_llm="\n".join(toc_lines), read_paths_delta=delta)

            chunks: list[str] = []
            boxes_data: list[dict[str, Any]] = []
            for pno in target_pages:
                if pno < 1 or pno > total:
                    continue
                pg = doc[pno - 1]
                w, h = pg.rect.width or 1.0, pg.rect.height or 1.0
                if with_boxes:
                    block_lines = [f"--- {rel} p.{pno} (0..1000 bbox) ---"]
                    for blk in pg.get_text("blocks"):
                        x0, y0, x1, y1, txt = blk[0], blk[1], blk[2], blk[3], str(blk[4]).strip()
                        if not txt:
                            continue
                        bbox = [int(y0 / h * 1000), int(x0 / w * 1000), int(y1 / h * 1000), int(x1 / w * 1000)]
                        snippet = txt.replace("\n", " ")[:180]
                        block_lines.append(f"@bbox({bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]}) {snippet}")
                        boxes_data.append({"page": pno, "bbox": bbox, "text": snippet})
                    chunks.append("\n".join(block_lines))
                else:
                    chunks.append(f"--- {rel} p.{pno} ---\n{pg.get_text('text').strip()}")
            delta = self.store.record_read(self.session_id, rel, f"p{','.join(map(str, target_pages))}")
            return ToolDualOutput(
                for_llm="\n\n".join(chunks)[:8500],
                read_paths_delta=delta,
                data={"path": rel, "pages": target_pages, "boxes": boxes_data},
            )
        finally:
            doc.close()

    # --- 비파괴 화면 마킹 드라이버 2종 (.vibe/resource-marks.json) ------------

    def _marks_file(self) -> Path:
        root = self._vault_root()
        mf = root / ".vibe" / "resource-marks.json"
        mf.parent.mkdir(parents=True, exist_ok=True)
        return mf

    def _load_marks_doc(self) -> dict[str, Any]:
        mf = self._marks_file()
        if not mf.exists():
            return {"files": {}}
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "files" in data:
                return data
            return {"files": {}}
        except Exception:
            return {"files": {}}

    def res_mark_upsert(
        self,
        marks: list[dict[str, Any]],
        path: Optional[str] = None,
        markSetId: Optional[str] = None,
        title: Optional[str] = None,
        mode: str = "replace",
        focusIndex: int = 1,
    ) -> ToolDualOutput:
        target_raw = path or (self.store.load(self.session_id).get("activeResourceViewer") or {}).get("path") or ""
        if not target_raw:
            return ToolDualOutput(for_llm="대상 PDF/이미지 path 를 지정하세요.", ok=False, error_code="MISSING_PATH")
        _, rel = self._ensure_inside(target_raw)
        if not marks:
            return ToolDualOutput(for_llm="marks 목록이 비어 있습니다.", ok=False, error_code="EMPTY_MARKS")

        doc = self._load_marks_doc()
        entry = doc["files"].setdefault(rel, {"path": rel, "userMarks": [], "aiMarkSets": {}})
        set_key = markSetId or "default"
        existing = list((entry["aiMarkSets"].get(set_key) or {}).get("marks") or [])
        normalized_marks = []
        for m in marks[:12]:
            normalized_marks.append({
                "page": m.get("page"),
                "bbox": m.get("bbox"),
                "quote": m.get("quote", ""),
                "label": str(m.get("label") or "근거"),
                "note": m.get("note", ""),
                "tone": m.get("tone") or "evidence",
                "group": m.get("group"),
                "cardId": m.get("cardId"),
            })
        if mode == "append":
            final_marks = existing + normalized_marks
        elif mode == "replace_set":
            final_marks = normalized_marks
        else:
            # replace: 일반 default 세트만 교체하고 userMarks 및 타 lens 세트는 보존
            final_marks = normalized_marks

        entry["aiMarkSets"][set_key] = {
            "markSetId": set_key,
            "title": title or set_key,
            "marks": final_marks,
        }
        mf = self._marks_file()
        mf.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

        focus_idx = max(1, min(int(focusIndex or 1), len(final_marks)))
        focus_mark = final_marks[focus_idx - 1]
        effects = [
            KernelEffect(
                type="artifact.mutated",
                payload={"path": ".vibe/resource-marks.json", "target": rel, "markSetId": set_key, "mode": mode, "marks": final_marks},
            ),
            KernelEffect(
                type="entity.focus",
                payload={
                    "target": rel,
                    "anchor": {
                        "page": focus_mark.get("page"),
                        "bbox": focus_mark.get("bbox"),
                        "quote": focus_mark.get("quote"),
                        "markIndex": focus_idx,
                    },
                },
            ),
        ]
        for eff in effects:
            self.store.append_effect(self.session_id, eff)
        return ToolDualOutput(
            for_llm=f"[마크 저장 · set={set_key}] {rel}에 {len(final_marks)}건 반영 (포커스 #{focus_idx})",
            effects=effects,
            data={"path": rel, "markSetId": set_key, "count": len(final_marks)},
        )

    def res_mark_clear(self, path: Optional[str] = None, markSetId: Optional[str] = None) -> ToolDualOutput:
        target_raw = path or (self.store.load(self.session_id).get("activeResourceViewer") or {}).get("path") or ""
        if not target_raw:
            return ToolDualOutput(for_llm="대상 path 를 지정하세요.", ok=False, error_code="MISSING_PATH")
        _, rel = self._ensure_inside(target_raw)
        doc = self._load_marks_doc()
        entry = doc["files"].get(rel)
        if entry:
            if markSetId:
                entry.get("aiMarkSets", {}).pop(markSetId, None)
            else:
                entry.get("aiMarkSets", {}).pop("default", None)
            self._marks_file().write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        eff = KernelEffect(
            type="artifact.mutated",
            payload={"path": ".vibe/resource-marks.json", "target": rel, "markSetId": markSetId or "default", "mode": "delete"},
        )
        self.store.append_effect(self.session_id, eff)
        return ToolDualOutput(for_llm=f"[마크 정리] {rel} ({markSetId or 'default'}) 제거 완료", effects=[eff])
