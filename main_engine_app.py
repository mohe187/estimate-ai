from __future__ import annotations

import io
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List

import numpy as np
import pandas as pd
import streamlit as st

from estimate_ai_engine import build_final_estimate, load_price_datasets, recommend_unit_prices
from feedback_learning_ai import (
    generate_rules_patch,
    log_feedback,
    patch_df_to_rules_payload,
    save_rules_patch_log,
)
from pdf_engine import extract_items_when_no_integrated, extract_measurements_from_pdf, validate_integrated_with_pdf
from rules_manager import (
    BASE_DATASET_COLUMNS,
    append_rows,
    apply_rules_patches,
    ensure_runtime_structure,
    load_config,
    load_rules,
    resolve_storage_path,
    save_config,
    save_rules,
)
from vendor_matching_engine import (
    auto_match_quotes,
    build_vendor_comparison,
    classify_estimate_type,
    standardize_quote_df,
)


st.set_page_config(page_title="견적 AI 자동화(베타)", layout="wide")

BASE_DIR = Path(__file__).resolve().parent
CONFIG = load_config(BASE_DIR)
RULES = load_rules(BASE_DIR)
STORAGE_DIR = resolve_storage_path(BASE_DIR, CONFIG)
ensure_runtime_structure(STORAGE_DIR)


def init_state() -> None:
    defaults = {
        "integrated_df": pd.DataFrame(),
        "vendor_quotes": {},
        "mapped_vendor_results": {},
        "vendor_comparison_df": pd.DataFrame(),
        "selected_price_df": pd.DataFrame(),
        "recommended_df": pd.DataFrame(),
        "final_estimate_df": pd.DataFrame(),
        "pdf_measure_df": pd.DataFrame(),
        "pdf_extracted_items_df": pd.DataFrame(),
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def read_uploaded_table(uploaded_file) -> pd.DataFrame:
    suffix = Path(uploaded_file.name).suffix.lower()
    if suffix == ".csv":
        try:
            return pd.read_csv(uploaded_file)
        except UnicodeDecodeError:
            uploaded_file.seek(0)
            return pd.read_csv(uploaded_file, encoding="cp949")
    xls = pd.ExcelFile(uploaded_file)
    for sheet in xls.sheet_names:
        df = xls.parse(sheet)
        if not df.empty:
            return df
    return pd.DataFrame()


def _normalize_header(header: str) -> str:
    return str(header).strip().lower().replace(" ", "")


def _resolve_column(df: pd.DataFrame, aliases: List[str]) -> str | None:
    normalized = {_normalize_header(c): c for c in df.columns}
    for a in aliases:
        a_norm = _normalize_header(a)
        if a_norm in normalized:
            return normalized[a_norm]
    for c in df.columns:
        c_norm = _normalize_header(c)
        for a in aliases:
            a_norm = _normalize_header(a)
            if a_norm in c_norm:
                return c
    return None


def _to_float(series: pd.Series) -> pd.Series:
    return (
        series.astype(str)
        .str.replace(",", "", regex=False)
        .str.extract(r"([-+]?\d*\.?\d+)")[0]
        .astype(float, errors="ignore")
        .fillna(0.0)
    )


def classify_trade(item_name: str, spec: str, rules: Dict) -> str:
    text = f"{item_name} {spec}".lower()
    for trade, keys in rules.get("trade_keywords", {}).items():
        if any(k.lower() in text for k in keys):
            return trade
    return "기타"


def analyze_integrated_sheet(raw_df: pd.DataFrame, rules: Dict) -> pd.DataFrame:
    aliases = {
        "공종": ["공종", "대공종", "공사종류", "work_type", "trade", "major_work"],
        "세부공종": ["세부공종", "소공종", "내역분류", "sub_work_type", "minor_work"],
        "품명": ["품명", "항목", "자재명", "공종명", "item_name", "item", "name", "description"],
        "규격": ["규격", "사양", "spec"],
        "단위": ["단위", "unit"],
        "수량": ["수량", "qty", "물량"],
        "단가": ["단가", "unit_price"],
        "금액": ["금액", "합계", "amount"],
    }
    out = pd.DataFrame()
    for col, al in aliases.items():
        src = _resolve_column(raw_df, al)
        out[col] = raw_df[src] if src else ""

    out["품명"] = out["품명"].astype(str).str.strip()
    out["규격"] = out["규격"].astype(str).str.strip()
    out["단위"] = out["단위"].astype(str).str.strip()
    out["수량"] = _to_float(out["수량"])
    out["단가"] = _to_float(out["단가"])
    out["금액"] = _to_float(out["금액"])
    out = out[out["품명"].str.len() > 0].copy()

    out["공종"] = out.apply(
        lambda r: r["공종"] if str(r["공종"]).strip() else classify_trade(str(r["품명"]), str(r["규격"]), rules),
        axis=1,
    )
    out["세부공종"] = out.apply(
        lambda r: r["세부공종"] if str(r["세부공종"]).strip() else r["공종"],
        axis=1,
    )
    out["금액"] = np.where(out["금액"] > 0, out["금액"], out["수량"] * out["단가"])
    out = out.reset_index(drop=True)
    return out


def build_quantity_table(integrated_df: pd.DataFrame) -> pd.DataFrame:
    if integrated_df.empty:
        return pd.DataFrame()
    table = (
        integrated_df.groupby(["공종", "세부공종"], as_index=False)
        .agg(항목수=("품명", "count"), 수량합계=("수량", "sum"), 금액합계=("금액", "sum"))
        .sort_values(["공종", "세부공종"])
    )
    return table


def build_quantity_compare(integrated_df: pd.DataFrame, mapped_dict: Dict[str, pd.DataFrame]) -> pd.DataFrame:
    if integrated_df.empty or not mapped_dict:
        return pd.DataFrame()
    compare = integrated_df[["공종", "세부공종", "품명", "규격", "단위", "수량"]].copy().reset_index(drop=True)
    qty_cols = []
    for vendor, mapped in mapped_dict.items():
        col = f"{vendor}_수량"
        qty_cols.append(col)
        compare[col] = pd.to_numeric(mapped.get("매칭수량", 0), errors="coerce").fillna(0).values[: len(compare)]
    if qty_cols:
        compare["업체평균수량"] = compare[qty_cols].replace(0, np.nan).mean(axis=1).fillna(0)
        compare["수량차이"] = compare["수량"] - compare["업체평균수량"]
    return compare


def df_to_excel_bytes(sheet_map: Dict[str, pd.DataFrame]) -> bytes:
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as writer:
        for sheet, df in sheet_map.items():
            df.to_excel(writer, index=False, sheet_name=sheet[:31])
    bio.seek(0)
    return bio.read()


def to_dataset_rows(
    source_df: pd.DataFrame,
    project_name: str,
    vendor_name: str,
    estimate_type: str,
    기준일자: str,
    region: str,
    site_type: str,
    price_col: str = "단가",
    amount_col: str = "금액",
) -> pd.DataFrame:
    rows = pd.DataFrame(index=source_df.index, columns=BASE_DATASET_COLUMNS)
    rows["project_name"] = project_name
    rows["vendor_name"] = vendor_name
    rows["estimate_type"] = estimate_type
    rows["기준일자"] = 기준일자
    rows["공종"] = source_df.get("공종", "")
    rows["세부공종"] = source_df.get("세부공종", "")
    rows["품명"] = source_df.get("품명", "")
    rows["규격"] = source_df.get("규격", "")
    rows["단위"] = source_df.get("단위", "")
    rows["수량"] = pd.to_numeric(source_df.get("수량", 0), errors="coerce").fillna(0.0)
    rows["단가"] = pd.to_numeric(source_df.get(price_col, 0), errors="coerce").fillna(0.0)
    rows["금액"] = pd.to_numeric(source_df.get(amount_col, 0), errors="coerce").fillna(0.0)
    rows["지역"] = region
    rows["현장유형"] = site_type
    return rows.reset_index(drop=True)


def save_output_excel(storage_dir: Path, final_df: pd.DataFrame, rec_df: pd.DataFrame, comparison_df: pd.DataFrame) -> Path:
    outputs_dir = storage_dir / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = outputs_dir / f"final_estimate_{ts}.xlsx"
    with pd.ExcelWriter(out_path, engine="openpyxl") as writer:
        final_df.to_excel(writer, index=False, sheet_name="최종견적")
        if not rec_df.empty:
            rec_df.to_excel(writer, index=False, sheet_name="AI추천")
        if not comparison_df.empty:
            comparison_df.to_excel(writer, index=False, sheet_name="업체비교")
    return out_path


def main() -> None:
    init_state()

    st.title("통합 공내역 기반 견적 AI 자동화 시스템 (베타)")
    st.caption("내역 분석 + PDF 추출/검증 + 업체견적 통합 + 과거 데이터 학습 기반 추천")

    with st.sidebar:
        st.subheader("프로젝트 기본정보")
        project_name = st.text_input("프로젝트명", value="신규 프로젝트")
        region = st.text_input("지역", value="수도권")
        site_type = st.text_input("현장유형", value="토목")
        base_date = st.date_input("기준일자", value=date.today())

        st.divider()
        st.subheader("저장 경로(OneDrive)")
        path_input = st.text_input("데이터 저장 경로", value=str(CONFIG.get("onedrive_base_path") or STORAGE_DIR))
        if st.button("저장 경로 적용", width="stretch"):
            CONFIG["onedrive_base_path"] = path_input.strip()
            save_config(BASE_DIR, CONFIG)
            st.success("저장 경로를 config.json에 저장했습니다. 새로고침 시 반영됩니다.")

        st.divider()
        st.subheader("매칭 임계값")
        auto_th = st.slider("자동매칭 기준", min_value=70, max_value=95, value=int(CONFIG.get("auto_match_threshold", 85)))
        cand_th = st.slider("후보매칭 기준", min_value=40, max_value=85, value=int(CONFIG.get("candidate_match_threshold", 65)))
        st.caption(f"실제 데이터 저장 위치: {STORAGE_DIR}")

    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs(
        ["내역 분석", "업체견적 통합", "AI 견적 생성", "PDF 엔진", "학습 관리", "데이터셋"]
    )

    with tab1:
        st.subheader("내역 분석 엔진")
        integrated_file = st.file_uploader("통합 공내역서 업로드 (xlsx/xls/csv)", type=["xlsx", "xls", "csv"], key="integrated")
        c1, c2 = st.columns([1, 1])
        if c1.button("내역 분석 실행", width="stretch", disabled=integrated_file is None):
            raw = read_uploaded_table(integrated_file)
            analyzed = analyze_integrated_sheet(raw, RULES)
            st.session_state["integrated_df"] = analyzed
            st.success(f"내역 분석 완료: {len(analyzed)}건")

        if c2.button("현재 내역 Excel 다운로드", width="stretch", disabled=st.session_state["integrated_df"].empty):
            export_bytes = df_to_excel_bytes({"integrated": st.session_state["integrated_df"]})
            st.download_button(
                "다운로드 실행",
                data=export_bytes,
                file_name=f"integrated_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                width="stretch",
            )

        integrated_df = st.session_state["integrated_df"]
        if not integrated_df.empty:
            m1, m2, m3 = st.columns(3)
            m1.metric("내역 항목수", f"{len(integrated_df):,}")
            m2.metric("내역 총금액", f"{integrated_df['금액'].sum():,.0f}")
            m3.metric("평균 단가", f"{integrated_df['단가'].replace(0, np.nan).mean():,.0f}")

            st.dataframe(integrated_df, width="stretch", height=300)
            st.markdown("**표준 수량표**")
            st.dataframe(build_quantity_table(integrated_df), width="stretch", height=250)

            qty_compare = build_quantity_compare(integrated_df, st.session_state["mapped_vendor_results"])
            if not qty_compare.empty:
                st.markdown("**수량 비교표 (내역 vs 업체견적)**")
                st.dataframe(qty_compare, width="stretch", height=280)
        else:
            st.info("내역서를 업로드하면 표준 수량표와 수량 비교표가 생성됩니다.")

    with tab2:
        st.subheader("업체견적 통합 엔진")
        vendor_files = st.file_uploader(
            "업체 견적 파일 여러 개 업로드",
            type=["xlsx", "xls", "csv"],
            accept_multiple_files=True,
            key="vendors",
        )

        if st.button("업체견적 표준화 + 매핑 실행", width="stretch", disabled=not vendor_files):
            vendor_quotes = {}
            for vf in vendor_files:
                raw = read_uploaded_table(vf)
                std = standardize_quote_df(raw)
                vendor_name = std["vendor_name"].astype(str).replace("", np.nan).dropna().head(1)
                if vendor_name.empty:
                    vendor_name_text = Path(vf.name).stem.split("_")[0]
                else:
                    vendor_name_text = str(vendor_name.iloc[0])
                content_text = " ".join(std["품명"].astype(str).head(120).tolist())
                estimate_type, score = classify_estimate_type(vf.name, content_text, std["금액"], RULES)
                std["vendor_name"] = vendor_name_text
                std["project_name"] = project_name
                std["estimate_type"] = estimate_type
                std["기준일자"] = str(base_date)
                std["지역"] = region
                std["현장유형"] = site_type
                std["분류점수"] = str(score)
                vendor_quotes[vendor_name_text] = std

                dataset_rows = to_dataset_rows(
                    std,
                    project_name=project_name,
                    vendor_name=vendor_name_text,
                    estimate_type=estimate_type,
                    기준일자=str(base_date),
                    region=region,
                    site_type=site_type,
                )
                append_rows(STORAGE_DIR / "vendor_quote_dataset.csv", dataset_rows)

            st.session_state["vendor_quotes"] = vendor_quotes

            integrated_df = st.session_state["integrated_df"]
            mapped = {}
            if integrated_df.empty:
                st.warning("통합 공내역서가 없어 자동매핑은 보류됩니다. PDF 탭에서 내역 추출 후 재실행하세요.")
            else:
                for v_name, v_df in vendor_quotes.items():
                    mapped[v_name] = auto_match_quotes(
                        integrated_df=integrated_df,
                        vendor_df=v_df,
                        auto_threshold=float(auto_th),
                        candidate_threshold=float(cand_th),
                    )
                st.session_state["mapped_vendor_results"] = mapped
                st.session_state["vendor_comparison_df"] = build_vendor_comparison(mapped)
                st.success("업체견적 통합 및 자동 매핑 완료")

        if st.session_state["vendor_quotes"]:
            st.markdown("**업체별 분류/표준화 결과**")
            for vendor_name, vdf in st.session_state["vendor_quotes"].items():
                with st.expander(f"{vendor_name} ({len(vdf)}건)", expanded=False):
                    st.dataframe(vdf.head(100), width="stretch", height=250)

        comparison_df = st.session_state["vendor_comparison_df"]
        if not comparison_df.empty:
            st.markdown("**업체별 단가 비교**")
            st.dataframe(comparison_df, width="stretch", height=280)

            vendor_columns = [c for c in comparison_df.columns if c.endswith("_단가")]
            vendor_names = [c.replace("_단가", "") for c in vendor_columns]
            selection_mode = st.selectbox("반영 선택 방식", ["최저단가", "평균단가"] + vendor_names, index=0)

            selected = comparison_df.copy()
            if selection_mode == "최저단가":
                selected["선택소스"] = "최저단가"
                selected["선택단가"] = selected["최저단가"]
            elif selection_mode == "평균단가":
                selected["선택소스"] = "평균단가"
                selected["선택단가"] = selected["평균단가"]
            else:
                selected["선택소스"] = selection_mode
                selected["선택단가"] = pd.to_numeric(selected[f"{selection_mode}_단가"], errors="coerce").fillna(0.0)

            edited = st.data_editor(
                selected[
                    [
                        "item_id",
                        "공종",
                        "세부공종",
                        "품명",
                        "규격",
                        "단위",
                        "수량",
                        "선택소스",
                        "선택단가",
                    ]
                ],
                hide_index=True,
                width="stretch",
                height=320,
            )
            if st.button("선택 단가 반영", width="stretch"):
                st.session_state["selected_price_df"] = edited
                st.success("선택 단가를 현재 프로젝트 우선 단가로 반영했습니다.")
        else:
            st.info("업체견적 업로드 후 자동매핑을 실행하면 비교표가 생성됩니다.")

    with tab3:
        st.subheader("과거 데이터 기반 AI 견적 엔진")
        integrated_df = st.session_state["integrated_df"]
        if integrated_df.empty:
            st.warning("통합 공내역서가 없습니다. 내역 분석 탭 또는 PDF 탭에서 내역을 먼저 준비하세요.")
        else:
            c1, c2, c3, c4 = st.columns(4)
            inflation = c1.number_input("물가변동 계수", min_value=0.5, max_value=2.0, value=1.0, step=0.01)
            region_factor = c2.number_input("지역 계수", min_value=0.5, max_value=2.0, value=1.0, step=0.01)
            site_factor = c3.number_input("현장조건 계수", min_value=0.5, max_value=2.0, value=1.0, step=0.01)
            method_factor = c4.number_input("공법 계수", min_value=0.5, max_value=2.0, value=1.0, step=0.01)

            current_prices_series = None
            if not st.session_state["selected_price_df"].empty:
                current_prices_series = st.session_state["selected_price_df"].set_index("item_id")["선택단가"]

            if st.button("AI 추천단가 생성", width="stretch"):
                datasets = load_price_datasets(STORAGE_DIR)
                rec_df = recommend_unit_prices(
                    integrated_df=integrated_df,
                    datasets=datasets,
                    current_project_prices=current_prices_series,
                    user_input_prices=integrated_df["단가"],
                    adjustment_factors={
                        "inflation": inflation,
                        "region": region_factor,
                        "site_condition": site_factor,
                        "method": method_factor,
                    },
                )
                st.session_state["recommended_df"] = rec_df
                st.success("추천단가 생성 완료")

            rec_df = st.session_state["recommended_df"]
            if not rec_df.empty:
                merged = integrated_df.reset_index().rename(columns={"index": "row_id"}).merge(rec_df, on="row_id", how="left")
                st.dataframe(merged, width="stretch", height=320)

                c5, c6 = st.columns(2)
                mgmt_rate = c5.number_input("관리비(%)", min_value=0.0, max_value=50.0, value=5.0, step=0.1)
                profit_rate = c6.number_input("이윤(%)", min_value=0.0, max_value=50.0, value=8.0, step=0.1)

                if st.button("최종 제출 견적 생성", width="stretch"):
                    final_df = build_final_estimate(integrated_df, rec_df, management_rate=mgmt_rate, profit_rate=profit_rate)
                    st.session_state["final_estimate_df"] = final_df
                    output_path = save_output_excel(STORAGE_DIR, final_df, rec_df, st.session_state["vendor_comparison_df"])
                    st.success(f"최종견적 생성 완료 / 저장: {output_path}")

                final_df = st.session_state["final_estimate_df"]
                if not final_df.empty:
                    st.markdown("**최종 제출 견적**")
                    st.dataframe(final_df, width="stretch", height=320)
                    st.metric("최종 총금액", f"{final_df['최종금액'].sum():,.0f}")

                    excel_bytes = df_to_excel_bytes(
                        {
                            "final_estimate": final_df,
                            "ai_recommendation": rec_df,
                            "vendor_comparison": st.session_state["vendor_comparison_df"],
                        }
                    )
                    st.download_button(
                        "최종견적 Excel 다운로드",
                        data=excel_bytes,
                        file_name=f"final_estimate_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        width="stretch",
                    )

                    d1, d2 = st.columns(2)
                    if d1.button("최종견적을 통합 이력(historical) 저장", width="stretch"):
                        rows = to_dataset_rows(
                            final_df.rename(columns={"최종단가": "단가", "최종금액": "금액"}),
                            project_name=project_name,
                            vendor_name="SYSTEM_FINAL",
                            estimate_type="실행",
                            기준일자=str(base_date),
                            region=region,
                            site_type=site_type,
                            price_col="단가",
                            amount_col="금액",
                        )
                        append_rows(STORAGE_DIR / "historical_price_dataset.csv", rows)
                        st.success("historical_price_dataset 저장 완료")

                    if d2.button("최종견적을 확정 데이터(approved) 저장", width="stretch"):
                        rows = to_dataset_rows(
                            final_df.rename(columns={"최종단가": "단가", "최종금액": "금액"}),
                            project_name=project_name,
                            vendor_name="SYSTEM_APPROVED",
                            estimate_type="확정",
                            기준일자=str(base_date),
                            region=region,
                            site_type=site_type,
                            price_col="단가",
                            amount_col="금액",
                        )
                        append_rows(STORAGE_DIR / "approved_price_dataset.csv", rows)
                        st.success("approved_price_dataset 저장 완료")
            else:
                st.info("AI 추천단가 생성 버튼을 누르면 견적 추천이 시작됩니다.")

    with tab4:
        st.subheader("PDF 추출/검증 엔진")
        pdf_files = st.file_uploader("PDF 파일 업로드", type=["pdf"], accept_multiple_files=True, key="pdfs")
        if st.button("PDF 추출 실행", width="stretch", disabled=not pdf_files):
            all_measures = []
            all_items = []
            for pf in pdf_files:
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf")
                tmp.write(pf.getbuffer())
                tmp.flush()
                pdf_path = Path(tmp.name)
                measures = extract_measurements_from_pdf(pdf_path, RULES)
                items = extract_items_when_no_integrated(pdf_path, RULES)
                if not measures.empty:
                    all_measures.append(measures)
                if not items.empty:
                    all_items.append(items)

            st.session_state["pdf_measure_df"] = (
                pd.concat(all_measures, ignore_index=True) if all_measures else pd.DataFrame()
            )
            st.session_state["pdf_extracted_items_df"] = (
                pd.concat(all_items, ignore_index=True) if all_items else pd.DataFrame()
            )
            st.success("PDF 추출 완료")

        measure_df = st.session_state["pdf_measure_df"]
        items_df = st.session_state["pdf_extracted_items_df"]
        if not measure_df.empty:
            st.markdown("**추출된 길이/높이/두께/배근/옹벽 요약값**")
            st.dataframe(measure_df, width="stretch", height=280)

        integrated_df = st.session_state["integrated_df"]
        if integrated_df.empty and not items_df.empty:
            st.markdown("**내역서 없음: PDF 추출 내역**")
            st.dataframe(items_df, width="stretch", height=280)
            if st.button("PDF 추출 내역을 통합 공내역으로 적용", width="stretch"):
                st.session_state["integrated_df"] = items_df[["공종", "세부공종", "품명", "규격", "단위", "수량", "단가", "금액"]]
                st.success("PDF 기반 내역을 기준 내역으로 반영했습니다.")
        elif not integrated_df.empty and not measure_df.empty:
            validation = validate_integrated_with_pdf(integrated_df, measure_df)
            st.markdown("**내역서 있음: PDF 교차 검증 결과**")
            st.dataframe(validation, width="stretch", height=280)
        else:
            st.info("PDF 업로드 후 추출 실행을 누르면 내역 생성 또는 교차 검증이 수행됩니다.")

    with tab5:
        st.subheader("피드백 학습 엔진")
        rec_df = st.session_state["recommended_df"]
        final_df = st.session_state["final_estimate_df"]
        integrated_df = st.session_state["integrated_df"]

        if rec_df.empty or final_df.empty or integrated_df.empty:
            st.info("AI 추천단가와 최종견적이 생성된 후 피드백 학습이 가능합니다.")
        else:
            fb = integrated_df.reset_index().rename(columns={"index": "row_id"})[
                ["row_id", "공종", "세부공종", "품명", "규격", "단위"]
            ].merge(rec_df[["row_id", "추천단가_보정후", "추천소스"]], on="row_id")
            fb = fb.merge(final_df.reset_index().rename(columns={"index": "row_id"})[["row_id", "최종단가"]], on="row_id")
            fb["추천단가"] = fb["추천단가_보정후"]
            fb["확정단가"] = fb["최종단가"]
            fb["채택여부"] = True
            fb["근거"] = fb["추천소스"]

            edited_fb = st.data_editor(
                fb[
                    [
                        "공종",
                        "세부공종",
                        "품명",
                        "규격",
                        "단위",
                        "추천단가",
                        "확정단가",
                        "채택여부",
                        "근거",
                    ]
                ],
                hide_index=True,
                width="stretch",
                height=320,
            )

            if st.button("피드백 저장 + rules_patch 생성", width="stretch"):
                edited_fb["project_name"] = project_name
                log_df = log_feedback(STORAGE_DIR, edited_fb)
                learning_cfg = RULES.get("learning", {"min_repeat": 3, "max_error_rate": 0.15})
                patch_df = generate_rules_patch(
                    log_df,
                    min_repeat=int(learning_cfg.get("min_repeat", 3)),
                    max_error_rate=float(learning_cfg.get("max_error_rate", 0.15)),
                )
                save_rules_patch_log(STORAGE_DIR, patch_df)
                if not patch_df.empty:
                    payload = patch_df_to_rules_payload(patch_df)
                    updated_rules = apply_rules_patches(RULES, payload)
                    save_rules(BASE_DIR, updated_rules)
                    st.success(f"학습 규칙 {len(payload)}건 반영 완료")
                    st.dataframe(patch_df, width="stretch", height=240)
                else:
                    st.info("반복 3회 이상 + 낮은 오류율 조건을 만족한 패치가 없습니다.")

    with tab6:
        st.subheader("데이터셋 상태")
        for name in ["approved_price_dataset", "vendor_quote_dataset", "historical_price_dataset", "feedback_log", "rules_patch_log"]:
            path = STORAGE_DIR / f"{name}.csv"
            df = pd.read_csv(path) if path.exists() else pd.DataFrame()
            with st.expander(f"{name} ({len(df):,} rows)", expanded=False):
                st.dataframe(df.head(200), width="stretch", height=250)
                st.download_button(
                    f"{name}.csv 다운로드",
                    data=df.to_csv(index=False).encode("utf-8-sig"),
                    file_name=f"{name}.csv",
                    mime="text/csv",
                    key=f"dl_{name}",
                    width="stretch",
                )


if __name__ == "__main__":
    main()
