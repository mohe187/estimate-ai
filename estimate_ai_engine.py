from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd


def _norm(value: object) -> str:
    return str(value or "").strip().lower()


def _safe_float(value: object) -> float:
    try:
        if pd.isna(value):
            return 0.0
        return float(str(value).replace(",", ""))
    except Exception:
        return 0.0


@dataclass
class PricePick:
    unit_price: float
    source: str
    confidence: float
    basis: str


def load_price_datasets(storage_dir: Path) -> Dict[str, pd.DataFrame]:
    datasets = {}
    for name in ["approved_price_dataset", "vendor_quote_dataset", "historical_price_dataset"]:
        path = storage_dir / f"{name}.csv"
        if path.exists():
            df = pd.read_csv(path)
        else:
            df = pd.DataFrame()
        datasets[name] = df
    return datasets


def _match_score(base_row: pd.Series, hist_row: pd.Series) -> float:
    score = 0.0
    fields = [
        ("품명", 40),
        ("규격", 20),
        ("단위", 10),
        ("세부공종", 10),
        ("공종", 10),
        ("지역", 5),
        ("현장유형", 5),
    ]
    for field, weight in fields:
        base_val = _norm(base_row.get(field))
        hist_val = _norm(hist_row.get(field))
        if base_val and hist_val and base_val == hist_val:
            score += weight
        elif base_val and hist_val and (base_val in hist_val or hist_val in base_val):
            score += weight * 0.5
    return score


def _best_from_dataset(base_row: pd.Series, dataset: pd.DataFrame, source_label: str) -> Optional[PricePick]:
    if dataset.empty:
        return None
    scored = []
    for _, hist in dataset.iterrows():
        price = _safe_float(hist.get("단가", 0))
        if price <= 0:
            continue
        score = _match_score(base_row, hist)
        if score <= 0:
            continue
        scored.append((score, price, hist))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[:5]
    weight_sum = sum(s for s, _, _ in top)
    avg_price = sum(s * p for s, p, _ in top) / (weight_sum + 1e-9)
    confidence = min(1.0, top[0][0] / 100.0)
    return PricePick(
        unit_price=float(avg_price),
        source=source_label,
        confidence=float(confidence),
        basis=f"top_match={top[0][0]:.1f}, sample={len(top)}",
    )


def apply_adjustment_layer(unit_price: float, factors: Dict[str, float]) -> Tuple[float, float]:
    inflation = float(factors.get("inflation", 1.0))
    region = float(factors.get("region", 1.0))
    site = float(factors.get("site_condition", 1.0))
    method = float(factors.get("method", 1.0))
    multiplier = inflation * region * site * method
    adjusted = unit_price * multiplier
    return adjusted, multiplier


def recommend_unit_prices(
    integrated_df: pd.DataFrame,
    datasets: Dict[str, pd.DataFrame],
    current_project_prices: Optional[pd.Series] = None,
    user_input_prices: Optional[pd.Series] = None,
    adjustment_factors: Optional[Dict[str, float]] = None,
) -> pd.DataFrame:
    if adjustment_factors is None:
        adjustment_factors = {"inflation": 1.0, "region": 1.0, "site_condition": 1.0, "method": 1.0}

    approved = datasets.get("approved_price_dataset", pd.DataFrame())
    vendor_hist = datasets.get("vendor_quote_dataset", pd.DataFrame())
    historical = datasets.get("historical_price_dataset", pd.DataFrame())

    rows = []
    for idx, row in integrated_df.iterrows():
        base_price = _safe_float(row.get("단가", 0))
        pick = None
        cp_price = 0.0
        if current_project_prices is not None and idx in current_project_prices.index:
            cp_price = _safe_float(current_project_prices.loc[idx])
        if cp_price > 0:
            pick = PricePick(cp_price, "현재 프로젝트 업체견적", 0.95, "current_project_match")
        else:
            pick = _best_from_dataset(row, vendor_hist, "과거 업체견적 데이터")
            if pick is None:
                pick = _best_from_dataset(row, historical, "과거 실행/통합 이력")
            if pick is None:
                pick = _best_from_dataset(row, approved, "과거 확정 금액")

        user_price = 0.0
        if user_input_prices is not None and idx in user_input_prices.index:
            user_price = _safe_float(user_input_prices.loc[idx])

        if pick is None:
            if user_price > 0:
                pick = PricePick(user_price, "사용자 입력", 0.6, "manual_fallback")
            elif base_price > 0:
                pick = PricePick(base_price, "내역 기본단가", 0.5, "integrated_sheet")
            else:
                pick = PricePick(0.0, "미추정", 0.0, "no_data")

        adjusted_price, multiplier = apply_adjustment_layer(pick.unit_price, adjustment_factors)
        rows.append(
            {
                "row_id": idx,
                "추천단가_기본": round(pick.unit_price, 2),
                "추천단가_보정후": round(adjusted_price, 2),
                "보정계수": round(multiplier, 6),
                "추천소스": pick.source,
                "신뢰도": round(pick.confidence, 3),
                "추천근거": pick.basis,
            }
        )
    return pd.DataFrame(rows)


def build_final_estimate(
    integrated_df: pd.DataFrame,
    recommended_df: pd.DataFrame,
    management_rate: float,
    profit_rate: float,
) -> pd.DataFrame:
    out = integrated_df.copy().reset_index(drop=True)
    rec = recommended_df.set_index("row_id")

    unit_prices = []
    for idx in out.index:
        if idx in rec.index:
            unit_price = _safe_float(rec.loc[idx, "추천단가_보정후"])
        else:
            unit_price = _safe_float(out.loc[idx, "단가"])
        unit_prices.append(unit_price)
    out["적용단가"] = unit_prices

    mgmt_multiplier = 1 + management_rate / 100.0
    profit_multiplier = 1 + profit_rate / 100.0
    out["조정계수"] = mgmt_multiplier * profit_multiplier
    out["최종단가"] = (out["적용단가"] * out["조정계수"]).round(2)
    out["수량"] = pd.to_numeric(out["수량"], errors="coerce").fillna(0.0)
    out["최종금액"] = (out["최종단가"] * out["수량"]).round(2)
    out["관리비율(%)"] = management_rate
    out["이윤율(%)"] = profit_rate

    cols = [
        "공종",
        "세부공종",
        "품명",
        "규격",
        "단위",
        "수량",
        "적용단가",
        "최종단가",
        "최종금액",
        "관리비율(%)",
        "이윤율(%)",
    ]
    for c in cols:
        if c not in out.columns:
            out[c] = ""
    return out[cols]
