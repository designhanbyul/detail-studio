"""제조사 레지스트리.

catalog/manufacturers.json 을 읽어 제조사 정보를 제공한다.
새 제조사는 JSON에 항목을 추가하면 코드 수정 없이 지원된다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

CATALOG_DIR = Path(__file__).resolve().parent / "catalog"


@dataclass
class Manufacturer:
    id: str
    name: str
    name_ko: str
    aliases: List[str]
    official_domains: List[str]
    search_url: str
    support_home: str
    product_url_patterns: List[str] = field(default_factory=list)
    product_url_template: Optional[str] = None
    model_prefixes: List[str] = field(default_factory=list)
    inf_provider_patterns: List[str] = field(default_factory=list)
    driver_name_patterns: List[str] = field(default_factory=list)
    universal_drivers: List[str] = field(default_factory=list)
    exe_extract_switches: List[str] = field(default_factory=list)

    # ---- 판정 도우미 -------------------------------------------------
    def matches_alias(self, text: str) -> bool:
        t = _norm(text)
        return any(_norm(a) and _norm(a) in t for a in self.aliases + [self.name, self.name_ko])

    def matches_provider(self, provider: str) -> bool:
        p = (provider or "").lower()
        return any(pat in p for pat in self.inf_provider_patterns)

    def matches_driver_name(self, driver_name: str) -> bool:
        return any(re.search(pat, driver_name or "", re.IGNORECASE) for pat in self.driver_name_patterns)

    def is_universal_driver(self, driver_name: str) -> bool:
        n = _norm(driver_name)
        if any(_norm(u) in n for u in self.universal_drivers):
            return True
        return bool(re.search(r"universal|generic|class driver|global print|upd\b|universaldriver", driver_name or "", re.I))

    def is_official_url(self, url: str) -> bool:
        try:
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            return False
        if not host:
            return False
        for d in self.official_domains:
            d = d.lower()
            if host == d or host.endswith("." + d):
                return True
        return False

    def is_product_page(self, url: str) -> bool:
        if not self.is_official_url(url):
            return False
        return any(re.search(p, url, re.IGNORECASE) for p in self.product_url_patterns)


def _norm(s: str) -> str:
    return re.sub(r"[\s\-_/().]+", "", (s or "").lower())


class ManufacturerRegistry:
    def __init__(self, catalog_dir: Path = CATALOG_DIR):
        self.catalog_dir = Path(catalog_dir)
        self._items: Dict[str, Manufacturer] = {}
        self._load()

    def _load(self) -> None:
        path = self.catalog_dir / "manufacturers.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for raw in data.get("manufacturers", []):
            raw = {k: v for k, v in raw.items() if not k.startswith("_")}
            m = Manufacturer(**raw)
            self._items[m.id] = m
        # 사용자 정의 제조사(catalog/custom/manufacturers.json) 병합
        custom = self.catalog_dir / "custom" / "manufacturers.json"
        if custom.exists():
            data = json.loads(custom.read_text(encoding="utf-8"))
            for raw in data.get("manufacturers", []):
                raw = {k: v for k, v in raw.items() if not k.startswith("_")}
                m = Manufacturer(**raw)
                self._items[m.id] = m

    # ---- 조회 -----------------------------------------------------------
    def all(self) -> List[Manufacturer]:
        return list(self._items.values())

    def get(self, mid: str) -> Optional[Manufacturer]:
        return self._items.get(mid)

    def detect_from_text(self, text: str) -> Optional[Manufacturer]:
        """문자열(모델명 입력, INF Provider 등)에서 제조사를 찾는다.

        여러 제조사가 동시에 매칭되면(예: 'Samsung ... HP') 더 긴 alias 가 매칭된 쪽을 우선한다.
        Samsung 은 HP 와 묶지 않고 독립적으로 판정한다.
        """
        best, best_len = None, 0
        t = _norm(text)
        for m in self._items.values():
            for a in m.aliases + [m.name, m.name_ko]:
                na = _norm(a)
                if na and na in t and len(na) > best_len:
                    best, best_len = m, len(na)
        return best

    def detect_from_provider(self, provider: str) -> Optional[Manufacturer]:
        p = (provider or "").lower()
        # 'samsung' 을 'hp' 보다 먼저 검사(HP 가 삼성 프린터 사업을 인수했지만 독립 처리)
        for mid in ["samsung"] + [k for k in self._items if k != "samsung"]:
            m = self._items[mid]
            if m.matches_provider(p):
                return m
        return None

    def detect_from_driver_name(self, driver_name: str) -> Optional[Manufacturer]:
        for m in self._items.values():
            if m.matches_driver_name(driver_name):
                return m
        return None

    def is_official_url(self, url: str) -> bool:
        return any(m.is_official_url(url) for m in self._items.values())


_registry: Optional[ManufacturerRegistry] = None


def registry() -> ManufacturerRegistry:
    global _registry
    if _registry is None:
        _registry = ManufacturerRegistry()
    return _registry
