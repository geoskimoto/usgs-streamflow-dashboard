"""NSE and KGE, copied verbatim from resid-cast's ``evaluation/metrics.py``.

That file is the project-wide definition; do not edit the maths here. It is a
copy rather than an import because the deployed dashboard runs under another
user than the resid-cast checkout. tests/test_verification_nse_scatter.py fails
if the two drift apart.
"""

import numpy as np


def nse(observed: np.ndarray, predicted: np.ndarray) -> float:
    """Nash-Sutcliffe Efficiency (Nash & Sutcliffe, 1970).

    NSE = 1   → perfect forecast
    NSE = 0   → model equals observed mean (no better than climatology)
    NSE < 0   → worse than the observed mean

    The denominator is the total variance of the observed series.  If all
    observations are identical (denom == 0), NSE is undefined → NaN.
    """
    obs  = np.asarray(observed,  dtype=float)
    pred = np.asarray(predicted, dtype=float)
    denom = np.sum((obs - obs.mean()) ** 2)
    if denom == 0:
        return np.nan
    return float(1.0 - np.sum((obs - pred) ** 2) / denom)


def kge(observed: np.ndarray, predicted: np.ndarray) -> float:
    """Kling-Gupta Efficiency (Gupta et al., 2009).

    KGE = 1   → perfect forecast
    KGE decomposes into three components, penalising failures in each independently:
      r : Pearson correlation      → timing / phasing errors
      α : variability ratio (σp/σo) → over/under-dispersion
      β : bias ratio (μp/μo)       → systematic over/under-estimation

    Degenerate inputs (zero variance or zero mean) return NaN rather than raising.
    """
    obs  = np.asarray(observed,  dtype=float)
    pred = np.asarray(predicted, dtype=float)

    if obs.std() == 0 or pred.std() == 0 or obs.mean() == 0:
        return np.nan

    r     = np.corrcoef(obs, pred)[0, 1]
    alpha = pred.std()  / obs.std()    # variability ratio
    beta  = pred.mean() / obs.mean()   # bias ratio
    return float(1.0 - np.sqrt((r - 1) ** 2 + (alpha - 1) ** 2 + (beta - 1) ** 2))
