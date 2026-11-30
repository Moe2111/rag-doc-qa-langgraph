"""Evals: the golden set run in-process against live models (ARCHITECTURE.md, "Evals").

Nothing here runs in pytest except the pure parts: loading the golden set,
scoring, and the runner with memory adapters. A real run spends credit.
"""
