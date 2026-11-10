"""Reproducible offline research. Phases enforce selection before final test.

Example: python -B tools/run_experiment.py prepare|fit|test
Dependencies are isolated from the architecture-only application runtime.
"""
from __future__ import annotations

import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'
os.environ['OMP_NUM_THREADS'] = '1'
import argparse
import hashlib
import json
import platform
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))
import numpy as np
import pandas as pd
import scipy
from dayline_research.research.data import read_day, read_names, decrypt_gbbq, apply_actions, fingerprint
from dayline_research.research.model import FEATURES, features, fixed_labels, fit_logistic, predict, probability_metrics, split_mask
from dayline_research.research.execution import simulate

OUT = ROOT/'var/research/longonly_v1'
# BEGIN PATH-REDACTED: TDX_ROOT; see docs/PATH_REDACTION.md
SOURCE = Path('%TDX_ROOT%')
# END PATH-REDACTED: TDX_ROOT


def save(name: str, value):
    (OUT/name).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), 'utf8')


def load(name: str):
    return json.loads((OUT/name).read_text('utf8'))


def config():
    return tomllib.loads((ROOT/'config/experiment_v1.toml').read_text('utf8'))


def day_path(market, code):
    return SOURCE/'vipdoc'/market/'lday'/f'{market}{code}.day'


def prepare(cfg):
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT/'selection.json').exists():
        raise RuntimeError('Experiment is frozen: use a new experiment id/output folder for new source data')
    gbpath = SOURCE/'T0002/hq_cache/gbbq'
    reference = ROOT/'var/research/references/gbbq_reader.py.reference'
    acts = decrypt_gbbq(gbpath, reference)
    acts.to_csv(OUT/'corporate_actions.csv.gz', index=False, compression='gzip')
    benchmark = read_day(day_path('sh', '000001'), 100)
    szbenchmark = read_day(day_path('sz', '399001'), 100)
    calendar = benchmark.index.intersection(szbenchmark.index)
    if len(calendar) != len(benchmark) or len(calendar) != len(szbenchmark):
        raise ValueError('SH and SZ historical calendars differ; inspect before continuing')
    pd.Series(calendar.astype(str)).to_csv(OUT/'calendar.csv', index=False, header=['date'])
    names = {m: read_names(SOURCE, m) for m in ['sh', 'sz']}
    stocks = []
    rejected = []
    for m, prefixes in [('sh', ('600','601','603','605')), ('sz', ('000','001','002','003'))]:
        for p in (SOURCE/'vipdoc'/m/'lday').glob(f'{m}*.day'):
            code = p.stem[2:]
            if not code.startswith(prefixes):
                continue
            # Hash selection uses only identity, not future returns/current liquidity.
            digest = hashlib.sha256((cfg['sample_seed']+m+code).encode()).hexdigest()
            stocks.append((digest, m, code))
    eligible = []
    # Eligibility at train cutoff only. Current local file coverage still has survival bias.
    for digest, m, code in sorted(stocks):
        try:
            raw = read_day(day_path(m, code), 100)
            if (raw.index <= pd.Timestamp('2023-12-31')).sum() < 120:
                rejected.append({'id': m+'.'+code, 'reason': 'under_120_train_bars'})
                continue
            eligible.append((m, code, 'stock', raw))
        except ValueError as exc:
            rejected.append({'id': m+'.'+code, 'reason': str(exc)})
        if len(eligible) >= cfg['stock_sample_size']:
            break
    for code in cfg['etf_codes']:
        m = 'sh' if code.startswith('5') else 'sz'
        p = day_path(m, code)
        if p.exists():
            eligible.append((m, code, 'etf', read_day(p, 1000)))
        else:
            rejected.append({'id': m+'.'+code, 'reason': 'missing_curated_etf'})
    bar_dir = OUT/'bars'
    bar_dir.mkdir(exist_ok=True)
    manifest, universe, quality = [], [], []
    panels = {h: [] for h in cfg['horizons']}
    for m, code, kind, raw in eligible:
        ident = m+'.'+code
        subset = acts[(acts.market == (1 if m == 'sh' else 0)) & (acts.code == code)]
        frame = apply_actions(raw, subset, kind)
        frame.to_csv(bar_dir/f'{ident}.csv.gz', index_label='date', compression='gzip')
        fact = features(frame, benchmark.close)
        fact['date'] = fact.index
        fact['code'], fact['kind'] = ident, kind
        # Signals require current bar liquidity, known at close.
        fact.loc[frame.volume <= 0, FEATURES] = np.nan
        for horizon in cfg['horizons']:
            labels = fixed_labels(frame, calendar, horizon, kind)
            panel = fact.join(labels).reset_index(drop=True)
            panel = panel.dropna(subset=FEATURES + ['net', 'label_end'])
            panels[horizon].append(panel)
        manifest.append(fingerprint(day_path(m, code)))
        universe.append({'id': ident, 'code': code, 'kind': kind, 'name': names[m].get(code),
                         'first': str(raw.index[0].date()), 'last': str(raw.index[-1].date()), 'rows': len(raw)})
        quality.append({'id': ident, 'missing_calendar_bars': len(calendar.difference(raw.index)),
                        'cash_bonus_events': int(((frame.cash_div != 0) | (frame.bonus_ratio != 0)).sum()),
                        'unsupported_events': [str(d.date()) for d in frame.index[frame.unsupported]],
                        'zero_volume': int((raw.volume == 0).sum()),
                        'largest_adjusted_daily_move': float(frame.adj_close.pct_change(fill_method=None).abs().max())})
    for horizon, panel_parts in panels.items():
        pd.concat(panel_parts, ignore_index=True).to_csv(OUT/f'panel_{horizon}.csv.gz', index=False, compression='gzip')
    manifest += [fingerprint(gbpath), fingerprint(reference), fingerprint(day_path('sh','000001')),
                 fingerprint(day_path('sz','399001')), fingerprint(ROOT/'config/experiment_v1.toml')]
    save('manifest.json', {'generated_utc': datetime.now(timezone.utc).isoformat(), 'sources': manifest,
                         'python': platform.python_version(), 'numpy': np.__version__, 'pandas': pd.__version__, 'scipy': scipy.__version__,
                         'calendar_first': str(calendar[0].date()), 'calendar_last': str(calendar[-1].date()),
                         'calendar_sessions': len(calendar), 'gbbq_records': len(acts), 'config': cfg})
    save('universe.json', universe)
    save('data_quality.json', {'assets': quality, 'rejections': rejected})
    from dayline_research.research.data_quality_review import backlog
    print(json.dumps({'data_quality_review':backlog(OUT,ROOT/'docs/data_quality_reviews.json',ROOT/'var/desktop/research.sqlite3')},ensure_ascii=False),flush=True)
    print(json.dumps({'phase':'prepare', 'stocks':sum(x['kind']=='stock' for x in universe),
                      'etfs':sum(x['kind']=='etf' for x in universe), 'last':str(calendar[-1].date()),
                      'unsupported':sum(len(x['unsupported_events']) for x in quality['assets']) if isinstance(quality,dict) else sum(len(x['unsupported_events']) for x in quality)}, ensure_ascii=False), flush=True)


def read_panel(horizon):
    return pd.read_csv(OUT/f'panel_{horizon}.csv.gz', dtype={'code':str}, parse_dates=['date','label_end','entry_date'])


def get_bars(kind):
    universe = [x for x in load('universe.json') if x['kind'] == kind]
    return {x['id']: pd.read_csv(OUT/'bars'/f"{x['id']}.csv.gz", index_col='date', parse_dates=['date']) for x in universe}


def get_calendar():
    return pd.DatetimeIndex(pd.read_csv(OUT/'calendar.csv', parse_dates=['date']).date)


def get_signals(bars, model):
    """Causal feature rows independent of future label availability."""
    benchmark = read_day(day_path('sh','000001'),100).close
    facts = []
    for code, frame in bars.items():
        f = features(frame,benchmark)
        f.loc[frame.volume<=0,FEATURES]=np.nan
        f['date'],f['code'] = f.index,code
        facts.append(f.dropna(subset=FEATURES).reset_index(drop=True))
    signals = pd.concat(facts,ignore_index=True)
    signals['probability'] = predict(model,signals[FEATURES].to_numpy())
    return signals


def source_guard():
    for rec in load('manifest.json')['sources']:
        if fingerprint(Path(rec['path'])) != rec:
            raise RuntimeError(f"Source changed after preparation: {rec['path']}")


def fit(cfg):
    if (OUT/'selection.json').exists():
        raise RuntimeError('Selection already frozen; do not tune after reading test')
    source_guard()
    calendar = get_calendar()
    models, candidates, comparisons, selections = {}, [], [], {}
    for kind in ['stock','etf']:
        bars = get_bars(kind)
        for horizon in cfg['horizons']:
            panel = read_panel(horizon)
            panel = panel[panel.kind == kind]
            train = panel[split_mask(panel, '1900-01-01', '2023-12-31')]
            val = panel[split_mask(panel, '2024-01-01', '2024-12-31')]
            best = None
            for penalty in cfg['l2_penalties']:
                model = fit_logistic(train[FEATURES].to_numpy(), (train.net>0).to_numpy(float), penalty)
                prob = predict(model, val[FEATURES].to_numpy())
                metrics = probability_metrics(val.net>0, prob)
                comparisons.append({'kind':kind,'horizon':horizon,'penalty':penalty,'train_n':len(train),'validation':metrics})
                if best is None or metrics['brier'] < best[0]:
                    best = (metrics['brier'], model, prob)
            _, model, prob = best
            models[f'{kind}_{horizon}'] = model
            val = val.copy()
            val['probability'] = prob
            # Signals are independent of future label availability.
            signals = get_signals(bars, model)
            for threshold in cfg['probability_thresholds']:
                result = simulate(bars, signals, calendar, '2024-01-01','2024-12-31', horizon, kind, cfg, threshold)
                metrics = result['metrics']
                objective = metrics['annualized_return'] + .5*metrics['max_drawdown']
                candidates.append({'kind':kind,'horizon':horizon,'threshold':threshold,'penalty':model['penalty'],
                                   'objective':objective, 'eligible':metrics['trades']>=20, 'metrics':metrics})
            print(f'fit {kind} H={horizon}, validation_n={len(val)}', flush=True)
        viable = [c for c in candidates if c['kind']==kind and c['eligible']]
        chosen = max(viable or [c for c in candidates if c['kind']==kind], key=lambda c:c['objective'])
        selections[kind] = chosen
    save('validation_models.json', models)
    save('validation_probability_metrics.json', comparisons)
    save('validation_candidates.json', candidates)
    # Write before any final-test read or computation.
    save('selection.json', {'frozen_utc':datetime.now(timezone.utc).isoformat(),
         'rule':'minimum validation Brier for L2 per horizon; then max annualized return + 0.5*drawdown, >=20 closed trades; cash comparator zero',
         'choices':selections, 'test_start':'2025-01-01', 'test_end':str(calendar[-1].date()),
         'industry_weight':0, 'status':'technical_reference_pending_final_test'})
    print(json.dumps(selections, ensure_ascii=False), flush=True)


def test(cfg):
    source_guard()
    selection = load('selection.json')
    if (OUT/'test_results.json').exists():
        raise RuntimeError('Final test already evaluated; inspect existing results instead of retuning')
    calendar = get_calendar()
    end = str(calendar[-1].date())
    results, fitted = {}, {}
    for kind, choice in selection['choices'].items():
        h = choice['horizon']
        panel = read_panel(h)
        panel = panel[panel.kind==kind]
        train = panel[split_mask(panel,'1900-01-01','2024-12-31')]
        test_panel = panel[split_mask(panel,'2025-01-01',end)].copy()
        model = fit_logistic(train[FEATURES].to_numpy(),(train.net>0).to_numpy(float),choice['penalty'])
        fitted[kind] = model
        test_panel['probability'] = predict(model,test_panel[FEATURES].to_numpy())
        prob_metrics = probability_metrics(test_panel.net>0,test_panel.probability)
        prior = float((train.net>0).mean())
        base_metrics = probability_metrics(test_panel.net>0,np.repeat(prior,len(test_panel)))
        # Trading signals must not depend on whether future target label exists.
        # Rebuild features for every available date, including late/missing labels.
        bars = get_bars(kind)
        benchmark = read_day(day_path('sh','000001'),100).close
        facts = []
        for code, frame in bars.items():
            f = features(frame,benchmark)
            f.loc[frame.volume<=0,FEATURES]=np.nan
            f['date'],f['code'] = f.index,code
            facts.append(f.dropna(subset=FEATURES).reset_index(drop=True))
        signals = pd.concat(facts,ignore_index=True)
        signals['probability'] = predict(model,signals[FEATURES].to_numpy())
        signals[(signals.date>=pd.Timestamp('2025-01-01'))].to_csv(OUT/f'{kind}_test_predictions.csv.gz',index=False,compression='gzip')
        portfolios = {}
        for name, mode, horizon, stress in [('ml','ml',h,1.),('ml_cost_stress','ml',h,3.),('trend20','trend',20,1.),('passive20','passive',20,1.)]:
            result = simulate(bars,signals,calendar,'2025-01-01',end,horizon,kind,cfg,choice['threshold'],mode,stress)
            save(f'{kind}_{name}_ledger.json',result)
            portfolios[name] = result['metrics']
        # Non-overlapping decision-date panels reduce exaggerated sample-size claims.
        date_positions = {d:i for i,d in enumerate(calendar)}
        sparse = test_panel[test_panel.date.map(date_positions).mod(h)==0]
        # Monthly blocks of selected fixed-horizon outcomes, descriptive bootstrap.
        selected = sparse[sparse.probability>=choice['threshold']]
        by_month = selected.groupby(selected.date.dt.to_period('M')).net.mean()
        rng = np.random.default_rng(20261029)
        ci = None
        if len(by_month)>=6:
            boot = rng.choice(by_month.to_numpy(),size=(2000,len(by_month)),replace=True).mean(axis=1)
            ci = np.quantile(boot,[.025,.975]).tolist()
        results[kind]={'choice':choice,'probability':prob_metrics,'constant_probability':base_metrics,
                       'sparse_probability':probability_metrics(sparse.net>0,sparse.probability),
                       'selected_sparse_n':len(selected),'selected_sparse_mean_net':float(selected.net.mean()) if len(selected) else None,
                       'monthly_block_mean_net_95pct':ci,'portfolios':portfolios,
                       'fit_n':len(train),'fit_last_label':str(train.label_end.max().date())}
        print(json.dumps({'kind':kind,'probability':prob_metrics,'portfolios':portfolios},ensure_ascii=False),flush=True)
    save('final_models.json',fitted)
    save('test_results.json',results)
    code_files = [ROOT/'tools/run_experiment.py']+sorted((ROOT/'src/dayline_research/research').glob('*.py'))
    save('code_fingerprints.json',[fingerprint(p) for p in code_files])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('phase',choices=['prepare','fit','test'])
    args = parser.parse_args()
    from dayline_research.research.task_lock import research_lock
    with research_lock(ROOT,'experiment_'+args.phase):
        from dayline_research.research.data_quality_review import backlog
        print(json.dumps({'data_quality_review':backlog(OUT,ROOT/'docs/data_quality_reviews.json',ROOT/'var/desktop/research.sqlite3')},ensure_ascii=False),flush=True)
        globals()[args.phase](config())
