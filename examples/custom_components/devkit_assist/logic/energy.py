"""Round only when presenting results. Power differences may be negative."""

from decimal import ROUND_HALF_UP, Decimal

KWH_PLACES = 3


def estimate(*, watts, minutes_per_day, days, cents_per_kwh):
    kwh = Decimal(watts * minutes_per_day * days) / 60_000
    cents = kwh * Decimal(str(cents_per_kwh))
    return {
        "kwh": float(kwh.quantize(Decimal(1).scaleb(-KWH_PLACES), rounding=ROUND_HALF_UP)),
        "cost_cents": int(cents.to_integral_value(rounding=ROUND_HALF_UP)),
    }
