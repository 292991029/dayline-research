"""Fixed Huber recipe from the archived alpha core (one optimizer invocation)."""
from datetime import datetime
import importlib.metadata
import platform

import numpy as np
import pandas as pd

from dayline_research.research.alpha.runtime import predict
from dayline_research.research.alpha.features import FEATURES

RECIPE = dict(kind='H', delta=1.35, penalty=.1, method='L-BFGS-B', maxiter=160,
              ftol=1e-10, weights='decision_day_equal', standardization='training_x_y')


def environment():
    return dict(python=platform.python_version(), platform=platform.platform(),
                packages={n:importlib.metadata.version(n) for n in ('numpy','pandas','scipy')})


def fit(frame):
    from scipy.optimize import minimize

    x, y = frame[FEATURES].to_numpy(float), frame.excess_return.to_numpy(float)
    if not len(x) or not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError('训练数据为空或含非有限值')
    w = 1/frame.groupby('date').date.transform('size').to_numpy(float)
    w /= w.sum()
    mean = w @ x
    std = np.sqrt(w @ np.square(x-mean))
    std[std < 1e-8] = 1
    ym = float(w @ y)
    ys = float(np.sqrt(w @ np.square(y-ym)))
    if ys < 1e-8:
        raise ValueError('目标变量恒定')
    z = np.column_stack([np.ones(len(x)), (x-mean)/std])
    target = (y-ym)/ys

    def loss(b):
        residual = z@b-target
        v = np.abs(residual)
        values = np.where(v<=1.35, residual**2/2, 1.35*(v-.675))
        grad = z.T@(w*np.clip(residual,-1.35,1.35))
        grad[1:] += .1*b[1:]
        return float(w@values+.1*np.dot(b[1:],b[1:])/2), grad

    r = minimize(loss,np.zeros(7),jac=True,method='L-BFGS-B',options={'maxiter':160,'ftol':1e-10})
    if not r.success or not np.isfinite(r.x).all():
        raise ValueError(f'固定配方未收敛：{r.message}')
    model = dict(kind='H', features=FEATURES, mean=mean.tolist(), std=std.tolist(), ym=ym, ys=ys,
                 coef=r.x.tolist(), iterations=int(r.nit))
    np.testing.assert_allclose(predict(model,frame), ym+ys*(z@r.x), atol=1e-12, rtol=1e-10)
    return model


def folds(calendar, panel):
    dates = pd.DatetimeIndex(pd.to_datetime(calendar))
    rows = []
    for first, last in [('2024-07-01','2024-12-31'),('2025-01-01','2025-06-30'),
                        ('2025-07-01','2025-12-31'),('2026-01-01','2026-06-30')]:
        idx = int(dates.searchsorted(first))
        end_idx = int(dates.searchsorted(last, side='right'))-1
        planned = dates[idx:max(idx,end_idx-20)]
        cutoff = calendar[idx-1] if idx else None
        anchor = calendar[idx-127] if idx >= 127 else None
        d = dict(id=first, first=first, last=last, anchor_cutoff=anchor, refresh_cutoff=cutoff,
                 account_start=calendar[idx] if idx <= end_idx else None,
                 account_end=calendar[end_idx] if idx <= end_idx else None,
                 eligible_sessions=planned.strftime('%Y-%m-%d').tolist(),
                 boundary_sessions=dates[max(idx,end_idx-20):end_idx+1].strftime('%Y-%m-%d').tolist(),
                 kind='historical_exploration')
        for role, c in [('H_anchor',anchor),('H_refresh',cutoff)]:
            f = training_rows(panel, c)
            d[role] = dict(rows=len(f), days=int(f.date.nunique()),
                           first_decision=str(f.date.min().date()) if len(f) else None,
                           last_decision=str(f.date.max().date()) if len(f) else None,
                           last_label=str(f.label_end.max().date()) if len(f) else None,
                           excluded_rows=len(panel)-len(f))
        rows.append(d)
    return rows


def training_rows(panel, cutoff):
    if not cutoff:
        return panel.iloc[:0]
    c = pd.Timestamp(cutoff)
    return panel.loc[panel.excess_return.notna() & panel.label_end.le(c) &
                     panel.date.lt(panel.entry_date) & panel.entry_date.lt(panel.label_end)].copy()
