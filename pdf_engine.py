import re
from pathlib import Path
from typing import Dict, List, Tuple

import pandas as pd
import pdfplumber


def extract_pdf_text_lines(pdf_path: Path) -> List[Tuple[int, str]]:
    lines: List[Tuple[int, str]] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            for raw_line in text.splitlines():
                line = raw_line.strip()
                if line:
                    lines.append((i, line))
    return lines


def _line_score(line: str, rules: Dict) -> int:
    score = 1
    for k in rules.get("pdf_context_keywords", []):
        if k in line:
            score += 2
    for k in rules.get("pdf_penalty_keywords", []):
        if k in line:
            score -= 2
    return score


def extract_measurements_from_pdf(pdf_path: Path, rules: Dict) -> pd.DataFrame:
    lines = extract_pdf_text_lines(pdf_path)

    regex_map = {
        "길이": re.compile(r"(?:\bL\b|길이)\s*=?\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE),
        "높이": re.compile(r"(?:\bH\b|높이)\s*=?\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE),
        "두께": re.compile(r"(?:\bT\b|두께)\s*=?\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE),
        "배근": re.compile(r"(D[0-9]{1,2}\s*@\s*[0-9]+)", re.IGNORECASE),
        "범위": re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*[-~]\s*([0-9]+(?:\.[0-9]+)?)"),
    }

    rows = []
    for page, line in lines:
        score = _line_score(line, rules)
        if score <= 0:
            continue
        for name, regex in regex_map.items():
            matches = regex.findall(line)
            if not matches:
                continue
            for m in matches:
                if isinstance(m, tuple):
                    value = " ~ ".join(m)
                else:
                    value = m
                rows.append(
                    {
                        "파일": pdf_path.name,
                        "페이지": page,
                        "항목": name,
                        "값": value,
                        "근거문장": line[:220],
                        "신뢰점수": score,
                    }
                )
        if "옹벽" in line:
            nums = re.findall(r"[0-9]+(?:\.[0-9]+)?", line)
            if nums:
                rows.append(
                    {
                        "파일": pdf_path.name,
                        "페이지": page,
                        "항목": "옹벽 요약값",
                        "값": ", ".join(nums[:5]),
                        "근거문장": line[:220],
                        "신뢰점수": max(score, 2),
                    }
                )
    if not rows:
        return pd.DataFrame(columns=["파일", "페이지", "항목", "값", "근거문장", "신뢰점수"])
    out = pd.DataFrame(rows).sort_values(["신뢰점수", "페이지"], ascending=[False, True]).reset_index(drop=True)
    return out


def extract_items_when_no_integrated(pdf_path: Path, rules: Dict) -> pd.DataFrame:
    lines = extract_pdf_text_lines(pdf_path)
    rows = []

    unit_pattern = r"(EA|M|M2|M3|TON|KG|식|개|m|m2|m3|톤|kg)"
    qty_pattern = r"([0-9]+(?:\.[0-9]+)?)"
    price_pattern = r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
    table_regex = re.compile(
        rf"^(?P<item>.+?)\s+(?P<unit>{unit_pattern})\s+(?P<qty>{qty_pattern})(?:\s+(?P<price>{price_pattern}))?$",
        re.IGNORECASE,
    )

    for page, line in lines:
        if any(x in line for x in rules.get("pdf_penalty_keywords", [])):
            continue
        m = table_regex.search(line)
        if not m:
            continue
        item = m.group("item").strip()
        unit = m.group("unit").strip()
        qty = float(m.group("qty"))
        price_raw = m.group("price")
        unit_price = float(str(price_raw).replace(",", "")) if price_raw else 0.0
        rows.append(
            {
                "공종": "",
                "세부공종": "",
                "품명": item,
                "규격": "",
                "단위": unit,
                "수량": qty,
                "단가": unit_price,
                "금액": qty * unit_price if unit_price else 0.0,
                "출처페이지": page,
            }
        )
    if not rows:
        return pd.DataFrame(columns=["공종", "세부공종", "품명", "규격", "단위", "수량", "단가", "금액", "출처페이지"])
    out = pd.DataFrame(rows)
    out = out.groupby(["공종", "세부공종", "품명", "규격", "단위"], as_index=False).agg(
        수량=("수량", "sum"),
        단가=("단가", "max"),
        금액=("금액", "sum"),
    )
    out["출처페이지"] = ""
    return out


def validate_integrated_with_pdf(integrated_df: pd.DataFrame, measure_df: pd.DataFrame) -> pd.DataFrame:
    if integrated_df.empty or measure_df.empty:
        return pd.DataFrame(columns=["품명", "규격", "검증항목", "PDF값", "검증상태", "근거"])

    rows = []
    measure_by_type = measure_df.groupby("항목")["값"].apply(list).to_dict()

    for _, row in integrated_df.iterrows():
        spec = str(row.get("규격", ""))
        item = str(row.get("품명", ""))
        for check_col in ["길이", "높이", "두께"]:
            values = measure_by_type.get(check_col, [])
            if not values:
                continue
            hit = any(str(v) in spec for v in values)
            rows.append(
                {
                    "품명": item,
                    "규격": spec,
                    "검증항목": check_col,
                    "PDF값": ", ".join(map(str, values[:3])),
                    "검증상태": "일치" if hit else "검토필요",
                    "근거": "규격 문자열 비교",
                }
            )
        rebars = measure_by_type.get("배근", [])
        if rebars:
            hit = any(str(v).replace(" ", "").lower() in spec.replace(" ", "").lower() for v in rebars)
            rows.append(
                {
                    "품명": item,
                    "규격": spec,
                    "검증항목": "배근",
                    "PDF값": ", ".join(map(str, rebars[:3])),
                    "검증상태": "일치" if hit else "검토필요",
                    "근거": "배근 패턴 비교",
                }
            )
    out = pd.DataFrame(rows)
    return out
