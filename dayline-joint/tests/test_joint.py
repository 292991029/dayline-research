from copy import deepcopy
from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dayline_joint.adapters import macro_bodies, technical_rows
from dayline_joint.portfolio import simulate, verify
from dayline_joint.research import build_cards, event, plans
from dayline_joint.store import Store, envelope, moment, read_bundle, write_bundle
from dayline_joint.study import evaluate, freeze, freeze_decision, review_due

T = '2026-11-13T07:44:00+00:00'
CODE = 'sh.600001'
ROOT = Path(__file__).parents[1]
SPEC = json.loads((ROOT / 'protocol.json').read_bytes())


def dates(start, count):
    return [(date.fromisoformat(start) + timedelta(days=i)).isoformat() for i in range(count)]


def model_row(i=1, size=50):
    return dict(security=f'sh.{600000 + i}', session='2026-11-13', kind='stock',
                horizon=20, unit='return_fraction', metric='gross_excess_vs_510300',
                value=(50-i)/100, status='available', group=0, rank=i, group_size=size,
                momentum=i/100, model_version=SPEC['model'], source_kind='same_session_reference')


def material(value='80', at=T, year=2026):
    out = dict(security=CODE, facts=[], hypotheses=[], conditions=[], observations=[])
    for y, val in [(year-1, '100'), (year, value)]:
        ident = f'fact{y}'
        source = dict(url='https://www.sse.com.cn/sample', coverage='full', quote='示例',
                      content_hash='fixture', published_at=f'{y}-10-30',
                      fetched_at=at)
        out['facts'].append(dict(id=ident, scope='security:'+CODE, status='confirmed',
                                 confirmed_at=at, sources=[source], payload={'title':'样例'}))
        slot = dict(scope='security:'+CODE, metric='归母净利润', basis='single',
                    consolidation='group', currency='CNY', unit='万元', definition='同口径',
                    start=f'{y}-07-01', end=f'{y}-09-30')
        out['observations'].append(dict(id=f'obs{y}', fact_id=ident, created_at=at, slot=slot, value=val))
    return out


class FixtureMarket:
    calendar = dates('2026-11-13', 45)

    def bars(self, code):
        return {day: dict(open=10., close=10., adj_open=10., adj_close=10., reference=10.,
                          unsupported=False, cash_div=.1 if i == 4 else 0.,
                          bonus_ratio=.1 if i == 4 else 0., volume=1_000_000,
                          capacity=1000. if i == 21 else 500_000.)
                for i, day in enumerate(self.calendar)}

    def fee(self, gross, kind, day, sell, cfg):
        return max(cfg['minimum_commission'], gross * cfg['commission'])

    def can_fill(self, row, kind, sell):
        return True

    def label(self, code, entry, exit):
        return .01


class JointTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'db')

    def add(self, producer, identity, stamp, rows):
        b = write_bundle(self.root / 'export', envelope(producer, identity, stamp, rows))
        return b, self.store.import_bundle(b)

    def test_hash_and_duplicate(self):
        bundle, (key, added) = self.add('technical','one',T,[model_row()])
        self.assertTrue(added)
        self.assertEqual((key, False), self.store.import_bundle(bundle))
        _, repeat = self.add('technical','one','2026-11-13T08:00:00+00:00',[model_row()])
        self.assertEqual((key, False), repeat)
        with (bundle / 'records.jsonl').open('ab') as out:
            out.write(b'\n')
        with self.assertRaisesRegex(ValueError, '摘要'):
            read_bundle(bundle)

    def test_mixed_probabilities_and_null(self):
        data = dict(horizon=20, model_version='h20', model_sha256='sha', as_of='2026-11-13',
                    source_digest='input', record_kind='historical_replay', rows=[
                        dict(code=CODE, score=-.03, status='available', group=0, rank=1, group_size=50),
                        dict(code='sh.510300', score=.55, status='available', model_version='legacy_h30'),
                        dict(code='sh.600003', score=0, status='unavailable')])
        rows = technical_rows(data)
        self.assertEqual([r['horizon'] for r in rows], [20,30,20])
        self.assertEqual([r['value'] for r in rows], [-.03,.55,None])

    def test_rule_and_time(self):
        cal = dates('2026-11-01', 55)
        close = '2026-11-13T07:45:00+00:00'
        self.assertEqual(event(material(), close, cal)['status'], 'active')
        self.assertEqual(event(material('80.01'), close, cal)['status'], 'not_triggered')
        self.assertEqual(event(material(at='2026-11-13T07:46:00+00:00'), close, cal)['status'], 'unknown')
        self.assertEqual(event(material(), '2026-12-03T07:45:00+00:00', cal)['status'], 'expired')
        changed = material()
        changed['observations'][0]['value'] = '0'
        self.assertEqual(event(changed, close, cal)['status'], 'unknown')
        changed = material()
        changed['observations'][0]['slot']['basis'] = 'cumulative'
        self.assertEqual(event(changed, close, cal)['status'], 'unknown')
        changed = material()
        changed['observations'].append(changed['observations'][1] | {'id':'conflict','value':'100'})
        self.assertIn('冲突', event(changed, close, cal)['reason'])
        changed = material()
        revised = '2026-11-25T07:44:00+00:00'
        changed['facts'].append(changed['facts'][1] | {'id':'revised', 'confirmed_at': revised})
        changed['observations'].append(changed['observations'][1] | {
            'id':'obs_revised','fact_id':'revised','created_at':revised,'value':'70',
            'replaces':['obs2026']})
        self.assertEqual(event(changed, '2026-12-03T07:45:00+00:00', cal)['status'], 'expired')

    def test_cards_revision_does_not_replace_history(self):
        cal = dates('2026-11-01', 40)
        self.add('technical','n','2026-11-13T07:45:00+00:00',[model_row()])
        self.add('macro','m',T,[material()])
        first = build_cards(self.store, '2026-11-13T07:50:00+00:00', cal)[0]
        self.assertEqual(first['status'], 'conflicting')
        self.add('macro','m2','2026-11-13T08:00:00+00:00',[material('95', '2026-11-13T08:00:00+00:00')])
        second = build_cards(self.store, '2026-11-13T08:01:00+00:00', cal)[0]
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(first['event'], second['event'])
        self.assertEqual(self.store.get('card',first['id'])[0]['material'], first['material'])

    def test_read_only_macro_snapshot_and_backup(self):
        macro = self.root / 'macro.sqlite3'
        m = material()
        snap = dict(facts=m['facts'], hypotheses=[], sources=[],
                    results=[{'inputs': m['observations']}])
        with closing(sqlite3.connect(macro)) as conn, conn:
            conn.execute('CREATE TABLE tracking_runs(id TEXT, scope TEXT, as_of TEXT, snapshot TEXT)')
            conn.execute('INSERT INTO tracking_runs VALUES(?,?,?,?)',
                         ('a','security:'+CODE,T,json.dumps(snap)))
        before = macro.read_bytes()
        bodies = list(macro_bodies(macro))
        self.assertEqual(bodies[0]['records'][0]['observations'], m['observations'])
        self.assertEqual(before, macro.read_bytes())
        self.add('macro', 'a', T, bodies[0]['records'])
        dest = self.store.backup(self.root/'restored'/'joint.sqlite3')
        self.assertEqual(Store(dest.parent).records('snapshot'), self.store.records('snapshot'))

    def test_controls_partial_exits_and_audit(self):
        rows = [model_row(i) for i in range(1,51)]
        signals = {r['security']: {'status':'unknown'} for r in rows}
        signals[CODE] = {'status':'active','period':'2026-09-30'}
        market = FixtureMarket()
        plan = plans(rows, signals, market.calendar[0])
        self.assertNotIn(CODE, plan['B'])
        self.assertEqual(len(plan['A'])-1, len(plan['B']))
        self.assertEqual(len(plan['B']), len(plan['D']))
        self.assertEqual(plan, plans(rows, signals, market.calendar[0]))
        batch = dict(session=market.calendar[0], entry=market.calendar[1], group=0,
                     events=signals, plans=plan, status='frozen')
        report = evaluate(market,[batch],SPEC,market.calendar[-1])
        self.assertEqual(len(report[0]['accounts']), 6)
        self.assertEqual(report[1]['status'], 'awaiting_forward_data')
        a = report[0]['accounts']['A']
        self.assertTrue(any(o['reason']=='partial_capacity' for o in a['orders']))
        self.assertTrue(all(x['holding_sessions']>=20 for x in a['closed']))
        self.assertTrue(verify(a, SPEC['initial_cash']))
        altered = deepcopy(a)
        altered['equity'][0]['cash'] += 1
        with self.assertRaises(ValueError):
            verify(altered, SPEC['initial_cash'])

    def test_end_preserves_open_holdings(self):
        market = FixtureMarket()
        batch = dict(session=market.calendar[0], entry=market.calendar[1], plans={'A':[CODE]})
        a = simulate(market, [batch], 'A', SPEC, market.calendar[10])
        self.assertEqual(a['metrics']['open_positions'],1)
        self.assertEqual(a['metrics']['closed_positions'],0)
        self.assertTrue(verify(a,SPEC['initial_cash']))

    def test_pre_entry_registration_and_review(self):
        market = FixtureMarket()
        before = moment('2026-11-13T07:50:00+00:00')
        with patch('dayline_joint.study.clock', return_value=before):
            freeze(self.store, ROOT / 'protocol.json')
        with patch('dayline_joint.store.clock', return_value=before):
            self.add('technical','n','2026-11-13T07:46:00+00:00',
                     [model_row(i) for i in range(1,51)])
            self.add('macro','m',T,[material()])
        with patch('dayline_joint.study.clock', return_value=before):
            result = freeze_decision(self.store, market, SPEC['id'], market.calendar[0])
            self.assertEqual(result[0]['status'], 'frozen')
            self.assertEqual(result[1]['status'], 'unavailable')
            self.assertNotIn(CODE, result[0]['plans']['B'])
        self.assertTrue(all(r['status'] == 'pending' for r in review_due(self.store, market, market.calendar[20])))
        self.assertTrue(all(r['status'] == 'matured' for r in review_due(self.store, market, market.calendar[21])))
        with patch('dayline_joint.study.clock', return_value=moment('2026-11-14T02:00:00+00:00')):
            self.assertEqual(result, freeze_decision(self.store, market, SPEC['id'], market.calendar[0]))
            with self.assertRaisesRegex(ValueError, '窗口'):
                freeze_decision(self.store, market, SPEC['id'], market.calendar[1])


if __name__ == '__main__':
    unittest.main()
