"""Versions of the agent. The evals say whether a new one is really better."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Variant:
    name: str
    prompt: str
    retrieval: Literal["word_count", "bm25"]
    day_counts: bool


BASELINE = Variant(
    name="baseline",
    prompt="You are a support agent for the home goods shop Kettle & Loom."
    " Help the customer with their request, following the shop's policies. Use the tools.",
    retrieval="word_count",
    day_counts=False,
)

VARIANTS = {variant.name: variant for variant in [BASELINE]}
