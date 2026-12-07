"""Bias-corrected failure prevalence for a monitoring period."""

from __future__ import annotations

from typing import Any, Sequence


def corrected_mode_prevalence(
    sample_preds: Sequence[int],
    test_labels: Sequence[int],
    test_preds: Sequence[int],
    confidence: float = 0.95,
    bootstrap_iterations: int = 20000,
    seed: int | None = 7,
) -> dict[str, Any]:
    """Bias-corrected live prevalence for one mode from sampled verdicts.

    The contract, precisely:

      1. ``raw`` is the uncorrected flag rate: ``mean(sample_preds)``.
      2. Compute the frozen judge's failure sensitivity and pass specificity
         from ``test_labels`` and ``test_preds``. Both use the monitoring
         convention that 1 means a failure is present. Failure sensitivity is
         the flagged fraction of human-labeled failures. Pass specificity is
         the unflagged fraction of human-labeled passes.
      3. Compute the Rogan-Gladen point estimate, then resample the held-out
         records and sampled predictions to obtain a percentile-bootstrap
         interval. Use a seeded NumPy generator so the committed result is
         reproducible.
      4. Resample the monitoring predictions and the paired held-out records
         independently with replacement. Keep their original sample sizes.
         Discard a draw if the correction cannot be computed. Clamp each
         retained estimate to [0, 1], then take the percentile interval.
         Raise ``ValueError`` if no replicate is valid.

    Args:
        sample_preds: the judge's 0/1 verdicts over the UNIFORM BASE sample
            only (never the risk strata; they are biased toward failure by
            design).
        test_labels: human labels for the frozen Homework 5 judge's test
            split.
        test_preds: the frozen judge's predictions on that test split.
        confidence: interval confidence level.
        bootstrap_iterations: number of percentile-bootstrap replicates.
        seed: numpy seed for a reproducible interval; None leaves the RNG
            untouched.

    Returns:
        {"raw", "corrected", "ci_low", "ci_high", "confidence",
         "failure_sensitivity", "pass_specificity", "n_sample"}
        with "corrected" clamped to [0, 1] and rates rounded to 4 places.

    Raises:
        ValueError: if an input is empty, the held-out inputs have different
            lengths, a value is not 0 or 1, a class is absent, the judge is
            missing a usable correction, or no bootstrap replicate is valid.
    """
    import numpy as np

    sample_preds = list(sample_preds)
    test_labels = list(test_labels)
    test_preds = list(test_preds)

    if not sample_preds:
        raise ValueError("sample_preds is empty")
    if not test_labels:
        raise ValueError("test_labels is empty")
    if len(test_labels) != len(test_preds):
        raise ValueError("test_labels and test_preds must have the same length")
    for v in sample_preds + test_labels + test_preds:
        if v not in (0, 1):
            raise ValueError(f"all values must be 0 or 1, got {v!r}")
    if not any(l == 1 for l in test_labels):
        raise ValueError("no failures in test labels — cannot compute sensitivity")
    if not any(l == 0 for l in test_labels):
        raise ValueError("no passes in test labels — cannot compute specificity")

    def _se_sp(labels: list[int], preds: list[int]) -> tuple[float, float] | None:
        """Return (failure_sensitivity, pass_specificity) or None if a class is absent."""
        failures = [(l, p) for l, p in zip(labels, preds) if l == 1]
        passes = [(l, p) for l, p in zip(labels, preds) if l == 0]
        if not failures or not passes:
            return None
        se = sum(p == 1 for _, p in failures) / len(failures)
        sp = sum(p == 0 for _, p in passes) / len(passes)
        return se, sp

    def _rogan_gladen(q: float, se: float, sp: float) -> float | None:
        denom = se + sp - 1.0
        if denom <= 0:
            return None
        return (q + sp - 1.0) / denom

    result = _se_sp(test_labels, test_preds)
    if result is None:
        raise ValueError("a class is absent from the test data")
    se, sp = result

    raw = sum(sample_preds) / len(sample_preds)
    corrected = _rogan_gladen(raw, se, sp)
    if corrected is None:
        raise ValueError("judge correction cannot be computed: se + sp <= 1")
    corrected = max(0.0, min(1.0, corrected))

    # Percentile bootstrap: resample predictions and test data independently.
    rng = np.random.default_rng(seed)
    sample_arr = np.array(sample_preds, dtype=np.int8)
    labels_arr = np.array(test_labels, dtype=np.int8)
    preds_arr = np.array(test_preds, dtype=np.int8)

    boot_estimates: list[float] = []
    for _ in range(bootstrap_iterations):
        boot_sample = rng.choice(sample_arr, size=len(sample_arr), replace=True)
        idx = rng.integers(0, len(labels_arr), size=len(labels_arr))
        boot_labels = labels_arr[idx].tolist()
        boot_preds = preds_arr[idx].tolist()

        q_boot = float(boot_sample.mean())
        pair = _se_sp(boot_labels, boot_preds)
        if pair is None:
            continue
        est = _rogan_gladen(q_boot, pair[0], pair[1])
        if est is None:
            continue
        boot_estimates.append(max(0.0, min(1.0, est)))

    if not boot_estimates:
        raise ValueError("no valid bootstrap replicate")

    alpha = 1.0 - confidence
    arr = np.array(boot_estimates)
    ci_low = float(np.percentile(arr, 100 * alpha / 2))
    ci_high = float(np.percentile(arr, 100 * (1 - alpha / 2)))

    return {
        "raw": round(raw, 4),
        "corrected": round(corrected, 4),
        "ci_low": round(ci_low, 4),
        "ci_high": round(ci_high, 4),
        "confidence": confidence,
        "failure_sensitivity": round(se, 4),
        "pass_specificity": round(sp, 4),
        "n_sample": len(sample_preds),
    }
