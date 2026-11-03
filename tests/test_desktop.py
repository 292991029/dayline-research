"""Ledger, persistence, revision, archive and backup recovery invariants."""
import json
import tempfile
import unittest
from pathlib import Path

from dayline_research.desktop.store import Store
from dayline_research.desktop.positions import position

CAL=['2026-10-19','2026-10-20','2026-10-21','2026-10-22','2026-10-23']


def trade(day='2026-10-19',side='buy',quantity=100,price='10',fees='0',ident=1):
    return dict(id=ident,day=day,side=side,quantity=quantity,price=price,fees=fees,note='test')


class PositionTests(unittest.TestCase):
    def test_average_cost_partial_sale_and_t1(self):
        rows=[trade(quantity=100,price='10',fees='5'),trade('2026-10-20',quantity=100,price='20',fees='5',ident=2),
              trade('2026-10-20',side='sell',quantity=50,price='15',fees='5',ident=3)]
        p=position(rows,CAL,'2026-10-20',16)
        self.assertAlmostEqual(p['average_cost'],15.05)
        self.assertEqual(p['quantity'],150)
        self.assertEqual(p['eligible_quantity'],50)
        self.assertAlmostEqual(p['realized'],-7.5)
        self.assertAlmostEqual(p['unrealized'],142.5)

    def test_sell_new_buy_same_day_or_oversell_rejected(self):
        with self.assertRaises(ValueError):position([trade(),trade(side='sell',ident=2)],CAL,CAL[-1],10)
        with self.assertRaises(ValueError):position([trade(),trade('2026-10-20','sell',101,ident=2)],CAL,CAL[-1],10)

    def test_dates_nonfinite_and_unknown_calendar_rejected(self):
        for row in [trade(day='2026-10-18'),trade(price='nan'),trade(price='0'),trade(quantity=0)]:
            with self.assertRaises(ValueError):position([row],CAL,CAL[-1],10)

    def test_quote_older_than_trade_does_not_fabricate_pnl(self):
        p=position([trade('2026-10-23')],CAL,'2026-10-22',10)
        self.assertIsNone(p['unrealized'])
        self.assertEqual(p['average_cost'],10)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.store=Store(self.root/'data')
        self.store.add('sh.600000','600000','浦发银行','stock')
    def tearDown(self):self.temp.cleanup()

    def report(self,close=10):
        sha=self.store.snapshot({'close':close})
        p={'rating':'中性观察','levels':{'stop':9,'target':12},'close':close}
        return self.store.save_report('sh.600000','2026-10-20','test_v1',sha,False,p,'# 原始报告')

    def test_reports_idempotent_and_corrections_preserve_versions(self):
        first=self.report()
        self.assertEqual(first,self.report())
        self.report(11)
        self.assertEqual(len(self.store.history('sh.600000')),2)
        self.assertEqual(self.store.report('sh.600000',first)['payload']['close'],10)
        self.assertEqual(len(list((self.store.root/'reports/sh.600000').glob('*.md'))),2)

    def test_clear_and_undo_do_not_erase_reports(self):
        rid=self.report()
        row=trade();row.pop('id')
        self.store.save_trades('sh.600000',[row],'add')
        self.store.save_trades('sh.600000',[],'clear')
        self.assertEqual(self.store.trades('sh.600000'),[])
        self.store.undo_trades('sh.600000')
        self.assertEqual(len(self.store.trades('sh.600000')),1)
        self.assertEqual(self.store.report('sh.600000')['id'],rid)
        with self.store.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM trade_audit').fetchone()[0],3)

    def test_archive_retains_everything_and_restore_rebuilds_text(self):
        rid=self.report()
        self.store.archive('sh.600000')
        self.assertFalse(self.store.watches())
        self.assertIsNotNone(self.store.report('sh.600000'))
        backup=self.store.backup(self.root/'research.zip')
        fresh=Store(self.root/'restored')
        fresh.restore(backup)
        self.assertEqual(fresh.report('sh.600000')['id'],rid)
        self.assertEqual(len(list((fresh.root/'reports/sh.600000').glob('*.md'))),1)
        self.assertEqual(len(fresh.watches(True)),1)

    def test_position_notes_versions_and_concurrent_backup_are_valid(self):
        import concurrent.futures
        import zipfile
        self.store.save_position_note('sh.600000','2026-10-20',{'quantity':100})
        self.store.save_position_note('sh.600000','2026-10-20',{'quantity':200})
        self.store.save_position_note('sh.600000','2026-10-20',{'quantity':100})
        self.assertEqual(len(list((self.store.root/'position_notes/sh.600000').glob('*.json'))),2)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            futures=[pool.submit(self.store.backup,self.root/'shared.zip') for _ in range(2)]
            for f in futures:f.result()
        with zipfile.ZipFile(self.root/'shared.zip') as archive:self.assertIsNone(archive.testzip())
        fresh=Store(self.root/'restored')
        fresh.restore(self.root/'shared.zip')
        self.assertEqual(len(list((fresh.root/'position_notes/sh.600000').glob('*.json'))),2)

    def test_frozen_plan_does_not_follow_latest_level(self):
        self.report()
        row=trade('2026-10-21');row.pop('id')
        ident=self.store.save_trades('sh.600000',[row],'add')[0]
        self.store.attach_plan(ident,'sh.600000')
        original=self.store.plans('sh.600000')[0]
        sha=self.store.snapshot({'close':8})
        self.store.save_report('sh.600000','2026-10-22','test_v1',sha,False,{'rating':'偏卖出','levels':{'stop':7,'target':10}},'changed')
        self.assertEqual(self.store.plans('sh.600000')[0],original)

    def test_trigger_record_survives_later_prices_and_history_has_no_future_event(self):
        self.report()
        row=trade('2026-10-21');row.pop('id')
        ident=self.store.save_trades('sh.600000',[row],'add')[0]
        self.store.attach_plan(ident,'sh.600000')
        plan=self.store.plans('sh.600000')[0]
        self.store.track_plans('sh.600000',{'data_date':'2026-10-21','action_dates':[],'chart':[{'low':8,'high':13}]})
        self.store.track_plans('sh.600000',{'data_date':'2026-10-22','action_dates':[],'chart':[{'low':10,'high':11}]})
        events=self.store.plan_events(plan['id'],'2026-10-22')
        self.assertEqual({x['event'] for x in events},{'stop','target','both'})
        self.assertEqual(self.store.plan_events(plan['id'],'2026-10-20'),[])


class EngineWorkflowTests(unittest.TestCase):
    def test_missing_update_revision_backfill_and_one_asset_failure(self):
        import numpy as np
        import pandas as pd
        from dayline_research.desktop.service import Engine
        from dayline_research.research.data import DAY_DTYPE
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            source=root/'source';source.mkdir()
            store=Store(root/'state')
            for code in ['600000','600001']:store.add('sh.'+code,code,code,'stock')
            calendar=pd.bdate_range(end='2026-10-29',periods=100)
            benchmark=pd.DataFrame({'close':np.linspace(3000,3500,100)},index=calendar)
            actions=pd.DataFrame(columns=['market','code','date','category','cash','rights_price','bonus','rights'])
            engine=Engine(root,store)
            engine.context=lambda:({'sh':source,'sz':source},benchmark,actions)
            def write(code,n,bad=False,revision=0):
                arr=np.zeros(n,dtype=DAY_DTYPE)
                arr['date']=[int(d.strftime('%Y%m%d')) for d in calendar[:n]]
                for col in ['open','close']:arr[col]=1000+np.arange(n)
                arr['high']=arr['close']+10
                arr['low']=arr['close']-10
                arr['close'][-1]+=revision
                arr['volume']=10000
                arr['amount']=100000
                if bad:arr['high'][-1]=1
                (source/f'sh{code}.day').write_bytes(arr.tobytes())
            write('600000',97);write('600001',97)
            # First context cutoff also ends on the 97th known session.
            engine.context=lambda:({'sh':source,'sz':source},benchmark.iloc[:97],actions)
            self.assertEqual(engine.run()['updated'],2)
            first=store.report('sh.600000')
            self.assertEqual(engine.run()['skipped'],2)
            engine.context=lambda:({'sh':source,'sz':source},benchmark,actions)
            write('600000',100);write('600001',100,bad=True)
            result=engine.run()
            self.assertEqual(result['updated'],1)
            self.assertEqual(result['failed'],1)
            history=store.history('sh.600000')
            self.assertEqual(len(history),4)
            self.assertEqual(sum(r['replay'] for r in history),2)
            self.assertEqual(store.report('sh.600001')['data_date'],str(calendar[96].date()))
            write('600000',100,revision=1)
            result=engine.run()
            self.assertEqual(len(store.history('sh.600000')),5)
            self.assertEqual(store.report('sh.600000',first['id'])['payload']['close'],10.96)


if __name__=='__main__':unittest.main()
