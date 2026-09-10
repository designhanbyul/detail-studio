"""정확한 드라이버 판정.

원칙
- 모델명이 '비슷하다'는 이유로 자동 선택하지 않는다.
- 제조사, 정확한 모델명(또는 HWID), 흑백/컬러, 아키텍처, 클래스, 서명을 모두 확인한다.
- 범용 드라이버는 해당 모델의 공식 지원(HWID 포함 또는 카탈로그 명시)이 확인될 때만 허용한다.
- 후보가 정확히 하나면 자동 확정, 여러 개면 선택을 요청한다.
"""
from __future__ import annotations

import platform
import re
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .inf_parser import InfInfo, InfModel
from .manufacturers import registry
from .model_search import ModelCandidate, normalize

MFR_PREFIX_RE = re.compile(
    r"^(samsung|epson|hp|hewlettpackard|canon|brother|sindoh|kyocera|ricoh|xerox|fujixerox|fujifilm|ff|fx|oki|lexmark|konicaminolta)"
)
SERIES_RE = re.compile(r"(series|printer|pcl6|pcl5|pcl|ps|ps3|ufrii|ufr2|xps|kx|gdi|v4|class|driver)")

PDL_PREFERENCE = {
    "canon": ["UFRII", "PCL6", "PS"],
    "hp": ["PCL6", "PCLm", "PS", "PCL5"],
    "samsung": ["GDI", "PCL6", "PS"],
    "brother": ["PCL6", "GDI", "PS"],
    "default": ["PCL6", "GDI", "PS", "PCL5", "UFRII", "unknown"],
}


@dataclass
class DriverMatch:
    inf: InfInfo
    model: InfModel
    manufacturer_id: str
    score: int = 0
    confidence: str = "none"   # exact | hwid | universal_supported | weak | none
    is_universal: bool = False
    signed: Optional[bool] = None
    signature_detail: str = ""
    reasons: List[str] = field(default_factory=list)
    blockers: List[str] = field(default_factory=list)
    recommended: bool = False

    @property
    def ok(self) -> bool:
        return not self.blockers and self.confidence in ("exact", "hwid", "universal_supported")

    def summary(self) -> str:
        c = {"mono": "흑백", "color": "컬러"}.get(self.model.color, "색상미상")
        sig = "서명 확인" if self.signed else ("서명 없음" if self.signed is False else "서명 미확인")
        u = " · 범용" if self.is_universal else ""
        return (f"{self.model.name}  |  {self.inf.path.name}  |  v{self.inf.driver_version or '?'}  |  "
                f"{'/'.join(self.model.archs)}  |  {c}  |  {self.model.pdl}{u}  |  {sig}")


@dataclass
class MatchResult:
    target: ModelCandidate
    matches: List[DriverMatch]
    auto_confirmed: Optional[DriverMatch] = None

    @property
    def usable(self) -> List[DriverMatch]:
        return [m for m in self.matches if m.ok]

    @property
    def needs_choice(self) -> bool:
        return self.auto_confirmed is None and len(self.usable) > 1

    @property
    def not_found(self) -> bool:
        return not self.usable


# ----------------------------------------------------------------------------
# 서명 검증
# ----------------------------------------------------------------------------

def verify_signature(inf: InfInfo) -> Tuple[Optional[bool], str]:
    """(signed, detail). Windows 에서는 Authenticode 로 .cat 을 검증하고, 그 외 OS 에서는 .cat 존재만 확인."""
    cat = inf.catalog_path()
    if cat is None:
        if inf.catalog_files:
            return False, f"카탈로그 파일 {inf.catalog_files[0]} 이(가) 폴더에 없습니다."
        return False, "INF 에 CatalogFile 항목이 없어 서명되지 않은 드라이버로 판단합니다."
    if platform.system() != "Windows":
        return None, f"카탈로그 존재 확인({cat.name}). 서명 검증은 Windows 에서 수행됩니다."
    try:
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
               f"(Get-AuthenticodeSignature -LiteralPath '{str(cat)}').Status"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        status = (out.stdout or "").strip()
        if status == "Valid":
            return True, f"Authenticode 서명 유효 ({cat.name})"
        return False, f"서명 상태: {status or out.stderr.strip() or '알 수 없음'} ({cat.name})"
    except Exception as e:
        return None, f"서명 검증 실패: {e}"


# ----------------------------------------------------------------------------
# 매칭
# ----------------------------------------------------------------------------

def _model_core(name: str) -> str:
    """'Samsung M2020 Series' -> 'm2020' 처럼 제조사·접미어를 제거한 핵심 토큰."""
    n = normalize(name)
    n = MFR_PREFIX_RE.sub("", n)
    n = SERIES_RE.sub("", n)
    return n


def _target_tokens(target: ModelCandidate) -> List[str]:
    toks = set()
    for n in [target.model] + target.aliases:
        c = _model_core(n)
        if len(c) >= 3:
            toks.add(c)
    return sorted(toks, key=len, reverse=True)


def _token_in(token: str, haystack: str) -> bool:
    return re.search(r"(?<![0-9a-z])" + re.escape(token) + r"(?![0-9])", haystack) is not None


def _hwid_supports(model: InfModel, tokens: List[str]) -> Optional[str]:
    for h in model.hardware_ids:
        nh = normalize(h)
        for t in tokens:
            if _token_in(t, nh):
                return h
    return None


def evaluate(target: ModelCandidate, inf: InfInfo, model: InfModel, require_amd64: bool = True,
             check_signature: bool = True) -> DriverMatch:
    reg = registry()
    tmfr = reg.get(target.manufacturer_id)
    dm = DriverMatch(inf=inf, model=model, manufacturer_id=target.manufacturer_id)

    # 1) 클래스
    if inf.is_scanner_class:
        dm.blockers.append("스캐너(Image) 클래스 드라이버 - 설치 대상 아님")
    elif not inf.is_printer_class:
        dm.blockers.append(f"프린터 클래스가 아님 (Class={inf.class_name or '?'})")

    # 2) 제조사
    inf_mfr = reg.detect_from_driver_name(model.name) or reg.detect_from_provider(inf.provider)
    if tmfr and inf_mfr and inf_mfr.id != tmfr.id:
        # Samsung 드라이버는 HP 가 배포하기도 하므로 이름 기준으로 재판정
        dm.blockers.append(f"제조사 불일치: 드라이버={inf_mfr.name}, 대상={tmfr.name}")
    elif tmfr and inf_mfr is None:
        dm.reasons.append(f"제조사 확인 불가(Provider='{inf.provider}') - 이름 기준으로 판정")

    # 3) 아키텍처
    if require_amd64 and not (model.supports_amd64() or inf.supports_amd64()):
        dm.blockers.append(f"64비트(amd64) 미지원: {','.join(model.archs) or '?'}")

    # 4) 이름/HWID 매칭
    tokens = _target_tokens(target)
    inf_core = _model_core(model.name)
    target_names = [normalize(x) for x in [target.model] + target.driver_names]
    dm.is_universal = bool(tmfr and tmfr.is_universal_driver(model.name))

    if normalize(model.name) in target_names:
        dm.confidence, dm.score = "exact", 100
        dm.reasons.append("드라이버 이름이 카탈로그의 모델/드라이버 이름과 정확히 일치")
    elif not dm.is_universal and inf_core and any(inf_core == t for t in tokens):
        dm.confidence, dm.score = "exact", 95
        dm.reasons.append(f"모델 핵심 토큰 정확 일치 ('{inf_core}')")
    else:
        hw = _hwid_supports(model, tokens)
        if hw:
            dm.confidence, dm.score = "hwid", 90
            dm.reasons.append(f"하드웨어 ID 가 대상 모델을 명시 ({hw})")
            if dm.is_universal:
                dm.confidence, dm.score = "universal_supported", 75
                dm.reasons.append("범용 드라이버이나 HWID 로 공식 지원 확인")
        elif dm.is_universal:
            if any(normalize(model.name) == normalize(d) for d in target.driver_names):
                dm.confidence, dm.score = "universal_supported", 70
                dm.reasons.append("카탈로그가 이 범용 드라이버를 공식 지원으로 명시")
            else:
                dm.confidence, dm.score = "weak", 20
                dm.blockers.append("범용 드라이버이나 대상 모델의 공식 지원을 확인할 수 없음")
        elif inf_core and any(t in inf_core or inf_core in t for t in tokens if len(t) >= 4):
            dm.confidence, dm.score = "weak", 40
            dm.reasons.append("모델명이 부분적으로만 유사 - 자동 확정하지 않음")
            dm.blockers.append("모델명 부분 유사(정확 일치 아님)")
        else:
            dm.confidence, dm.score = "none", 0

    # 5) 흑백/컬러
    if target.color in ("mono", "color") and model.color in ("mono", "color") and target.color != model.color:
        dm.blockers.append(f"색상 불일치: 대상={target.color}, 드라이버={model.color}")

    # 6) 서명
    if check_signature and dm.confidence != "none":
        dm.signed, dm.signature_detail = verify_signature(inf)
        if dm.signed is False:
            dm.blockers.append("디지털 서명 확인 실패: " + dm.signature_detail)
        else:
            dm.reasons.append(dm.signature_detail)
    return dm


def match_drivers(target: ModelCandidate, infs: List[InfInfo], require_amd64: bool = True,
                  check_signature: bool = True) -> MatchResult:
    matches: List[DriverMatch] = []
    for inf in infs:
        if not inf.models:
            continue
        for model in inf.models:
            dm = evaluate(target, inf, model, require_amd64, check_signature)
            if dm.confidence != "none":
                matches.append(dm)

    pref = PDL_PREFERENCE.get(target.manufacturer_id, PDL_PREFERENCE["default"])

    def pdl_rank(m: DriverMatch) -> int:
        return pref.index(m.model.pdl) if m.model.pdl in pref else len(pref)

    matches.sort(key=lambda m: (bool(m.blockers), -m.score, pdl_rank(m), m.model.name))
    result = MatchResult(target=target, matches=matches)
    usable = result.usable
    if usable:
        usable[0].recommended = True
    strong = [m for m in usable if m.confidence in ("exact", "hwid")]
    # 자동 확정: 강한 후보가 정확히 하나(동일 드라이버 이름의 다른 INF 사본은 하나로 취급)
    distinct = {(m.model.name.lower(), m.inf.driver_version) for m in strong}
    if len(strong) >= 1 and len(distinct) == 1:
        result.auto_confirmed = strong[0]
    elif len(usable) == 1:
        result.auto_confirmed = usable[0]
    return result


def compat_driver_names(target: ModelCandidate, chosen: DriverMatch) -> List[str]:
    """대상 PC 의 DriverStore 재사용 시 허용할 '정확한' 드라이버 이름 목록."""
    names = [chosen.model.name]
    for d in target.driver_names:
        if d not in names:
            names.append(d)
    return names
