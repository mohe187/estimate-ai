import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

try:
    from rapidfuzz import fuzz
except Exception:
    fuzz = None


STANDARD_COLUMNS = {
    "project_name": ["project_name", "프로젝트", "프로젝트명", "현장명", "공사명"],
    "vendor_name": ["vendor_name", "업체", "업체명", "거래처"],
    "estimate_type": ["estimate_type", "견적유형", "유형"],
    "기준일자": ["기준일자", "일자", "날짜", "date"],
    "공종": ["공종", "공사종류", "대공종"],
    "세부공종": ["세부공종", "소공종", "내역분류"],
    "품명": ["품명", "항목", "자재명", "공종명"],
    "규격": ["규격", "사양", "spec"],
    "단위": ["단위", "unit"],
    "수량": ["수량", "qty", "물량"],
    "단가": ["단가", "unit_price"],
    "금액": ["금액", "합계", "amount"],
    "지역": ["지역", "권역"],
    "현장유형": ["현장유형", "site_type", "현장타입"],
}


def _normalize_text(value: object) -> str:
    if pd.isna(value):
        return ""
    text = str(value).strip().lower()
    text = re.sub(r"\s+", " ", text)
    return text


def _to_float(series: pd.Series) -> pd.Series:
    return (
        series.astype(str)
        .str.replace(",", "", regex=False)
        .str.replace(" ", "", regex=False)
        .str.extract(r"([-+]?\d*\.?\d+)")[0]
        .astype(float, errors="ignore")
        .fillna(0.0)
    )


def _resolve_column(df: pd.DataFrame, aliases: List[str]) -> Optional[str]:
    normalized = {c: _normalize_text(c) for c in df.columns}
    alias_norm = {_normalize_text(a) for a in aliases}
    for col, norm in normalized.items():
        if norm in alias_norm:
            return col
    for col, norm in normalized.items():
        for alias in alias_norm:
            if alias and alias in norm:
                return col
    return None


def standardize_quote_df(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame()
    for std_col, aliases in STANDARD_COLUMNS.items():
        source_col = _resolve_column(df, aliases)
        if source_col is None:
            out[std_col] = ""
        else:
            out[std_col] = df[source_col]

    out["수량"] = _to_float(out["수량"])
    out["단가"] = _to_float(out["단가"])
    out["금액"] = _to_float(out["금액"])
    out["품명"] = out["품명"].astype(str).str.strip()
    out["규격"] = out["규격"].astype(str).str.strip()
    out["단위"] = out["단위"].astype(str).str.strip()
    out = out[out["품명"].str.len() > 0].reset_index(drop=True)
    return out


def classify_estimate_type(
    file_name: str,
    content_text: str,
    amount_values: Optional[pd.Series],
    rules: Dict,
) -> Tuple[str, Dict[str, int]]:
    keywords = rules.get("estimate_type_keywords", {})
    weights = rules.get("estimate_type_weights", {"filename": 60, "content": 30, "amount_pattern": 10})
    score = {k: 0 for k in ["입찰", "실행", "확정"]}

    file_lower = _normalize_text(file_name)
    content_lower = _normalize_text(content_text)

    for est_type, keys in keywords.items():
        if any(_normalize_text(k) in file_lower for k in keys):
            score[est_type] += int(weights.get("filename", 60))
        hit_count = sum(1 for k in keys if _normalize_text(k) in content_lower)
        if hit_count > 0:
            score[est_type] += int(weights.get("content", 30) * min(1, hit_count / 3))

    if amount_values is not None and len(amount_values) > 0:
        numeric = pd.to_numeric(amount_values, errors="coerce").dropna()
        if len(numeric) > 0:
            variance_ratio = float(numeric.std() / (numeric.mean() + 1e-9))
            if variance_ratio < 0.2:
                score["확정"] += int(weights.get("amount_pattern", 10))
            elif variance_ratio < 0.5:
                score["실행"] += int(weights.get("amount_pattern", 10))
            else:
                score["입찰"] += int(weights.get("amount_pattern", 10))

    max_type = max(score, key=score.get)
    if score[max_type] == 0:
        return "미확정", score
    return max_type, score


def build_match_key(row: pd.Series) -> str:
    return " ".join(
        [
            _normalize_text(row.get("품명", "")),
            _normalize_text(row.get("규격", "")),
            _normalize_text(row.get("단위", "")),
            _normalize_text(row.get("세부공종", "")),
            _normalize_text(row.get("공종", "")),
        ]
    ).strip()


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if fuzz is not None:
        return float(fuzz.token_set_ratio(a, b))
    a_tokens = set(a.split())
    b_tokens = set(b.split())
    inter = len(a_tokens & b_tokens)
    union = len(a_tokens | b_tokens)
    if union == 0:
        return 0.0
    return 100.0 * inter / union


@dataclass
class MatchResult:
    integrated_index: int
    vendor_index: Optional[int]
    score: float
    status: str


def auto_match_quotes(
    integrated_df: pd.DataFrame,
    vendor_df: pd.DataFrame,
    auto_threshold: float = 85.0,
    candidate_threshold: float = 65.0,
) -> pd.DataFrame:
    int_df = integrated_df.copy().reset_index(drop=True)
    ven_df = vendor_df.copy().reset_index(drop=True)
    int_df["match_key"] = int_df.apply(build_match_key, axis=1)
    ven_df["match_key"] = ven_df.apply(build_match_key, axis=1)

    results: List[MatchResult] = []
    used_vendor_indices: set = set()

    for i, int_row in int_df.iterrows():
        best_idx = None
        best_score = 0.0
        for j, ven_row in ven_df.iterrows():
            if j in used_vendor_indices:
                continue
            score = similarity(int_row["match_key"], ven_row["match_key"])
            if _normalize_text(int_row.get("단위")) and _normalize_text(int_row.get("단위")) == _normalize_text(ven_row.get("단위")):
                score += 4
            qty_a = float(int_row.get("수량", 0) or 0)
            qty_b = float(ven_row.get("수량", 0) or 0)
            if qty_a > 0 and qty_b > 0:
                qty_gap = abs(qty_a - qty_b) / max(qty_a, qty_b)
                if qty_gap < 0.1:
                    score += 6
                elif qty_gap < 0.3:
                    score += 3
            score = min(score, 100)
            if score > best_score:
                best_score = score
                best_idx = j

        if best_idx is None:
            results.append(MatchResult(i, None, 0.0, "미매칭"))
            continue

        if best_score >= auto_threshold:
            status = "자동매칭"
            used_vendor_indices.add(best_idx)
        elif best_score >= candidate_threshold:
            status = "후보매칭"
        else:
            status = "미매칭"
            best_idx = None
        results.append(MatchResult(i, best_idx, float(best_score), status))

    out_rows = []
    for r in results:
        base = int_df.loc[r.integrated_index].to_dict()
        if r.vendor_index is not None:
            vendor = ven_df.loc[r.vendor_index].to_dict()
            base["매칭품명"] = vendor.get("품명", "")
            base["매칭규격"] = vendor.get("규격", "")
            base["매칭단위"] = vendor.get("단위", "")
            base["매칭수량"] = vendor.get("수량", 0)
            base["매칭단가"] = vendor.get("단가", 0)
            base["매칭금액"] = vendor.get("금액", 0)
        else:
            base["매칭품명"] = ""
            base["매칭규격"] = ""
            base["매칭단위"] = ""
            base["매칭수량"] = 0.0
            base["매칭단가"] = 0.0
            base["매칭금액"] = 0.0
        base["매칭점수"] = r.score
        base["매칭상태"] = r.status
        out_rows.append(base)
    out = pd.DataFrame(out_rows)
    return out


def build_vendor_comparison(mapped_dict: Dict[str, pd.DataFrame]) -> pd.DataFrame:
    base_items = None
    comparison_rows = []
    for vendor_name, mapped_df in mapped_dict.items():
        mapped = mapped_df.copy()
        if base_items is None:
            base_items = mapped[["품명", "규격", "단위", "수량", "공종", "세부공종"]].copy()
            base_items["item_id"] = np.arange(len(base_items))
        mapped["item_id"] = np.arange(len(mapped))
        rows = mapped[["item_id", "매칭단가", "매칭상태"]].rename(
            columns={
                "매칭단가": f"{vendor_name}_단가",
                "매칭상태": f"{vendor_name}_상태",
            }
        )
        comparison_rows.append(rows)

    if base_items is None:
        return pd.DataFrame()

    comparison = base_items
    for rows in comparison_rows:
        comparison = comparison.merge(rows, on="item_id", how="left")

    price_cols = [c for c in comparison.columns if c.endswith("_단가")]
    if price_cols:
        comparison["최저단가"] = comparison[price_cols].replace(0, np.nan).min(axis=1).fillna(0)
        comparison["평균단가"] = comparison[price_cols].replace(0, np.nan).mean(axis=1).fillna(0)
    else:
        comparison["최저단가"] = 0.0
        comparison["평균단가"] = 0.0
    return comparison
