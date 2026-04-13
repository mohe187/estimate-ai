import json
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd


BASE_DATASET_COLUMNS = [
    "project_name",
    "vendor_name",
    "estimate_type",
    "기준일자",
    "공종",
    "세부공종",
    "품명",
    "규격",
    "단위",
    "수량",
    "단가",
    "금액",
    "지역",
    "현장유형",
]

DEFAULT_CONFIG: Dict[str, Any] = {
    "onedrive_base_path": "",
    "local_data_path": "data",
    "auto_match_threshold": 85,
    "candidate_match_threshold": 65,
}

DEFAULT_RULES: Dict[str, Any] = {
    "estimate_type_keywords": {
        "확정": ["확정", "정산", "준공", "완료", "final"],
        "실행": ["실행", "원가", "실행예산", "cost"],
        "입찰": ["입찰", "제출", "견적", "bid"],
    },
    "estimate_type_weights": {
        "filename": 60,
        "content": 30,
        "amount_pattern": 10,
    },
    "trade_keywords": {
        "토공": ["터파기", "되메우기", "토사", "흙막이"],
        "철근콘크리트": ["철근", "콘크리트", "거푸집", "타설"],
        "배수": ["배수", "관로", "우수", "집수정"],
        "포장": ["아스콘", "포장", "보도블록"],
        "구조물": ["옹벽", "측구", "맨홀", "암거"],
    },
    "pdf_context_keywords": ["상세도", "전개도", "단면도"],
    "pdf_penalty_keywords": ["관로", "기존관", "UA", "UB"],
    "learning": {
        "min_repeat": 3,
        "max_error_rate": 0.15,
    },
}


def load_json(path: Path, default_value: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return default_value
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def load_config(base_dir: Path) -> Dict[str, Any]:
    config_path = base_dir / "config.json"
    config = load_json(config_path, DEFAULT_CONFIG)
    merged = dict(DEFAULT_CONFIG)
    merged.update(config)
    return merged


def save_config(base_dir: Path, config: Dict[str, Any]) -> None:
    config_path = base_dir / "config.json"
    save_json(config_path, config)


def load_rules(base_dir: Path) -> Dict[str, Any]:
    rules_path = base_dir / "rules.json"
    rules = load_json(rules_path, DEFAULT_RULES)
    merged = dict(DEFAULT_RULES)
    merged.update(rules)
    return merged


def save_rules(base_dir: Path, rules: Dict[str, Any]) -> None:
    rules_path = base_dir / "rules.json"
    save_json(rules_path, rules)


def resolve_storage_path(base_dir: Path, config: Dict[str, Any]) -> Path:
    onedrive_base = str(config.get("onedrive_base_path", "")).strip()
    if onedrive_base:
        path = Path(onedrive_base)
    else:
        path = base_dir / str(config.get("local_data_path", "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ensure_dataset(path: Path, columns: List[str]) -> None:
    if not path.exists():
        pd.DataFrame(columns=columns).to_csv(path, index=False, encoding="utf-8-sig")
        return
    try:
        existing = pd.read_csv(path)
    except Exception:
        pd.DataFrame(columns=columns).to_csv(path, index=False, encoding="utf-8-sig")
        return
    missing = [c for c in columns if c not in existing.columns]
    if missing:
        for col in missing:
            existing[col] = ""
        existing.to_csv(path, index=False, encoding="utf-8-sig")


def ensure_runtime_structure(storage_dir: Path) -> None:
    storage_dir.mkdir(parents=True, exist_ok=True)
    outputs_dir = storage_dir / "outputs"
    outputs_dir.mkdir(parents=True, exist_ok=True)

    _ensure_dataset(storage_dir / "approved_price_dataset.csv", BASE_DATASET_COLUMNS)
    _ensure_dataset(storage_dir / "vendor_quote_dataset.csv", BASE_DATASET_COLUMNS)
    _ensure_dataset(storage_dir / "historical_price_dataset.csv", BASE_DATASET_COLUMNS)
    _ensure_dataset(
        storage_dir / "feedback_log.csv",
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
    _ensure_dataset(
        storage_dir / "rules_patch_log.csv",
        [
            "timestamp",
            "공종",
            "세부공종",
            "품명",
            "규격",
            "단위",
            "추천보정계수",
            "반복건수",
            "평균오차율",
            "활성",
        ],
    )


def append_rows(csv_path: Path, rows: pd.DataFrame) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    if csv_path.exists():
        base = pd.read_csv(csv_path)
    else:
        base = pd.DataFrame(columns=rows.columns)
    for col in rows.columns:
        if col not in base.columns:
            base[col] = ""
    for col in base.columns:
        if col not in rows.columns:
            rows[col] = ""
    merged = pd.concat([base, rows[base.columns]], ignore_index=True)
    merged.to_csv(csv_path, index=False, encoding="utf-8-sig")


def apply_rules_patches(rules: Dict[str, Any], patches: List[Dict[str, Any]]) -> Dict[str, Any]:
    learned_rules = rules.get("learned_multiplier_rules", [])
    learned_rules.extend(patches)
    rules["learned_multiplier_rules"] = learned_rules[-500:]
    return rules
