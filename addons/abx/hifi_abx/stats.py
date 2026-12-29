"""Exact one-sided binomial test for an ABX score."""

from math import comb

ALPHA = 0.05


def guess_probability(correct: int, trials: int) -> float:
    """Chance of scoring at least this well by guessing every answer."""
    if not 0 <= correct <= trials:
        raise ValueError("score out of range")
    return sum(comb(trials, k) for k in range(correct, trials + 1)) / 2**trials


def needed(trials: int) -> int:
    """Lowest score that guessing reaches less than 5% of the time."""
    return next(k for k in range(trials + 1) if guess_probability(k, trials) <= ALPHA)
