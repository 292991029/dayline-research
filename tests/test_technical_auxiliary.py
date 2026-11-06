"""Numerical semantics, temporal boundaries and explicit auxiliary availability."""
import copy
import json
import unittest

import numpy as np
import pandas as pd

from dayline_research.research.technical_auxiliary import (
    add_chip_shape, capital_history, clock_state, clock_means, clock_evidence,
    chip_evidence, indicator_evidence, build_auxiliary, auxiliary_markdown,
)
from dayline_research.research.data import apply_actions
from dayline_research.research.model import features
from dayline_research.desktop.service import make_payload


def bars(count=120, flat=False):
    index = pd.bdate_range('2026-01-05', periods=count)
    close = np.full(count, 10.0) if flat else 10+np.arange(count)*.02+np.sin(np.arange(count)/7)*.3
    frame = pd.DataFrame({'open': close, 'close': close,
                          'high': close if flat else close+.12,
                          'low': close if flat else close-.12,
                          'volume': np.full(count, 100000.0),
                          'amount': close*100000}, index=index)
    for field in ('open', 'high', 'low', 'close'):
        frame['adj_'+field] = frame[field]
    frame['segment'] = 0
    return frame


def actions(records=()):
    return pd.DataFrame(records, columns=['market', 'code', 'date', 'category', 'cash', 'rights_price', 'bonus', 'rights'])


def capital(date=20200101, value=1000):
    return [1, '600000', date, 2, 0, 0, value, 0]


PRIMARY = {'ma20_gap': .02, 'ma20_ma60': .01}


class NumericSemanticsTests(unittest.TestCase):
    def test_clock_has_eight_directions_and_neutral_is_not_price_up(self):
        cases = [(1, 0, 0), (1, 1, 1), (0, 1, 2), (-1, 1, 3),
                 (-1, 0, 4), (-1, -1, 5), (0, -1, 6), (1, -1, 7), (0, 0, 8)]
        for dp, dv, expected in cases:
            self.assertEqual(clock_state(100, 100+dp, 100, 100+dv)['code'], expected)
        flat = clock_state(100, 100, 100, 100)
        self.assertEqual(flat['native_code'], 0)
        self.assertEqual(flat['price_direction'], 0)
        self.assertEqual(flat['label'], '均价量均平')
        # Equality belongs inside the ignored zone.
        self.assertEqual(clock_state(100, 101, 100, 99, 1, 1)['code'], 8)

    def test_clock_rounds_each_addition_and_compares_rolling_means(self):
        # float32 loses the unit before subtracting the large value.
        self.assertEqual(clock_means([16777216, 1, -16777216], 3), [0.0])
        frame = bars(26, flat=True)
        frame['volume'] = 100.0
        frame.iloc[0, frame.columns.get_loc('volume')] = 1000
        # Last volume equals yesterday; the rolling mean still changes when
        # the old high-volume bar leaves the window.
        result = clock_evidence(frame.iloc[:25])
        self.assertEqual(result['latest']['volume_direction'], -1)

    def test_native_triangle_odd_interval_is_not_silently_normalized(self):
        h = np.zeros(1000)
        add_chip_shape(h, 10, 20, 100)
        np.testing.assert_array_equal(h[10:21], [0, 4, 8, 12, 16, 20, 16, 12, 8, 4, 0])
        odd = np.zeros(1000)
        add_chip_shape(odd, 10, 21, 100)
        self.assertAlmostEqual(float(odd.sum()), 110)
        uniform = np.zeros(1000)
        add_chip_shape(uniform, 10, 21, 100, 'uniform')
        self.assertAlmostEqual(float(uniform.sum()), 100)
        single = np.zeros(1000)
        add_chip_shape(single, 4, 4, 100)
        self.assertEqual(single[4], 100)

    def test_flat_and_one_way_indicators_are_finite_with_explicit_conventions(self):
        flat = indicator_evidence(bars(flat=True))
        self.assertEqual(flat['macd']['histogram'], 0)
        self.assertEqual(flat['rsi']['value'], 50)
        self.assertEqual(flat['kdj'], {'k': 50, 'd': 50, 'j': 50})
        self.assertIsNone(flat['boll']['position'])
        rising = bars()
        for name in ('close', 'high', 'low'):
            rising[name] = np.arange(len(rising))+10.0
        self.assertAlmostEqual(indicator_evidence(rising)['rsi']['value'], 100)


class TemporalAndAvailabilityTests(unittest.TestCase):
    def test_capital_never_backfills_from_future_or_uses_f0_as_current(self):
        frame = bars()
        date = int(frame.index[30].strftime('%Y%m%d'))
        records = actions([capital(date, 1234), capital(20990101, 9999)])
        values = capital_history(frame.index, records)
        self.assertTrue(np.isnan(values[:30]).all())
        self.assertTrue((values[30:] == 1234*10000).all())
        future = chip_evidence(frame, actions([capital(20990101)]), 'stock')
        self.assertEqual(future['status'], 'unavailable')

    def test_missing_and_etf_shares_remain_unavailable(self):
        frame = bars()
        for records, kind in [(actions(), 'stock'), (actions([capital()]), 'etf')]:
            result = chip_evidence(frame, records, kind)
            self.assertEqual(result['status'], 'unavailable')
            self.assertEqual(result['histogram'], [])
        recent = int(frame.index[-20].strftime('%Y%m%d'))
        self.assertEqual(chip_evidence(frame, actions([capital(recent)]), 'stock')['status'], 'unavailable')

    def test_distribution_quantiles_ordered_and_json_has_no_nan(self):
        result = build_auxiliary(bars(), actions([capital()]), 'stock', PRIMARY)
        chip = result['chip']
        self.assertEqual(chip['status'], 'available')
        self.assertAlmostEqual(sum(row['proportion'] for row in chip['histogram']), 1)
        self.assertLessEqual(chip['cost90'][0], chip['cost70'][0])
        self.assertLessEqual(chip['cost70'][0], chip['median_cost'])
        self.assertLessEqual(chip['median_cost'], chip['cost70'][1])
        self.assertLessEqual(chip['cost70'][1], chip['cost90'][1])
        self.assertTrue(0 <= chip['profit_ratio'] <= 1+1e-12)
        json.dumps(result, allow_nan=False)

    def test_future_data_does_not_change_report_prefix_or_input_frame(self):
        frame = bars(160)
        past = frame.iloc[:120]
        original = past.copy(deep=True)
        known = actions([capital()])
        later = actions([capital(), capital(int(frame.index[130].strftime('%Y%m%d')), 9000)])
        first = build_auxiliary(past, known, 'stock', PRIMARY)
        second = build_auxiliary(past, later, 'stock', PRIMARY)
        self.assertEqual(first, second)
        pd.testing.assert_frame_equal(past, original)
        self.assertTrue(all(p['date'] <= first['data_date'] for p in first['clock']['points']))

    def test_unsupported_segment_resets_auxiliary_warmup(self):
        frame = bars()
        frame.loc[frame.index[-20]:, 'segment'] = 1
        result = build_auxiliary(frame, actions([capital()]), 'stock', PRIMARY)
        self.assertEqual(result['clock']['status'], 'unavailable')
        self.assertEqual(result['indicators']['status'], 'unavailable')
        self.assertEqual(result['chip']['status'], 'unavailable')

    def test_supported_action_uses_report_day_coordinate_without_changing_prior_report(self):
        raw = bars(140)[['open', 'high', 'low', 'close', 'volume', 'amount']]
        event_date = int(raw.index[125].strftime('%Y%m%d'))
        records = actions([capital(), [1, '600000', event_date, 1, 1.0, 0, 0, 0]])
        adjusted = apply_actions(raw, records)
        old = build_auxiliary(adjusted.iloc[:120], records, 'stock', PRIMARY)
        without_future = build_auxiliary(apply_actions(raw.iloc[:120], actions([capital()])), actions([capital()]), 'stock', PRIMARY)
        self.assertEqual(old, without_future)
        latest = build_auxiliary(adjusted, records, 'stock', PRIMARY)
        self.assertAlmostEqual(latest['chip']['close'], raw.close.iloc[-1])

    def test_auxiliary_never_changes_primary_score_or_levels(self):
        raw = bars()[['open', 'high', 'low', 'close', 'volume', 'amount']]
        frame = apply_actions(raw, actions())
        facts = features(frame, raw.close)
        instrument = {'id': 'sh.600000', 'code': '600000', 'name': '测试', 'kind': 'stock'}
        before = make_payload(frame, facts, frame.index, instrument, False, None)
        after = make_payload(frame, facts, frame.index, instrument, False, None, actions([capital()]))
        for key in ('rating', 'technical_score', 'levels', 'features'):
            self.assertEqual(before[key], after[key])
        self.assertNotEqual(before['auxiliary']['chip']['status'], after['auxiliary']['chip']['status'])
        self.assertIn('支持依据', auxiliary_markdown(after['auxiliary']))
        self.assertIn('尚无辅助证据', auxiliary_markdown(None))


if __name__ == '__main__':
    unittest.main()
