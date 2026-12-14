"""ABC (value), XYZ (variability) and Syntetos-Boylan demand classes."""

from __future__ import annotations

import numpy as np

ADI_CUTOFF = 1.32
CV2_CUTOFF = 0.49


def abc_classes(revenue: np.ndarray, a_share: float = 0.80, b_share: float = 0.95) -> list[str]:
    """Class by cumulative revenue share *before* the item, so the top item is always A.

    Items with zero revenue are C. Ties keep input order (stable sort), which keeps results deterministic.
    """
    n = len(revenue)
    total = float(revenue.sum())
    classes = ["C"] * n
    if total <= 0:
        return classes
    order = np.argsort(-revenue, kind="stable")
    cumulative_before = 0.0
    for idx in order:
        value = float(revenue[idx])
        if value <= 0:
            break
        share_before = cumulative_before / total
        classes[idx] = "A" if share_before < a_share else ("B" if share_before < b_share else "C")
        cumulative_before += value
    return classes


def xyz_class(y: np.ndarray) -> str:
    """Coefficient of variation of weekly demand: X < 0.5 <= Y < 1.0 <= Z."""
    mean = float(y.mean()) if len(y) else 0.0
    if mean <= 0:
        return "Z"
    cv = float(y.std()) / mean
    return "X" if cv < 0.5 else ("Y" if cv < 1.0 else "Z")


def demand_class(y: np.ndarray) -> str:
    """Syntetos, Boylan & Croston (2005) quadrants using ADI and CV^2 of non-zero demand sizes."""
    nonzero = y[y > 0]
    if len(nonzero) == 0:
        return "none"
    first = int(np.argmax(y > 0))
    span = len(y) - first
    adi = span / len(nonzero)
    mean = float(nonzero.mean())
    cv2 = float((nonzero.std() / mean) ** 2) if len(nonzero) > 1 and mean > 0 else 0.0
    if adi < ADI_CUTOFF:
        return "smooth" if cv2 < CV2_CUTOFF else "erratic"
    return "intermittent" if cv2 < CV2_CUTOFF else "lumpy"
