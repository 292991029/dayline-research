"""Daily-only transport, exact DAY encoding, locked append and startup updates."""
import io
import json
import struct
import tempfile
import unittest
import urllib.error
import zipfile
from datetime import date, datetime
from pathlib import Path

from dayline_research.adapters.tdx_daily import DailyQuote, PackageNotPublished, fetch_package, parse_package
from dayline_research.desktop.freshness import TZ
from dayline_research.desktop.source_update import append_record, update_source
from dayline_research.desktop.task_control import TaskCancelled


DAY = date(2026, 11, 4)
NOW = datetime(2026, 11, 4, 16, tzinfo=TZ)


def quote(ident='sh.600000', session=DAY, volume=123456):
    return DailyQuote(ident, session, 10, 12, 9, 11, 1234567, volume, 12, 8)


def archive_blob(day=DAY):
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for market, code in [('sh', '000001'), ('sz', '399001'), ('bj', '920000')]:
            cod = bytearray(150);cod[:6] = code.encode('ascii')
            block = bytearray(512)
            struct.pack_into('<4d', block, 12, 10, 12, 9, 11)
            struct.pack_into('<Q', block, 56, 123456)
            struct.pack_into('<d', block, 72, 1234567)
            archive.writestr(f'{market}{day:%y%m%d}.cod', cod)
            archive.writestr(f'{market}{day:%y%m%d}.md1', block)
    return output.getvalue()


def project_at(root):
    project = root/'project';(project/'config').mkdir(parents=True)
    source = root/'source'
    (project/'config/desktop-paths.json').write_text(json.dumps({'source_root': str(source)}), 'utf8')
    for market, code in [('sh', '000001'), ('sz', '399001')]:
        path = source/'vipdoc'/market/'lday'/f'{market}{code}.day'
        path.parent.mkdir(parents=True)
        path.write_bytes(quote(f'{market}.{code}', date(2026, 11, 3)).day_record(100, True))
    return project, source


class DailyPackageTests(unittest.TestCase):
    def test_parser_verifies_inner_date_and_rejects_history_zip(self):
        result = parse_package(archive_blob(), DAY)
        self.assertEqual(result['sh.000001'].close, 11)
        with self.assertRaises(ValueError):parse_package(archive_blob(date(2026, 11, 3)), DAY)
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:archive.writestr('sh/lday/sh000001.day', bytes(32))
        with self.assertRaises(ValueError):parse_package(output.getvalue(), DAY)

    def test_exact_encoding_for_stock_etf_index_and_overflow_volume(self):
        bar = quote(volume=8_134_512_542)
        record = bar.day_record(100)
        raw = struct.unpack('<5If2I', record)
        self.assertEqual(raw[:5], (20261104, 1000, 1200, 900, 1100))
        self.assertEqual(raw[6:], (81_345_125, 0xc3640000 | 42))
        self.assertEqual(struct.unpack_from('<I', quote().day_record(1000), 4)[0], 10000)
        self.assertEqual(struct.unpack_from('<I', quote().day_record(100, True), 28)[0], 12 | (8 << 16))

    def test_zero_bar_is_not_written_and_bad_ohlc_is_rejected(self):
        self.assertIsNone(DailyQuote('sh.600000', DAY, 0, 0, 0, 0, 0, 0, 0, 0).day_record(100))
        with self.assertRaises(ValueError):DailyQuote('sh.600000', DAY, 10, 9, 8, 11, 1, 1, 0, 0).day_record(100)

    def test_valid_cache_needs_no_network_and_404_is_pending(self):
        class NoNetwork:
            def open(self, *args, **kwargs):raise AssertionError('Unexpected network request')
        class Missing:
            def open(self, request, **kwargs):
                raise urllib.error.HTTPError(request.full_url, 404, 'missing', {}, None)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'20261104.zip').write_bytes(archive_blob())
            rows, evidence = fetch_package(DAY, root, NoNetwork())
            self.assertTrue(evidence['cached']);self.assertEqual(len(rows), 3)
            with self.assertRaises(PackageNotPublished):fetch_package(date(2026, 11, 5), root, Missing())
            self.assertFalse((root/'20261105.zip').exists())


class SourceUpdateTests(unittest.TestCase):
    def test_cancel_before_last_benchmark_preserves_retry_eligibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, source = project_at(root)

            def fetcher(day, cache):
                return {ident: quote(ident, day) for ident in ('sh.000001', 'sz.399001')}, {}

            def progress(message):
                if message.endswith('2/2'):
                    raise TaskCancelled()

            stopped = update_source(project, [], root/'state', progress, now=NOW, fetcher=fetcher)
            self.assertEqual((stopped['status'], stopped['appended']), ('cancelled', 1))
            self.assertTrue(stopped['source_after']['download_due'])
            retry = update_source(project, [], root/'state', now=NOW, fetcher=fetcher)
            self.assertEqual((retry['status'], retry['appended']), ('updated', 1))

    def test_append_preserves_every_old_byte_backup_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp);path = root/'stock.day';saved = root/'backup/stock.day'
            original = quote(session=date(2026, 11, 3)).day_record(100)
            path.write_bytes(original)
            record = quote().day_record(100)
            self.assertTrue(append_record(path, record, saved))
            self.assertEqual(path.read_bytes(), original+record)
            self.assertEqual(saved.read_bytes(), original)
            self.assertFalse(append_record(path, record, saved))
            self.assertEqual(path.read_bytes(), original+record)

    def test_empty_or_truncated_history_is_not_silently_rebuilt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp);path = root/'stock.day'
            for blob in [b'', bytes(33)]:
                path.write_bytes(blob)
                with self.assertRaises(ValueError):append_record(path, quote().day_record(100), root/'backup.day')
                self.assertEqual(path.read_bytes(), blob)

    def test_stale_benchmarks_update_once_and_second_launch_has_zero_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp);project, source = project_at(root);calls = []
            def fetcher(day, cache):
                calls.append(day)
                return {ident: quote(ident, day) for ident in ('sh.000001', 'sz.399001')}, {'session': day.isoformat()}
            first = update_source(project, [], root/'state', now=NOW, fetcher=fetcher)
            self.assertEqual(first['status'], 'updated');self.assertEqual(first['appended'], 2)
            self.assertEqual(first['source_after']['status'], 'current')
            second = update_source(project, [], root/'state', now=NOW, fetcher=fetcher)
            self.assertEqual(second['status'], 'skipped');self.assertEqual(calls, [DAY])
            self.assertEqual((source/'vipdoc/sh/lday/sh000001.day').stat().st_size, 64)

    def test_before_cutoff_and_unpublished_package_do_not_mutate_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp);project, source = project_at(root)
            path = source/'vipdoc/sh/lday/sh000001.day';original = path.read_bytes()
            def pending(day, cache):raise PackageNotPublished('尚未发布')
            early = update_source(project, [], root/'state', now=NOW.replace(hour=15, minute=44), fetcher=pending)
            self.assertEqual(early['status'], 'skipped')
            result = update_source(project, [], root/'state', now=NOW, fetcher=pending)
            self.assertEqual(result['status'], 'pending');self.assertEqual(result['appended'], 0)
            self.assertEqual(path.read_bytes(), original)

    def test_wrong_date_or_missing_required_security_cannot_partially_write_a_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp);project, source = project_at(root)
            path = source/'vipdoc/sh/lday/sh000001.day';original = path.read_bytes()
            def bad(day, cache):return {'sh.000001': quote('sh.000001', day)}, {}
            result = update_source(project, [], root/'state', now=NOW, fetcher=bad)
            self.assertEqual(result['status'], 'failed');self.assertEqual(path.read_bytes(), original)


if __name__ == '__main__':unittest.main()
