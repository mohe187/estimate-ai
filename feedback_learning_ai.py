from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Dict, List

import pandas as pd


def _ensure_csv(path: Path, columns: List[str]) -> pd.DataFrame:
    if path.exists():
        try:
            return pd.read_csv(path)
        except Exception:
            pass
    return pd.DataFrame(columns=columns)


def log_feedback(storage_dir: Path, feedback_rows: pd.DataFrame) -> pd.DataFrame:
    path = storage_dir / "feedback_log.csv"
    base = _ensure_csv(
        path,
        [
            "timestamp",
            "project_name",
            "품명",
            "규격",
            "단위",
            "공종",
            "세부공종",
            "추천단가",
            "확정단가",
            "오차율",
            "채택여부",
            "근거",
        ],
    )
    rows = feedback_rows.copy()
    if "timestamp" not in rows.columns:
        rows["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows["추천단가"] = pd.to_numeric(rows["추천단가"], errors="coerce").fillna(0.0)
    rows["확정단가"] = pd.to_numeric(rows["확정단가"], errors="coerce").fillna(0.0)
    rows["오차율"] = (rows["확정단가"] - rows["추천단가"]).abs() / rows["확정단가"].replace(0, 1)
    rows["채택여부"] = rows["채택여부"].astype(bool)
    merged = pd.concat([base, rows[base.columns]], ignore_index=True)
    merged.to_csv(path, index=False, encoding="utf-8-sig")
    return merged


def generate_rules_patch(feedback_df: pd.DataFrame, min_repeat: int, max_error_rate: float) -> pd.DataFrame:
    if feedback_df.empty:
        return pd.DataFrame(
            columns=["공종", "세부공종", "품명", "규격", "단위", "추천보정계수", "반복건수", "평균오차율", "활성"]
        )

    key_cols = ["공종", "세부공종", "품명", "규격", "단위"]
    grouped = (
        feedback_df.groupby(key_cols, dropna=False)
        .agg(
            반복건수=("품명", "count"),
            평균오차율=("오차율", "mean"),
            추천평균=("추천단가", "mean"),
            확정평균=("확정단가", "mean"),
            채택률=("채택여부", "mean"),
        )
        .reset_index()
    )
    filtered = grouped[
        (grouped["반복건수"] >= min_repeat)
        & (grouped["평균오차율"] <= max_error_rate)
        & (grouped["추천평균"] > 0)
    ].copy()
    if filtered.empty:
        return pd.DataFrame(
            columns=["공종", "세부공종", "품명", "규격", "단위", "추천보정계수", "반복건수", "평균오차율", "활성"]
        )

    filtered["추천보정계수"] = (filtered["확정평균"] / filtered["추천평균"]).round(6)
    filtered["활성"] = filtered["채택률"] >= 0.7
    patch_cols = ["공종", "세부공종", "품명", "규격", "단위", "추천보정계수", "반복건수", "평균오차율", "활성"]
    return filtered[patch_cols]


def save_rules_patch_log(storage_dir: Path, patch_df: pd.DataFrame) -> pd.DataFrame:
    path = storage_dir / "rules_patch_log.csv"
    base = _ensure_csv(
        path,
        ["timestamp", "공종", "세부공종", "품명", "규격", "단위", "추천보정계수", "반복건수", "평균오차율", "활성"],
    )
    if patch_df.empty:
        return base
    rows = patch_df.copy()
    rows.insert(0, "timestamp", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    merged = pd.concat([base, rows[base.columns]], ignore_index=True)
    merged.to_csv(path, index=False, encoding="utf-8-sig")
    return merged


def patch_df_to_rules_payload(patch_df: pd.DataFrame) -> List[Dict]:
    payload = []
    for _, row in patch_df.iterrows():
        payload.append(
            {
                "공종": row.get("공종", ""),
                "세부공종": row.get("세부공종", ""),
                "품명": row.get("품명", ""),
                "규격": row.get("규격", ""),
                "단위": row.get("단위", ""),
                "추천보정계수": float(row.get("추천보정계수", 1.0)),
                "반복건수": int(row.get("반복건수", 0)),
                "평균오차율": float(row.get("평균오차율", 0.0)),
                "활성": bool(row.get("활성", False)),
            }
        )
    return payload
