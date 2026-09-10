"""범용 프린터 원클릭 설치도구 - 생성기(관리자용) 패키지.

구성
- catalog/      제조사·모델 카탈로그(JSON, 확장형)
- manufacturers 제조사 레지스트리 및 공식 도메인 판정
- model_search  모델명 부분 검색
- inf_parser    Windows INF 파서(프린터 클래스 판정, 모델/HWID/서명 추출)
- driver_matcher 모델 <-> INF 드라이버 정확 매칭
- package_extract ZIP/CAB/EXE/MSI 추출
- web_lookup    공식 드라이버 페이지 자동 연결
- builder       설정+드라이버가 포함된 단일 EXE 생성
- gui           초보자용 생성기 UI(Tkinter)
"""

__version__ = "1.0.0"
