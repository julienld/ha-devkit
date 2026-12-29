"""Two typed functions. Both Home Assistant and ha-mcp use this catalog."""

from typing import Annotated, TypedDict

from .energy import estimate


class Cost(TypedDict):
    kwh: float
    cost_cents: int


class Savings(TypedDict):
    saved_kwh: float
    saved_cents: int


async def async_setup(scope):
    field = scope.tools.field
    Power = Annotated[int, field("Power in watts", minimum=0, maximum=100_000)]
    Minutes = Annotated[int, field("Daily run time", minimum=0, maximum=1440)]
    Days = Annotated[int, field(minimum=1, maximum=366)]
    Rate = Annotated[float, field("Flat rate in cents per kWh", minimum=0, maximum=10_000)]
    hints = dict(read_only=True, idempotent=True, open_world=False)

    @scope.tool(title="Estimate appliance energy", **hints)
    async def devkit_assist_estimate(
        watts: Power, minutes_per_day: Minutes, days: Days, cents_per_kwh: Rate
    ) -> Cost:
        """Estimate appliance consumption in kWh and cost in cents."""
        return estimate(
            watts=watts, minutes_per_day=minutes_per_day, days=days, cents_per_kwh=cents_per_kwh
        )

    @scope.tool(title="Compare appliances", **hints)
    async def devkit_assist_compare(
        watts: Power,
        replacement_watts: Power,
        minutes_per_day: Minutes,
        days: Days,
        cents_per_kwh: Rate,
    ) -> Savings:
        """Compare appliances at equal run times. Negative savings indicate an increase."""
        diff = await devkit_assist_estimate(
            watts - replacement_watts, minutes_per_day, days, cents_per_kwh
        )
        return {"saved_kwh": diff["kwh"], "saved_cents": diff["cost_cents"]}
