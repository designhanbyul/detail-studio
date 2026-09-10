"""드라이버 패키지 추출.

지원: ZIP, CAB, EXE(자체추출/내장 CAB/7-Zip), MSI(관리 설치 추출), INF, 폴더.
원칙: 제조사 전체 설치 프로그램을 실행하지 않는다. EXE 는 '실행 없이' 열 수 있는 방법을 먼저 쓰고,
      제조사가 공식 문서화한 '추출 전용' 스위치는 사용자가 허용한 경우에만 사용한다.
"""
from __future__ import annotations

import os
import platform
import shutil
import struct
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from .inf_parser import InfInfo, printer_infs, scan_folder_for_infs

IS_WINDOWS = platform.system() == "Windows"


@dataclass
class ExtractResult:
    source: Path
    root: Optional[Path]              # 추출된(또는 원본) 폴더
    method: str = ""
    infs: List[InfInfo] = field(default_factory=list)      # 프린터 클래스 INF 만
    all_infs: List[InfInfo] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    needs_manual: bool = False        # 자동 분석 불가 → 압축 푼 폴더 선택 안내
    temp_dirs: List[Path] = field(default_factory=list)

    @property
    def scanner_only(self) -> bool:
        return bool(self.all_infs) and not self.infs and any(i.is_scanner_class for i in self.all_infs)


def _new_temp(prefix: str = "prt_") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))


def _find_7zip() -> Optional[str]:
    for c in ("7z", "7z.exe"):
        p = shutil.which(c)
        if p:
            return p
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        p = Path(base) / "7-Zip" / "7z.exe"
        if p.exists():
            return str(p)
    return None


# ----------------------------------------------------------------------------
# 개별 형식
# ----------------------------------------------------------------------------

def extract_zip(src: Path, dest: Path) -> None:
    with zipfile.ZipFile(src) as z:
        for info in z.infolist():
            name = info.filename
            if not (info.flag_bits & 0x800):  # UTF-8 플래그 없음 → cp949 재해석 시도
                try:
                    name = name.encode("cp437").decode("cp949")
                except Exception:
                    pass
            target = dest / name
            if not str(target.resolve()).startswith(str(dest.resolve())):
                continue  # zip slip 방지
            if info.is_dir() or name.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as f, open(target, "wb") as o:
                shutil.copyfileobj(f, o)


def extract_cab(src: Path, dest: Path) -> bool:
    dest.mkdir(parents=True, exist_ok=True)
    if IS_WINDOWS:
        r = subprocess.run(["expand.exe", str(src), "-F:*", str(dest)], capture_output=True, text=True)
        if r.returncode == 0:
            return True
    sz = _find_7zip()
    if sz:
        r = subprocess.run([sz, "x", "-y", f"-o{dest}", str(src)], capture_output=True, text=True)
        if r.returncode == 0:
            return True
    ce = shutil.which("cabextract")
    if ce:
        r = subprocess.run([ce, "-q", "-d", str(dest), str(src)], capture_output=True, text=True)
        return r.returncode == 0
    return False


def carve_embedded_cabs(src: Path, dest: Path) -> int:
    """EXE 안에 붙어 있는 CAB(MSCF) 덩어리를 실행 없이 잘라내어 푼다."""
    data = src.read_bytes()
    count, pos = 0, 0
    while True:
        i = data.find(b"MSCF", pos)
        if i < 0 or i + 36 > len(data):
            break
        try:
            cb = struct.unpack_from("<I", data, i + 8)[0]
            reserved1 = struct.unpack_from("<I", data, i + 4)[0]
            if reserved1 == 0 and 36 <= cb <= len(data) - i:
                cab = dest / f"embedded_{count}.cab"
                cab.write_bytes(data[i:i + cb])
                out = dest / f"embedded_{count}"
                if extract_cab(cab, out):
                    count += 1
                pos = i + cb
                continue
        except Exception:
            pass
        pos = i + 4
    return count


def extract_msi(src: Path, dest: Path) -> bool:
    dest.mkdir(parents=True, exist_ok=True)
    if IS_WINDOWS:
        r = subprocess.run(["msiexec", "/a", str(src), "/qn", f"TARGETDIR={dest}"], capture_output=True, text=True)
        if r.returncode == 0:
            return True
    sz = _find_7zip()
    if sz:
        r = subprocess.run([sz, "x", "-y", f"-o{dest}", str(src)], capture_output=True, text=True)
        return r.returncode == 0
    return False


def extract_exe(src: Path, dest: Path, vendor_switches: Optional[List[str]] = None,
                allow_vendor_extract: bool = False) -> str:
    """실행 없이 여는 방법 → 7-Zip → 내장 CAB → (허용 시) 제조사 추출 전용 스위치. 성공한 방법 이름 반환, 실패 시 ''."""
    dest.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(src):
        try:
            extract_zip(src, dest)
            return "zip-sfx"
        except Exception:
            pass
    sz = _find_7zip()
    if sz:
        r = subprocess.run([sz, "x", "-y", f"-o{dest}", str(src)], capture_output=True, text=True)
        if r.returncode == 0 and any(dest.rglob("*")):
            return "7zip"
    if carve_embedded_cabs(src, dest) > 0:
        return "embedded-cab"
    if allow_vendor_extract and vendor_switches and IS_WINDOWS:
        for sw in vendor_switches:
            args = sw.replace("{dest}", str(dest))
            try:
                r = subprocess.run(f'"{src}" {args}', shell=True, capture_output=True, text=True, timeout=600)
                if any(dest.rglob("*.inf")):
                    return "vendor-switch"
            except Exception:
                continue
    return ""


# ----------------------------------------------------------------------------
# 진입점
# ----------------------------------------------------------------------------

def _scan(result: ExtractResult) -> None:
    if result.root is None:
        return
    result.all_infs = scan_folder_for_infs(result.root)
    result.infs = printer_infs(result.all_infs)
    if result.scanner_only:
        result.warnings.append("스캐너 드라이버(Image 클래스)만 발견되었습니다. 프린터 드라이버 패키지를 선택하세요.")
    if not result.all_infs:
        result.needs_manual = True


def _extract_nested(root: Path, depth: int = 0) -> None:
    """추출 폴더 안의 zip/cab 을 한 단계 더 푼다(설치 프로그램 exe 는 실행하지 않음)."""
    if depth > 1:
        return
    for p in list(root.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        out = p.with_name(p.stem + "_extracted")
        if out.exists():
            continue
        try:
            if ext == ".zip" and zipfile.is_zipfile(p):
                out.mkdir()
                extract_zip(p, out)
                _extract_nested(out, depth + 1)
            elif ext == ".cab":
                if extract_cab(p, out):
                    _extract_nested(out, depth + 1)
        except Exception:
            continue


def prepare_driver_source(path: Path, vendor_switches: Optional[List[str]] = None,
                          allow_vendor_extract: bool = False) -> ExtractResult:
    path = Path(path)
    result = ExtractResult(source=path, root=None)
    if not path.exists():
        result.warnings.append("경로가 존재하지 않습니다.")
        result.needs_manual = True
        return result

    if path.is_dir():
        result.root, result.method = path, "folder"
        _extract_nested(path)
        _scan(result)
        return result

    ext = path.suffix.lower()
    if ext == ".inf":
        result.root, result.method = path.parent, "inf"
        _scan(result)
        # 선택한 INF 를 우선 배치
        result.infs.sort(key=lambda i: 0 if i.path.resolve() == path.resolve() else 1)
        return result

    dest = _new_temp()
    result.temp_dirs.append(dest)
    try:
        if ext == ".zip" or (ext not in (".exe", ".msi", ".cab") and zipfile.is_zipfile(path)):
            extract_zip(path, dest)
            result.method = "zip"
        elif ext == ".cab":
            if not extract_cab(path, dest):
                result.warnings.append("CAB 압축 해제 실패 (expand.exe / 7-Zip 필요)")
                result.needs_manual = True
                return result
            result.method = "cab"
        elif ext == ".msi":
            if not extract_msi(path, dest):
                result.warnings.append("MSI 관리 설치 추출 실패")
                result.needs_manual = True
                return result
            result.method = "msi"
        elif ext == ".exe":
            m = extract_exe(path, dest, vendor_switches, allow_vendor_extract)
            if not m:
                result.warnings.append("EXE 내부에서 드라이버를 실행 없이 꺼낼 수 없습니다. 제조사 프로그램으로 압축만 푼 뒤 그 폴더를 선택하세요.")
                result.needs_manual = True
                return result
            result.method = f"exe:{m}"
        else:
            result.warnings.append(f"지원하지 않는 형식: {ext}")
            result.needs_manual = True
            return result
    except Exception as e:
        result.warnings.append(f"추출 실패: {e}")
        result.needs_manual = True
        return result

    result.root = dest
    _extract_nested(dest)
    _scan(result)
    return result


def cleanup(result: ExtractResult) -> None:
    for d in result.temp_dirs:
        shutil.rmtree(d, ignore_errors=True)
