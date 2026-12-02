"""Watch convenience, immutable notes and portable source configuration."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from dayline_research.desktop.insights import comparison,parse_codes,evidence
from dayline_research.desktop.paths import market_paths,configure_source
from dayline_research.desktop.store import Store


def payload(day='2026-10-20'):
    return {'instrument':'sh.600000','data_date':day,'rating':'偏买入','technical_score':100,
            'features':{'r20':.1,'ma20_gap':.02,'atr14':.01,'ma20_ma60':.01,'slope20':.01},
            'levels':{'support':9,'resistance':12,'stop':8,'target':14},'action_dates':[],
            'chart':[{'date':'2026-10-21','low':7,'high':15}]}


class WorkspaceTests(unittest.TestCase):
    def test_codes_preserve_zero_deduplicate_and_reject_partial_input(self):
        self.assertEqual(parse_codes('000001，600000\n000001;510300'),['000001','600000','510300'])
        self.assertEqual(parse_codes('000001,\n600000,'),['000001','600000'])
        for text in ['000001 bad','12345','１２３４５６','600000600001','']:
            with self.assertRaises(ValueError):parse_codes(text)

    def test_comparison_preserves_reports_and_detects_condition_change(self):
        old=payload();new=payload('2026-10-21');new['features']['ma20_gap']=-.01
        original=copy.deepcopy([old,new]);lines='\n'.join(comparison(new,old))
        self.assertIn('价格与MA20关系',lines);self.assertIn('-3.00 个百分点',lines)
        self.assertIn('止损曾触及',lines);self.assertEqual([old,new],original)

    def test_corporate_action_blocks_price_comparison(self):
        old=payload();new=payload('2026-10-21');new['action_dates']=['2026-10-21']
        lines='\n'.join(comparison(new,old))
        self.assertIn('暂停跨价格坐标',lines);self.assertNotIn('止损曾触及',lines)

    def test_evidence_zero_and_waiting_rating_do_not_imply_positive_condition(self):
        p=payload();p['features']['ma20_gap']=0;p['rating']='等待回落'
        rows=evidence(p);self.assertEqual(rows[0][2],-15)
        self.assertEqual(50+sum(r[2] for r in rows),70)

    def test_notes_and_grouping_survive_backup_without_mutating_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);s=Store(root/'one');s.add('sh.600000','600000','测试','stock')
            p=payload();sha=s.snapshot(p)
            rid=s.save_report('sh.600000',p['data_date'],'v1',sha,False,p,'# 原报告')
            before=s.report('sh.600000')
            s.add_research_note('sh.600000',rid,'观察MA20关系')
            s.add_research_note('sh.600000',rid,'后续复盘补充')
            s.set_setting('watch_metadata',{'sh.600000':{'pinned':True,'group':'银行'}})
            fresh=Store(root/'two');fresh.restore(s.backup(root/'backup.zip'))
            self.assertEqual(len(fresh.research_notes('sh.600000')),2)
            self.assertEqual(fresh.research_notes('sh.600000')[0]['text'],'后续复盘补充')
            self.assertEqual(fresh.report('sh.600000'),before)
            self.assertTrue(fresh.setting('watch_metadata')['sh.600000']['pinned'])
            with self.assertRaises(ValueError):fresh.add_research_note('sh.600000',rid,'  ')

    def test_source_root_can_be_relative_after_moving_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'config').mkdir()
            (root/'config/desktop-paths.json').write_text(json.dumps({'source_root':'market'}),'utf8')
            source,paths=market_paths(root)
            self.assertEqual(paths['sz'],root/'market/vipdoc/sz/lday')
            with self.assertRaises(ValueError):configure_source(root,root/'missing')
            self.assertEqual(market_paths(root)[0],source)


if __name__=='__main__':unittest.main()
