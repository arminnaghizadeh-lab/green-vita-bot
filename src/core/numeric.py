from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)

def plain_decimal_string(value, default="0"):
    """Return a finite decimal as non-scientific ASCII text, without rounding."""
    if value is None:
        return default

    raw = str(value).strip().translate(_DIGITS)
    raw = (
        raw.replace(",", "")
           .replace("٬", "")
           .replace("،", "")
           .replace("٫", ".")
           .replace("\u00a0", "")
           .replace(" ", "")
    )

    if not raw:
        return default

    try:
        number = Decimal(raw)
    except (InvalidOperation, ValueError):
        return raw

    if not number.is_finite():
        return default

    if number == 0:
        return "0"

    result = format(number, "f")
    if "." in result:
        result = result.rstrip("0").rstrip(".")

    return result or "0"


def round_rial(value):
    """Round a rial-denominated amount to the nearest 1,000 rial, half-up."""
    try:
        amount = Decimal(plain_decimal_string(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("مبلغ ریالی معتبر نیست.")

    if not amount.is_finite():
        raise ValueError("مبلغ ریالی معتبر نیست.")

    return (
        (amount / Decimal("1000")).quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP,
        ) * Decimal("1000")
    )
