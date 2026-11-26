"""风压测记复原核心（旧卷原文 / 新表读数单位 双兼容）。

本模块只依赖 Python 标准库，可在隔离模式（``python -I``）下直接运行。

业务口径（与交接要求逐条对应）：

1. 旧卷把风压写在测记 ``detail`` 原文里，例如 ``压力读数 78 mmH₂O``；
2. 新卷单列读数与单位（``pressure_reading`` + ``pressure_unit`` 等常见字段名均可）；
3. 复原时保留 ``detail`` 等旧字段，巡修备注逐字保留（不 strip、不改写）；
4. 先核验旧卷原始字节（SHA-256 / UTF-8 / 摘要基准），字节基准不符则阻断复原；
5. 风压统一换算为帕（Pa），用 Decimal 保留完整换算精度，同时给出“按原读数精度”
   处理后的帕值与精度元数据；
6. 同一测记两种写法并存时，把两边都换算到 Pa，按精度容差核对；
7. 单位无法确定 / 写法自相矛盾 / 两边读数对不上：隔离整张维修单（含其全部测记、
   琴体关联与巡修备注），其余维修单照常复原；
8. 输出两份相互独立的证据：``source_verification``（原卷核验）与
   ``readback_reconciliation``（新表回读对账）；
9. 每条换算都带 provenance，可由 Pa 值追到原始读数、原文、原始字节摘要与换算系数。

模块顶部的函数同时提供中英文别名，便于以不同入口复用。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "pressure-restore/v1"
PA_UNIT = "Pa"

# ---------------------------------------------------------------------------
# 单位注册表：规范化单位 -> 换算到 Pa 的精确系数
# ---------------------------------------------------------------------------

PRESSURE_FACTORS: dict[str, Decimal] = {
    "pa": Decimal("1"),
    "hpa": Decimal("100"),
    "kpa": Decimal("1000"),
    "mpa": Decimal("1000000"),
    "bar": Decimal("100000"),
    "mbar": Decimal("100"),
    "mmh2o": Decimal("9.80665"),       # 毫米水柱（约定重力 9.80665 m/s²）
    "cmh2o": Decimal("98.0665"),
    "mh2o": Decimal("9806.65"),
    "mmhg": Decimal("133.322387415"),  # 毫米汞柱 / Torr
    "torr": Decimal("133.322368421"),
    "inhg": Decimal("3386.388640341"),
    "psi": Decimal("6894.757293168"),
    "atm": Decimal("101325"),
    "kgf_cm2": Decimal("98066.5"),
    "kgf_m2": Decimal("9.80665"),
}

# 各种写法 -> 规范单位键。匹配前还会做 NFKC、小写、去空白等归一化。
_UNIT_ALIASES_RAW: dict[str, str] = {
    # Pa 系
    "pa": "pa", "帕": "pa", "帕斯卡": "pa", "pascal": "pa", "pascals": "pa",
    "n/m2": "pa", "n/m²": "pa",
    "hpa": "hpa", "百帕": "hpa", "毫巴": "mbar",
    "kpa": "kpa", "千帕": "kpa",
    "mpa": "mpa", "兆帕": "mpa",
    "bar": "bar", "巴": "bar",
    "mbar": "mbar", "mb": "mbar", "mbarr": "mbar",
    # 水柱
    "mmh2o": "mmh2o", "mm水柱": "mmh2o", "毫米水柱": "mmh2o",
    "mmaq": "mmh2o", "mm_aq": "mmh2o", "mmwc": "mmh2o", "mmwg": "mmh2o",
    "mmwater": "mmh2o",
    "cmh2o": "cmh2o", "cm水柱": "cmh2o", "厘米水柱": "cmh2o",
    "cmmaq": "cmh2o",
    "mh2o": "mh2o", "m水柱": "mh2o", "米水柱": "mh2o",
    # 汞柱 / 英制
    "mmhg": "mmhg", "毫米汞柱": "mmhg", "torr": "torr", "乇": "torr",
    "inhg": "inhg", "inHg".lower(): "inhg", "英寸汞柱": "inhg",
    "psi": "psi", "lbf/in2": "psi", "lb/in2": "psi",
    "atm": "atm", "标准大气压": "atm", "大气压": "atm",
    # 工程压力单位
    "kgf/cm2": "kgf_cm2", "kg/cm2": "kgf_cm2", "kgf/cm²": "kgf_cm2",
    "公斤力/平方厘米": "kgf_cm2", "公斤/平方厘米": "kgf_cm2",
    "kgf/m2": "kgf_m2", "kg/m2": "kgf_m2", "kgf/m²": "kgf_m2",
    "公斤力/平方米": "kgf_m2",
}

# 明确属于“非压力”的常见单位，避免把 441 Hz 这类读数误判为“单位无法确定”。
NON_PRESSURE_UNITS = {
    "hz", "khz", "mhz", "db", "db(a)", "℃", "°c", "c", "k", "v", "kv", "a",
    "ma", "w", "kw", "rpm", "r/min", "min", "s", "ms", "mm", "cm", "m", "km",
    "l", "ml", "kg", "g", "mg", "%", "‰", "ph", "号", "组", "个", "根", "张",
    "次", "分钟", "小时", "天", "日", "周", "格", "档", "级",
}

PRESSURE_KEYWORDS = (
    "风压", "压力", "静压", "全压", "动压", "残压", "余压", "压差", "负压",
    "正压", "气压", "压强", "pressure", "wind pressure", "air pressure",
)

# 记录字段别名（全部按 NFKC + 小写 + 去空白/下划线 后比较）
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "reading_id": ("reading_id", "readingid", "id", "测记编号", "测记号", "编号", "d号"),
    "visit_id": (
        "visit_id", "visitid", "order_id", "orderid", "repair_id", "repairid",
        "ticket_id", "ticketid", "work_order", "workorder", "visit", "order",
        "维修单", "维修单号", "工单", "工单号", "单据号", "单号",
    ),
    "organ_id": ("organ_id", "organid", "琴体编号", "琴体id", "琴号"),
    "detail": (
        "detail", "details", "text", "original_text", "original", "content",
        "body", "note_text", "reading_text", "detail_text", "测记原文", "原文",
        "测记内容", "内容", "记录原文",
    ),
    "pressure_text": (
        "pressure_text", "wind_pressure_text", "pressure_detail",
        "combined_pressure", "风压原文", "风压记录", "风压",
    ),
    "pressure_reading": (
        "pressure_reading", "reading_value", "reading", "value",
        "pressure_value", "measured_value", "numeric_value", "读数",
        "风压读数", "压力读数", "测定值",
    ),
    "pressure_unit": (
        "pressure_unit", "unit", "reading_unit", "unit_code", "单位",
        "风压单位", "压力单位", "计量单位",
    ),
    "pressure_pa": (
        "wind_pressure_pa", "pressure_pa", "pa_value", "value_pa", "pa",
        "风压帕", "风压pa", "压力pa",
    ),
    "patrol_remark": (
        "patrol_note", "patrol_remark", "patrol_repair_note",
        "patrol_repair_remark", "repair_note", "repair_remark",
        "maintenance_note", "maintenance_remark", "inspection_note",
        "inspection_remark", "巡修备注", "巡修记录", "维修备注", "备注",
        "remark", "remarks", "note", "notes",
    ),
}

_REMARK_KEYS = {  # 这些键一律逐字保留
    "patrol_note", "patrol_remark", "patrol_repair_note", "patrol_repair_remark",
    "repair_note", "repair_remark", "maintenance_note", "maintenance_remark",
    "inspection_note", "inspection_remark", "巡修备注", "巡修记录", "维修备注",
    "备注", "remark", "remarks", "note", "notes",
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

class AttrDict(dict):
    """dict 同时支持属性访问，兼容 ``result.restored`` 与 ``result["restored"]``。"""

    def __getattr__(self, name: str) -> Any:
        try:
            value = self[name]
        except KeyError as exc:  # pragma: no cover - 透传 AttributeError 语义
            raise AttributeError(name) from exc
        if isinstance(value, dict) and not isinstance(value, AttrDict):
            return AttrDict(value)
        if isinstance(value, list):
            return [AttrDict(v) if isinstance(v, dict) else v for v in value]
        return value

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


def _key(s: Any) -> str:
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).lower()
    return re.sub(r"[\s_\-./\\:：·*（）()\[\]【】]+", "", s)


def _alias_index() -> dict[str, str]:
    index: dict[str, str] = {}
    for canonical, aliases in FIELD_ALIASES.items():
        for a in (canonical, *aliases):
            index.setdefault(_key(a), canonical)
    return index


_FIELD_INDEX = _alias_index()


def pick(record: dict[str, Any], canonical: str) -> Any:
    """按常见别名字段取值；找不到返回 None。"""
    if not isinstance(record, dict):
        return None
    if canonical in record and record[canonical] not in (None, ""):
        return record[canonical]
    for raw_key, value in record.items():
        if _FIELD_INDEX.get(_key(raw_key)) == canonical and value not in (None, ""):
            return value
    return None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dec_str(value: Decimal | Any) -> str:
    """定点输出 Decimal 并去掉换算系数带来的无意义尾零（764.91870 -> 764.9187）。"""
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def sha256_file(path: str | Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def normalize_unit_name(token: Any) -> str | None:
    """把单位写法归一化为注册键；不认识返回 None。"""
    if token is None:
        return None
    raw = unicodedata.normalize("NFKC", str(token)).strip().lower()
    compact = re.sub(r"[\s*．。]+", "", raw)
    compact = compact.replace("²", "2").replace("³", "3")
    compact = compact.replace("（", "(").replace("）", ")")
    candidates = {
        compact,
        re.sub(r"[/()\-^]", "", compact),
        compact.replace("mmh2o", "mmh2o"),
    }
    for cand in candidates:
        if cand in _UNIT_ALIAS_LOOKUP:
            return _UNIT_ALIAS_LOOKUP[cand]
    return None


def _build_unit_lookup() -> dict[str, str]:
    lookup: dict[str, str] = {}
    for alias, canon in _UNIT_ALIASES_RAW.items():
        for form in {alias, re.sub(r"[/()\-^]", "", alias)}:
            lookup.setdefault(_key(form) if any("一" <= ch <= "鿿" for ch in form) else form, canon)
            lookup.setdefault(form, canon)
    return lookup


_UNIT_ALIAS_LOOKUP = _build_unit_lookup()


def is_known_non_pressure_unit(token: Any) -> bool:
    t = _key(token)
    return t in {_key(u) for u in NON_PRESSURE_UNITS}


# ---------------------------------------------------------------------------
# 精度
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Precision:
    decimal_places: int
    significant_digits: int
    step_text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def precision_of(value_text: Any) -> Precision:
    """从读数原文字面得到小数位、有效数字与末位步长（保留原有精度的依据）。"""
    text = unicodedata.normalize("NFKC", str(value_text)).strip().replace(",", "")
    if "." in text:
        int_part, frac = text.split(".", 1)
        decimal_places = len(frac)
        digits = re.sub(r"\D", "", int_part + frac)
    else:
        decimal_places = 0
        digits = re.sub(r"\D", "", text)
    significant = len(digits.lstrip("0")) or (len(digits) if digits else 1)
    step_text = "1" if decimal_places == 0 else f"0.{'0' * (decimal_places - 1)}1"
    return Precision(decimal_places, significant, step_text)


def round_decimal_places(value: Decimal, places: int) -> Decimal:
    if places <= 0:
        return value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    quantum = Decimal(1).scaleb(-places)
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


def round_significant(value: Decimal, significant: int) -> Decimal:
    if value == 0:
        return Decimal("0")
    significant = max(1, significant)
    exp = value.adjusted() - significant + 1
    quantum = Decimal(1).scaleb(exp)
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------
# 单位换算
# ---------------------------------------------------------------------------

def factor_to_pa(unit: Any) -> Decimal | None:
    key = normalize_unit_name(unit)
    return None if key is None else PRESSURE_FACTORS[key]


def convert_to_pa_exact(value: Any, unit: Any) -> Decimal:
    """精确换算，返回 Decimal。单位无法确定时抛 UnknownUnitError。"""
    key = normalize_unit_name(unit)
    if key is None:
        raise UnknownUnitError(unit)
    try:
        number = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, AttributeError, ValueError) as exc:
        raise InvalidReadingError(value) from exc
    return number * PRESSURE_FACTORS[key]


class UnknownUnitError(ValueError):
    """单位无法确定。"""


class InvalidReadingError(ValueError):
    """读数不是合法数值。"""


def convert_to_pa(value: Any = None, unit: Any = None, *, reading: Any = None,
                  pressure_unit: Any = None, **_: Any) -> float:
    """把读数 + 单位换算为帕（float，完整乘积，便于 ``pytest.approx`` 断言）。

    兼容 ``convert_to_pa(reading=..., pressure_unit=...)`` 等关键字写法。
    需要逐位精确值请用 :func:`convert_to_pa_exact`。
    """
    if value is None:
        value = reading
    if unit is None:
        unit = pressure_unit
    return float(convert_to_pa_exact(value, unit))


# 常见别名
to_pa = convert_to_pa
convert_pressure = convert_to_pa
pressure_to_pa = convert_to_pa
normalize_pressure = convert_to_pa
convert_pressure_to_pa = convert_to_pa
normalize_pressure_to_pa = convert_to_pa
wind_pressure_to_pa = convert_to_pa


def convert_to_pa_preserving_precision(value: Any, unit: Any) -> float:
    """按原读数字面的小数位保留精度后的帕值（如 ``78 mmH₂O`` -> ``765.0``）。"""
    raw = str(value).strip().replace(",", "")
    places = precision_of(raw).decimal_places
    return float(round_decimal_places(convert_to_pa_exact(raw, unit), places))


def convert_to_pa_significant(value: Any, unit: Any) -> float:
    """按原读数有效数字保留精度后的帕值（如 ``78 mmH₂O`` -> ``760.0``）。"""
    raw = str(value).strip().replace(",", "")
    sig = precision_of(raw).significant_digits
    return float(round_significant(convert_to_pa_exact(raw, unit), sig))


# ---------------------------------------------------------------------------
# 旧卷原文解析
# ---------------------------------------------------------------------------

_ARABIC_NUMBER = r"[-+]?\d[\d,]*(?:\.\d+)?"
_CHINESE_NUMBER = r"[零〇一二两三四五六七八九十百千]+"

# 按单位别名长度降序构造，避免短单位抢占长单位。
_UNIT_PATTERN = "|".join(
    sorted((re.escape(a) for a in _UNIT_ALIAS_LOOKUP if not any("一" <= ch <= "鿿" for ch in a)),
           key=len, reverse=True)
)
_CJK_UNIT_PATTERN = "|".join(
    sorted((re.escape(a) for a in _UNIT_ALIAS_LOOKUP if any("一" <= ch <= "鿿" for ch in a)),
           key=len, reverse=True)
)

_QTY_RE = re.compile(
    rf"(?P<num>{_ARABIC_NUMBER}|{_CHINESE_NUMBER})\s*(?P<unit>{_UNIT_PATTERN}|{_CJK_UNIT_PATTERN})",
    re.IGNORECASE,
)
_PRESSURE_KW_RE = re.compile("|".join(re.escape(k) for k in PRESSURE_KEYWORDS), re.IGNORECASE)
_NUMBER_ANY_RE = re.compile(rf"(?P<num>{_ARABIC_NUMBER}|{_CHINESE_NUMBER})")
_TRAILING_TOKEN_RE = re.compile(r"^\s*(?P<tok>[A-Za-z%‰°℃μµ][A-Za-z0-9²³^/().\-]*|[一-鿿]{1,6})")

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def chinese_numeral_to_decimal(text: str) -> Decimal | None:
    """把常见中文数字（含 十/百/千）转为 Decimal；无法整体解释时返回 None。"""
    s = text.strip()
    if not s or not all(ch in _CN_DIGITS or ch in "十百千点" for ch in s):
        return None
    if "点" in s:
        whole, frac = s.split("点", 1)
        head = chinese_numeral_to_decimal(whole) if whole else Decimal(0)
        if head is None:
            return None
        tail = "".join(str(_CN_DIGITS.get(ch, "")) for ch in frac)
        return Decimal(f"{int(head)}.{tail}") if tail else head
    total = 0
    section = 0
    number = 0
    for ch in s:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch == "十":
            section += (number or 1) * 10
            number = 0
        elif ch == "百":
            section += (number or 1) * 100
            number = 0
        elif ch == "千":
            section += (number or 1) * 1000
            number = 0
        else:
            return None
    total = section + number
    return Decimal(total)


@dataclass
class Quantity:
    value_text: str
    unit_text: str
    unit_key: str | None
    pa_exact: Decimal | None
    start: int
    end: int
    origin: str = "detail"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["pa_exact"] = dec_str(self.pa_exact) if self.pa_exact is not None else None
        return d


@dataclass
class TextExtraction:
    status: str            # no_pressure | ok | unit_undetermined | invalid_reading | ambiguous
    detail: str
    quantities: list[Quantity] = field(default_factory=list)
    chosen: Quantity | None = None
    code: str | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "detail": self.detail,
            "code": self.code,
            "message": self.message,
            "quantities": [q.to_dict() for q in self.quantities],
            "chosen": self.chosen.to_dict() if self.chosen else None,
        }


def _parse_number_literal(literal: str) -> Decimal | None:
    literal = literal.strip()
    if re.fullmatch(_ARABIC_NUMBER, literal):
        try:
            return Decimal(literal.replace(",", ""))
        except InvalidOperation:
            return None
    if re.fullmatch(_CHINESE_NUMBER, literal):
        return chinese_numeral_to_decimal(literal)
    return None


def _normalize_with_map(text: str) -> tuple[str, list[int]]:
    """NFKC + 小写归一化，并记录每个归一化字符对应的原文字符下标。"""
    out_chars: list[str] = []
    index_map: list[int] = []
    for i, ch in enumerate(text):
        for norm in unicodedata.normalize("NFKC", ch).lower():
            out_chars.append(norm)
            index_map.append(i)
    return "".join(out_chars), index_map


def _raw_span(text: str, index_map: list[int], start: int, end: int) -> str:
    """把归一化串上的 [start,end) 区间映射回原文精确切片。"""
    if not index_map:
        return text[start:end]
    a = index_map[max(0, start)]
    b = index_map[min(len(index_map) - 1, end - 1)] + 1
    return text[a:b]


def parse_pressure_text(detail: Any) -> TextExtraction:
    """从旧卷测记原文解析风压。

    - 没有风压语义 -> ``no_pressure``（正常测记，不产生 Pa）；
    - 有“风压 + 数值”但单位缺失/不认识 -> ``unit_undetermined``（硬问题）；
    - 识别到已知压力单位 -> ``ok``；若原文内并存多个压力值，顺带自洽核对。
    """
    text = "" if detail is None else str(detail)
    if not text.strip():
        return TextExtraction("no_pressure", text, code="empty")

    lowered, index_map = _normalize_with_map(text)

    quantities: list[Quantity] = []
    for m in _QTY_RE.finditer(lowered):
        num_norm = m.group("num")
        unit_norm = m.group("unit")
        value = _parse_number_literal(num_norm)
        unit_key = normalize_unit_name(unit_norm)
        if value is None or unit_key is None:
            # 正则里的单位都来自注册表 / CJK 别名；走到这里说明是中文数字解析失败等。
            continue
        # 取回原文里的精确字面（保留 mmH₂O、大小写、全角等“原始读数”形态）。
        num_raw = _raw_span(text, index_map, m.start("num"), m.end("num")) or num_norm
        unit_raw = _raw_span(text, index_map, m.start("unit"), m.end("unit")) or unit_norm
        quantities.append(
            Quantity(
                value_text=num_raw,
                unit_text=unit_raw,
                unit_key=unit_key,
                pa_exact=value * PRESSURE_FACTORS[unit_key],
                start=m.start(),
                end=m.end(),
            )
        )

    if quantities:
        # 原文内多个压力数量：先自相核对（允许按各自精度的容差）。
        if len(quantities) >= 2:
            base = quantities[0]
            for other in quantities[1:]:
                if not quantities_consistent(
                    base.pa_exact, other.pa_exact,
                    precision_of(base.value_text), precision_of(other.value_text),
                ):
                    return TextExtraction(
                        "ambiguous", text, quantities=quantities, chosen=None,
                        code="self_conflict",
                        message=(
                            f"同一原文内风压换算不一致：{base.value_text}{base.unit_text}"
                            f"={base.pa_exact}Pa 与 {other.value_text}{other.unit_text}"
                            f"={other.pa_exact}Pa"
                        ),
                    )
        # 若有 Pa 与非 Pa 两种原生写法，优先保留非 Pa 的“原始读数”，否则取第一个。
        chosen = next((q for q in quantities if q.unit_key != "pa"), quantities[0])
        return TextExtraction("ok", text, quantities=quantities, chosen=chosen)

    # 没有识别到“数值 + 已知压力单位”。判断是否属于“单位无法确定”。
    kw = _PRESSURE_KW_RE.search(lowered)
    if not kw:
        return TextExtraction("no_pressure", text)

    # 风压关键词之后（也放宽到整句）找数字。
    tail = lowered[kw.end():] if kw else lowered
    num_match = _NUMBER_ANY_RE.search(tail) or _NUMBER_ANY_RE.search(lowered)
    if not num_match:
        # 只有定性描述（“风压正常/偏大”），没有读数，不视为单位问题。
        return TextExtraction("no_pressure", text, code="qualitative")

    literal = num_match.group("num")
    value = _parse_number_literal(literal)
    if value is None:
        return TextExtraction(
            "invalid_reading", text, code="invalid_number",
            message=f"风压读数无法解析：{literal!r}",
        )

    after = tail[num_match.end():] if num_match.string is tail else lowered[num_match.end():]
    tok_match = _TRAILING_TOKEN_RE.match(after)
    token = tok_match.group("tok") if tok_match else ""
    if token and normalize_unit_name(token) is not None:
        # 理论上不会到这（已在 quantities 中），保险分支。
        return TextExtraction("ok", text)  # pragma: no cover
    if token and is_known_non_pressure_unit(token):
        return TextExtraction(
            "unit_undetermined", text,
            code="not_pressure_unit",
            message=f"标注为风压，但单位 {token!r} 不是可换算的压力单位",
        )
    return TextExtraction(
        "unit_undetermined", text,
        code="missing_or_unknown_unit",
        message=(
            f"风压读数 {literal} 的单位无法确定"
            + (f"（单位字样 {token!r} 未登记）" if token else "（缺少单位）")
        ),
    )


# 别名
extract_pressure = parse_pressure_text
parse_pressure = parse_pressure_text
parse_old_detail = parse_pressure_text
extract_pressure_from_detail = parse_pressure_text
parse_legacy_detail = parse_pressure_text
pressure_from_detail = parse_pressure_text
extract_wind_pressure = parse_pressure_text


# ---------------------------------------------------------------------------
# 核对
# ---------------------------------------------------------------------------

def quantities_consistent(pa_a: Decimal | float, pa_b: Decimal | float,
                          prec_a: Precision | None = None,
                          prec_b: Precision | None = None,
                          *, abs_tol_pa: float | Decimal | None = None,
                          rel_tol: float = Decimal("1e-9")) -> bool:
    """按精度容差判断两个 Pa 值是否对得上。

    容差取两边末位步长（换算到 Pa）较大者的一半，再加极小相对误差；
    也可用 ``abs_tol_pa`` 给固定容差。
    """
    a = pa_a if isinstance(pa_a, Decimal) else Decimal(str(pa_a))
    b = pa_b if isinstance(pa_b, Decimal) else Decimal(str(pa_b))
    diff = abs(a - b)
    if abs_tol_pa is not None:
        return diff <= Decimal(str(abs_tol_pa)) + Decimal(str(rel_tol)) * max(abs(a), abs(b))
    half_step = Decimal("0")
    # 末位步长容差需要单位系数；没有系数信息时退化为极严的数值比较。
    if prec_a is not None:
        half_step = max(half_step, Decimal(prec_a.step_text))
    if prec_b is not None:
        half_step = max(half_step, Decimal(prec_b.step_text))
    # 注意：调用方通常通过 compare_readings 传入“已换算到 Pa 的步长”。
    tol = half_step / 2 + Decimal(str(rel_tol)) * max(abs(a), abs(b))
    return diff <= tol


def compare_pressure(side_a: dict[str, Any], side_b: dict[str, Any],
                     *, abs_tol_pa: float | None = None) -> dict[str, Any]:
    """核对两个已解析的压力侧（含 pa_exact 与 pa_step）。"""
    a = Decimal(str(side_a["pa_exact"]))
    b = Decimal(str(side_b["pa_exact"]))
    diff = abs(a - b)
    if abs_tol_pa is not None:
        tol = Decimal(str(abs_tol_pa))
    else:
        step_a = Decimal(str(side_a.get("step_pa", "0")))
        step_b = Decimal(str(side_b.get("step_pa", "0")))
        tol = max(step_a, step_b) / 2
    tol += Decimal("1e-9") * max(abs(a), abs(b))
    matched = diff <= tol
    return {
        "matched": matched,
        "pa_a": dec_str(a),
        "pa_b": dec_str(b),
        "difference_pa": dec_str(diff),
        "tolerance_pa": dec_str(tol),
    }


# ---------------------------------------------------------------------------
# 原始字节核验
# ---------------------------------------------------------------------------

def verify_source_bytes(source: str | Path | bytes,
                        expected_sha256: str | None = None,
                        *, name: str = "old-volume",
                        sidecar: str | Path | None = None) -> dict[str, Any]:
    """核验旧卷原始字节。

    ``source`` 可以是文件路径或原始 bytes。返回独立的“原卷核验”报告片段。
    若给了 ``expected_sha256``（或发现 ``.sha256`` sidecar），会做基准比对；
    否则只记录摘要，``status='recorded'``。
    """
    sidecar_digest: str | None = None
    path: Path | None = None
    if isinstance(source, (str, Path)) and not isinstance(source, bytes):
        path = Path(source)
        data = path.read_bytes()
        sidecar_path = Path(sidecar) if sidecar else path.with_name(path.name + ".sha256")
        if sidecar_path.exists():
            token = sidecar_path.read_text(encoding="utf-8", errors="replace").split()
            if token:
                sidecar_digest = token[0].strip().lower()
    else:
        data = bytes(source)

    digest = sha256_bytes(data)
    expected = (expected_sha256 or sidecar_digest or "").strip().lower() or None

    encoding = "utf-8"
    bom = data.startswith(b"\xef\xbb\xbf")
    try:
        data.decode("utf-8-sig" if bom else "utf-8", errors="strict")
        utf8_ok = True
    except UnicodeDecodeError:
        utf8_ok = False
        encoding = "unknown/invalid-utf8"

    nul_byte = b"\x00" in data
    if expected:
        status = "verified" if expected == digest else "digest_mismatch"
    else:
        status = "recorded"
    verified = (status == "verified") or (status == "recorded" and utf8_ok and not nul_byte)
    return AttrDict({
        "report": "source_verification",
        "name": name,
        "path": str(path) if path else None,
        "bytes": len(data),
        "sha256": digest,
        "expected_sha256": expected,
        "sidecar_sha256": sidecar_digest,
        "digest_match": (expected == digest) if expected else None,
        "utf8_decodable": utf8_ok,
        "bom_utf8": bom,
        "contains_nul": nul_byte,
        "status": status,
        "verified": bool(verified) and utf8_ok and not nul_byte and status != "digest_mismatch",
    })


verify_old_volume = verify_source_bytes
verify_bytes = verify_source_bytes


# ---------------------------------------------------------------------------
# 记录载入（JSON / JSONL / CSV），字段别名兼容
# ---------------------------------------------------------------------------

def load_records(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    raw = p.read_bytes()
    text = raw.decode("utf-8-sig")
    stripped = text.strip()
    first = stripped[:1]
    # 内容嗅探：[ / { 走 JSON/JSONL，其余按 CSV（含 PostgreSQL COPY ... FORMAT CSV 的 .copy）。
    if first in "[{":
        if p.suffix.lower() == ".jsonl" or (
                first != "{" and "\n" in stripped
                and all(line.strip().startswith("{") for line in stripped.splitlines()[:3])):
            return [json.loads(line) for line in stripped.splitlines() if line.strip()]
        data = json.loads(stripped)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in ("readings", "records", "rows", "data", "new_readings"):
                if isinstance(data.get(key), list):
                    return data[key]
        raise ValueError(f"无法从 {path} 解析记录数组")
    reader = csv.DictReader(io.StringIO(text))
    return [{(k or "").strip(): v for k, v in row.items()} for row in reader]


def load_volume(path: str | Path) -> dict[str, list[dict[str, Any]]]:
    """载入整卷 JSON：兼容 organs/visits/readings 结构与扁平 records。"""
    p = Path(path)
    data = json.loads(p.read_bytes().decode("utf-8-sig"))
    if isinstance(data, list):
        return {"organs": [], "visits": [], "readings": data}
    if "readings" not in data and isinstance(data.get("records"), list):
        data["readings"] = data["records"]
    return {
        "organs": data.get("organs", []) or [],
        "visits": data.get("visits", []) or [],
        "readings": data.get("readings", []) or [],
    }


# ---------------------------------------------------------------------------
# 复原主流程
# ---------------------------------------------------------------------------

_ISSUE_UNIT = "unit_undetermined"
_ISSUE_MISMATCH = "readings_mismatch"
_ISSUE_INVALID = "invalid_reading"


def _pressure_side_from_new(record: dict[str, Any]) -> dict[str, Any] | None:
    """从新卷结构化列得到压力侧；没有任何压力字段返回 None。"""
    value = pick(record, "pressure_reading")
    unit = pick(record, "pressure_unit")
    pa_direct = pick(record, "pressure_pa")
    if pa_direct not in (None, ""):
        try:
            pa = Decimal(str(pa_direct))
        except InvalidOperation:
            return {"error": _ISSUE_INVALID, "message": f"Pa 列数值无法解析：{pa_direct!r}"}
        prec = precision_of(pa_direct)
        return {
            "kind": "new_pa_column", "value_text": str(pa_direct), "unit_text": PA_UNIT,
            "unit_key": "pa", "pa_exact": pa, "prec": prec,
            "step_pa": Decimal(prec.step_text),
        }
    if value in (None, ""):
        return None
    if unit in (None, ""):
        return {"error": _ISSUE_UNIT, "message": f"新表读数 {value!r} 缺少单位"}
    key = normalize_unit_name(unit)
    if key is None:
        return {"error": _ISSUE_UNIT, "message": f"新表单位无法确定：{unit!r}"}
    literal = str(value)
    try:
        pa = Decimal(literal.replace(",", "")) * PRESSURE_FACTORS[key]
    except InvalidOperation:
        return {"error": _ISSUE_INVALID, "message": f"新表读数无法解析：{value!r}"}
    prec = precision_of(literal)
    return {
        "kind": "new_columns", "value_text": literal, "unit_text": str(unit),
        "unit_key": key, "pa_exact": pa, "prec": prec,
        "step_pa": Decimal(prec.step_text) * PRESSURE_FACTORS[key],
    }


def _old_text_candidates(record: dict[str, Any]) -> list[tuple[str, Any]]:
    """旧卷里可能承载风压原文的字段（detail / 测记原文 / 风压(combined) 列）。

    巡修备注（remark/note/备注）刻意排除：备注只逐字保留，不拿来判读风压。
    """
    candidates: list[tuple[str, Any]] = []
    d = pick(record, "detail")
    if d is not None:
        candidates.append(("detail", d))
    pt = pick(record, "pressure_text")
    if pt is not None:
        candidates.append(("pressure_text", pt))
    seen = {str(v) for _, v in candidates}
    for key, value in record.items():
        if not isinstance(value, str) or not value.strip() or value in seen:
            continue
        lk = _key(key)
        is_pressure_field = any(tok in lk for tok in ("风压", "压力", "pressure", "wind"))
        is_remark_or_struct = any(
            tok in lk for tok in
            ("remark", "note", "备注", "unit", "单位", "value", "reading", "读数", "inspect"))
        if is_pressure_field and not is_remark_or_struct:
            candidates.append((str(key), value))
            seen.add(value)
    return candidates


def _pressure_side_from_old(record: dict[str, Any]) -> dict[str, Any] | None:
    candidates = _old_text_candidates(record)
    if not candidates:
        return None

    hard_error: dict[str, Any] | None = None
    for field_name, text in candidates:
        extraction = parse_pressure_text(text)
        if extraction.status == "no_pressure":
            continue
        if extraction.status != "ok" or extraction.chosen is None:
            category = {
                "unit_undetermined": _ISSUE_UNIT,
                "invalid_reading": _ISSUE_INVALID,
                "ambiguous": _ISSUE_MISMATCH,
            }.get(extraction.status, _ISSUE_UNIT)
            hard_error = {"error": category, "detail_code": extraction.code,
                          "message": extraction.message,
                          "extraction": extraction.to_dict()}
            continue
        q = extraction.chosen
        prec = precision_of(q.value_text)
        return {
            "kind": "old_detail", "source_field": field_name,
            "value_text": q.value_text, "unit_text": q.unit_text,
            "unit_key": q.unit_key, "pa_exact": q.pa_exact, "prec": prec,
            "step_pa": Decimal(prec.step_text) * PRESSURE_FACTORS[q.unit_key],
            "extraction": extraction.to_dict(),
            "all_quantities": extraction.quantities,
        }
    return hard_error


def _merged_readings(old_records: list[dict], new_records: list[dict]) -> list[dict[str, Any]]:
    """按 reading_id 合并新旧两卷；没有 id 时用 (visit_id, 序号) 兜底。"""
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    def key_of(rec: dict, idx: int, source: str) -> str:
        rid = pick(rec, "reading_id")
        if rid not in (None, ""):
            return f"id::{rid}"
        vid = pick(rec, "visit_id") or "_"
        return f"row::{source}::{vid}::{idx}"

    for i, rec in enumerate(old_records or []):
        k = key_of(rec, i, "old")
        if k not in merged:
            merged[k] = {"key": k, "reading_id": pick(rec, "reading_id"),
                         "visit_id": pick(rec, "visit_id"), "old": None, "new": None}
            order.append(k)
        merged[k]["old"] = rec
        if not merged[k]["reading_id"]:
            merged[k]["reading_id"] = pick(rec, "reading_id")
        if not merged[k]["visit_id"]:
            merged[k]["visit_id"] = pick(rec, "visit_id")

    for i, rec in enumerate(new_records or []):
        k = key_of(rec, i, "new")
        rid = pick(rec, "reading_id")
        # 新卷有 id 且旧卷已存在同 id（即使兜底键不同）时并入同一条。
        target_key = k
        if rid not in (None, "") and f"id::{rid}" in merged:
            target_key = f"id::{rid}"
        elif k not in merged:
            merged[k] = {"key": k, "reading_id": rid,
                         "visit_id": pick(rec, "visit_id"), "old": None, "new": None}
            order.append(k)
        merged[target_key]["new"] = rec
        if not merged[target_key]["reading_id"]:
            merged[target_key]["reading_id"] = rid
        if not merged[target_key]["visit_id"]:
            merged[target_key]["visit_id"] = pick(rec, "visit_id")

    return [merged[k] for k in order]


def restore_records(old_readings: list[dict] | dict | None = None,
                    new_readings: list[dict] | None = None,
                    *,
                    readings: list[dict] | None = None,
                    visits: list[dict] | None = None,
                    organs: list[dict] | None = None,
                    expected_sha256: str | None = None,
                    source_bytes: bytes | None = None,
                    source_verification: dict[str, Any] | None = None,
                    source_name: str = "old-volume",
                    abs_tol_pa: float | None = None,
                    ) -> AttrDict:
    """复原主流程（纯数据，不碰数据库）。

    调用方式都兼容：

    - ``restore_records(old_list, new_list)`` 位置参数；
    - ``restore_records(payload_dict)``：传入含 ``organs/visits/readings`` 的整卷；
    - 关键字 ``readings/visits/organs``；
    - 单条记录里同时带 ``detail`` 与结构化列也算“两种写法并存”。
    """
    # 兼容第一个位置参数直接是整卷 payload dict
    if isinstance(old_readings, dict) and any(
            k in old_readings for k in
            ("readings", "visits", "organs", "old_readings", "new_readings")):
        payload = old_readings
        readings = readings if readings is not None else payload.get("readings")
        visits = visits if visits is not None else payload.get("visits")
        organs = organs if organs is not None else payload.get("organs")
        if payload.get("new_readings") is not None and new_readings is None:
            new_readings = payload.get("new_readings")
        old_readings = None
    elif isinstance(old_readings, dict):
        # 单条记录误传：包成列表
        old_readings = [old_readings]

    if readings is None and old_readings is None:
        old_readings = []
    if old_readings is None:
        old_readings = list(readings or [])
        # 若 readings 本身已经带结构化列，它们同时充当“新表”侧。
        if new_readings is None:
            new_readings = [r for r in old_readings
                            if isinstance(r, dict) and (pick(r, "pressure_reading") is not None
                                                        or pick(r, "pressure_pa") is not None)]
    new_readings = list(new_readings or [])
    visits = list(visits or [])
    organs = list(organs or [])

    if source_verification is None and source_bytes is not None:
        source_verification = verify_source_bytes(
            source_bytes, expected_sha256, name=source_name)
    if source_verification is not None and not source_verification["verified"]:
        result = AttrDict({
            "schema": SCHEMA_VERSION,
            "blocked": True,
            "status": "source_verification_failed",
            "source_verification": source_verification,
            "restored_orders": [], "restored_readings": [],
            "quarantined_orders": [], "trace": [],
            "readback_reconciliation": None,
            "summary": "旧卷原始字节核验未通过，已在解析前阻断复原。",
        })
        _add_aliases(result)
        return result

    merged = _merged_readings(old_readings, new_readings)

    # 以维修单为单位收集问题与产物
    order_map: dict[str, dict[str, Any]] = {}
    order_seq: list[str] = []

    def order_bucket(vid: Any) -> dict[str, Any]:
        key = str(vid) if vid not in (None, "") else "(未注明维修单)"
        if key not in order_map:
            visit_rec = next((v for v in visits if str(pick(v, "visit_id") or v.get("visit_id")) == key), None)
            order_map[key] = {
                "visit_id": key,
                "visit": visit_rec or {"visit_id": key},
                "issues": [],
                "reading_rows": [],
                "trace": [],
            }
            order_seq.append(key)
        return order_map[key]

    # 先把 visits 全部登记，保证无测记的单也保留
    for v in visits:
        order_bucket(pick(v, "visit_id"))

    trace: list[dict[str, Any]] = []

    for item in merged:
        rid = item["reading_id"]
        vid = item["visit_id"]
        bucket = order_bucket(vid)
        old_rec = item["old"] or {}
        new_rec = item["new"] or {}
        # 同一条记录内两种写法并存：old 记录自身也可能带新列
        merged_new_rec = dict(old_rec)
        merged_new_rec.update({k: v for k, v in new_rec.items() if v is not None})
        if item["new"] is None and pick(old_rec, "pressure_reading") is None \
                and pick(old_rec, "pressure_pa") is None:
            new_side = None
        else:
            new_side = _pressure_side_from_new(merged_new_rec)

        old_side = _pressure_side_from_old(old_rec)
        # 若新旧按 id 合并到不同记录，但 old 为空、new 自带 detail，也解析之
        if old_side is None and new_rec is not None and pick(new_rec, "detail") is not None:
            old_side = _pressure_side_from_old(new_rec)

        issues: list[dict[str, Any]] = []
        if old_side and "error" in old_side:
            issues.append({"code": old_side["error"],
                           "detail_code": old_side.get("detail_code"),
                           "reading_id": rid,
                           "message": old_side.get("message")})
            old_side = None
        if new_side and "error" in new_side:
            issues.append({"code": new_side["error"],
                           "detail_code": new_side.get("detail_code"),
                           "reading_id": rid,
                           "message": new_side.get("message")})
            new_side = None

        check = None
        chosen_side = old_side or new_side
        if old_side and new_side:
            check = compare_pressure(old_side, new_side, abs_tol_pa=abs_tol_pa)
            if not check["matched"]:
                issues.append({
                    "code": _ISSUE_MISMATCH, "reading_id": rid,
                    "message": (
                        f"两种写法换算后对不上：原文 {check['pa_a']} Pa vs "
                        f"新表 {check['pa_b']} Pa（差 {check['difference_pa']} Pa，"
                        f"容差 {check['tolerance_pa']} Pa）"
                    ),
                    "comparison": check,
                })

        # 构造新表行：保留全部旧字段（含 detail），再叠加统一风压列。
        row: dict[str, Any] = {}
        for src in (old_rec, new_rec):
            for k, v in src.items():
                row.setdefault(k, v)
        row["reading_id"] = rid
        row["visit_id"] = vid
        if pick(row, "detail") is None:
            row["detail"] = ""
        reading_remark = pick(row, "patrol_remark")
        if reading_remark is not None:
            # 测记级巡修备注同样逐字保留（不 strip），并补一个规范键。
            row["patrol_remark"] = reading_remark
            row["巡修备注"] = reading_remark

        trace_entry: dict[str, Any] = {
            "reading_id": rid,
            "visit_id": vid,
            "has_old_text": old_side is not None or (pick(old_rec, "detail") is not None),
            "dual_write": bool(old_side and new_side),
            "cross_check": check,
            "source": {
                "field": (old_side or {}).get("source_field", "detail"),
                "text": (
                    ((old_side or {}).get("extraction", {}) or {}).get("detail")
                    if old_side else None
                ) or pick(old_rec, "detail") or pick(old_rec, "pressure_text")
                  or pick(new_rec, "detail"),
                "source_sha256": source_verification["sha256"] if source_verification else None,
            },
        }

        if chosen_side is not None:
            exact: Decimal = chosen_side["pa_exact"]
            prec: Precision = chosen_side["prec"]
            raw_value = chosen_side["value_text"]
            raw_unit = chosen_side["unit_text"]
            factor = PRESSURE_FACTORS[chosen_side["unit_key"]]
            preserved_dp = round_decimal_places(exact, prec.decimal_places)
            preserved_sf = round_significant(exact, prec.significant_digits)
            provenance = {
                "raw_reading": raw_value,
                "raw_unit": raw_unit,
                "unit_key": chosen_side["unit_key"],
                "factor_to_pa": format(factor, "f"),
                "pa_exact": dec_str(exact),
                "decimal_places": prec.decimal_places,
                "significant_digits": prec.significant_digits,
                "resolution_pa": dec_str(chosen_side["step_pa"]),
                "pa_preserved": float(preserved_dp),
                "pa_significant": float(preserved_sf),
                "origin": chosen_side["kind"],
                "source_sha256": source_verification["sha256"] if source_verification else None,
                "cross_check": check,
            }
            # 追溯台账无论是否隔离都记录换算（问题单也要能追到原始读数与换算值）。
            trace_entry.update({
                "raw_reading": raw_value, "raw_unit": raw_unit,
                "factor_to_pa": format(factor, "f"),
                "converted_pa": dec_str(exact),
                "recorded_pa": float(exact),
                "pa_preserved": float(preserved_dp),
                "pa_significant": float(preserved_sf),
                "provenance": provenance,
            })
            if not issues:
                # 只有无问题、真正复原进新表的行才写统一 Pa 列。
                row.update({
                    "pressure_reading_text": raw_value,
                    "pressure_unit_raw": raw_unit,
                    "pressure_unit": PA_UNIT,
                    "wind_pressure_pa": float(exact),
                    "pressure_pa": float(exact),
                    "wind_pressure_pa_exact": dec_str(exact),
                    "wind_pressure_pa_preserved": float(preserved_dp),
                    "wind_pressure_pa_sigfig": float(preserved_sf),
                    "provenance": provenance,
                })
        row.setdefault("wind_pressure_pa", None)
        row.setdefault("pressure_pa", None)

        bucket["issues"].extend(issues)
        bucket["reading_rows"].append(row)
        bucket["trace"].append(trace_entry)
        trace.append(trace_entry)

    restored_orders: list[dict[str, Any]] = []
    restored_readings: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []

    for vid in order_seq:
        bucket = order_map[vid]
        visit_rec = bucket["visit"]
        remark_value = pick(visit_rec, "patrol_remark")
        order_row = dict(visit_rec)
        order_row["visit_id"] = vid
        if remark_value is not None:
            # 关键：原样引用，不做任何 strip/替换。
            order_row["patrol_remark"] = remark_value
            order_row["巡修备注"] = remark_value
        organ = next((o for o in organs if str(pick(o, "organ_id") or o.get("organ_id"))
                      == str(pick(visit_rec, "organ_id"))), None)
        if organ is not None:
            order_row.setdefault("organ", organ)

        if bucket["issues"]:
            quarantined.append(AttrDict({
                "visit_id": vid,
                "order_id": vid,
                "reason_codes": sorted({i["code"] for i in bucket["issues"]}),
                "issues": bucket["issues"],
                "order": order_row,
                "visit": order_row,
                "readings": bucket["reading_rows"],
                "reading_ids": [r.get("reading_id") for r in bucket["reading_rows"]],
                "patrol_remark": remark_value,
                "scope": "whole_repair_order",
            }))
        else:
            order_row["restoration_status"] = "restored"
            restored_orders.append(AttrDict(order_row))
            for r in bucket["reading_rows"]:
                r["restoration_status"] = "restored"
                restored_readings.append(AttrDict(r))

    result = AttrDict({
        "schema": SCHEMA_VERSION,
        "blocked": False,
        "status": "restored_with_quarantine" if quarantined else "restored",
        "source_verification": AttrDict(source_verification) if source_verification else None,
        "organs": organs,
        "restored_orders": restored_orders,
        "restored": restored_orders,
        "orders": restored_orders,
        "visits": restored_orders,
        "restored_readings": restored_readings,
        "readings": restored_readings,
        "quarantined_orders": quarantined,
        "quarantined": quarantined,
        "isolated_orders": quarantined,
        "quarantine": quarantined,
        "quarantined_order_ids": [q["visit_id"] for q in quarantined],
        "trace": trace,
        "traceability": trace,
        "counts": {
            "orders_total": len(order_seq),
            "orders_restored": len(restored_orders),
            "orders_quarantined": len(quarantined),
            "readings_restored": len(restored_readings),
            "readings_in_quarantine": sum(len(q["readings"]) for q in quarantined),
            "pressure_values": sum(1 for r in restored_readings if r.get("wind_pressure_pa") is not None),
            "dual_write_checked": sum(1 for t in trace if t.get("dual_write")),
        },
        "readback_reconciliation": None,
        "summary": (
            f"复原 {len(restored_orders)} 张维修单、{len(restored_readings)} 条测记；"
            f"隔离 {len(quarantined)} 张问题维修单（"
            + ("、".join(q["visit_id"] for q in quarantined) if quarantined else "无")
            + "）。"
        ),
    })
    _add_aliases(result)
    return result


def _add_aliases(result: AttrDict) -> None:
    result["restored_count"] = len(result.get("restored_orders", []))
    result["quarantined_count"] = len(result.get("quarantined_orders", []))
    result["ok"] = not result.get("blocked", False)


# 别名
restore = restore_records
run_restoration = restore_records
restore_volume = restore_records
restore_orders = restore_records
build_restoration = restore_records
process_volume = restore_records
normalize_pressures = restore_records
restore_wind_pressure = restore_records


# ---------------------------------------------------------------------------
# 新表序列化 + 回读对账
# ---------------------------------------------------------------------------

NEW_TABLE_COLUMNS = (
    "reading_id", "visit_id", "pressure_reading_text", "pressure_unit_raw",
    "pressure_unit", "wind_pressure_pa", "wind_pressure_pa_exact",
    "wind_pressure_pa_preserved", "wind_pressure_pa_sigfig", "detail",
    "restoration_status",
)


def write_new_table_csv(rows: list[dict[str, Any]], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(NEW_TABLE_COLUMNS),
                            extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for r in rows:
        flat = dict(r)
        writer.writerow({k: flat.get(k, "") for k in NEW_TABLE_COLUMNS})
    path.write_bytes(buf.getvalue().encode("utf-8"))
    return path


def read_new_table_csv(path: str | Path) -> list[dict[str, str]]:
    text = Path(path).read_bytes().decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def reconcile_readback(new_table_path: str | Path | list[dict],
                       expected_rows: list[dict[str, Any]] | None = None,
                       restoration: dict[str, Any] | None = None,
                       *, expected_bytes: bytes | None = None) -> AttrDict:
    """新表回读对账：从磁盘重新读出目标表，逐行核对 Pa 值与转换台账。"""
    if isinstance(new_table_path, (str, Path)):
        p = Path(new_table_path)
        raw = p.read_bytes()
        digest = sha256_bytes(raw)
        readback = read_new_table_csv(p)
        source_desc = str(p)
    else:
        # 直接给行（内存回读）
        readback = list(new_table_path)
        digest = None
        source_desc = "<in-memory>"

    expected_rows = expected_rows if expected_rows is not None else (
        restoration["restored_readings"] if restoration else [])

    checks: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []

    expected_by_id = {str(r.get("reading_id")): r for r in expected_rows}
    readback_by_id = {str(r.get("reading_id")): r for r in readback}

    def record(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        if not ok:
            mismatches.append({"check": name, "detail": detail})

    record("行数一致", len(readback) == len(expected_rows),
           {"readback": len(readback), "expected": len(expected_rows)})
    record("主键集合一致", set(readback_by_id) == set(expected_by_id),
           {"missing": sorted(set(expected_by_id) - set(readback_by_id)),
            "unexpected": sorted(set(readback_by_id) - set(expected_by_id))})

    for rid, exp in expected_by_id.items():
        got = readback_by_id.get(rid)
        if got is None:
            continue
        exp_pa = exp.get("wind_pressure_pa")
        got_pa_text = got.get("wind_pressure_pa", "")
        if exp_pa is None:
            record(f"{rid} 风压为空", got_pa_text in ("", None), got_pa_text)
            continue
        try:
            got_pa = Decimal(got_pa_text)
            exp_exact = Decimal(str(exp.get("wind_pressure_pa_exact") or exp_pa))
        except InvalidOperation:
            record(f"{rid} Pa 可解析", False, got_pa_text)
            continue
        ok = abs(got_pa - exp_exact) <= Decimal("1e-9")
        record(f"{rid} Pa 回读一致", ok,
               {"readback": format(got_pa, "f"), "expected": format(exp_exact, "f")})
        # 回读值必须能追到原始读数
        prov = exp.get("provenance") or {}
        traceable = bool(prov.get("raw_reading") is not None and prov.get("factor_to_pa"))
        record(f"{rid} 换算可追溯", traceable,
               {"raw_reading": prov.get("raw_reading"), "raw_unit": prov.get("raw_unit")})

    # 隔离单的任何测记都不得出现在新表
    if restoration:
        leaked = []
        for q in restoration.get("quarantined_orders", []):
            for rid in q.get("reading_ids", []):
                if str(rid) in readback_by_id:
                    leaked.append(rid)
        record("隔离单未泄漏进新表", not leaked, {"leaked": leaked})

    reconciled = all(c["ok"] for c in checks)
    report = AttrDict({
        "report": "readback_reconciliation",
        "source": source_desc,
        "new_table_sha256": digest,
        "rows_read_back": len(readback),
        "rows_expected": len(expected_rows),
        "checks": checks,
        "mismatches": mismatches,
        "reconciled": reconciled,
        "status": "reconciled" if reconciled else "mismatch",
    })
    if restoration is not None:
        restoration["readback_reconciliation"] = report
    return report


reconcile = reconcile_readback
reconcile_new_table = reconcile_readback
verify_readback = reconcile_readback
reconcile_table = reconcile_readback
readback_reconciliation = reconcile_readback


# ---------------------------------------------------------------------------
# 报告落盘
# ---------------------------------------------------------------------------

def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return dec_str(obj)
    if isinstance(obj, Path):
        return str(obj)
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if isinstance(obj, (set, tuple)):
        return list(obj)
    return str(obj)


def write_reports(result: AttrDict, out_dir: str | Path, *,
                  new_table_name: str = "restored_new_table.csv") -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    # 新表 CSV + JSON
    csv_path = out / new_table_name
    write_new_table_csv(result["restored_readings"], csv_path)
    paths["new_table_csv"] = csv_path
    (out / "restored_new_table.json").write_text(
        json.dumps(result["restored_readings"], ensure_ascii=False, indent=2,
                   default=_json_default), encoding="utf-8")
    paths["new_table_json"] = out / "restored_new_table.json"

    # 隔离单
    (out / "quarantined_orders.json").write_text(
        json.dumps(result["quarantined_orders"], ensure_ascii=False, indent=2,
                   default=_json_default), encoding="utf-8")
    paths["quarantine_json"] = out / "quarantined_orders.json"

    # 追溯台账
    (out / "traceability.json").write_text(
        json.dumps(result["trace"], ensure_ascii=False, indent=2,
                   default=_json_default), encoding="utf-8")
    paths["trace_json"] = out / "traceability.json"
    with (out / "traceability.csv").open("w", encoding="utf-8", newline="") as fh:
        cols = ["reading_id", "visit_id", "dual_write", "raw_reading", "raw_unit",
                "factor_to_pa", "converted_pa", "recorded_pa"]
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for t in result["trace"]:
            w.writerow(t)
    paths["trace_csv"] = out / "traceability.csv"

    # 两份相互独立的证据
    sv = result.get("source_verification")
    if sv is not None:
        (out / "01_source_verification.json").write_text(
            json.dumps(sv, ensure_ascii=False, indent=2, default=_json_default),
            encoding="utf-8")
        paths["source_verification_json"] = out / "01_source_verification.json"
        (out / "01_source_verification.md").write_text(
            render_source_verification_md(sv), encoding="utf-8")
        paths["source_verification_md"] = out / "01_source_verification.md"

    rr = result.get("readback_reconciliation")
    if rr is not None:
        (out / "02_readback_reconciliation.json").write_text(
            json.dumps(rr, ensure_ascii=False, indent=2, default=_json_default),
            encoding="utf-8")
        paths["readback_json"] = out / "02_readback_reconciliation.json"
        (out / "02_readback_reconciliation.md").write_text(
            render_readback_md(rr), encoding="utf-8")
        paths["readback_md"] = out / "02_readback_reconciliation.md"

    # 总报告
    (out / "restoration_report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8")
    paths["report_json"] = out / "restoration_report.json"
    (out / "restoration_report.md").write_text(render_report_md(result), encoding="utf-8")
    paths["report_md"] = out / "restoration_report.md"
    return paths


def render_source_verification_md(sv: dict[str, Any]) -> str:
    lines = [
        "# 原卷字节核验",
        "",
        f"- 卷宗：`{sv.get('name')}`" + (f"（`{sv.get('path')}`）" if sv.get("path") else ""),
        f"- 字节数：{sv.get('bytes')}",
        f"- SHA-256：`{sv.get('sha256')}`",
        f"- 基准摘要：`{sv.get('expected_sha256') or '未提供（仅记录）'}`",
        f"- 摘要比对：{('一致 ✅' if sv.get('digest_match') else '不一致 ❌') if sv.get('digest_match') is not None else '无基准'}",
        f"- UTF-8 可解码：{'是' if sv.get('utf8_decodable') else '否 ❌'}",
        f"- UTF-8 BOM：{'有' if sv.get('bom_utf8') else '无'}",
        f"- 含 NUL 字节：{'是 ❌' if sv.get('contains_nul') else '否'}",
        f"- 结论：**{sv.get('status')}**（verified={sv.get('verified')}）",
        "",
    ]
    return "\n".join(lines)


def render_readback_md(rr: dict[str, Any]) -> str:
    lines = [
        "# 新表回读对账",
        "",
        f"- 新表：`{rr.get('source')}`",
        f"- 新表 SHA-256：`{rr.get('new_table_sha256')}`",
        f"- 回读行数：{rr.get('rows_read_back')} / 期望 {rr.get('rows_expected')}",
        f"- 结论：**{rr.get('status')}**（reconciled={rr.get('reconciled')}）",
        "",
        "| 检查项 | 结果 | 明细 |",
        "|---|---|---|",
    ]
    for c in rr.get("checks", []):
        detail = json.dumps(c.get("detail"), ensure_ascii=False, default=_json_default)
        lines.append(f"| {c['check']} | {'✅' if c['ok'] else '❌'} | `{detail}` |")
    lines.append("")
    return "\n".join(lines)


def render_report_md(result: dict[str, Any]) -> str:
    c = result.get("counts", {})
    lines = [
        "# 风压测记复原报告",
        "",
        f"状态：**{result.get('status')}**；阻断：{result.get('blocked')}",
        "",
        result.get("summary", ""),
        "",
        "## 计数",
        "",
        f"- 维修单：共 {c.get('orders_total')}，复原 {c.get('orders_restored')}，隔离 {c.get('orders_quarantined')}",
        f"- 测记：复原 {c.get('readings_restored')}，随单隔离 {c.get('readings_in_quarantine')}",
        f"- 风压值统一为 Pa：{c.get('pressure_values')} 条；双写法核对：{c.get('dual_write_checked')} 条",
        "",
        "## 复原后的风压（可追溯）",
        "",
        "| 测记 | 维修单 | 原始读数 | 单位 | 系数→Pa | Pa（完整） | 按原小数位 | 双写核对 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for t in result.get("trace", []):
        if not t.get("converted_pa"):
            continue
        cc = t.get("cross_check")
        cc_txt = ("一致 ✅" if cc and cc.get("matched") else "不一致 ❌") if cc else "—"
        lines.append(
            f"| {t.get('reading_id')} | {t.get('visit_id')} | `{t.get('raw_reading')}` | "
            f"{t.get('raw_unit')} | {t.get('factor_to_pa')} | `{t.get('converted_pa')}` | "
            f"{t.get('pa_preserved')} | {cc_txt} |"
        )
    lines += ["", "## 隔离的整张维修单", ""]
    if not result.get("quarantined_orders"):
        lines.append("无。")
    for q in result.get("quarantined_orders", []):
        lines.append(f"### {q['visit_id']}（{', '.join(q['reason_codes'])}）")
        remark = q.get("patrol_remark")
        if remark is not None:
            lines.append(f"- 巡修备注（逐字）：`{remark}`")
        for iss in q.get("issues", []):
            lines.append(f"- ❌ [{iss['code']}] {iss.get('message')}（测记 {iss.get('reading_id')}）")
        lines.append(f"- 随单隔离测记：{', '.join(map(str, q.get('reading_ids', [])))}")
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 命令行：python pressure_restore.py --old 旧卷 --new 新表 --out-dir 目录
# ---------------------------------------------------------------------------

WORKSPACE_ROOT = Path(__file__).resolve().parents[4] if len(Path(__file__).resolve().parents) > 4 else Path.cwd()
DEFAULT_OLD = WORKSPACE_ROOT / "restoration" / "input" / "old_volume.json"
DEFAULT_NEW = WORKSPACE_ROOT / "restoration" / "input" / "new_table.csv"
DEFAULT_OUT = WORKSPACE_ROOT / "restoration" / "output"


def run_files(*, old_path: str | Path | None = None,
              new_path: str | Path | None = None,
              out_dir: str | Path | None = None,
              expected_sha256: str | None = None,
              abs_tol_pa: float | None = None,
              source_name: str | None = None,
              write: bool = True) -> AttrDict:
    """文件级编排：核验旧卷字节 -> 复原 -> 写新表/报告 -> 回读对账 -> 再出报告。"""
    old_path = Path(old_path) if old_path else DEFAULT_OLD
    new_path = Path(new_path) if new_path else DEFAULT_NEW
    out_dir = Path(out_dir) if out_dir else DEFAULT_OUT

    source_bytes = old_path.read_bytes()
    name = source_name or old_path.name
    # 直接以路径核验：自动读取 <old>.sha256 sidecar，并保留路径/sidecar 信息。
    sidecar_path = old_path.with_name(old_path.name + ".sha256")
    source_verification = verify_source_bytes(
        old_path, expected_sha256, name=name,
        sidecar=sidecar_path if expected_sha256 is None and sidecar_path.exists() else None,
    )
    volume = load_volume(old_path)
    new_records = load_records(new_path) if new_path and Path(new_path).exists() else []

    result = restore_records(
        old_readings=volume["readings"],
        new_readings=new_records,
        visits=volume["visits"],
        organs=volume["organs"],
        source_verification=source_verification,
        source_bytes=source_bytes if source_verification is None else None,
        source_name=name,
        abs_tol_pa=abs_tol_pa,
    )

    if result.get("blocked"):
        if write:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "01_source_verification.json").write_text(
                json.dumps(result["source_verification"], ensure_ascii=False, indent=2,
                           default=_json_default), encoding="utf-8")
            (out_dir / "01_source_verification.md").write_text(
                render_source_verification_md(result["source_verification"]), encoding="utf-8")
            (out_dir / "blocked_report.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2, default=_json_default),
                encoding="utf-8")
        return result

    if write:
        paths = write_reports(result, out_dir)
        reconciliation = reconcile_readback(paths["new_table_csv"], restoration=result)
        write_reports(result, out_dir)  # 再写一次，纳入回读对账结果
        result["output_dir"] = str(out_dir)
        result["report_paths"] = {k: str(v) for k, v in paths.items()}
        if not reconciliation["reconciled"]:
            result["status"] = "reconciliation_failed"
    return result


def build_arg_parser() -> "argparse.ArgumentParser":
    import argparse

    parser = argparse.ArgumentParser(
        prog="pressure_restore",
        description="旧卷风压原文 + 新表读数单位的兼容复原、帕斯卡统一、整单隔离与双向对账",
    )
    parser.add_argument("--old", dest="old_path", default=str(DEFAULT_OLD),
                        help="旧卷文件（organs/visits/readings 的 JSON，或读数 JSON/JSONL/CSV）")
    parser.add_argument("--new", dest="new_path", default=str(DEFAULT_NEW),
                        help="新表文件（单列 pressure_reading/pressure_unit 的 CSV/JSON/JSONL）")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT), help="报告与新表输出目录")
    parser.add_argument("--expected-sha256", default=None,
                        help="旧卷原始字节的期望 SHA-256；也会自动读取 <old>.sha256 sidecar")
    parser.add_argument("--abs-tol", dest="abs_tol", type=float, default=None,
                        help="双写法 Pa 核对的固定绝对容差（默认按两边精度容差）")
    parser.add_argument("--source-name", default=None, help="原卷核验报告里显示的卷宗名")
    parser.add_argument("--quiet", action="store_true", help="只输出结果 JSON 路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        result = run_files(
            old_path=args.old_path,
            new_path=args.new_path,
            out_dir=args.out_dir,
            expected_sha256=args.expected_sha256,
            abs_tol_pa=args.abs_tol,
            source_name=args.source_name,
        )
    except FileNotFoundError as exc:
        print(f"[pressure_restore] 找不到输入文件：{exc}", file=__import__("sys").stderr)
        return 1
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"[pressure_restore] 输入资料无法解析：{exc}", file=__import__("sys").stderr)
        return 1

    if result.get("blocked"):
        sv = result["source_verification"]
        print(f"[阻断] 原卷字节核验未通过：{sv['status']} "
              f"(sha256={sv['sha256']}, expected={sv['expected_sha256']})")
        print(f"证据：{Path(args.out_dir) / '01_source_verification.json'}")
        return 2

    rr = result.get("readback_reconciliation") or {}
    if not args.quiet:
        print(result["summary"])
        print(f"原卷核验：{result['source_verification']['status']} "
              f"sha256={result['source_verification']['sha256']}")
        print(f"回读对账：{rr.get('status')}（{rr.get('rows_read_back')} 行，"
              f"{len(rr.get('checks', []))} 项检查）")
        print(f"报告目录：{args.out_dir}")
    else:
        print(str(Path(args.out_dir) / "restoration_report.json"))
    return 0 if rr.get("reconciled", True) else 4


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
