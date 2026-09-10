"""모델명 자동검색.

- 모델명의 일부만 입력해도 후보를 찾는다.
- 후보가 하나(또는 확실한 1등)면 자동 확정, 여러 개면 선택 목록을 돌려준다.
- 자동 확정이 불가능하면 임의로 고르지 않는다(auto_confirmed=False).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from .manufacturers import CATALOG_DIR, Manufacturer, registry


@dataclass
class ModelCandidate:
    manufacturer_id: str
    manufacturer_name: str
    model: str                      # 정식 모델명(가능하면 Windows 드라이버 이름과 같게)
    aliases: List[str] = field(default_factory=list)
    color: str = "unknown"          # mono | color | unknown
    type: str = "unknown"
    driver_names: List[str] = field(default_factory=list)
    model_code: Optional[str] = None  # 공식 사이트 URL 코드(삼성 등)
    slug: Optional[str] = None        # 공식 사이트 slug(Xerox 등)
    source: str = "catalog"           # catalog | inf | user
    score: int = 0
    reason: str = ""

    def display(self) -> str:
        c = {"mono": "흑백", "color": "컬러"}.get(self.color, "색상미상")
        return f"[{self.manufacturer_name}] {self.model}  ({c})"


@dataclass
class SearchResult:
    query: str
    candidates: List[ModelCandidate]
    auto_confirmed: Optional[ModelCandidate] = None
    manufacturer_hint: Optional[Manufacturer] = None

    @property
    def needs_choice(self) -> bool:
        return self.auto_confirmed is None and len(self.candidates) > 1

    @property
    def not_found(self) -> bool:
        return not self.candidates


def normalize(s: str) -> str:
    return re.sub(r"[\s\-_/().,]+", "", (s or "").lower())


def tokens(s: str) -> List[str]:
    return [t for t in re.split(r"[\s/,]+", (s or "").strip()) if t]


class ModelCatalog:
    def __init__(self, catalog_dir: Path = CATALOG_DIR):
        self.catalog_dir = Path(catalog_dir)
        self.models: List[ModelCandidate] = []
        self._load()

    def _load(self) -> None:
        reg = registry()
        paths = sorted((self.catalog_dir / "models").glob("*.json"))
        paths += sorted((self.catalog_dir / "custom").glob("*.json"))
        for p in paths:
            if p.name == "manufacturers.json":
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            mid = data.get("manufacturer")
            m = reg.get(mid) if mid else None
            if not m:
                continue
            for raw in data.get("models", []):
                self.models.append(ModelCandidate(
                    manufacturer_id=m.id,
                    manufacturer_name=m.name,
                    model=raw["model"],
                    aliases=list(raw.get("aliases", [])),
                    color=raw.get("color", "unknown"),
                    type=raw.get("type", "unknown"),
                    driver_names=list(raw.get("driver_names", [])),
                    model_code=raw.get("model_code"),
                    slug=raw.get("slug"),
                ))

    def add_custom_model(self, cand: ModelCandidate) -> None:
        """사용자가 확정한 모델을 catalog/custom/user_models.json 에 누적 저장(확장형)."""
        custom_dir = self.catalog_dir / "custom"
        custom_dir.mkdir(parents=True, exist_ok=True)
        path = custom_dir / f"user_{cand.manufacturer_id}.json"
        data = {"manufacturer": cand.manufacturer_id, "models": []}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                pass
        if any(normalize(x.get("model")) == normalize(cand.model) for x in data["models"]):
            return
        data["models"].append({
            "model": cand.model, "aliases": cand.aliases, "color": cand.color,
            "type": cand.type, "driver_names": cand.driver_names,
        })
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self.models.append(cand)

    # ---- 검색 -------------------------------------------------------------
    def search(self, query: str, manufacturer_id: Optional[str] = None) -> SearchResult:
        reg = registry()
        q = (query or "").strip()
        result = SearchResult(query=q, candidates=[])
        if not q:
            return result

        mfr_hint = reg.get(manufacturer_id) if manufacturer_id else reg.detect_from_text(q)
        result.manufacturer_hint = mfr_hint

        # 제조사 단어를 제거한 순수 모델 토큰
        q_model = q
        if mfr_hint:
            for a in sorted(mfr_hint.aliases + [mfr_hint.name, mfr_hint.name_ko], key=len, reverse=True):
                q_model = re.sub(re.escape(a), " ", q_model, flags=re.IGNORECASE)
        q_model = q_model.strip()
        nq = normalize(q_model) or normalize(q)
        if not nq:
            return result

        scored: List[ModelCandidate] = []
        for c in self.models:
            if mfr_hint and c.manufacturer_id != mfr_hint.id:
                continue
            score, reason = self._score(c, nq, q_model)
            if score > 0:
                cc = ModelCandidate(**{**c.__dict__})
                cc.score, cc.reason = score, reason
                scored.append(cc)

        scored.sort(key=lambda c: (-c.score, c.model))
        result.candidates = scored

        # 자동 확정 규칙: 후보 1개, 또는 정확 일치(점수 100 이상)가 1개뿐일 때
        if len(scored) == 1 and scored[0].score >= 60:
            result.auto_confirmed = scored[0]
        elif scored and scored[0].score >= 100 and (len(scored) == 1 or scored[1].score < 100):
            result.auto_confirmed = scored[0]
        return result

    @staticmethod
    def _score(c: ModelCandidate, nq: str, raw_q: str) -> tuple[int, str]:
        names = [c.model] + c.aliases + c.driver_names
        best, why = 0, ""
        nq_digits = re.sub(r"\D", "", nq)
        for n in names:
            nn = normalize(n)
            if not nn:
                continue
            # 제조사 이름을 뺀 모델 부분
            if nn == nq:
                return 100, f"'{n}' 정확 일치"
            # 별칭에서 제조사 이름 제거 후 비교
            stripped = re.sub(r"^(samsung|epson|hp|canon|brother|sindoh|kyocera|ricoh|xerox|fujifilm|oki|lexmark|konicaminolta)", "", nn)
            if stripped == nq:
                return 100, f"'{n}' 정확 일치"
            if stripped.startswith(nq) and len(nq) >= 3:
                s = 80
                if s > best:
                    best, why = s, f"'{n}' 앞부분 일치"
            elif nq in nn and len(nq) >= 3:
                s = 60
                if s > best:
                    best, why = s, f"'{n}' 부분 일치"
            elif nq_digits and len(nq_digits) >= 4 and nq_digits in re.sub(r"\D", "", nn):
                s = 40
                if s > best:
                    best, why = s, f"'{n}' 숫자 일치"
        return best, why


_catalog: Optional[ModelCatalog] = None


def catalog() -> ModelCatalog:
    global _catalog
    if _catalog is None:
        _catalog = ModelCatalog()
    return _catalog


def search_models(query: str, manufacturer_id: Optional[str] = None) -> SearchResult:
    return catalog().search(query, manufacturer_id)
