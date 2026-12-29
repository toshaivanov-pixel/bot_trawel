"""Поддерживаемые страны: названия и соответствующие коды валют ISO 4217."""

COUNTRIES = {
    "россия": "RUB", "китай": "CNY", "италия": "EUR", "франция": "EUR",
    "германия": "EUR", "испания": "EUR", "португалия": "EUR", "греция": "EUR",
    "финляндия": "EUR", "австрия": "EUR", "нидерланды": "EUR",
    "сша": "USD", "великобритания": "GBP", "япония": "JPY", "турция": "TRY",
    "таиланд": "THB", "оаэ": "AED", "казахстан": "KZT", "армения": "AMD",
    "грузия": "GEL", "беларусь": "BYN", "индия": "INR", "египет": "EGP",
    "швейцария": "CHF", "канада": "CAD", "австралия": "AUD", "польша": "PLN",
    "чехия": "CZK", "южная корея": "KRW", "узбекистан": "UZS",
}


def currency_for_country(name: str) -> str:
    try:
        return COUNTRIES[name.strip().casefold().replace("ё", "е")]
    except KeyError as exc:
        raise ValueError("Неизвестная страна. Список: /countries") from exc
