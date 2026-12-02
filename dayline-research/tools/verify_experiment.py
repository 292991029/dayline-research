"""Audit frozen results without refitting or selecting any parameter."""
import json
from pathlib import Path
import run_experiment as experiment
from dayline_research.research.execution import simulate


def main():
    experiment.source_guard()
    cfg=experiment.config()
    calendar=experiment.get_calendar()
    results=experiment.load('test_results.json')
    models=experiment.load('final_models.json')
    checks=[]
    for kind,result in results.items():
        bars=experiment.get_bars(kind)
        signals=experiment.get_signals(bars,models[kind])
        choice=result['choice']
        for name,mode,h,stress in [('ml','ml',choice['horizon'],1.),('ml_cost_stress','ml',choice['horizon'],3.),('trend20','trend',20,1.),('passive20','passive',20,1.)]:
            fresh=simulate(bars,signals,calendar,'2025-01-01',str(calendar[-1].date()),h,kind,cfg,choice['threshold'],mode,stress)
            previous=experiment.load(f'{kind}_{name}_ledger.json')
            assert fresh==previous, f'Frozen ledger changed: {kind} {name}'
            assert fresh['metrics']['t1_violations']==0
            assert fresh['metrics']['min_cash']>=0
            checks.append({'kind':kind,'strategy':name,'frozen_ledger_exact_match':True,
                           'valid_for_performance_claim':fresh['metrics']['blocked']['unsupported_held']==0})
    report={'source_hashes_match':True,'portfolios':checks,
            'method_note':'Opening orders no longer inspect the current close-derived unsupported flag. All eight frozen ledgers are exactly unchanged after this correctness fix. No parameters were retuned.',
            'artifacts': [experiment.fingerprint(p) for p in sorted((experiment.ROOT/'src/dayline_research/research').glob('*.py'))]}
    experiment.save('verification.json',report)
    print(json.dumps(report['portfolios'],ensure_ascii=False))


if __name__=='__main__':
    main()
