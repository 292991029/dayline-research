"""Historical report switching clears unrelated auxiliary graphics."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import unittest
from copy import deepcopy
from PySide6.QtWidgets import QApplication
from dayline_research.desktop.auxiliary_view import AuxiliaryView
from dayline_research.desktop.themes import DARK, LIGHT
from dayline_research.research.technical_auxiliary import build_auxiliary
try:
    from tests.test_technical_auxiliary import bars, actions, capital, PRIMARY
except ImportError:
    from test_technical_auxiliary import bars, actions, capital, PRIMARY


class AuxiliaryViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_report_switch_and_legacy_missing_states_never_reuse_graphs(self):
        view = AuxiliaryView()
        payload = {'auxiliary': build_auxiliary(bars(), actions([capital()]), 'stock', PRIMARY)}
        original = deepcopy(payload)
        view.resize(850, 700)
        view.set_payload(payload)
        view.show(); self.app.processEvents()
        self.assertTrue(view.clock_chart.hit_points)
        self.assertTrue(view.chip_chart.hit_points)
        self.assertIn('支持依据', view.evidence_browser.toPlainText())
        view.set_payload({'auxiliary': build_auxiliary(bars(), actions(), 'etf', PRIMARY)})
        self.app.processEvents()
        self.assertEqual(view.chip_chart.hit_points, [])
        self.assertIn('筹码不可用', view.cards['chip'].value.text())
        self.assertTrue(view.clock_chart.hit_points)
        view.set_payload({'rating': '中性观察'})
        self.app.processEvents()
        self.assertIsNone(view.clock_chart.data)
        self.assertIsNone(view.chip_chart.data)
        self.assertIn('旧版', view.basis.text())
        view.set_payload(None)
        self.assertIn('尚无有效报告', view.basis.text())
        self.assertEqual(payload, original)
        view.close()

    def test_both_charts_follow_theme_and_render_small_view(self):
        view = AuxiliaryView()
        view.set_payload({'auxiliary': build_auxiliary(bars(), actions([capital()]), 'stock', PRIMARY)})
        for colors in (DARK, LIGHT):
            view.set_colors(colors)
            view.resize(720, 600)
            view.show(); self.app.processEvents()
            self.assertEqual(view.clock_chart.colors, colors)
            self.assertEqual(view.chip_chart.colors, colors)
            self.assertFalse(view.grab().isNull())
        view.close()


if __name__ == '__main__':
    unittest.main()
