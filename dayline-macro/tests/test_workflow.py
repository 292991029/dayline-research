"""Scenario tests using isolated databases and simulated HTTP/model services."""
from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from dayline_macro.config import Settings
from dayline_macro.core import MacroError, encoded, utcnow, validate_extraction
from dayline_macro.providers import DeepSeek, HTTP
from dayline_macro.review import source_hint
from dayline_macro.service import Service, report_text
from dayline_macro.store import Store
from dayline_macro.worksheets import create_worksheet, ensure_profile, save_markdown


BODY = '测试公告：公司已于2026年10月30日披露新增订单，订单金额为人民币100万元。该段只用于隔离验收。'
URL = 'https://example.org/announcement'


def extraction(packet, *, kind='event', key='test-order', value='', unit='', effective=None):
    return {'facts': [{'kind': kind, 'key': key, 'title': '测试订单披露', 'statement': '公司披露新增订单。',
                       'value': value, 'unit': unit, 'effective_at': effective,
                       'citations': [{'source_id': packet['documents'][0]['id'], 'quote': '公司已于2026年10月30日披露新增订单'}]}],
            'analysis': [{'statement': '订单变化的影响仍需核查履行条件。',
                          'citations': [{'source_id': packet['documents'][0]['id'], 'quote': '订单金额为人民币100万元'}]}],
            'questions': ['订单履行条件是否已经满足？']}


class Response(io.BytesIO):
    def __init__(self, value, content_type='application/json'):
        raw = json.dumps(value, ensure_ascii=False).encode() if isinstance(value, dict) else value.encode()
        super().__init__(raw)
        self.headers = Message()
        self.headers['Content-Type'] = content_type + '; charset=utf-8'


class Opener:
    def __init__(self):
        self.calls = []
        self.responses = {}
        self.failures = []

    def open(self, request, timeout):
        self.calls.append(request.full_url)
        if self.failures:
            raise self.failures.pop(0)
        if request.full_url.endswith('/v1/tools/search'):
            return Response({'results': [{'title': '测试公告', 'url': URL, 'date': None, 'content': ''}]})
        if request.full_url.endswith('/v1/tools/fetch'):
            return Response({'title': '测试公告', 'content': BODY})
        if request.full_url.endswith('/chat/completions'):
            payload = json.loads(request.data)
            if payload.get('thinking') != {'type': 'disabled'}:
                raise AssertionError('Routine extraction must not inherit high-effort thinking defaults')
            packet = json.loads(payload['messages'][1]['content'])
            return Response({'choices': [{'finish_reason': 'stop', 'message': {'content': encoded(extraction(packet))}}],
                             'usage': {'prompt_tokens': 100, 'completion_tokens': 50}})
        value = self.responses.get(request.full_url, '<html><title>测试公告</title><body><p>' + BODY + '</p></body></html>')
        if isinstance(value, Exception):
            raise value
        return Response(value, 'text/html')


class OfflineCodex:
    calls = 0

    def __init__(self, settings, store, check):
        self.check = check

    def research(self, packet, task_id):
        type(self).calls += 1
        self.check()
        return {'title': '隔离测试报告', 'summary': '仅基于测试材料形成的独立宏观报告。',
                'findings': [{'statement': '已有披露，但影响仍有条件。',
                              'source_ids': [packet['documents'][0]['id']]}],
                'uncertainties': ['未核查真实经营资料。']}


class SettingsPaths(unittest.TestCase):
    def test_checkout_named_dayline_research_keeps_independent_data_directories(self):
        test_root = ROOT / 'var/test-runs'
        test_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=test_root) as temp:
            root = Path(temp).resolve() / 'dayline-research'
            macro = root / 'dayline-macro'
            (macro / 'config').mkdir(parents=True)
            shutil.copyfile(ROOT / 'config/settings.toml', macro / 'config/settings.toml')
            data = macro / 'var/macro'
            self.assertEqual(Settings.load(macro).data, data)
            self.assertEqual(Settings.load(macro, data).data, data)
            with self.assertRaises(MacroError):
                Settings.load(macro, root / 'dayline-research/var/desktop')


class Workflow(unittest.TestCase):
    def setUp(self):
        test_root = (ROOT / 'var/test-runs').resolve()
        test_root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=test_root)
        self.assertTrue(Path(self.temp.name).resolve().is_relative_to(test_root))
        self.settings = Settings.load(ROOT, Path(self.temp.name) / 'data')
        self.settings = replace(self.settings, deepseek=dict(self.settings.deepseek, enabled=True))
        self.env = patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'TEST-NOT-A-REAL-KEY'})
        self.env.start()
        self.store = Store(self.settings.data)
        self.opener = Opener()
        def factory(store, settings, task_id, check):
            return HTTP(store, settings, task_id, check, opener=self.opener)
        self.service = Service(self.settings, self.store, http_factory=factory, codex_factory=OfflineCodex)
        OfflineCodex.calls = 0

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def document(self, scope='global', coverage='manual', body=BODY):
        return self.store.add_document(scope, '测试公告', URL, body, coverage=coverage)

    def extract_task(self):
        ident = self.service.queue('extract', 'global')
        self.service.run(ident)
        return ident

    def test_worksheet_after_partial_collection_shows_evidence_and_gap(self):
        self.store.add_source('global', 'direct', URL, '正常来源')
        blocked = 'https://example.org/blocked'
        self.store.add_source('global', 'direct', blocked, '不可访问来源')
        self.opener.responses[blocked] = urllib.error.HTTPError(blocked, 403, 'Forbidden', None, None)
        collect = self.service.queue('collect', 'global')
        with self.assertRaisesRegex(MacroError, '部分更新未完成'):
            self.service.run(collect)
        self.extract_task()
        self.opener.calls.clear()
        sheet = create_worksheet(self.store, 'global').read_text('utf-8')
        self.assertIn('最近一次本范围采集：失败', sheet)
        self.assertIn('不可访问来源** · 失败', sheet)
        self.assertIn(URL, sheet)
        self.assertIn('发布时间 未知', sheet)
        self.assertIn('候选，待核查', sheet)
        self.assertIn('订单履行条件是否已经满足？', sheet)
        self.assertIn('核查状态（待查 / 已查 / 暂无新披露 / 无法访问 / 不适用）：待查', sheet)
        self.assertEqual(self.opener.calls, [])

    def test_new_worksheet_keeps_profile_and_previous_edits_with_scoped_evidence(self):
        self.store.add_instrument({'id': 'sh.510300', 'market': 'sh', 'code': '510300', 'name': '隔离 ETF',
                                   'kind': 'etf', 'industry': 'tdx:test', 'industry_name': '测试行业',
                                   'identity_source': '测试夹具'})
        scope = 'security:sh.510300'
        self.document('global')
        shared = self.document('industry:tdx:test')
        self.document('security:sh.600519', body=BODY + '另一证券专有内容')
        profile = ensure_profile(self.store, scope)
        profile_text = profile.read_text('utf-8')
        self.assertIn('跟踪指数', profile_text)
        save_markdown(profile, profile_text + '\n档案手工记录\n')
        first = create_worksheet(self.store, scope)
        save_markdown(first, first.read_text('utf-8') + '\n本轮手工记录\n')
        second = create_worksheet(self.store, scope)
        latest = second.read_text('utf-8')
        self.assertNotEqual(first, second)
        self.assertIn(first.name, latest)
        self.assertIn('本轮手工记录', first.read_text('utf-8'))
        self.assertIn('档案手工记录', profile.read_text('utf-8'))
        self.assertEqual(latest.count(f'`{shared}`'), 1)
        self.assertIn('industry:tdx:test, global', latest)
        self.assertNotIn('security:sh.600519', latest)

    def test_complete_search_fetch_extract_review_research(self):
        self.store.add_source('global', 'search', '测试公司 公告', '测试检索')
        collect = self.service.queue('collect', 'global', auto_extract=True)
        self.service.run(collect)
        self.assertEqual(self.store.task(collect)['state'], 'completed')
        self.assertEqual(len(self.opener.calls), 3)
        self.assertEqual(OfflineCodex.calls, 0)
        fact = self.store.facts()[0]
        self.assertEqual(fact['status'], 'pending')
        self.store.confirm_fact(fact['id'], True, reviewed=True)
        research = self.service.queue('research', 'global')
        self.service.run(research)
        self.assertEqual(OfflineCodex.calls, 1)
        report = self.store.rows('SELECT * FROM reports')[0]
        self.assertIn(URL, report_text(report))
        self.assertNotIn('body', json.loads(report['snapshot'])['documents'][0])
        self.assertEqual(self.store.rows('SELECT SUM(input_tokens) n FROM requests')[0]['n'], 100)

    def test_invalid_citation_never_creates_facts_or_processing_marker(self):
        self.document()
        class BadDS:
            def __init__(self, *args):
                pass
            def extract(self, packet):
                result = extraction(packet)
                result['facts'][0]['citations'][0]['source_id'] = 'invented-source'
                return result
        self.service.ds_factory = BadDS
        task = self.service.queue('extract', 'global')
        with self.assertRaises(MacroError):
            self.service.run(task)
        self.assertEqual(self.store.task(task)['state'], 'failed')
        self.assertEqual(self.store.facts(), [])
        self.assertEqual(self.store.rows('SELECT * FROM processed_documents'), [])

    def test_fabricated_quote_rejected(self):
        self.document()
        packet = self.service.packet('global')
        value = extraction(packet)
        value['facts'][0]['citations'][0]['quote'] = '原文完全没有的伪造内容'
        with self.assertRaises(MacroError):
            validate_extraction(value, packet)

    def test_truncated_live_style_reply_is_not_parsed_or_committed(self):
        self.document()
        class LengthOpener(Opener):
            def open(self, request, timeout):
                if request.full_url.endswith('/chat/completions'):
                    return Response({'choices': [{'finish_reason': 'length', 'message': {'content': '{unfinished'}}],
                                     'usage': {'prompt_tokens': 100, 'completion_tokens': 4096}})
                return super().open(request, timeout)
        self.opener = LengthOpener()
        task = self.service.queue('extract', 'global')
        with self.assertRaisesRegex(MacroError, '未完整结束'):
            self.service.run(task)
        self.assertEqual(self.store.facts(), [])
        self.assertEqual(self.store.rows('SELECT * FROM processed_documents'), [])
        self.assertEqual(self.store.rows('SELECT output_tokens FROM requests')[0]['output_tokens'], 4096)

    def test_incomplete_metric_is_quarantined_without_weakening_validation(self):
        self.document()
        class MissingTimeDS:
            def __init__(self, *args):
                pass
            def extract(self, packet):
                return extraction(packet, kind='state', key='rate', value='2', unit='%', effective=None)
        self.service.ds_factory = MissingTimeDS
        task = self.service.queue('extract', 'global')
        with self.assertRaisesRegex(MacroError, '生效/报价时间'):
            self.service.run(task)
        self.assertEqual(self.store.facts(), [])
        paths = list((self.settings.data / 'quarantine' / task).glob('*.json'))
        self.assertEqual(len(paths), 1)
        saved = json.loads(paths[0].read_text('utf-8'))
        self.assertIsNone(saved['model_output']['facts'][0]['effective_at'])
        self.assertNotIn('TEST-NOT-A-REAL-KEY', paths[0].read_text('utf-8'))

    def test_retry_attempts_are_counted_and_no_secret_in_error(self):
        self.document()
        task = self.store.enqueue('collect', 'global', {})
        self.store.claim(task, 60)
        self.opener.failures = [urllib.error.URLError('test')]
        http = HTTP(self.store, self.settings, task, lambda: 60, self.opener)
        with patch.object(http, '_delay'):
            http.request(URL, scope='global', purpose='fetch')
        requests = self.store.rows('SELECT * FROM requests')
        self.assertEqual([r['status'] for r in requests], ['network-error', 'success'])

    def test_budget_stops_retries(self):
        limits = dict(self.settings.budget, max_http_attempts_per_run=1)
        settings = replace(self.settings, budget=limits)
        task = self.store.enqueue('collect', 'global', {})
        self.store.claim(task, 60)
        self.opener.failures = [urllib.error.URLError('test')]
        http = HTTP(self.store, settings, task, lambda: 60, self.opener)
        with patch.object(http, '_delay'), self.assertRaisesRegex(MacroError, '预算'):
            http.request(URL, scope='global', purpose='fetch')
        self.assertEqual(len(self.opener.calls), 1)

    def test_auth_failure_not_retried(self):
        self.document()
        task = self.service.queue('extract', 'global')
        self.opener.failures = [urllib.error.HTTPError(URL, 401, 'SECRET-REMOTE-BODY', {}, None)]
        with self.assertRaises(MacroError) as caught:
            self.service.run(task)
        self.assertNotIn('SECRET', str(caught.exception))
        self.assertEqual(len(self.opener.calls), 1)

    def test_partial_collection_keeps_success_and_retry_uses_cache(self):
        self.store.add_source('global', 'direct', URL, '可访问来源')
        bad = 'https://example.org/bad'
        self.store.add_source('global', 'direct', bad, '失败来源')
        self.opener.responses[bad] = urllib.error.HTTPError(bad, 404, 'not found', {}, None)
        task = self.service.queue('collect', 'global')
        with self.assertRaises(MacroError):
            self.service.run(task)
        self.assertEqual(len(self.store.documents(['global'])), 1)
        self.assertEqual(self.store.rows('SELECT status FROM sources WHERE target=?', (bad,))[0]['status'], '失败')
        del self.opener.responses[bad]
        self.store.retry(task)
        self.service.run(task)
        self.assertEqual(self.opener.calls.count(URL), 1)
        self.assertEqual(self.store.task(task)['state'], 'completed')

    def test_same_document_shared_without_copy(self):
        one = self.document('industry:tdx:test')
        two = self.document('security:sh.600000')
        self.assertEqual(one, two)
        self.assertEqual(len(self.store.rows('SELECT * FROM documents')), 1)
        self.assertEqual(len(self.store.rows('SELECT * FROM document_links')), 2)

    def test_security_reuses_global_and_industry_without_technical_database(self):
        self.store.add_instrument({'id': 'sh.600000', 'market': 'sh', 'code': '600000',
                                   'name': '测试证券', 'kind': 'stock', 'industry': 'tdx:test',
                                   'industry_name': '测试行业', 'identity_source': 'test fixture'})
        self.document('global')
        self.document('industry:tdx:test')
        self.document('security:sh.600000')
        packet = self.service.packet('security:sh.600000')
        self.assertEqual(set(packet['scopes']), {'global', 'industry:tdx:test', 'security:sh.600000'})
        self.assertEqual(len(packet['documents']), 1)
        self.assertEqual(packet['instruments'][0]['name'], '测试证券')

    def test_finished_report_does_not_trigger_same_materials_again(self):
        self.document()
        first = self.service.queue('research', 'global')
        self.service.run(first)
        self.assertEqual(self.service.queue('research', 'global'), first)

    def test_research_packet_carries_ds_questions_and_history_cutoff(self):
        self.document()
        self.extract_task()
        packet = self.service.packet('global')
        self.assertIn('订单履行条件', packet['ds_context'][0]['payload']['questions'][0])
        task = self.service.queue('research', 'global')
        self.service.run(task)
        self.assertIsNotNone(self.service.packet('global')['prior_research_cutoff'])

    def test_task_dedup_ignores_snapshot_creation_clock(self):
        self.document()
        first = self.service.queue('research', 'global')
        packet = self.service.packet('global')
        packet['as_of'] = '2026-01-01T00:00:00+00:00'
        self.assertEqual(self.store.enqueue('research', 'global', packet), first)
        self.service.run(first)
        packet['as_of'] = '2026-02-01T00:00:00+00:00'
        self.assertEqual(self.store.enqueue('research', 'global', packet), first)

    def test_only_one_active_worker_can_claim(self):
        first = self.store.enqueue('collect', 'global', {})
        second = self.store.enqueue('collect', 'industry:other', {})
        self.store.claim(first, 60)
        with self.assertRaises(MacroError):
            self.store.claim(second, 60)

    def test_cancellation_preserves_task_and_material(self):
        self.document()
        task = self.service.queue('extract', 'global')
        cancel = Event()
        cancel.set()
        self.service.run(task, cancel)
        self.assertEqual(self.store.task(task)['state'], 'cancelled')
        self.assertEqual(len(self.store.documents(['global'])), 1)
        self.assertEqual(self.opener.calls, [])

    def test_expired_running_task_can_be_recovered_after_restart(self):
        task = self.store.enqueue('collect', 'global', {})
        self.store.claim(task, 60)
        with self.store.connect() as c:
            c.execute("UPDATE tasks SET lease_until='2000-01-01T00:00:00+00:00' WHERE id=?", (task,))
        Store(self.settings.data).recover()
        self.assertEqual(self.store.task(task)['state'], 'failed')
        self.store.retry(task)
        self.store.claim(task, 60)

    def test_snippet_is_not_confirmed_as_original_evidence(self):
        self.document(coverage='snippet')
        self.extract_task()
        with self.assertRaisesRegex(MacroError, '摘要'):
            self.store.confirm_fact(self.store.facts()[0]['id'], True, reviewed=True)

    def metric(self, key, value, unit, date, original=None):
        quote = original or f'测试披露值为 {value}{unit}，记录时间为 {date}。'
        source = self.document(body=BODY + '\n' + quote)
        packet = self.service.packet('global')
        result = extraction(packet, kind='state', key=key, value=value, unit=unit, effective=date)
        result['facts'][0]['citations'] = [{'source_id': source, 'quote': quote}]
        validate_extraction(result, packet)
        task = self.store.enqueue('extract', 'global', {'nonce': str(value) + str(unit) + str(date)})
        self.store.save_extraction(task, 'global', result)
        return next(f for f in self.store.facts() if json.loads(f['payload'])['value'] == value and json.loads(f['payload'])['unit'] == unit)['id']

    def test_wrong_number_or_unit_stays_pending_even_with_real_quote(self):
        when = '2026-01-01T00:00:00+00:00'
        cases = [('7', '%', '公布的增长率为 0.7%。'),
                 ('0.7', '%', '公布的增长率为 −0.7%。'),
                 ('0.7', '%', '本次增幅较上月扩大 0.7 个百分点。'),
                 ('123', '元', '披露的金额为 1,123元。'),
                 ('12', 'bp', '报价变动为 12bps。')]
        for index, (value, unit, quote) in enumerate(cases):
            with self.subTest(quote=quote):
                ident = self.metric(f'rate-{index}', value, unit, when, original=quote)
                review = self.store.fact_review(ident)
                self.assertFalse(review['number_match'])
                self.assertEqual(review['references'][0]['quote'], quote)
                with self.assertRaisesRegex(MacroError, '数值和单位'):
                    self.store.confirm_fact(ident, True, reviewed=True)
        self.assertEqual(len(self.store.facts(status='pending')), len(cases))
        self.assertEqual(self.store.facts(status='confirmed'), [])

    def test_matching_numeric_quote_still_requires_manual_review(self):
        ident = self.metric('amount', '1234.5', '亿元', '2026-01-01T00:00:00+00:00',
                            original='原文披露金额为 １，２３４．５０ 亿元。')
        review = self.store.fact_review(ident)
        self.assertTrue(review['number_match'])
        self.assertEqual(review['references'][0]['url'], URL)
        self.assertEqual(review['references'][0]['hint'], '发布渠道需核实')
        self.assertEqual(source_hint('https://www.stats.gov.cn/sj/'), '政府或公共机构域名')
        self.assertEqual(source_hint('https://www.stats.gov.cn.example.org/'), '发布渠道需核实')
        with self.assertRaisesRegex(MacroError, '核对发布主体'):
            self.store.confirm_fact(ident, True)
        self.store.confirm_fact(ident, True, reviewed=True)
        self.assertEqual(self.store.facts(status='confirmed')[0]['id'], ident)
        audit = self.store.rows("SELECT detail FROM audits WHERE action='confirm' AND target=?", (ident,))
        self.assertIn('事实口径', audit[0]['detail'])

    def test_metric_units_cannot_silently_change(self):
        first = self.metric('rate', '1', '%', '2026-01-01T00:00:00+00:00')
        self.store.confirm_fact(first, True, reviewed=True)
        second = self.metric('rate', '100', 'bp', '2026-02-01T00:00:00+00:00')
        with self.assertRaisesRegex(MacroError, '单位'):
            self.store.confirm_fact(second, True, reviewed=True)
        self.assertEqual(self.store.facts(status='confirmed')[0]['id'], first)

    def test_conflicting_same_date_metric_not_overwritten(self):
        first = self.metric('rate', '1', '%', '2026-01-01T00:00:00+00:00')
        self.store.confirm_fact(first, True, reviewed=True)
        second = self.metric('rate', '2', '%', '2026-01-01T00:00:00+00:00')
        with self.assertRaisesRegex(MacroError, '冲突'):
            self.store.confirm_fact(second, True, reviewed=True)

    def test_metric_history_kept_and_old_state_cannot_replace_new(self):
        first = self.metric('rate', '1', '%', '2026-01-01T00:00:00+00:00')
        self.store.confirm_fact(first, True, reviewed=True)
        second = self.metric('rate', '2', '%', '2026-02-01T00:00:00+00:00')
        self.store.confirm_fact(second, True, reviewed=True)
        old = self.metric('rate', '0', '%', '2025-01-01T00:00:00+00:00')
        with self.assertRaisesRegex(MacroError, '早于'):
            self.store.confirm_fact(old, True, reviewed=True)
        self.assertEqual(len(self.store.facts()), 3)
        self.assertEqual(self.store.facts(status='confirmed')[0]['id'], second)

    def test_future_metric_not_current_state(self):
        future = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
        ident = self.metric('future-rate', '3', '%', future)
        with self.assertRaisesRegex(MacroError, '未来'):
            self.store.confirm_fact(ident, True, reviewed=True)

    def test_long_documents_advance_segments_without_repeating_first_segment(self):
        budget = dict(self.settings.budget, max_chars_per_document=100)
        self.service.settings = replace(self.settings, budget=budget)
        self.document(body=BODY * 8)
        class EmptyDS:
            def __init__(self, *args):
                pass
            def extract(self, packet):
                return {'facts': [], 'analysis': [], 'questions': []}
        self.service.ds_factory = EmptyDS
        first = self.service.queue('extract', 'global')
        self.service.run(first)
        packet = self.service.packet('global', extraction=True)
        self.assertEqual(packet['documents'][0]['next_offset'], 200)
        second = self.service.queue('extract', 'global')
        self.assertNotEqual(first, second)
        self.service.run(second)
        self.assertEqual(self.store.rows('SELECT processed_chars FROM processed_documents')[0]['processed_chars'], 200)

    def test_body_cleanup_keeps_facts_reports_and_protected_evidence(self):
        document = self.document()
        self.extract_task()
        fact = self.store.facts()[0]
        self.store.confirm_fact(fact['id'], False)
        research = self.service.queue('research', 'global')
        self.service.run(research)
        with self.store.connect() as c:
            c.execute("UPDATE documents SET fetched_at='2000-01-01T00:00:00+00:00'")
        self.assertEqual(self.store.cleanup_preview(14), [])  # Not verified yet.
        self.store.verify_document(document, protected=True)
        self.assertEqual(self.store.cleanup_preview(14), [])
        self.store.verify_document(document, protected=False)
        self.assertEqual(self.store.cleanup(14), 1)
        self.assertIsNone(self.store.documents(['global'])[0]['body'])
        self.assertEqual(len(self.store.facts()), 1)
        self.assertEqual(len(self.store.rows('SELECT * FROM reports')), 1)
        self.assertIn('公司已于', self.store.facts()[0]['payload'])

    def test_pending_facts_protect_evidence_from_cleanup(self):
        document = self.document()
        self.extract_task()
        self.store.verify_document(document)
        with self.store.connect() as c:
            c.execute("UPDATE documents SET fetched_at='2000-01-01T00:00:00+00:00'")
        self.assertEqual(self.store.cleanup_preview(14), [])

    def test_future_source_rejected_unknown_date_kept_unknown(self):
        future = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
        with self.assertRaises(MacroError):
            self.store.add_document('global', '未来材料', URL, BODY, future)
        self.document()
        self.assertIsNone(self.store.documents(['global'])[0]['published_at'])

    def test_rss_is_stored_as_lead_not_original_full_text(self):
        source = {'scope': 'global', 'label': 'RSS test', 'target': 'https://example.org/rss'}
        xml = '''<rss><channel><item><title>测试条目</title><link>https://example.org/rss-item</link>
                 <description>测试摘要，尚未抓取原始正文。</description>
                 <pubDate>Fri, 30 Oct 2026 08:00:00 GMT</pubDate></item></channel></rss>'''
        self.assertEqual(self.service._save_public(source, {'body': xml, 'content_type': 'application/rss+xml'}), 1)
        doc = self.store.documents(['global'])[0]
        self.assertEqual(doc['coverage'], 'snippet')
        self.assertEqual(doc['published_at'], '2026-10-30T08:00:00+00:00')

    def test_archived_event_retains_history_and_leaves_active_context(self):
        self.document()
        self.extract_task()
        fact = self.store.facts()[0]
        self.store.confirm_fact(fact['id'], True, reviewed=True)
        self.store.archive_event(fact['id'])
        self.assertEqual(len(self.store.facts()), 1)
        self.assertEqual(self.store.facts(status='confirmed'), [])
        self.assertEqual(self.store.facts()[0]['status'], 'archived')

    def test_codex_launch_budget_counts_each_attempt(self):
        task = self.store.enqueue('research', 'global', {})
        self.store.reserve_codex(task, 1)
        with self.assertRaisesRegex(MacroError, 'Codex'):
            self.store.reserve_codex(task, 1)
        self.assertEqual(len(self.store.rows('SELECT * FROM codex_runs')), 1)

    def test_add_security_prepares_shared_queries_without_network(self):
        item = {'id': 'sh.600000', 'market': 'sh', 'code': '600000', 'name': '测试银行',
                'kind': 'stock', 'industry': 'tdx:bank', 'industry_name': '银行', 'identity_source': 'test'}
        self.service.add_instrument(item)
        self.service.add_instrument(dict(item, id='sz.000001', market='sz', code='000001'))
        self.assertEqual(len(self.store.rows('SELECT * FROM sources')), 3)
        self.assertEqual(self.opener.calls, [])

    def test_disabled_ds_fails_without_using_key_or_network(self):
        self.document()
        self.service.settings = replace(self.settings, deepseek=dict(self.settings.deepseek, enabled=False))
        task = self.service.queue('extract', 'global')
        with self.assertRaisesRegex(MacroError, '尚未启用'):
            self.service.run(task)
        self.assertEqual(self.opener.calls, [])

    def test_reports_with_unknown_sources_are_not_saved(self):
        self.document()
        class BadCodex(OfflineCodex):
            def research(self, packet, task_id):
                value = super().research(packet, task_id)
                value['findings'][0]['source_ids'] = ['unknown']
                return value
        self.service.codex_factory = BadCodex
        task = self.service.queue('research', 'global')
        with self.assertRaises(MacroError):
            self.service.run(task)
        self.assertEqual(self.store.rows('SELECT * FROM reports'), [])

    def test_monthly_paid_budget_does_not_block_public_source(self):
        self.document()
        settings = replace(self.settings, budget=dict(self.settings.budget, max_paid_attempts_per_month=1))
        task = self.store.enqueue('collect', 'global', {})
        self.store.claim(task, 60)
        self.store.reserve_request(task, 'deepseek', 'search', 'global', settings.budget)
        with self.assertRaisesRegex(MacroError, '本月'):
            self.store.reserve_request(task, 'deepseek', 'fetch', 'global', settings.budget)
        self.store.reserve_request(task, 'public', 'fetch', 'global', settings.budget)

    def test_configuration_does_not_read_secrets_and_rejects_technical_data(self):
        with patch.object(Settings, 'credentials', side_effect=AssertionError('no key reads')):
            Settings.load(ROOT, Path(self.temp.name) / 'safe')
        with self.assertRaises(MacroError):
            Settings.load(ROOT, ROOT.parent / 'dayline-research/var/desktop')

    def test_no_technical_imports_or_database_access(self):
        for path in (ROOT / 'src').rglob('*.py'):
            source = path.read_text('utf-8')
            self.assertNotIn('from dayline_research', source)
            self.assertNotIn('import dayline_research', source)
            self.assertNotIn('research.sqlite3', source)

    def test_quarantined_entries_reads_actual_quarantine_files(self):
        from dayline_macro.number_review import quarantined_entries

        self.document()
        bad = lambda packet: {
            'facts': [{'kind': 'state', 'key': 'order', 'title': '订单金额', 'statement': '公司披露订单金额。',
                       'value': '100', 'unit': '', 'effective_at': None,
                       'citations': [{'source_id': packet['documents'][0]['id'], 'quote': '订单金额为人民币100万元'}]}],
            'analysis': [], 'questions': []}

        class BadDS(DeepSeek):
            def extract(self, packet):
                return bad(packet)

        self.service.ds_factory = BadDS
        task = self.service.queue('extract', 'global')
        with self.assertRaises(MacroError):
            self.service.run(task)
        entries, errors = quarantined_entries(self.store, task)
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]['id'].startswith('quarantine:'))
        self.assertTrue(entries[0]['missing_time'])
        self.assertTrue(errors)

    def test_cleanup_protects_pending_extract_packet_documents(self):
        doc_id = self.document()
        old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec='seconds')
        with self.store.connect() as c:
            c.execute('UPDATE documents SET fetched_at=?, verified_at=? WHERE id=?', (old, old, doc_id))
        self.service.queue('extract', 'global')
        self.assertEqual(self.store.cleanup_preview(14), [])
        self.assertEqual(self.store.cleanup(14), 0)

    def test_deepseek_uses_configured_base_url_without_doubling_v1(self):
        settings = replace(self.settings, deepseek=dict(self.settings.deepseek, base_url='https://api.deepseek.com/v1'))
        task = self.store.enqueue('collect', 'global', {})
        self.store.claim(task, 60)
        http = HTTP(self.store, settings, task, lambda: 30, opener=self.opener)
        ds = DeepSeek(settings, http)
        ds.search('测试', 'global')
        self.assertEqual(self.opener.calls[-1], 'https://api.deepseek.com/v1/tools/search')


if __name__ == '__main__':
    unittest.main()
