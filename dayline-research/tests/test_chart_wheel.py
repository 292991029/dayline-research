"""Wheel routing follows the visible chart bounds, including stale Qt targets."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import unittest
from PySide6.QtCore import Qt,QPoint,QPointF
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication,QScrollArea,QWidget,QVBoxLayout,QLabel
from dayline_research.desktop.charts import CandleChart
from dayline_research.desktop.scrolling import ChartRangeSelector


class ChartWheelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.scroll=QScrollArea()
        self.scroll.setWidgetResizable(True)
        page=QWidget()
        layout=QVBoxLayout(page)
        self.heading=QLabel('Page above chart')
        self.heading.setFixedHeight(80)
        self.selector=ChartRangeSelector()
        for label,count in [('60',60),('120',120),('250',250)]:self.selector.addItem(label,count)
        self.selector.setCurrentIndex(1)
        self.selector.currentIndexChanged.connect(lambda _:self.chart.set_range(self.selector.currentData()))
        layout.addWidget(self.heading)
        layout.addWidget(self.selector)
        self.chart=CandleChart()
        self.chart.setFixedHeight(410)
        rows=[dict(date='2026-10-20',open=10,close=11,high=12,low=9,ma20=10,ma60=10,volume=100) for _ in range(300)]
        self.chart.set_data(rows,{})
        layout.addWidget(self.chart)
        self.details=QLabel('Page below chart')
        self.details.setFixedHeight(500)
        layout.addWidget(self.details)
        self.scroll.setWidget(page)
        self.scroll.resize(680,440)
        self.scroll.show()
        self.app.processEvents()
        self.bar=self.scroll.verticalScrollBar()
        self.assertGreater(self.bar.maximum(),0)

    def tearDown(self):
        self.scroll.close()
        self.scroll.deleteLater()
        self.app.processEvents()

    def send_wheel(self,global_point,delta=-120,phase=Qt.ScrollPhase.NoScrollPhase):
        # Model an ongoing wheel stream still addressed to the chart after the
        # pointer left it. Global position is the actual pointer location.
        event=QWheelEvent(QPointF(150,100),QPointF(global_point),QPoint(),QPoint(0,delta),
            Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier,phase,False)
        QApplication.sendEvent(self.chart,event)
        self.app.processEvents()
        return event

    def test_inside_chart_zooms_without_scrolling_page(self):
        before=self.bar.value()
        point=self.chart.mapToGlobal(QPoint(150,100))
        self.send_wheel(point,120)
        self.assertLess(self.chart.view_count,120)
        self.assertEqual(self.bar.value(),before)

    def test_zoom_then_pointer_leaves_chart_scrolls_page(self):
        self.send_wheel(self.chart.mapToGlobal(QPoint(150,100)),120)
        count=self.chart.view_count
        before=self.bar.value()
        self.send_wheel(self.heading.mapToGlobal(self.heading.rect().center()))
        self.assertEqual(self.chart.view_count,count,'Chart must not zoom after pointer leaves')
        self.assertGreater(self.bar.value(),before,'Wheel must reach page scroll area')

    def test_wheel_update_phase_after_leaving_scrolls_page(self):
        self.send_wheel(self.chart.mapToGlobal(QPoint(150,100)),120,Qt.ScrollPhase.ScrollBegin)
        count=self.chart.view_count
        self.send_wheel(self.heading.mapToGlobal(self.heading.rect().center()),-120,Qt.ScrollPhase.ScrollUpdate)
        self.assertEqual(self.chart.view_count,count)
        self.assertGreater(self.bar.value(),0)

    def test_clipped_chart_area_does_not_capture_footer_wheel(self):
        # Local coordinates remain inside the widget but outside its visible
        # viewport; this is not an active chart region.
        point=self.chart.mapToGlobal(QPoint(150,405))
        self.assertTrue(self.chart.rect().contains(self.chart.mapFromGlobal(point)))
        self.assertFalse(self.chart.visibleRegion().contains(self.chart.mapFromGlobal(point)))
        count=self.chart.view_count
        self.send_wheel(point)
        self.assertEqual(self.chart.view_count,count)
        self.assertGreater(self.bar.value(),0)

    def test_empty_chart_allows_page_scroll(self):
        self.chart.set_data([],{})
        self.send_wheel(self.chart.mapToGlobal(QPoint(150,100)))
        self.assertEqual(self.chart.view_count,120)
        self.assertGreater(self.bar.value(),0)

    def test_range_selector_scrolls_page_instead_of_changing_range(self):
        count=self.chart.view_count
        point=self.selector.mapToGlobal(self.selector.rect().center())
        event=QWheelEvent(QPointF(self.selector.rect().center()),QPointF(point),QPoint(),QPoint(0,-120),
            Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier,Qt.ScrollPhase.NoScrollPhase,False)
        QApplication.sendEvent(self.selector,event)
        self.app.processEvents()
        self.assertEqual(self.selector.currentData(),120)
        self.assertEqual(self.chart.view_count,count)
        self.assertGreater(self.bar.value(),0)

    def test_reenter_chart_restores_zoom_without_scroll_lock(self):
        self.send_wheel(self.chart.mapToGlobal(QPoint(150,100)),120)
        self.send_wheel(self.heading.mapToGlobal(self.heading.rect().center()))
        self.bar.setValue(0)
        self.app.processEvents()
        count=self.chart.view_count
        self.send_wheel(self.chart.mapToGlobal(QPoint(150,100)),120)
        self.assertLess(self.chart.view_count,count)
        self.assertEqual(self.bar.value(),0)


if __name__=='__main__':unittest.main()
