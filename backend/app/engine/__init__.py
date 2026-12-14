"""Deterministic planning engine: pure functions, no I/O, no clock, no randomness (except the seeded
synthetic data generator). Bump ENGINE_VERSION whenever a formula or default changes; it is part of the
plan cache key."""

ENGINE_VERSION = "0.1.0"

__all__ = ["ENGINE_VERSION"]
