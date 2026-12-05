"""Exercise the shared workspace and a cooperative close with isolated state."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from dayline_joint import dashboard
from dayline_joint.portfolio_ui import HoldingDialog
from dayline_joint.ui import Window as JointWindow

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT / component / 'src') for component in ('dayline-research', 'dayline-macro')]
from dayline_macro.config import Settings
from dayline_macro.store import Store
from dayline_macro.ui import Window as MacroWindow
from dayline_research.desktop.ui import MainWindow as TechnicalWindow


class DashboardTest(unittest.TestCase):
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
                workbench.navigate('今日')
                self.assertIs(workbench.stack.currentWidget(), workbench.home)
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
