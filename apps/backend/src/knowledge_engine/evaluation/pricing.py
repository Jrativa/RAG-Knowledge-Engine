from decimal import Decimal
from typing import Annotated, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from knowledge_engine.core.usage import TokenUsage

type Rate = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=6)]


class EvaluationPricing(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KE_EVALUATION_", env_ignore_empty=True
    )

    pricing_revision: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    generation_input_usd_per_million: Rate | None = None
    generation_output_usd_per_million: Rate | None = None
    rewrite_input_usd_per_million: Rate | None = None
    rewrite_output_usd_per_million: Rate | None = None

    @model_validator(mode="after")
    def validate_rates(self) -> Self:
        for left, right in (
            (
                self.generation_input_usd_per_million,
                self.generation_output_usd_per_million,
            ),
            (self.rewrite_input_usd_per_million, self.rewrite_output_usd_per_million),
        ):
            if (left is None) != (right is None) or (
                left is not None and self.pricing_revision is None
            ):
                raise ValueError("Set both stage rates and the pricing revision")
        return self


def estimate(
    usage: TokenUsage | None, input_rate: Rate | None, output_rate: Rate | None
) -> str | None:
    if usage is None or input_rate is None or output_rate is None:
        return None
    cost = (
        input_rate * usage.prompt_tokens + output_rate * usage.output_tokens
    ) / 1_000_000
    return format(cost, "f")
