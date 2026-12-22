"""Structured textual critique flowing through `Blamer`, `pullback`, and `rewrite`."""

from __future__ import annotations

from pydantic import BaseModel, Field


class TextualGradient(BaseModel):
    """Structured critique flowing through `pullback()`.

    `severity == 0.0` is the null-gradient sentinel ("no update needed").
    """

    message: str
    by_field: dict[str, str] = Field(default_factory=dict)
    severity: float = 1.0
    target_paths: list[str] = Field(default_factory=list)

    @classmethod
    def null_gradient(cls) -> TextualGradient:
        return cls(message="", severity=0.0)


__all__ = ["TextualGradient"]
