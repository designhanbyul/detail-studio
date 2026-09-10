"""공식 드라이버 다운로드 페이지 자동 연결.

- 제조사의 공식 도메인만 사용한다(비공식/광고 링크 차단).
- 모델별 상세페이지 URL 을 확정할 수 있으면 그 페이지를, 아니면 공식 검색 결과 화면을 연다.
- 인터넷이 없으면 검색 URL 을 그대로 돌려준다(브라우저가 열리면 사용자가 진행).
"""
from __future__ import annotations

import re
import webbrowser
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import List, Optional, Tuple
from urllib.parse import quote, quote_plus, urljoin
from urllib.request import Request, urlopen

from .manufacturers import Manufacturer, registry
from .model_search import ModelCandidate, normalize

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PrinterOneClickGenerator/1.0"


@dataclass
class LookupResult:
    url: str
    kind: str            # product | search | home
    manufacturer: str
    reason: str = ""

    @property
    def is_product_page(self) -> bool:
        return self.kind == "product"


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: List[Tuple[str, str]] = []
        self._href: Optional[str] = None
        self._text: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            d = dict(attrs)
            self._href = d.get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._href is not None:
            self.links.append((self._href, " ".join(self._text).strip()))
            self._href = None


def _fetch(url: str, timeout: float = 8.0) -> Optional[str]:
    try:
        req = Request(url, headers={"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.5"})
        with urlopen(req, timeout=timeout) as r:
            if r.status != 200:
                return None
            raw = r.read(2_000_000)
            ctype = r.headers.get("Content-Type", "")
            enc = "utf-8"
            m = re.search(r"charset=([\w\-]+)", ctype)
            if m:
                enc = m.group(1)
            try:
                return raw.decode(enc, errors="replace")
            except LookupError:
                return raw.decode("utf-8", errors="replace")
    except Exception:
        return None


def _exists(url: str, timeout: float = 8.0) -> bool:
    try:
        req = Request(url, headers={"User-Agent": UA}, method="GET")
        with urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 400
    except Exception:
        return False


def build_search_url(mfr: Manufacturer, query: str) -> str:
    if "{q}" in mfr.search_url:
        return mfr.search_url.replace("{q}", quote(query))
    return mfr.search_url or mfr.support_home


def build_template_url(mfr: Manufacturer, cand: ModelCandidate) -> Optional[str]:
    t = mfr.product_url_template
    if not t:
        return None
    if "{model_code}" in t:
        if not cand.model_code:
            return None
        return t.replace("{model_code}", quote(cand.model_code))
    if "{slug}" in t:
        if not cand.slug:
            return None
        return t.replace("{slug}", quote(cand.slug))
    if "{model_plus}" in t:
        core = re.sub(r"^\s*(fujifilm|ff|fx)\s+", "", cand.model, flags=re.I)
        return t.replace("{model_plus}", quote_plus(core))
    return None


def find_official_page(query: str, cand: Optional[ModelCandidate] = None,
                       manufacturer_id: Optional[str] = None, online: bool = True) -> Optional[LookupResult]:
    reg = registry()
    mfr = None
    if cand:
        mfr = reg.get(cand.manufacturer_id)
    if mfr is None and manufacturer_id:
        mfr = reg.get(manufacturer_id)
    if mfr is None:
        mfr = reg.detect_from_text(query)
    if mfr is None:
        return None

    model_query = query
    if cand:
        model_query = re.sub(r"^\s*(" + "|".join(map(re.escape, [mfr.name, mfr.name_ko] + mfr.aliases)) + r")\s+", "", cand.model, flags=re.I)

    # 1) 모델 코드 기반 상세페이지 템플릿
    if cand:
        turl = build_template_url(mfr, cand)
        if turl and mfr.is_official_url(turl):
            if not online or _exists(turl):
                return LookupResult(turl, "product", mfr.name, "모델 코드로 상세페이지 확정")

    search_url = build_search_url(mfr, model_query)

    # 2) 검색 결과 페이지에서 제품 상세 링크 찾기
    if online and "{q}" in mfr.search_url:
        html = _fetch(search_url)
        if html:
            p = _LinkParser()
            try:
                p.feed(html)
            except Exception:
                pass
            wanted = [normalize(model_query)] + ([normalize(a) for a in cand.aliases] if cand else [])
            wanted = [w for w in wanted if len(w) >= 3]
            hits = []
            for href, text in p.links:
                full = urljoin(search_url, href)
                if not mfr.is_product_page(full):
                    continue
                blob = normalize(text + " " + full)
                if any(w in blob for w in wanted):
                    if full not in [h[0] for h in hits]:
                        hits.append((full, text))
            if len(hits) == 1:
                return LookupResult(hits[0][0], "product", mfr.name, f"검색 결과에서 상세페이지 1건 확정: {hits[0][1][:60]}")
            if len(hits) > 1:
                exact = [h for h in hits if normalize(model_query) == normalize(h[1]) or normalize(model_query) in normalize(h[1])]
                if len(exact) == 1:
                    return LookupResult(exact[0][0], "product", mfr.name, "검색 결과 중 정확 일치 1건")

    # 3) 공식 검색 화면
    if mfr.is_official_url(search_url):
        return LookupResult(search_url, "search", mfr.name, "상세페이지 미확정 - 공식 검색 화면")
    return LookupResult(mfr.support_home, "home", mfr.name, "공식 고객지원 홈")


def open_official(result: LookupResult) -> bool:
    """공식 도메인일 때만 브라우저로 연다."""
    if not registry().is_official_url(result.url):
        return False
    return webbrowser.open(result.url)
