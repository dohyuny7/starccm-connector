"""Local Simcenter STAR-CCM+ 2506 HTML User Guide search and page reader."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup


def _parse_js_json(js_path: Path, open_char: str, close_char: str) -> Any:
    """Extract a JSON array or object embedded in an Oxygen WebHelp JS index file."""
    if not js_path.exists():
        return [] if open_char == "[" else {}
    text = js_path.read_text(encoding="utf-8", errors="replace")
    start = text.find(open_char)
    end = text.rfind(close_char)
    if start == -1 or end == -1 or end <= start:
        return [] if open_char == "[" else {}
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return [] if open_char == "[" else {}


class UserGuideIndex:
    """Fast local search over STAR-CCM+ 2506 HTML User Guide (7,000+ pages) via Oxygen WebHelp index."""

    def __init__(self, user_guide_dir: Path | None) -> None:
        self.user_guide_dir = Path(user_guide_dir) if user_guide_dir else None
        self._files: list[tuple[str, str, str]] | None = None  # (filename, title, summary)
        self._inverted: dict[str, str] | None = None

    @property
    def available(self) -> bool:
        return bool(self.user_guide_dir and self.user_guide_dir.exists())

    @property
    def _index_dir(self) -> Path | None:
        if not self.user_guide_dir:
            return None
        return self.user_guide_dir / "oxygen-webhelp" / "app" / "search" / "index"

    def _load_files(self) -> list[tuple[str, str, str]]:
        if self._files is None:
            self._files = []
            if self._index_dir and self._index_dir.exists():
                raw = _parse_js_json(self._index_dir / "htmlFileInfoList.js", "[", "]")
                for entry in raw:
                    if not isinstance(entry, str):
                        continue
                    parts = entry.split("@@@")
                    filename = parts[0] if len(parts) > 0 else ""
                    title = parts[1] if len(parts) > 1 else filename
                    summary = parts[2] if len(parts) > 2 else ""
                    self._files.append((filename, title, summary))
        return self._files

    def _load_inverted(self) -> dict[str, str]:
        if self._inverted is None:
            merged: dict[str, str] = {}
            if self._index_dir and self._index_dir.exists():
                for idx_file in sorted(self._index_dir.glob("index-*.js")):
                    chunk = _parse_js_json(idx_file, "{", "}")
                    if isinstance(chunk, dict):
                        merged.update(chunk)
            self._inverted = merged
        return self._inverted

    def search(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        """Search STAR-CCM+ User Guide titles, summaries, and full-text inverted index."""
        if not self.available:
            return []

        q_clean = query.strip().lower()
        if not q_clean:
            return []

        files = self._load_files()
        if not files:
            return []

        tokens = [t for t in re.findall(r"[a-z0-9_+.-]+", q_clean) if len(t) >= 2]
        if not tokens:
            tokens = [q_clean]

        scores: dict[int, float] = defaultdict(float)

        # 1. Exact phrase & token matching against titles and summaries (highest signal)
        for doc_id, (_, title, summary) in enumerate(files):
            t_low = title.lower()
            s_low = summary.lower()
            if q_clean in t_low:
                scores[doc_id] += 50.0
            if q_clean in s_low:
                scores[doc_id] += 20.0
            for tok in tokens:
                if tok in t_low:
                    scores[doc_id] += 12.0
                if tok in s_low:
                    scores[doc_id] += 4.0

        # 2. Full-text inverted index lookup across all 7,000+ pages
        inv = self._load_inverted()
        for tok in tokens:
            # Exact word hit
            postings = inv.get(tok)
            if postings:
                for item in postings.split(","):
                    parts = item.split("*")
                    if parts and parts[0].isdigit():
                        doc_id = int(parts[0])
                        weight = float(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1.0
                        if 0 <= doc_id < len(files):
                            scores[doc_id] += 3.0 + min(weight, 10.0) * 0.5

        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], len(files[kv[0]][1])))
        results: list[dict[str, Any]] = []
        for doc_id, score in ranked[:limit]:
            filename, title, summary = files[doc_id]
            results.append(
                {
                    "page": filename,
                    "title": title,
                    "summary": summary[:300],
                    "score": round(score, 2),
                }
            )
        return results

    def read_page(self, page: str, max_chars: int = 12_000) -> dict[str, Any]:
        """Read and clean the main text, headings, steps, and code blocks of a User Guide HTML page."""
        if not self.available or not self.user_guide_dir:
            return {"found": False, "error": "Local STAR-CCM+ User Guide directory is not available."}

        safe_name = Path(page).name
        html_path = self.user_guide_dir / safe_name
        if not html_path.exists():
            return {"found": False, "error": f"User Guide page not found: {safe_name}"}

        soup = BeautifulSoup(html_path.read_text(encoding="utf-8", errors="replace"), "html.parser")

        # Remove navigation, scripts, styles
        for tag in soup.select("script, style, nav, header, footer, .wh_publication_toc, .wh_breadcrumb"):
            tag.decompose()

        title_el = soup.select_one("h1.title") or soup.select_one("h1") or soup.select_one("title")
        title = re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)) if title_el else safe_name

        main = soup.select_one("main") or soup.select_one("article") or soup.select_one("div.wh_topic_content") or soup.body
        raw_text = main.get_text("\n", strip=True) if main else soup.get_text("\n", strip=True)
        # Collapse excessive blank lines
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        content = "\n".join(lines)

        truncated = len(content) > max_chars
        if truncated:
            content = content[:max_chars] + "\n... [truncated]"

        return {
            "found": True,
            "page": safe_name,
            "title": title,
            "truncated": truncated,
            "content": content,
        }
