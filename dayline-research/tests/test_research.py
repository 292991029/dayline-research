"""Financial semantics and leakage checks, using deterministic synthetic data."""
import unittest
import numpy as np
import pandas as pd
from dayline_research.research.data import apply_actions
from dayline_research.research.model import FEATURES, features, fixed_labels, split_mask, fit_logistic, predict
from dayline_research.research.execution import simulate


def bars(n=100):
    dates = pd.bdate_range('2023-01-02', periods=n)
    c = 10 + np.arange(n)*.01
    f = pd.DataFrame({'open':c,'close':c,'high':c+.1,'low':c-.1,'volume':10000.,'amount':100000.},index=dates)
    return f


def actions(date, cash=0, bonus=0, category=1, rights=0):
    return pd.DataFrame([dict(date=int(date.strftime('%Y%m%d')),cash=cash,bonus=bonus,category=category,rights=rights,rights_price=0.)])


def cfg():
    return dict(initial_cash=100000.,slots=1,commission=0.,minimum_commission=0.,slippage=0.,stock_transfer_fee=0.)


class ResearchTests(unittest.TestCase):
    def test_future_event_and_future_price_do_not_change_features(self):
        raw = bars(160)
        before = apply_actions(raw,actions(raw.index[150],cash=1.))
        changed = raw.copy()
        changed.loc[raw.index[130]:,['open','high','low','close']] *= 2
        after = apply_actions(changed,actions(raw.index[150],cash=2.))
        a,b = features(before,raw.close),features(after,changed.close)
        pd.testing.assert_frame_equal(a.loc[:raw.index[129]],b.loc[:raw.index[129]])

    def test_etf_split_neutral_economics(self):
        raw = bars()
        raw.loc[raw.index[70]:,['open','high','low','close']] /= 2
        adjusted = apply_actions(raw,actions(raw.index[70],bonus=2,category=11),'etf')
        self.assertAlmostEqual(adjusted.adj_close.iloc[70],10.7)
        self.assertAlmostEqual(adjusted.reference.iloc[70],10.69/2)
        self.assertFalse(adjusted.unsupported.any())

    def test_dividend_reference(self):
        raw = bars()
        raw.loc[raw.index[70]:,['open','high','low','close']] -= 1
        adjusted = apply_actions(raw,actions(raw.index[70],cash=10))
        self.assertAlmostEqual(adjusted.reference.iloc[70],9.69)
        self.assertLess(abs(adjusted.adj_close.pct_change().iloc[70]),.002)

    def test_t1_and_same_day_sale_cash_reuse(self):
        raw = bars(80)
        f = apply_actions(raw,pd.DataFrame())
        d = raw.index
        signals = pd.DataFrame([{'date':d[0],'code':'a','probability':.9}, {'date':d[1],'code':'b','probability':.9}])
        result = simulate({'a':f,'b':f},signals,d,str(d[1].date()),str(d[-1].date()),1,'etf',cfg())
        trades = result['trades']
        self.assertEqual(trades[0]['exit'],trades[1]['entry'])
        self.assertTrue(all(t['holding_sessions']>=1 for t in trades))
        self.assertGreaterEqual(result['metrics']['min_cash'],0)

    def test_missing_calendar_exit_is_delayed(self):
        raw = bars(80)
        d = raw.index
        f = apply_actions(raw.drop(d[2]),pd.DataFrame())
        signals = pd.DataFrame([{'date':d[0],'code':'a','probability':.9}])
        result = simulate({'a':f},signals,d,str(d[1].date()),str(d[-1].date()),1,'etf',cfg())
        self.assertEqual(result['trades'][0]['holding_sessions'],2)
        self.assertEqual(result['metrics']['blocked']['exit'],1)

    def test_label_uses_exact_calendar_no_hindsight_repair(self):
        raw = bars()
        f = apply_actions(raw.drop(raw.index[12]),pd.DataFrame())
        labels = fixed_labels(f,raw.index,10,'etf')
        self.assertTrue(np.isnan(labels.net.iloc[1]))
        self.assertEqual(labels.label_end.iloc[0],raw.index[11])

    def test_training_boundary_purges_future_target(self):
        f = pd.DataFrame({'date':pd.to_datetime(['2023-12-01','2023-12-29']),
                          'label_end':pd.to_datetime(['2023-12-20','2024-01-20'])})
        self.assertEqual(split_mask(f,'2023-01-01','2023-12-31').tolist(),[True,False])

    def test_scaler_is_train_only_and_model_is_small(self):
        rng=np.random.default_rng(1)
        x=rng.normal(size=(200,len(FEATURES)))
        y=(x[:,0]>0).astype(float)
        model=fit_logistic(x,y,.1)
        np.testing.assert_allclose(model['mean'],x.mean(axis=0))
        original=list(model['mean'])
        predict(model,np.full((2,len(FEATURES)),100000.))
        self.assertEqual(original,model['mean'])
        self.assertGreater(((predict(model,x)>.5)==y).mean(),.85)


if __name__ == '__main__':
    unittest.main()
