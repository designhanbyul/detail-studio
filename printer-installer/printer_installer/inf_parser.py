"""Windows INF 파서 (프린터 드라이버 판정용).

추출 항목
- Class / ClassGUID  : Printer 클래스만 설치 대상. Image(스캐너) 등은 제외
- Provider, DriverVer(날짜/버전), CatalogFile(서명 카탈로그)
- [Manufacturer] 의 플랫폼 데코레이션(NTamd64/NTx86/NTarm64)
- 모델별: 표시 이름(=Windows 드라이버 이름), 설치 섹션, 하드웨어 ID 목록, 지원 아키텍처
- 설치 섹션의 DataFile(GPD/PPD)로 컬러 여부, 출력 방식(PDL) 추정
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PRINTER_CLASS_GUID = "{4D36E979-E325-11CE-BFC1-08002BE10318}"
IMAGE_CLASS_GUID = "{6BDD1FC6-810F-11D0-BEC7-08002BE2092F}"  # 스캐너/카메라(WIA) - 제외

ARCH_MAP = {
    "ntamd64": "amd64",
    "ntx86": "x86",
    "ntarm64": "arm64",
    "ntarm": "arm",
    "ntia64": "ia64",
    "nt": "x86",
}


@dataclass
class InfModel:
    name: str                        # Windows 드라이버 이름(모델 설명)
    install_section: str
    hardware_ids: List[str] = field(default_factory=list)
    archs: List[str] = field(default_factory=list)   # amd64/x86/arm64/all
    data_file: Optional[str] = None                 # GPD/PPD 등
    color: str = "unknown"                          # mono|color|unknown
    pdl: str = "unknown"                            # PCL6|PCL5|PS|UFRII|GDI|ESC/P|PCLm|XPS|unknown

    def supports_amd64(self) -> bool:
        return "amd64" in self.archs or "all" in self.archs


@dataclass
class InfInfo:
    path: Path
    class_name: str = ""
    class_guid: str = ""
    provider: str = ""
    driver_ver: str = ""       # 원문 "MM/DD/YYYY,1.2.3.4"
    driver_date: str = ""
    driver_version: str = ""
    catalog_files: List[str] = field(default_factory=list)
    signature: str = ""
    archs: List[str] = field(default_factory=list)   # INF 전체가 지원하는 아키텍처
    models: List[InfModel] = field(default_factory=list)
    strings: Dict[str, str] = field(default_factory=dict)
    sections: Dict[str, List[str]] = field(default_factory=dict)
    encoding: str = ""
    warnings: List[str] = field(default_factory=list)

    @property
    def is_printer_class(self) -> bool:
        return self.class_name.lower() == "printer" or self.class_guid.upper() == PRINTER_CLASS_GUID

    @property
    def is_scanner_class(self) -> bool:
        return self.class_name.lower() == "image" or self.class_guid.upper() == IMAGE_CLASS_GUID

    @property
    def has_catalog(self) -> bool:
        return any((self.path.parent / c).exists() for c in self.catalog_files)

    def catalog_path(self) -> Optional[Path]:
        for c in self.catalog_files:
            p = self.path.parent / c
            if p.exists():
                return p
        return None

    def supports_amd64(self) -> bool:
        return "amd64" in self.archs or "all" in self.archs

    def find_model(self, name: str) -> Optional[InfModel]:
        n = name.strip().lower()
        for m in self.models:
            if m.name.strip().lower() == n:
                return m
        return None


# ----------------------------------------------------------------------------
# 파일 읽기 (BOM/인코딩 판정)
# ----------------------------------------------------------------------------

def read_inf_text(path: Path) -> Tuple[str, str]:
    raw = Path(path).read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16"), "utf-16"
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    # UTF-16 without BOM 추정: NUL 바이트 비율
    if len(raw) > 4 and raw.count(b"\x00") > len(raw) // 4:
        try:
            return raw.decode("utf-16-le"), "utf-16-le"
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8", "cp949", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace"), "latin-1"


# ----------------------------------------------------------------------------
# 섹션 파싱
# ----------------------------------------------------------------------------

def _strip_comment(line: str) -> str:
    out, in_q = [], False
    for ch in line:
        if ch == '"':
            in_q = not in_q
        if ch == ";" and not in_q:
            break
        out.append(ch)
    return "".join(out).strip()


def parse_sections(text: str) -> Dict[str, List[str]]:
    sections: Dict[str, List[str]] = {}
    cur = None
    pending = ""
    for raw in text.splitlines():
        line = _strip_comment(raw)
        if not line:
            continue
        if pending:
            line = pending + line
            pending = ""
        if line.endswith("\\"):
            pending = line[:-1]
            continue
        m = re.match(r"^\[(.+?)\]\s*$", line)
        if m:
            cur = m.group(1).strip().lower()
            sections.setdefault(cur, [])
            continue
        if cur is not None:
            sections[cur].append(line)
    return sections


def _split_kv(line: str) -> Tuple[str, str]:
    # 첫 '=' 기준 분할 (따옴표 안의 '=' 무시)
    in_q = False
    for i, ch in enumerate(line):
        if ch == '"':
            in_q = not in_q
        elif ch == "=" and not in_q:
            return line[:i].strip(), line[i + 1:].strip()
    return line.strip(), ""


def _split_values(s: str) -> List[str]:
    vals, cur, in_q = [], [], False
    for ch in s:
        if ch == '"':
            in_q = not in_q
            continue
        if ch == "," and not in_q:
            vals.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    vals.append("".join(cur).strip())
    return vals


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def load_strings(sections: Dict[str, List[str]]) -> Dict[str, str]:
    strings: Dict[str, str] = {}
    # 지역화 섹션(strings.0412 등)을 먼저 넣고 기본 [strings]로 덮어써 기본 언어 우선
    ordered = [k for k in sections if k.startswith("strings.")] + (["strings"] if "strings" in sections else [])
    for sec in ordered:
        for line in sections[sec]:
            k, v = _split_kv(line)
            if k:
                strings[k.lower()] = _unquote(v)
    return strings


def substitute(s: str, strings: Dict[str, str]) -> str:
    def rep(m):
        key = m.group(1).lower()
        return strings.get(key, m.group(0))
    return re.sub(r"%([^%]+)%", rep, s)


# ----------------------------------------------------------------------------
# 주요 파서
# ----------------------------------------------------------------------------

def parse_inf(path: Path) -> InfInfo:
    path = Path(path)
    text, enc = read_inf_text(path)
    sections = parse_sections(text)
    info = InfInfo(path=path, sections=sections, encoding=enc)
    info.strings = load_strings(sections)
    S = info.strings

    ver = _kv_section(sections.get("version", []))
    info.signature = substitute(ver.get("signature", ""), S).strip('"')
    info.class_name = substitute(ver.get("class", ""), S)
    info.class_guid = substitute(ver.get("classguid", ""), S).upper()
    info.provider = substitute(ver.get("provider", ""), S)
    info.driver_ver = substitute(ver.get("driverver", ""), S)
    if info.driver_ver:
        parts = [p.strip() for p in info.driver_ver.split(",")]
        info.driver_date = parts[0] if parts else ""
        info.driver_version = parts[1] if len(parts) > 1 else ""
    for k, v in ver.items():
        if k.startswith("catalogfile"):
            cf = substitute(v, S).strip()
            if cf and cf not in info.catalog_files:
                info.catalog_files.append(cf)

    # [Manufacturer]
    mfr_lines = sections.get("manufacturer", [])
    model_sections: List[Tuple[str, List[str]]] = []   # (section name lower, archs)
    for line in mfr_lines:
        k, v = _split_kv(line)
        if not v:
            continue
        vals = _split_values(v)
        base = vals[0].strip()
        decorations = [d.strip() for d in vals[1:] if d.strip()]
        if not decorations:
            model_sections.append((base.lower(), ["all"]))
            if "all" not in info.archs:
                info.archs.append("all")
        for d in decorations:
            arch = ARCH_MAP.get(d.split(".")[0].lower(), d.lower())
            if arch not in info.archs:
                info.archs.append(arch)
            model_sections.append((f"{base}.{d}".lower(), [arch]))
            # 데코레이션 섹션이 없으면 undecorated 섹션을 fallback 으로 사용
    seen = set()
    for sec_name, archs in model_sections:
        lines = sections.get(sec_name)
        if lines is None:
            # 'Models.NTamd64.6.1' 이 없으면 'Models.NTamd64' → 'Models' 순으로 탐색
            parts = sec_name.split(".")
            found = None
            for i in range(len(parts) - 1, 0, -1):
                cand = ".".join(parts[:i])
                if cand in sections:
                    found = cand
                    break
            if found is None:
                continue
            lines = sections[found]
        for line in lines:
            k, v = _split_kv(line)
            if not v:
                continue
            name = substitute(_unquote(k), S).strip()
            vals = _split_values(substitute(v, S))
            install = vals[0].strip() if vals else ""
            hwids = [h.strip() for h in vals[1:] if h.strip()]
            key = (name.lower(), install.lower())
            existing = next((m for m in info.models if (m.name.lower(), m.install_section.lower()) == key), None)
            if existing:
                for a in archs:
                    if a not in existing.archs:
                        existing.archs.append(a)
                for h in hwids:
                    if h not in existing.hardware_ids:
                        existing.hardware_ids.append(h)
                continue
            seen.add(key)
            model = InfModel(name=name, install_section=install, hardware_ids=hwids, archs=list(archs))
            _enrich_model(model, sections, S, path.parent)
            info.models.append(model)

    if not info.models:
        info.warnings.append("모델 섹션을 찾지 못했습니다.")
    return info


def _kv_section(lines: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in lines:
        k, v = _split_kv(line)
        if k:
            out[k.lower()] = v
    return out


def _find_install_section(sections: Dict[str, List[str]], install: str) -> List[str]:
    base = install.lower()
    for suffix in ("", ".ntamd64", ".ntx86", ".nt"):
        if base + suffix in sections:
            return sections[base + suffix]
    return []


def _enrich_model(model: InfModel, sections: Dict[str, List[str]], S: Dict[str, str], base_dir: Path) -> None:
    lines = _find_install_section(sections, model.install_section)
    kv = _kv_section(lines)
    data_file = substitute(kv.get("datafile", ""), S).strip().strip('"')
    if data_file:
        model.data_file = data_file
    # 이름/데이터파일에서 PDL 추정
    model.pdl = guess_pdl(model.name, data_file, kv)
    # 컬러 추정: GPD/PPD 파일 내용 → 이름 휴리스틱
    model.color = guess_color_from_datafile(base_dir, data_file)
    if model.color == "unknown":
        model.color = guess_color_from_name(model.name)


def guess_pdl(name: str, data_file: str = "", kv: Optional[Dict[str, str]] = None) -> str:
    n = f"{name} {data_file}".lower()
    if re.search(r"pcl\s*6|pcl6|pclxl|pcl xl", n):
        return "PCL6"
    if re.search(r"pcl\s*5|pcl5", n):
        return "PCL5"
    if re.search(r"pclm", n):
        return "PCLm"
    if re.search(r"\bps\b|postscript|br-script|\.ppd$|ps3", n):
        return "PS"
    if re.search(r"ufr\s*ii|ufrii|ufr2", n):
        return "UFRII"
    if re.search(r"xps", n):
        return "XPS"
    if re.search(r"esc/p|escp", n):
        return "ESC/P"
    if re.search(r"\bgdi\b|host[- ]based|spl\b|hostbased", n):
        return "GDI"
    if data_file.lower().endswith(".ppd"):
        return "PS"
    if data_file.lower().endswith(".gpd"):
        return "GPD"
    return "unknown"


def guess_color_from_name(name: str) -> str:
    n = name.lower()
    if re.search(r"color|colour|컬러|칼라", n):
        return "color"
    if re.search(r"mono|black|흑백|\bb/w\b", n):
        return "mono"
    return "unknown"


def guess_color_from_datafile(base_dir: Path, data_file: str) -> str:
    if not data_file:
        return "unknown"
    cands = list(base_dir.rglob(Path(data_file).name)) if base_dir.exists() else []
    for p in cands[:3]:
        try:
            txt = p.read_bytes()[:400000].decode("latin-1", errors="ignore")
        except Exception:
            continue
        # PPD: *ColorDevice: True/False   GPD: *ColorDevice?: TRUE/FALSE
        m = re.search(r"\*ColorDevice\??\s*:\s*\"?(true|false)", txt, re.IGNORECASE)
        if m:
            return "color" if m.group(1).lower() == "true" else "mono"
    return "unknown"


# ----------------------------------------------------------------------------
# 폴더 스캔
# ----------------------------------------------------------------------------

def scan_folder_for_infs(folder: Path) -> List[InfInfo]:
    folder = Path(folder)
    out: List[InfInfo] = []
    for p in sorted(folder.rglob("*.inf")):
        try:
            out.append(parse_inf(p))
        except Exception as e:  # 손상된 INF 는 건너뛰되 기록
            bad = InfInfo(path=p)
            bad.warnings.append(f"INF 파싱 실패: {e}")
            out.append(bad)
    return out


def printer_infs(infs: List[InfInfo]) -> List[InfInfo]:
    return [i for i in infs if i.is_printer_class and i.models]
