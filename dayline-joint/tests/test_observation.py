"""Desktop research only. All writes go to isolated stores."""
from datetime import datetime
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dayline_joint import observation as o
from dayline_joint.evening_inputs import import_records, holdings_at
from dayline_joint.store import Store, CHINA

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'dayline-research/src'))


def sample():
    codes = ['sh.688001']+[f'sh.600{i:03d}' for i in range(19)]
    quotes = {k:dict(name='正常',close=10.,adv=1e9,dy=.03,turn=.02,down=.01,turn20=.02,
                     ret=[.01]*60,opens=[10.]*61,sector='制造',blocked='')
              for k in [*codes,o.BENCH,'sz.000001']}
    dates = [f'2026-11-{i:02d}' for i in range(1,31)]
    return dict(day=dates[-1], expected=dates[-1], dates=dates, quotes=quotes, issues={},
                ordered=codes, covered=3000,version=o.VERSION)


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.b = sample()
        self.k = 'sz.000001'
        self.pos = {self.k:dict(quantity=350,sellable_quantity=350)}
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name)/'joint')

    def test_filters(self):
        for name in ('*ＳＴ甲',' S t 乙','退市公司','丙退','',None):
            self.assertTrue(o.risk_name(name))
        q = self.b['quotes']
        q[self.k]['name'] = '*ST甲'
        q['sh.688001']['blocked'] = '收盘涨停'
        q['sh.600000']['turn'] = None
        selected = o.rank(q,set(q))
        self.assertFalse({self.k,'sh.688001','sh.600000'} & set(selected))

    def test_weights_lots_fees(self):
        for cap,n in ((30000,1),(300000,2),(3000000,4)):
            rows,left = o.plan(self.b,{},cap,n,30)
            self.assertAlmostEqual(sum(r['weight'] for r in rows),1)
            self.assertTrue(all(r['change']%100==0 for r in rows))
            self.assertTrue(all(r['fees']>=5 and r['slip']>0 for r in rows))
            self.assertAlmostEqual(left+sum(10*r['change']+r['fees']+r['slip'] for r in rows),cap)
            self.assertGreaterEqual(left,0)
        small,_ = o.plan(self.b,{},20000,2,10)
        self.assertEqual(small[0]['change'],0)
        with self.assertRaises(ValueError):
            o.plan(self.b,{},20000,2,0)

    def test_tax_boundary(self):
        f = lambda day:o.cost(self.k,100,10,day,True,10)[1]
        self.assertAlmostEqual(f('2023-08-27')-f('2023-08-28'),.4995)
        self.assertEqual(o.cost(o.BENCH,100,10,'2026-12-01',True,10)[1],5.)

    def test_capacity_and_cash(self):
        self.b['quotes'][o.BENCH]['adv']=1000.
        self.assertEqual(o.plan(self.b,{},30000,1,10)[0][0]['change'],0)
        rows,_ = o.plan(self.b,self.pos,300000,2,10,100000,self.b['day'])
        self.assertLessEqual(sum(abs(r['change'])*10 for r in rows),60000)
        rows,_ = o.plan(self.b,self.pos,300000,2,10,None,self.b['day'])
        self.assertFalse(any(r['change']>0 for r in rows))

    def test_odd_lot_t1_and_unknown_sellable(self):
        for sellable,expected in ((350,-350),(249,-200),(50,0),(None,0),(0,0)):
            self.pos[self.k]['sellable_quantity']=sellable
            rows,_=o.plan(self.b,self.pos,30000,1,10,0,self.b['day'])
            self.assertEqual(rows[-1]['change'],expected)
            self.assertEqual(rows[0]['change'],0)

    def test_stale_and_missing(self):
        rows,_=o.plan(self.b,self.pos,300000,2,10,10000,'2026-11-02')
        self.assertTrue(all(not r['change'] for r in rows))
        self.b['quotes'].pop(self.k)
        rows,_=o.plan(self.b,self.pos,300000,2,10,10000,self.b['day'])
        self.assertTrue(all(not r['change'] for r in rows))
        self.assertIsNone(o.exposure(self.b,self.pos)[1])

    def test_freeze_no_backfill_or_paper_fills(self):
        with patch.object(o,'clock',return_value=datetime(2026,12,1,18,tzinfo=CHINA)):
            with self.assertRaises(ValueError):
                o.freeze(self.store,self.b,{})
        with patch.object(o,'clock',return_value=datetime(2026,11,30,16,tzinfo=CHINA)):
            self.assertTrue(o.freeze(self.store,self.b,{}))
            self.assertFalse(o.freeze(self.store,self.b,{}))
        rec=o.saved(self.store)[0]
        self.assertEqual(o.forward(self.b,rec),(0,[None]*3))
        self.b['dates'] += [f'2026-12-{i:02d}' for i in range(1,25)]
        n,marks=o.forward(self.b,rec)
        self.assertEqual(n,20)
        self.assertAlmostEqual(marks[0],1.01**20-1)
        self.assertIsNone(marks[2])
        self.assertFalse(holdings_at(self.store))
        self.assertFalse(self.store.records('evening_decision'))

    def test_execution_overlap(self):
        f=Path(self.tmp.name)/'trades.csv'
        header='security,quantity,execution_date,side,price,row_id,fees\n'
        for price in ('10.1','10.1','10.2'):
            f.write_text(header+f'{self.k},100,2025-01-03,buy,{price},x,5\n',encoding='utf8')
            import_records(self.store,f,'A',None,commit=True,executions=True)
            if price=='10.1':
                self.assertEqual(len(o.executions(self.store,'A')[0]),1)
        self.assertEqual(o.executions(self.store,'A'),([],1))
        self.assertEqual(o.executions(self.store,'B'),([],0))
        self.assertFalse(holdings_at(self.store))

    def test_shortfall_sign_and_coverage(self):
        row=dict(security=self.k,execution_date=self.b['day'],price='10.10',side='buy')
        self.assertAlmostEqual(o.shortfall(self.b,row)[1],100)
        row['side']='sell'
        self.assertAlmostEqual(o.shortfall(self.b,row)[1],-100)
        row['execution_date']='2025-01-02'
        self.assertEqual(o.shortfall(self.b,row),(None,None))

    def test_no_implicit_off_pool_liquidation(self):
        self.b['quotes'][self.k]['in_pool']=False
        rows,_=o.plan(self.b,self.pos,300000,2,10,10000,self.b['day'])
        self.assertEqual(rows[-1]['change'],0)
        self.assertIn('池外',rows[-1]['reason'])

    def test_events_are_filtered_locally_and_keep_pending_status(self):
        from unittest.mock import Mock
        macro = Mock()
        macro.rows.return_value = [
            dict(scope='security:sz.000001',status='pending',payload='{"title":"股份减持计划"}'),
            dict(scope='security:sh.600008',status='confirmed',payload='{"title":"监管问询"}'),
            dict(scope='security:sz.000001',status='confirmed',payload='{"title":"股东大会"}')]
        result=o.event_queue(macro,{self.k})
        self.assertEqual(list(result),[self.k])
        self.assertEqual(len(result[self.k]),1)
        self.assertIn('待核验',result[self.k][0])
        self.assertIn('日期未知',result[self.k][0])
        self.assertNotIn(self.k,str(macro.rows.call_args))

    def test_matured_record_survives_history_window(self):
        with patch.object(o,'clock',return_value=datetime(2026,11,30,16,tzinfo=CHINA)):
            o.freeze(self.store,self.b,{})
        self.b['dates'] += [f'2026-12-{i:02d}' for i in range(1,21)]
        self.b['day']=self.b['expected']='2026-12-20'
        with patch.object(o,'clock',return_value=datetime(2026,12,20,16,tzinfo=CHINA)):
            self.assertTrue(o.freeze(self.store,self.b,{}))
            self.assertFalse(o.freeze(self.store,self.b,{}))
        self.b['dates']=[]
        n,marks=o.forward(self.b,o.saved(self.store)[0])
        self.assertEqual(n,20)
        self.assertAlmostEqual(marks[0],1.01**20-1)
