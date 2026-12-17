import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from weekly_handoff import eligible_weekly_candidates, risk_name, style_flags
from weekly_st_register import first_observations
from weekly_forward_record import encode, ordered_board_picks, record_version, release_status
from dayline_research.desktop.freshness import TZ


class WeeklyCandidateEligibilityTests(unittest.TestCase):
    def test_style_flags_use_all_eligible_names(self):
        board=pd.DataFrame({'close':list(range(20)),'turn':list(reversed(range(20))),'mom20':list(range(20))})
        labels=style_flags(board)
        self.assertEqual(labels[0],'相对低价、近月弱势')
        self.assertEqual(labels[19],'低成交额')
        self.assertEqual(labels[10],'—')

    def test_first_publication_and_mechanical_board_order(self):
        day=date(2026,11,20)
        boards={p:pd.DataFrame({'symbol':[p+'-1',p+'-2']}) for p in ['sh60','sz00','sz30','sh688']}
        self.assertEqual(ordered_board_picks(day,boards),['sh60-1','sz30-1','sz00-1','sh60-2'])
        with TemporaryDirectory() as work:
            folder=Path(work)
            first=record_version(folder,'候选',encode({'version':1}),datetime(2026,11,20,18,tzinfo=TZ))
            later=datetime(2026,11,25,17,tzinfo=TZ)
            self.assertEqual(record_version(folder,'候选',encode({'version':1}),later),first)
            self.assertIn('开盘前',release_status(first,day))
            revised=record_version(folder,'候选',encode({'version':2}),later)
            self.assertIn('开盘后补记',release_status(revised,day))
            self.assertIn('待核验',release_status(revised,date(2026,12,31)))

    def test_past_warning_survives_a_clean_name_and_archive_rotation(self):
        with TemporaryDirectory() as work:
            root=Path(work)
            seed=root/'first.csv'
            ledger=root/'first.sqlite'
            seed.write_text('symbol,known_since\nsz000001,2024-01-01\n','utf8')
            evidence=root/'20250106.zip'
            evidence.write_bytes(b'package')
            def known(day):
                return first_observations(date.fromisoformat(day),seed,ledger,(root,))
            with patch('weekly_st_register.read_names',return_value={'sh600001':'＊ＳＴ甲'}):
                self.assertEqual(known('2023-12-29'),{})
                self.assertEqual(set(known('2025-01-06')),{'sz000001','sh600001'})
            evidence.unlink()
            self.assertEqual(known('2025-01-03'),{'sz000001':'2024-01-01'})
            frame=pd.DataFrame(dict(symbol=['sh600001','sz000002'],name=['甲公司','乙公司'],
                                    score=[2.,1.],turn=np.log1p(9e6)))
            self.assertEqual(eligible_weekly_candidates(frame,known('2025-02-07')).symbol.tolist(),['sz000002'])

    def test_risk_names_cannot_occupy_a_candidate_or_alternate_slot(self):
        names = ['ST雪发', '*ST海华', 'Ｓ＊ＳＴ样例', '退市样例', '样例退', '甲公司', '乙公司']
        frame = pd.DataFrame(dict(name=names, symbol=list(range(len(names))),
                                  score=list(reversed(range(len(names)))), turn=np.log1p(9e6)))
        ranked = eligible_weekly_candidates(frame)
        self.assertEqual(ranked.name.tolist(), ['甲公司', '乙公司'])
        self.assertEqual(ranked['rank'].tolist(), [1, 2])
        self.assertEqual(ranked.attrs['risk_excluded'], 5)

    def test_unverified_names(self):
        for name in ['', None, '   ', '＊ ｓ ｔ 公司', '资料\ufffd']:
            with self.subTest(name=name):
                self.assertTrue(risk_name(name))
        frame = pd.DataFrame([dict(name=None, symbol='sz000001', score=1., turn=np.log1p(9e6))])
        with self.assertRaisesRegex(ValueError, '简称覆盖不足'):
            eligible_weekly_candidates(frame)
