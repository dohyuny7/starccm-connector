"""Local Simcenter STAR-CCM+ 2506 Javadoc search and class documentation reader."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from bs4 import BeautifulSoup


def _parse_javadoc_js_array(js_path: Path) -> list[dict[str, Any]]:
    """Parse a Javadoc *-search-index.js file (e.g. `typeSearchIndex = [...];updateSearchResults();`)."""
    if not js_path.exists():
        return []
    text = js_path.read_text(encoding="utf-8", errors="replace")
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []
    try:
        data = json.loads(text[start : end + 1])
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def _is_noisy_package(pkg: str) -> bool:
    """Return True for UI/action packages that are rarely used in headless/batch Java macros."""
    p = f".{pkg.lower()}."
    return ".ui." in p or ".actions." in p or ".action." in p


class JavadocIndex:
    """Fast in-memory search and HTML parser for local STAR-CCM+ Javadoc."""

    def __init__(self, javadoc_dir: Path | None) -> None:
        self.javadoc_dir = Path(javadoc_dir) if javadoc_dir else None
        self._types: list[dict[str, Any]] | None = None
        self._members: list[dict[str, Any]] | None = None

    @property
    def available(self) -> bool:
        return bool(self.javadoc_dir and self.javadoc_dir.exists())

    def _load_types(self) -> list[dict[str, Any]]:
        if self._types is None:
            if not self.available or not self.javadoc_dir:
                self._types = []
            else:
                self._types = _parse_javadoc_js_array(self.javadoc_dir / "type-search-index.js")
        return self._types

    def _load_members(self) -> list[dict[str, Any]]:
        if self._members is None:
            if not self.available or not self.javadoc_dir:
                self._members = []
            else:
                self._members = _parse_javadoc_js_array(self.javadoc_dir / "member-search-index.js")
        return self._members

    def search_api(
        self,
        query: str,
        kind: Literal["all", "class", "member"] = "all",
        limit: int = 12,
        include_ui: bool = False,
    ) -> list[dict[str, Any]]:
        """Search STAR-CCM+ Java classes and/or methods by substring (case-insensitive)."""
        if not self.available:
            return []

        q = query.strip().lower()
        if not q:
            return []

        results: list[tuple[int, dict[str, Any]]] = []

        if kind in ("all", "class"):
            for item in self._load_types():
                label = str(item.get("l", ""))
                pkg = str(item.get("p", ""))
                if not label or label == "All Classes and Interfaces":
                    continue
                if not include_ui and _is_noisy_package(pkg):
                    continue
                fqn = f"{pkg}.{label}" if pkg else label
                l_lower = label.lower()
                fqn_lower = fqn.lower()
                if q in l_lower or q in fqn_lower:
                    if l_lower == q or fqn_lower == q:
                        rank = 0
                    elif l_lower.startswith(q):
                        rank = 1
                    else:
                        rank = 2
                    rel_html = f"{pkg.replace('.', '/')}/{label}.html" if pkg else f"{label}.html"
                    results.append(
                        (
                            rank,
                            {
                                "kind": "class",
                                "name": label,
                                "package": pkg,
                                "qualified_name": fqn,
                                "html_path": rel_html,
                            },
                        )
                    )

        if kind in ("all", "member"):
            for item in self._load_members():
                label = str(item.get("l", ""))
                pkg = str(item.get("p", ""))
                cls = str(item.get("c", ""))
                url_frag = str(item.get("u", label))
                if not label:
                    continue
                if not include_ui and _is_noisy_package(pkg):
                    continue
                combined = f"{cls}.{label}".lower()
                if q in label.lower() or q in combined:
                    if label.lower().startswith(q):
                        rank = 3
                    else:
                        rank = 4
                    rel_html = f"{pkg.replace('.', '/')}/{cls}.html" if pkg else f"{cls}.html"
                    results.append(
                        (
                            rank,
                            {
                                "kind": "member",
                                "name": label,
                                "class_name": cls,
                                "package": pkg,
                                "qualified_name": f"{pkg}.{cls}#{label}" if pkg else f"{cls}#{label}",
                                "html_path": rel_html,
                                "anchor": url_frag,
                            },
                        )
                    )

        results.sort(key=lambda pair: (pair[0], len(pair[1]["name"]), pair[1]["qualified_name"]))
        return [item for _, item in results[:limit]]

    def resolve_html_path(self, class_or_path: str) -> Path | None:
        """Resolve either a qualified class name (star.common.Simulation) or relative HTML path."""
        if not self.available or not self.javadoc_dir:
            return None

        cleaned = class_or_path.strip().split("#")[0]
        if cleaned.endswith(".html"):
            candidate = self.javadoc_dir / cleaned
            if candidate.exists():
                return candidate

        # Convert star.common.Simulation -> star/common/Simulation.html
        if "." in cleaned:
            candidate = self.javadoc_dir / f"{cleaned.replace('.', '/')}.html"
            if candidate.exists():
                return candidate

        # Fallback: exact simple class name lookup in type index
        matches = self.search_api(cleaned, kind="class", limit=5)
        for m in matches:
            if m["name"].lower() == cleaned.lower() or m["qualified_name"].lower() == cleaned.lower():
                candidate = self.javadoc_dir / m["html_path"]
                if candidate.exists():
                    return candidate
        return None

    def get_doc(
        self,
        class_or_path: str,
        method_filter: str | None = None,
        max_chars: int = 3_500,
        include_deprecated: bool = False,
    ) -> dict[str, Any]:
        """Extract clean class header, description, and method signatures from a Javadoc HTML page."""
        if not self.available:
            return {"found": False, "error": "Local STAR-CCM+ Javadoc directory is not configured or missing."}

        html_path = self.resolve_html_path(class_or_path)
        if not html_path:
            return {"found": False, "error": f"Could not find Javadoc page for '{class_or_path}'."}

        soup = BeautifulSoup(html_path.read_text(encoding="utf-8", errors="replace"), "html.parser")

        title_el = soup.select_one("h1.title") or soup.select_one("h1")
        title = title_el.get_text(" ", strip=True) if title_el else html_path.stem

        sig_el = soup.select_one("div.type-signature")
        signature = re.sub(r"\s+", " ", sig_el.get_text(" ", strip=True)) if sig_el else ""

        desc_el = soup.select_one("section.class-description div.block")
        description = re.sub(r"\s+", " ", desc_el.get_text(" ", strip=True)) if desc_el else ""

        # Extract method summary rows (JDK 17/21 Javadoc grid layout)
        methods: list[dict[str, str]] = []
        method_section = soup.select_one("section.method-summary")
        if method_section:
            ret_cols = method_section.select("div.col-first")
            sig_cols = method_section.select("div.col-second")
            desc_cols = method_section.select("div.col-last")
            # Skip table header row
            for ret_el, sig_m_el, desc_m_el in zip(ret_cols[1:], sig_cols[1:], desc_cols[1:]):
                m_sig = re.sub(r"\s+", " ", sig_m_el.get_text(" ", strip=True))
                m_ret = re.sub(r"\s+", " ", ret_el.get_text(" ", strip=True))
                m_desc = re.sub(r"\s+", " ", desc_m_el.get_text(" ", strip=True))
                if not include_deprecated and (
                    m_desc.lower().startswith("deprecated") or "@deprecated" in m_desc.lower()
                ):
                    continue
                if method_filter and method_filter.lower() not in m_sig.lower() and method_filter.lower() not in m_desc.lower():
                    continue
                methods.append(
                    {
                        "returns": m_ret,
                        "signature": m_sig,
                        "summary": m_desc,
                    }
                )

        # Enforce character budget so responses stay concise for LLM context
        rendered_methods: list[dict[str, str]] = []
        budget = max_chars - len(title) - len(signature) - len(description)
        for m in methods:
            cost = len(m["returns"]) + len(m["signature"]) + len(m["summary"]) + 20
            if budget - cost < 0 and rendered_methods:
                break
            rendered_methods.append(m)
            budget -= cost

        return {
            "found": True,
            "title": title,
            "html_path": str(html_path.relative_to(self.javadoc_dir)) if self.javadoc_dir else str(html_path),
            "signature": signature,
            "description": description,
            "total_methods": len(methods),
            "returned_methods": len(rendered_methods),
            "methods": rendered_methods,
        }
