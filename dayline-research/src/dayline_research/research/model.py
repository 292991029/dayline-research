"""Small auditable logistic model, train-only scaling, chronological labels."""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit
from scipy.stats import rankdata

FEATURES = ['r5', 'r20', 'r60', 'ma20_gap', 'ma20_ma60', 'slope20',
            'volatility20', 'atr14', 'volume_ratio', 'range20', 'market20']


def features(frame: pd.DataFrame, benchmark: pd.Series) -> pd.DataFrame:
    # A rolling window never crosses an unsupported corporate-action reset.
    results = []
    for _, part in frame.groupby('segment', sort=False):
        c, h, low = part.adj_close, part.adj_high, part.adj_low
        ret = c.pct_change(fill_method=None)
        ma20, ma60 = c.rolling(20).mean(), c.rolling(60).mean()
        tr = pd.concat([h-low, (h-c.shift()).abs(), (low-c.shift()).abs()], axis=1).max(axis=1)
        f = pd.DataFrame(index=part.index)
        for n in [5, 20, 60]:
            f[f'r{n}'] = c.pct_change(n, fill_method=None)
        f['ma20_gap'] = c / ma20 - 1
        f['ma20_ma60'] = ma20 / ma60 - 1
        f['slope20'] = ma20 / ma20.shift(5) - 1
        f['volatility20'] = ret.rolling(20).std()
        f['atr14'] = tr.rolling(14).mean() / c
        f['volume_ratio'] = part.volume / part.volume.shift().rolling(20).mean() - 1
        bottom, top = low.shift().rolling(20).min(), h.shift().rolling(20).max()
        f['range20'] = (c-bottom)/(top-bottom)
        f['market20'] = benchmark.pct_change(20, fill_method=None).reindex(part.index)
        results.append(f)
    return pd.concat(results).sort_index().replace([np.inf, -np.inf], np.nan)


def fixed_labels(frame: pd.DataFrame, calendar: pd.DatetimeIndex, horizon: int,
                 kind: str) -> pd.DataFrame:
    """Scheduled next-open to open H sessions later; no hindsight exit search.

    Missing exact entry/exit remains unknown. Labels are economic price-index
    proxies; the event ledger is evaluated separately for executable portfolios.
    """
    a = frame.reindex(calendar)
    entry = a.adj_open.shift(-1)
    exit_price = a.adj_open.shift(-(horizon+1))
    gross = exit_price / entry - 1
    dates = pd.Series(calendar, index=calendar)
    # Approximate proportional reference cost, not the full trade ledger cost.
    tax = pd.Series(np.where(calendar < pd.Timestamp('2023-08-28'), .001, .0005), index=calendar).shift(-(horizon+1)) if kind == 'stock' else 0
    cost = .0006 + .001 + (.00002 if kind == 'stock' else 0) + tax
    unsupported = a.unsupported.eq(True).astype(int)
    forward_bad = sum(unsupported.shift(-j).fillna(0) for j in range(1, horizon+2)) > 0
    net = gross - cost
    net[forward_bad] = np.nan
    return pd.DataFrame({'net': net, 'gross': gross, 'label_end': dates.shift(-(horizon+1)),
                         'entry_date': dates.shift(-1), 'unsupported_label': forward_bad})


def split_mask(frame: pd.DataFrame, start: str, end: str) -> pd.Series:
    # Purge by realized label_end, not by feature date alone.
    return (frame.date >= pd.Timestamp(start)) & (frame.date <= pd.Timestamp(end)) & (frame.label_end <= pd.Timestamp(end))


def fit_logistic(x: np.ndarray, y: np.ndarray, penalty: float) -> dict:
    mean, std = x.mean(axis=0), x.std(axis=0)
    std[std < 1e-8] = 1.0
    z = np.clip((x-mean)/std, -8, 8)
    z = np.column_stack([np.ones(len(z)), z])
    def loss(w):
        scores = z @ w
        val = np.mean(np.logaddexp(0, scores) - y*scores) + penalty*np.dot(w[1:], w[1:])/2
        grad = z.T @ (expit(scores)-y)/len(y)
        grad[1:] += penalty*w[1:]
        return val, grad
    res = minimize(loss, np.zeros(z.shape[1]), jac=True, method='L-BFGS-B', options={'maxiter': 160, 'ftol': 1e-10})
    if not res.success:
        raise RuntimeError(f'Logistic optimization failed: {res.message}')
    return {'mean': mean.tolist(), 'std': std.tolist(), 'weights': res.x.tolist(),
            'penalty': penalty, 'iterations': int(res.nit), 'feature_names': FEATURES}


def predict(model: dict, x: np.ndarray) -> np.ndarray:
    z = np.clip((x - np.array(model['mean']))/np.array(model['std']), -8, 8)
    return expit(model['weights'][0] + z @ np.array(model['weights'][1:]))


def probability_metrics(y, prob) -> dict:
    y, p = np.asarray(y, dtype=int), np.asarray(prob, dtype=float)
    if not len(y):
        return {'n': 0}
    positive, negative = int(y.sum()), int((1-y).sum())
    pred = p >= .5
    auc = ((rankdata(p)[y == 1].sum() - positive*(positive+1)/2) / (positive*negative)) if positive and negative else None
    return {'n': len(y), 'positive_rate': float(y.mean()), 'accuracy': float((pred == y).mean()),
            'balanced_accuracy': float(((pred[y == 1]).mean() + (~pred[y == 0]).mean())/2) if positive and negative else None,
            'brier': float(np.mean((p-y)**2)), 'auc': float(auc) if auc is not None else None,
            'log_loss': float(-np.mean(y*np.log(np.clip(p,1e-9,1))+(1-y)*np.log(np.clip(1-p,1e-9,1))))}
