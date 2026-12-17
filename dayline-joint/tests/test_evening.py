
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from dayline_joint import evening, evening_protocol as protocol
from dayline_joint.evening_evaluation import evaluate
from dayline_joint.evening_inputs import holdings_at, import_records, save_manual_holding
from dayline_joint.evening_jobs import Busy, exclusive, missed_batches
from dayline_joint.store import Store, digest, envelope, moment, write_bundle
from test_joint import FixtureMarket, dates, material, model_row


DAY = '2026-11-13'
EARLY = '2026-11-13T16:00:00+08:00'
RECEIVED = '2026-11-13T21:55:00+08:00'
LATE = '2026-11-13T22:02:00+08:00'


def clock(value):
    return lambda: moment(value)


class EveningTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = Store(self.root / 'db')
        self.members = {f'sh.{600001 + group * 128 + i}': group
                        for group in range(3) for i in range(128)}
        self.calendar = dict(source='fixture:calendar', sessions=dates(DAY, 45))
        self.spec = dict(prepared=dict(calendar=self.calendar,
                                       model_ref=dict(weights_sha256='fixture', members=self.members)),
                         anchor=DAY, sha256='fixture-protocol')
        self.store.put('evening_protocol', protocol.ID, self.spec)

    def test_manual_holdings_preserve_other_positions_and_effective_dates(self):
        def save(day, code, quantity):
            return save_manual_holding(self.store, '测试账户', day, code, quantity=quantity)

        save('2026-11-12', 'sh.600000', '100')
        save(DAY, 'sz.000001', '200')
        full = save(DAY, 'sh.600000', '300')
        self.assertEqual(save(DAY, 'sh.600000', '300'), full)
        save('2026-11-12', 'sh.600000', '500')
        latest, snapshot = holdings_at(self.store)['测试账户']
        self.assertEqual(latest, full)
        self.assertEqual([item['quantity'] for item in snapshot['positions']], [300, 200])
        save(DAY, 'sh.600000', '0')
        self.assertEqual([item['security'] for item in holdings_at(self.store)['测试账户'][1]['positions']], ['sz.000001'])
        self.assertEqual(holdings_at(self.store, '2026-11-12')['测试账户'][1]['positions'][0]['quantity'], 500)
        with self.assertRaisesRegex(ValueError, '可卖'):
            save_manual_holding(self.store, '测试账户', DAY, 'sz.000001', quantity='200', sellable_quantity='201')

    def put_bundle(self, producer, identity, stamp, rows, receipt=RECEIVED):
        exported = write_bundle(self.root / 'exports', envelope(producer, identity, stamp, rows))
        with patch('dayline_joint.store.clock', clock(receipt)):
            return evening.ingest(self.store, exported, now=clock(receipt))['snapshot']

    def setup_numeric(self, stamp=EARLY, *, unavailable_group=None):
        rows = [dict(model_row(i+1, size=128), security=code, group=group,
                     model_sha256='fixture', input_digest='same-input')
                for i, (code, group) in enumerate(self.members.items())]
        for i, row in enumerate(rows):
            row['rank'] = i % 128 + 1
            if row['group'] == unavailable_group:
                row.update(status='unavailable', value=None, rank=None, momentum=None)
        key = self.put_bundle('technical', 'fixture', stamp, rows)
        with patch('dayline_joint.store.clock', clock(RECEIVED)):
            evening.coverage_for(self.store, self.spec, DAY, key)
        return key

    def test_late_import_cannot_select_early_macro_snapshot(self):
        tech = self.setup_numeric()
        self.put_bundle('macro', 'late', '2026-11-13T21:50:00+08:00', [material()], LATE)
        result = evening.freeze_session(self.store, self.spec, DAY, now=clock(LATE))
        self.assertEqual('prospective_paper', result['status'])
        seal, _ = self.store.get('evening_seal', result['decision'])
        self.assertEqual(tech, seal['technical_snapshot'])
        self.assertEqual([], seal['macro_inputs'])
        self.assertEqual(seal['groups'][0]['plans']['A'], seal['groups'][0]['plans']['B'])

    def test_eligible_event_filters_without_replacing(self):
        self.setup_numeric()
        self.put_bundle('macro', 'early', EARLY, [material()])
        seal = evening.seal(self.store, self.spec, DAY, now=clock(LATE))
        plans = seal['groups'][0]['plans']
        self.assertEqual(10, len(plans['A']))
        self.assertEqual(9, len(plans['B']))
        self.assertNotIn('sh.600001', plans['B'])
        self.assertEqual(len(plans['B']), len(plans['D']))

    def test_late_save_cannot_be_promoted_by_repeat(self):
        self.setup_numeric()
        command = evening.freeze_session
        late = '2026-11-13T22:15:00+08:00'
        self.assertEqual('late_saved', command(self.store, self.spec, DAY, now=clock(late))['status'])
        self.assertEqual('late_saved', command(self.store, self.spec, DAY, now=clock(LATE))['status'])

    def test_fixed_anchor_and_tail_extension(self):
        extension = self.calendar | {'sessions': dates(DAY, 60)}
        protocol.extend_calendar(self.store, self.spec, extension)
        calendar = protocol.latest_calendar(self.store, self.spec)
        self.assertTrue(protocol.schedule(self.spec, calendar, calendar['sessions'][20])['is_batch'])
        self.assertFalse(protocol.schedule(self.spec, calendar, calendar['sessions'][1])['is_batch'])
        self.assertEqual(calendar['sessions'][21], protocol.schedule(self.spec, calendar, DAY)['maturity'])
        with self.assertRaises(ValueError):
            protocol.extend_calendar(self.store, self.spec,
                                     self.calendar | {'sessions': calendar['sessions'][1:]})
        with patch('dayline_joint.evening_jobs.clock', clock('2026-12-07T22:16:00+08:00')):
            self.assertEqual([DAY, calendar['sessions'][20]],
                             missed_batches(self.store, '2026-12-07')['missing_batches'])

    def test_evaluation_accounts_share_dates_even_for_missing_group(self):
        self.setup_numeric(unavailable_group=2)
        self.put_bundle('macro', 'early', EARLY, [material()])
        evening.freeze_session(self.store, self.spec, DAY, now=clock(LATE))
        market = FixtureMarket()
        with patch('dayline_joint.evening_evaluation.clock',
                   clock('2026-12-20T22:00:00+08:00')):
            result = evaluate(self.store, self.spec, market, end=market.calendar[24])
        self.assertEqual(result['start'], market.calendar[1])
        ledger, _ = self.store.get('evening_ledger', result['id'])
        accounts = ledger['accounts']
        self.assertEqual([result['start']] * 3, [a['A']['equity'][0]['day'] for a in accounts])
        self.assertEqual([result['end']] * 3, [a['A']['equity'][-1]['day'] for a in accounts])
        self.assertEqual('no_valid_batch', result['groups'][2]['status'])
        self.assertEqual(1000000, accounts[2]['A']['equity'][-1]['nav'])
        self.assertIsFinite(sum(leg['net_pnl'] for leg in accounts[0]['A']['contributions'].values()))
        frames, _ = self.store.get('evening_market_inputs', result['market_inputs'])
        self.assertEqual(result['market_inputs'], digest(frames))

    def assertIsFinite(self, value):
        import math
        self.assertTrue(math.isfinite(value))

    def test_csv_preview_and_validation(self):
        path = self.root / 'holdings.csv'
        path.write_text('security,quantity,sellable_quantity\nsh.600001,100,50\n', 'utf-8')
        preview = import_records(self.store, path, 'fixture', DAY, commit=False)
        self.assertEqual([], self.store.records('evening_holdings'))
        saved = import_records(self.store, path, 'fixture', DAY, commit=True)
        self.assertEqual(preview['id'], saved['id'])
        self.assertFalse(import_records(self.store, path, 'fixture', DAY, commit=True)['added'])
        save_manual_holding(self.store, 'fixture', DAY, 'sh.600001', quantity='200', sellable_quantity='50')
        reimport = import_records(self.store, path, 'fixture', DAY, commit=True)
        self.assertTrue(reimport['added'])
        self.assertEqual(holdings_at(self.store, DAY)['fixture'][1]['positions'][0]['quantity'], 100)
        path.write_text('security,quantity,sellable_quantity\nsh.600001,100,200\n', 'utf-8')
        with self.assertRaisesRegex(ValueError, '可卖数量'):
            import_records(self.store, path, 'fixture', DAY, commit=True)
        self.assertEqual(3, len(self.store.records('evening_holdings')))

    def test_same_machine_lock(self):
        with exclusive(self.root):
            with self.assertRaises(Busy):
                with exclusive(self.root):
                    self.fail('second runner obtained lock')
        with exclusive(self.root):
            pass
