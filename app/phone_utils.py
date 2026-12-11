import re


def normalize_phone(raw: str) -> str:
    trimmed = raw.strip()
    has_plus = trimmed.startswith("+")
    digits = re.sub(r"\D", "", trimmed)
    if not digits:
        return ""
    if has_plus:
        return f"+{digits}"
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        return f"+91{digits}"
    if len(digits) == 12 and digits.startswith("91"):
        return f"+{digits}"
    return f"+{digits}"


def is_valid_phone(raw: str) -> bool:
    normalized = normalize_phone(raw)
    digits = re.sub(r"\D", "", normalized)
    return 10 <= len(digits) <= 15


def to_exotel_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", normalize_phone(phone))
    if digits.startswith("91") and len(digits) == 12:
        return f"0{digits[2:]}"
    return digits


def to_plivo_phone(phone: str) -> str:
    return normalize_phone(phone).lstrip("+")
