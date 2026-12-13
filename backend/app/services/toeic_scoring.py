"""Heuristic TOEIC Reading scaled score estimator (5 - 495) with confidence interval.

Note: Official ETS TOEIC scores use proprietary Item Response Theory (IRT) equating
tables per test form. This module provides a transparent piecewise heuristic estimate
together with a sample-size-aware uncertainty margin (wider for short quizzes, narrower
for 100-question Full Reading Tests).
"""

from __future__ import annotations

import math
from typing import Any

# Piecewise heuristic conversion curve: (accuracy_percent, estimated_reading_score)
_READING_SCORE_CURVE: tuple[tuple[float, int], ...] = (
    (0.0, 5),
    (10.0, 15),
    (20.0, 45),
    (30.0, 95),
    (40.0, 155),
    (50.0, 215),
    (60.0, 275),
    (70.0, 335),
    (80.0, 395),
    (85.0, 425),
    (90.0, 455),
    (95.0, 480),
    (98.0, 495),
    (100.0, 495),
)


def _round_to_nearest_5(value: float) -> int:
    rounded = int(round(value / 5.0) * 5)
    return max(5, min(495, rounded))


def estimate_reading_score_from_accuracy(accuracy_percent: float) -> int:
    """Convert accuracy percentage (0..100) into a heuristic TOEIC Reading score (5..495)."""
    pct = max(0.0, min(100.0, float(accuracy_percent)))

    for idx in range(len(_READING_SCORE_CURVE) - 1):
        x0, y0 = _READING_SCORE_CURVE[idx]
        x1, y1 = _READING_SCORE_CURVE[idx + 1]
        if x0 <= pct <= x1:
            if x1 == x0:
                return _round_to_nearest_5(float(y1))
            ratio = (pct - x0) / (x1 - x0)
            interpolated = y0 + ratio * (y1 - y0)
            return _round_to_nearest_5(interpolated)

    return 495


def _estimate_margin_of_error(total_questions: int) -> int:
    """Compute a conservative score uncertainty margin (+/- points, multiple of 5)."""
    if total_questions <= 0:
        return 100
    # ~1.5 standard errors of a binomial proportion mapped to the 490-point scale,
    # floored at +/-20 for 100-question Full Tests to reflect form-equating variance.
    raw_margin = 1.5 * math.sqrt(0.25 / total_questions) * 490.0
    margin = max(20, int(round(raw_margin / 5.0) * 5))
    return min(100, margin)


def reading_cefr_band(reading_score: int) -> tuple[str, str]:
    """Return (cefr_level, Vietnamese band description) for a TOEIC Reading score."""
    if reading_score >= 455:
        return "C1", "Cao cấp (C1)"
    if reading_score >= 385:
        return "B2", "Khá (B2)"
    if reading_score >= 275:
        return "B1", "Trung cấp (B1)"
    if reading_score >= 115:
        return "A2", "Sơ cấp (A2)"
    return "A1", "Nền tảng (A1)"


def estimate_toeic_reading_score(
    correct_count: int,
    total_questions: int,
) -> dict[str, Any]:
    """Estimate heuristic TOEIC Reading score (5..495), confidence interval, and CEFR band."""
    if total_questions <= 0:
        return {
            "estimated_reading_score": 5,
            "score_min": 5,
            "score_max": 105,
            "margin_of_error": 100,
            "score_range_label": "5–105",
            "max_reading_score": 495,
            "accuracy_percent": 0.0,
            "cefr_level": "A1",
            "band_label": "Nền tảng (A1)",
            "is_full_test_calibration": False,
        }

    clamped_correct = max(0, min(correct_count, total_questions))
    accuracy = round(clamped_correct / total_questions * 100.0, 2)
    score = estimate_reading_score_from_accuracy(accuracy)
    margin = _estimate_margin_of_error(total_questions)
    score_min = max(5, score - margin)
    score_max = min(495, score + margin)
    cefr, band = reading_cefr_band(score)

    return {
        "estimated_reading_score": score,
        "score_min": score_min,
        "score_max": score_max,
        "margin_of_error": margin,
        "score_range_label": f"{score_min}–{score_max}",
        "max_reading_score": 495,
        "accuracy_percent": accuracy,
        "cefr_level": cefr,
        "band_label": band,
        "is_full_test_calibration": total_questions >= 100,
    }
