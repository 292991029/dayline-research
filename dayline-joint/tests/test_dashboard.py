"""Exercise the shared workspace and a cooperative close with isolated state."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from dayline_joint import cli, dashboard, research_home
from dayline_joint.portfolio_ui import HoldingDialog
from dayline_joint.store import Store as JointStore
from dayline_joint.ui import Window as JointWindow

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT / component / 'src') for component in ('dayline-research', 'dayline-macro')]
from dayline_macro.config import Settings
from dayline_macro.store import Store
from dayline_macro.ui import Window as MacroWindow
from dayline_research.desktop.ui import MainWindow as TechnicalWindow


class DashboardTest(unittest.TestCase):
    def test_cli_home_uses_shared_dashboard(self):
        args = cli.parser().parse_args(['gui', '--home'])
        with patch.object(dashboard, 'run', return_value=0) as run:
            self.assertEqual(cli.dispatch(args), 0)
        run.assert_called_once_with(args.project, args.data, initial_page='训练')

    def test_portable_home(self):
        with TemporaryDirectory() as directory:
            project = Path(directory)
            store = JointStore(project / 'joint')
            self.assertEqual(research_home.training_items(project, store), [])
            (store.root / 'research-index.json').write_text(
                '[{"question":"Example","status":"open","next_step":"check","source":"a.md"}]',
                encoding='utf8')
            self.assertEqual(research_home.training_items(project, store)[0][-1], 'record:0')
            self.assertIn('Example', research_home.render(project, store))
            self.assertIn('H20', research_home.h20_status(store))

    def test_scroll_and_cancel_on_close(self):
        app = QApplication.instance() or QApplication([])

        def wait_until(condition):
            deadline = time.monotonic() + 5
            while not condition() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            self.assertTrue(condition())

        with TemporaryDirectory() as directory:
            root = Path(directory)
            with patch('dayline_research.desktop.ui.QTimer.singleShot'):
                technical = TechnicalWindow(PROJECT / 'dayline-research', root / 'technical', embedded=True)
            settings = Settings.load(PROJECT / 'dayline-macro', root / 'macro')
            macro = MacroWindow(settings, Store(settings.data), embedded=True)
            joint = JointWindow(PROJECT, root / 'joint', home=True, embedded=True)
            workbench = dashboard.Dashboard(technical, macro, joint)
            workbench.resize(1180, 710)
            workbench.show()
            try:
                app.processEvents()
                for view in (technical, macro, joint):
                    self.assertIs(view.window(), workbench)
                wheel = QWheelEvent(
                    QPointF(12, 12), QPointF(24, 24), QPoint(), QPoint(0, -120),
                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.ScrollUpdate, False,
                )
                app.sendEvent(workbench.scroll.viewport(), wheel)
                self.assertGreater(workbench.scroll.verticalScrollBar().value(), 0)
                self.assertIs(workbench.stack.currentWidget(), workbench.home)
                workbench.navigate('宏观详情')
                self.assertTrue(macro.isVisible())
                workbench.navigate('持仓')
                self.assertTrue(workbench.portfolio_frame.isVisible())
                self.assertFalse(workbench.training_frame.isVisible())
                workbench.navigate('训练')
                self.assertTrue(workbench.training_frame.isVisible())
                self.assertFalse(workbench.portfolio_frame.isVisible())
                workbench.navigate('今日')
                self.assertIs(workbench.stack.currentWidget(), workbench.home)
                self.assertTrue(workbench.portfolio_frame.isVisible() and workbench.training_frame.isVisible())
                entry = HoldingDialog(workbench.portfolio, '测试账户', '')
                entry.market.setCurrentIndex(entry.market.findData('sz'))
                entry.security.setText('000001')
                entry.quantity.setText('200')
                entry.sellable.setText('100')
                entry.cost.setText('12.45')
                entry.save()
                workbench.portfolio.refresh()
                workbench.portfolio.account.setEditText('测试账户')
                self.assertEqual(workbench.portfolio.table.item(0, 0).text(), 'sz.000001')
                self.assertEqual(workbench.portfolio.table.item(0, 1).text(), '200')
                pasted = HoldingDialog(workbench.portfolio, '测试账户', '')
                pasted.security.setText(' sh600519 ')
                pasted.quantity.setText('100')
                pasted.save()
                workbench.portfolio.refresh()
                codes = [workbench.portfolio.table.item(r, 0).text() for r in range(workbench.portfolio.table.rowCount())]
                self.assertIn('sh.600519', codes)

                def wait_for_cancel(progress):
                    for _ in range(300):
                        progress('正在读取日线')
                        time.sleep(0.01)

                technical.submit(wait_for_cancel, lambda _: None, title='验证取消', cancellable=True)
                wait_until(lambda: any('读取日线' in item[1] for item in technical.background_tasks()))
                workbench.refresh()
                self.assertIn('验证取消', workbench.activity_text.text())
                self.assertTrue(workbench.stop_button.isVisible())
                with patch.object(dashboard, 'QMessageBox') as prompt:
                    prompt.ButtonRole = QMessageBox.ButtonRole
                    dialog = prompt.return_value
                    wait, stop, back = object(), object(), object()
                    dialog.addButton.side_effect = [wait, stop, back]
                    dialog.clickedButton.return_value = stop
                    workbench.close()
                wait_until(lambda: not workbench.isVisible() and not technical.jobs)
                self.assertIn('已停止', technical.last_task)
            finally:
                technical.cancel_background()
                technical.pool.waitForDone(5000)
                app.processEvents()
                workbench.close()

    def test_lazy_workbenches_scan_cancel_and_trend_bounds(self):
        from dayline_joint.desk import Trend
        app = QApplication.instance() or QApplication([])
        trend = Trend()
        trend.resize(400, 180)
        trend.load({'dates': ['2026-12-01', '2026-12-02', '2026-12-03'],
                    'quotes': {'sh.512890': {'ret': [0.01, -0.005]}}})
        trend.grab()

        with TemporaryDirectory() as directory:
            root = Path(directory)
            created = []
            settings = Settings.load(PROJECT / 'dayline-macro', root / 'macro')
            macro_store = Store(settings.data)
            joint = JointWindow(PROJECT, root / 'joint', home=True, embedded=True)

            def make_tech():
                created.append('tech')
                with patch('dayline_research.desktop.ui.QTimer.singleShot'):
                    return TechnicalWindow(PROJECT / 'dayline-research', root / 'technical', embedded=True)

            def make_macro():
                created.append('macro')
                return MacroWindow(settings, macro_store, embedded=True)

            workbench = dashboard.Dashboard(
                make_tech, make_macro, joint,
                macro_store=macro_store, tech_project=PROJECT / 'dayline-research',
            )
            try:
                self.assertEqual(created, [])
                self.assertIsNone(workbench.technical)
                self.assertIsNone(workbench.macro)
                workbench.navigate('宏观详情')
                self.assertEqual(created, ['macro'])
                self.assertIsNotNone(workbench.macro)
                self.assertIsNone(workbench.technical)
                workbench.navigate('技术详情')
                self.assertEqual(created, ['macro', 'tech'])
                self.assertIsNotNone(workbench.technical)
                tab_labels = [workbench.technical.tabs.tabText(i)
                              for i in range(workbench.technical.tabs.count())]
                self.assertNotIn('持仓记账', tab_labels)

                def slow_scan(_project, _extras, progress):
                    for _ in range(200):
                        progress('测试取消')
                        time.sleep(0.01)
                    return {}

                with patch.object(dashboard.obs, 'scan', side_effect=slow_scan):
                    workbench.scan()
                    self.assertTrue(workbench.scanning)
                    workbench.cancel_background()
                    deadline = time.monotonic() + 5
                    while workbench.scanning and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(0.01)
                    self.assertFalse(workbench.scanning)
                    self.assertTrue(workbench.refresh_button.isEnabled())
                    self.assertIn('取消', workbench.scan_error)
            finally:
                workbench.cancel_background()
                workbench.scan_pool.waitForDone(5000)
                if workbench.technical is not None:
                    workbench.technical.pool.waitForDone(5000)
                app.processEvents()
                workbench.close()
