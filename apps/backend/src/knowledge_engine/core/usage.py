from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TokenUsage:
    prompt_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class ProviderResult[T]:
    value: T
    usage: TokenUsage | None
