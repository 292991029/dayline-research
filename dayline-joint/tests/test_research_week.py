"""No production workspace, feedback or account database is required."""
from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
import csv
import json

from dayline_joint import cli, research_home, research_week as week
from dayline_joint.research_ledger import archived_cost, BookDay, Costs, PaperCash, summarize


class CashTests(TestCase):
    def test_receivables_and_delayed_bonus(self):
        day = date(2026, 1, 6)
        d1 = date(2026, 1, 7)
        b = PaperCash(50, {'x': 100})
        b.open_day(day)
        b.entitlement('x', dividend=75, stock=30, available=d1)
        self.assertEqual((b.cash, b.receivable), (50, 75))
        with self.assertRaises(ValueError):
            b.fill('x', -130, 1, Costs(0))
        with self.assertRaises(ValueError):
            b.fill('y', 100, 1, Costs(0))
        with self.assertRaises(ValueError):
            b.pay(76)
        self.assertEqual(b.holdings, {'x': 130})
        b.pay(75)
        b.fill('y', 100, 1, Costs(0))
        with self.assertRaises(ValueError):
            b.fill('y', -100, 1, Costs(0))
        b.open_day(d1)
        b.fill('x', -130, 1, Costs(0))
        b.fill('y', -100, 1, Costs(0))
        self.assertEqual((b.cash, b.holdings, b.receivable), (255, {}, 0))

    def test_charges_and_lots(self):
        self.assertEqual(Costs(.00025, minimum=5).fee(10000),5)
        self.assertEqual(Costs(.00025, fixed=5).fee(10000),7.5)
        self.assertEqual(Costs(.005, fixed=5).fee(0),0)
        self.assertAlmostEqual(archived_cost('2023-08-28', .005, stock=True).fee(10000, sale=True),60.1)
        self.assertAlmostEqual(archived_cost('2022-04-28', .005, stock=True).fee(10000, sale=True),65.2)
        b=PaperCash(10000)
        b.open_day(date(2026,1,6))
        for amount in (150,0,-100):
            with self.assertRaises(ValueError):
                b.fill('x',amount,10,Costs(0))

    def test_drawdown_and_incomplete(self):
        days=[date(2026,1,n) for n in (6,7,8)]
        book=[BookDay(d,n,0,0,0,n) for d,n in zip(days,[95,120,90])]
        self.assertAlmostEqual(summarize(100,book,days)['max_drawdown'],-.25)
        self.assertAlmostEqual(summarize(100,book[:1],days[:1])['max_drawdown'],-.05)
        with self.assertRaises(ValueError):
            summarize(100,book[::2],days)
        with self.assertRaises(ValueError):
            BookDay(days[-1],90,11,0,1,90).check()
        for last in [BookDay(days[-1],89,0,1,0,90),BookDay(days[-1],80,10,0,1,90),
                     BookDay(days[-1],90,0,0,0,90,True)]:
            rec=summarize(100,[*book[:2],last],days)
            self.assertIsNone(rec['cash_cagr'])
            self.assertFalse(rec['cleared'])


class ReviewTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.p=Path(temp.name)
        self.docs=self.p/'文档'
        self.docs.mkdir()
        self.day='2026-01-09'
        self.w='2026-W02'
        self.four=dict(signal=self.day,model_cut='2025-12-31',mechanical_four=[
            'sh600001','sh601001','sz300001','sz000901'],weight_per_slot=.25)
        self.set_json('four.json',dict(self.four,category='private_research_replay',
                      published=False,accepted_as_forward=False,observed_positions=None,reported_fills=None))
        self.set_json('cal.json',{'sessions':[self.day,'2026-01-12']})
        self.set_json('obs.json',{'research':True})
        self.csvrows=[dict(week_signal=self.day,capital=k,protocol=v,history_status='cleared',
            start='2025-01-02',end='2025-12-31',comparison='首日锁仓',cash_a=k+1,cash_b=k,
            pending_a=0,pending_b=0,positions_a=0,positions_b=0,weekly_status='not_generated',
            reason='缺独立前向期初') for k,v in week.RULES.items()]
        self.save_rows()
        self.s=dict(schema=1,signal=self.day,week=self.w,four='replay',decision='仅作历史比较',
            sources={'calendar':'文档/cal.json','four':'文档/four.json','accounts':'文档/money.csv','test':'文档/obs.json'},
            observations=[dict(id='A',title='已登记观察',stage='pending',detail='等待执行日',
                               session='2026-01-12',source='test')])

    def set_json(self,name,data):
        (self.docs/name).write_text(json.dumps(data),encoding='utf8')

    def save_rows(self):
        with (self.docs/'money.csv').open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(self.csvrows[0]))
            w.writeheader()
            w.writerows(self.csvrows)

    def test_append_and_idempotence(self):
        self.assertIsNone(week.verify(self.p))
        r=week.register(self.p,self.s)
        self.assertEqual(r,week.register(self.p,self.s))
        orig=Path(r['path']).read_bytes()
        self.assertIn('本地复演，未发布',orig.decode())
        self.s['decision']='补一项观察'
        v=week.register(self.p,self.s)
        self.assertEqual(v['versions'],2)
        self.assertEqual(orig,Path(r['path']).read_bytes())
        self.assertEqual(research_home.training_items(self.p)[0][-1],'research-week')
        a=cli.parser().parse_args(['--project',str(self.p),'review-week','--week',self.w])
        self.assertEqual(cli.dispatch(a)['sha256'],v['sha256'])
        self.assertFalse((self.p/'dayline-joint').exists())
        self.assertFalse((self.p/'Dayline周度同步包').exists())
        Path(r['path']).write_bytes(b'changed')
        with self.assertRaises(ValueError):
            week.verify(self.p)

    def test_integrity_failures_hide_the_link(self):
        week.register(self.p,self.s)
        self.set_json('obs.json',{'research':False})
        with self.assertRaises(ValueError):
            week.verify(self.p)
        self.assertIsNone(research_home.training_items(self.p)[0][-1])
        (self.docs/'obs.json').unlink()
        self.assertIsNone(research_home.training_items(self.p)[0][-1])

    def test_future_and_unsupported_days(self):
        self.s['observations'][0]['stage']='observed'
        with self.assertRaises(ValueError):
            week.register(self.p,self.s)
        self.s['observations'][0].update(stage='pending',session='2027-01-04')
        with self.assertRaises(ValueError):
            week.register(self.p,self.s)
        self.s['observations'][0].update(stage='calendar',session=None)
        self.assertEqual(week.register(self.p,self.s)['versions'],1)

    def test_correction_requires_a_new_source_path(self):
        first=week.register(self.p,self.s)
        first_md=Path(first['path']).read_bytes()
        self.set_json('obs.json',{'research':'corrected'})
        with self.assertRaisesRegex(ValueError,'新路径'):
            week.register(self.p,self.s)
        self.set_json('obs-v2.json',{'research':'corrected'})
        self.s['sources']['test']='文档/obs-v2.json'
        second=week.register(self.p,self.s)
        self.assertEqual(second['versions'],2)
        self.assertEqual(week.verify(self.p),second)
        self.assertEqual(Path(first['path']).read_bytes(),first_md)
        self.assertIn('2026-01-12',first_md.decode())
        Path(first['path']).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'已被修改'):
            week.register(self.p,self.s)

    def test_cannot_reuse_modified_first_version_after_a_correction(self):
        week.register(self.p,self.s)
        self.set_json('obs-v2.json',{'research':'updated'})
        self.s['sources']['test']='文档/obs-v2.json'
        last=week.register(self.p,self.s)
        self.set_json('obs.json',{'research':'replaced'})
        del self.s['sources']['test']
        self.s['sources']['changed-key']='文档/obs.json'
        self.s['observations'][0]['source']='changed-key'
        with self.assertRaisesRegex(ValueError,'新路径'):
            week.register(self.p,self.s)
        self.assertEqual(week.verify(self.p),last)
        self.assertFalse((self.p/week.ROOT/self.w/'.writing').exists())

    def test_training_links_follow_available_reports(self):
        source=research_home.SOURCES['cash-study']
        self.assertFalse(source.available(self.p))
        file=self.p/source.path
        file.parent.mkdir(parents=True)
        file.write_text('# 研究结论',encoding='utf8')
        self.assertEqual(research_home.training_items(self.p)[0][-1],'cash-study')
        week.register(self.p,self.s)
        keys=[r[-1] for r in research_home.training_items(self.p)]
        self.assertEqual(keys[:2],['research-week','cash-study'])

    def test_passive_read_when_no_reports_or_source(self):
        self.assertIsNone(week.verify(self.p))
        self.assertFalse((self.p/week.ROOT).exists())
        item=self.s['observations'][0]
        item.update(stage='observed',session=self.day)
        self.assertIn('已核观察值',week.make(self.p,self.s)[1].decode())
        self.s['observations'].append(item.copy())
        with self.assertRaisesRegex(ValueError,'重复观察'):
            week.make(self.p,self.s)

    def test_reject_role_mixup_and_dependence_on_feedback(self):
        self.csvrows[0]['protocol']=week.RULES[300000]
        self.save_rows()
        with self.assertRaises(ValueError):
            week.make(self.p,self.s)
        self.csvrows[0]['protocol']=week.RULES[30000]
        self.csvrows[1]['positions_b']=1
        self.save_rows()
        with self.assertRaises(ValueError):
            week.make(self.p,self.s)
        for path in ['../secret','文档/../private','Dayline周度同步包/每周/2026-W02/我的反馈.csv']:
            with self.assertRaises(ValueError):
                week.document(self.p,path)
        self.csvrows[1]['positions_b']=0
        self.csvrows.pop()
        self.save_rows()
        with self.assertRaises(ValueError):
            week.make(self.p,self.s)

    def test_frozen_uses_original_hash_and_dated_folder(self):
        h=sha256(json.dumps(self.four,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        f=Path('Dayline周度同步包/每周')/self.w/'冻结记录'/('候选-'+h[:16]+'.json')
        (self.p/f).parent.mkdir(parents=True)
        entry=dict(sha256=h,first_saved=self.day+'T21:00:00+08:00',record=self.four)
        (self.p/f).write_text(json.dumps(entry),encoding='utf8')
        self.s.update(four='frozen')
        self.s['sources']['four']=f.as_posix()
        self.assertIn('已有本机候选留档',week.make(self.p,self.s)[1].decode())
        self.four['mechanical_four'][0]='sh600003'
        (self.p/f).write_text(json.dumps(entry),encoding='utf8')
        with self.assertRaises(ValueError):
            week.make(self.p,self.s)

    def test_missing_has_an_explicit_reason(self):
        self.s.update(four='missing',four_reason='缺当日收盘包')
        del self.s['sources']['four']
        self.csvrows[2].update(history_status='unknown',cash_a='',cash_b='')
        self.save_rows()
        text=week.make(self.p,self.s)[1].decode()
        self.assertIn('暂无可配对',text)
        self.assertIn('缺当日收盘包',text)

if __name__=='__main__':
    main()
