"""Объяснимая проверка синтетических параметров без оценки вероятности."""
from decimal import Decimal, InvalidOperation

RULES_VERSION = "range-v1"
OK = "В диапазоне"
DEVIATION = "Отклонение"
UNKNOWN = "Недостаточно данных"


def number(value):
    """Возвращает конечное десятичное число или None, если значение непригодно для сравнения."""
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def compare(value, ranges, unit):
    """Возвращает статус и причину сравнения с единственным включительным диапазоном."""
    if len(ranges) != 1:
        return UNKNOWN, "Нет однозначного диапазона"
    low, high = map(number, ranges[0])
    if low is None or high is None or low > high:
        return UNKNOWN, "Некорректные границы"
    if not unit:
        return UNKNOWN, "Неизвестная единица измерения"
    actual = number(value)
    if actual is None:
        return UNKNOWN, "Нет достоверного числового измерения"
    if actual < low or actual > high:
        return DEVIATION, "Значение вне включительного диапазона"
    return OK, "Включительные границы соблюдены"
