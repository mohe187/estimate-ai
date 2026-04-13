# 견적 AI 자동화(베타)

## 프로그램 목적
이 프로그램은 단순 견적 입력기가 아니라, 다음 4개 엔진을 통합한 실사용 견적 시스템입니다.

1. 내역 분석 엔진
2. PDF 추출/검증 엔진
3. 업체견적 통합 엔진
4. 과거 데이터 기반 AI 견적 엔진(피드백 학습 포함)

핵심 흐름은 `통합 공내역서`를 중심으로 업체견적/과거데이터/PDF를 결합해 최종 제출 견적을 생성하는 것입니다.

## 사용 방법
1. `실행_윈도우.bat` 실행
2. 브라우저에서 Streamlit 화면 접속
3. 탭 순서대로 작업

## Windows 실행 순서(권장)
1. PowerShell 또는 CMD를 열고 프로젝트 폴더로 이동
2. 가상환경 생성(최초 1회)
   - `python -m venv .venv`
3. 가상환경 활성화
   - `.\.venv\Scripts\activate`
4. 패키지 설치
   - `pip install -r requirements.txt`
5. 앱 실행
   - `streamlit run main_engine_app.py`
6. 터미널에 표시된 Local URL 접속
   - 예: `http://localhost:8501`

- `내역 분석` 탭:
  - 통합 공내역서 업로드
  - 품명/규격/단위/수량/금액 정규화
  - 표준 수량표 및 수량 비교표 확인
- `업체견적 통합` 탭:
  - 업체 견적 여러 파일 업로드
  - 견적유형(입찰/실행/확정/미확정) 자동 분류
  - 기준 내역 자동매핑(자동/후보/미매칭) 및 업체별 단가 비교
  - 반영 단가 선택
- `AI 견적 생성` 탭:
  - 업체견적 우선 + 과거 데이터 기반 추천단가 생성
  - 물가/지역/현장/공법 보정 계수 적용
  - 관리비/이윤 반영 최종견적 생성
  - 최종견적 엑셀 저장/다운로드
- `PDF 엔진` 탭:
  - 내역서 없을 때 PDF에서 내역 추출
  - 내역서 있을 때 L/H/T/배근 기반 교차 검증
- `학습 관리` 탭:
  - 추천단가 대비 확정단가 피드백 저장
  - 반복 패턴에서 rules patch 생성 및 반영

## OneDrive 설명
- 기본 저장 경로는 `config.json`의 `onedrive_base_path`입니다.
- 기본값:
  - `C:\Users\mohe1\OneDrive\문서\견적_AI_자동화(베타)\data`
- 앱 좌측 사이드바에서 경로를 변경하고 `저장 경로 적용`을 누르면 `config.json`에 저장됩니다.
- 저장 데이터:
  - `approved_price_dataset.csv`
  - `vendor_quote_dataset.csv`
  - `historical_price_dataset.csv`
  - `feedback_log.csv`
  - `rules_patch_log.csv`
  - `outputs/final_estimate_*.xlsx`

## 모바일/PC 역할
- 모바일:
  - 파일 업로드
  - 결과 요약 확인
  - PDF 검토
  - 간단 승인
- PC:
  - 전체 테이블 검토
  - 업체견적 매핑 조정
  - 가격 비교 및 단가 선택
  - 학습 관리
  - 최종 견적 생성

## 데이터셋 구조
아래 3개 핵심 데이터셋을 누적 학습합니다.

1. `approved_price_dataset` (확정 금액)
2. `vendor_quote_dataset` (업체견적)
3. `historical_price_dataset` (통합 가격 이력)

공통 컬럼:
- `project_name`
- `vendor_name`
- `estimate_type`
- `기준일자`
- `공종`
- `세부공종`
- `품명`
- `규격`
- `단위`
- `수량`
- `단가`
- `금액`
- `지역`
- `현장유형`

## 한계
- PDF 정확도:
  - PDF 도면/스캔 품질과 표 구조에 따라 추출 정확도가 달라질 수 있습니다.
  - 문맥 가중치/감점 규칙으로 보완하지만 100% 보장하지 않습니다.
- CAD 미지원:
  - DWG/DXF 직접 파싱은 현재 버전에서 지원하지 않습니다.
  - CAD 수치가 필요하면 PDF 내보내기 후 PDF 엔진으로 처리해야 합니다.

## 실행 파일 구성
- `main_engine_app.py`
- `vendor_matching_engine.py`
- `pdf_engine.py`
- `estimate_ai_engine.py`
- `feedback_learning_ai.py`
- `rules_manager.py`
- `rules.json`
- `config.json`
- `requirements.txt`
- `README.md`
- `실행_윈도우.bat`
