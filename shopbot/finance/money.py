"""Lossless monetary conversion; legacy float values are not accepted silently."""

from decimal import Decimal, InvalidOperation


def rubles_to_cents(value: str | Decimal | int) -> int:
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError("Укажите сумму строкой с точностью до копеек.")
    try:
        amount = Decimal(str(value))
        kopecks = amount * 100
        if not amount.is_finite() or kopecks != kopecks.to_integral_value():
            raise ValueError("Сумма должна быть указана с точностью до копейки.")
        if not 0 <= kopecks < 2**63:
            raise ValueError("Сумма выходит за допустимые пределы.")
        return int(kopecks)
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError("Некорректная денежная сумма.") from exc


def validate_cents(value: int, *, positive: bool = False) -> int:
    if type(value) is not int or value < int(positive) or value >= 2**63:
        raise ValueError("Некорректная сумма в копейках.")
    return value
