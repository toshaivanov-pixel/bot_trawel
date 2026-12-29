"""Получение кросс-курса из USD-котировок exchangerate.host /live."""
import json
from decimal import Decimal, InvalidOperation

import requests


class RateError(Exception):
    """Безопасное сообщение об ошибке внешнего сервиса, без ключа в тексте."""


def get_rate(api_key: str, source: str, target: str) -> Decimal:
    """Вернуть число единиц target за одну единицу source.

    Запрашиваем USD как базу, чтобы не зависеть от доступности смены source
    на выбранном тарифе. Денежные значения JSON сразу читаем как Decimal.
    """
    if source == target:
        return Decimal(1)
    currencies = sorted({source, target} - {"USD"})
    try:
        response = requests.get(
            "https://api.exchangerate.host/live",
            params={"access_key": api_key, "currencies": ",".join(currencies)},
            timeout=10,
        )
        response.raise_for_status()
        data = json.loads(response.text, parse_float=Decimal, parse_int=Decimal)
        if not isinstance(data, dict) or data.get("success") is not True or data.get("source") != "USD":
            raise RateError("Сервис курсов отклонил запрос или вернул неверный ответ. Проверьте ключ и тариф.")
        # В ответе, например, USDRUB — рублей за доллар, USDEUR — евро за
        # доллар. Разделив USDEUR на USDRUB, получаем евро за один рубль.
        # Для самого USD отдельная котировка не нужна: один доллар равен одному.
        quotes = data["quotes"]
        def quote(code: str) -> Decimal:
            value = Decimal(1) if code == "USD" else Decimal(str(quotes["USD" + code]))
            if not value.is_finite() or value <= 0:
                raise ValueError
            return value
        return quote(target) / quote(source)
    except RateError:
        raise
    except (requests.RequestException, ValueError, KeyError, TypeError, InvalidOperation, ZeroDivisionError):
        # Исключения requests могут содержать URL с access_key, поэтому не выводим их.
        raise RateError("Не удалось получить корректный курс. Попробуйте позже.") from None
