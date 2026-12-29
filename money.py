"""Единые правила ввода и округления денежных сумм."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("1000000000000")


def amount(text: str) -> Decimal:
    try:
        value = Decimal(text.strip().replace(",", "."))
        if not value.is_finite() or value <= 0 or value > MAX_AMOUNT:
            raise ValueError
        # Не округляем ввод незаметно: пользователь должен видеть точную сумму.
        if value.as_tuple().exponent < -2:
            raise ValueError
        return value.quantize(CENT)
    except (InvalidOperation, ValueError):
        raise ValueError("Введите положительную сумму до 1 000 000 000 000, не более двух знаков после запятой.") from None


def rounded(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)
