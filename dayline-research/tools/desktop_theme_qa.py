"""Theme acceptance on isolated cached QA data. No formal watchlist changes."""
from __future__ import annotations
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
import sys,time,sqlite3,json
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from dayline_research.desktop.store import Store
from dayline_research.desktop.ui import MainWindow,TradeDialog
from dayline_research.desktop.themes import PALETTES,system_theme


def main():
    output=ROOT/'var/desktop_theme_qa'
    output.mkdir(parents=True,exist_ok=True)
    source=ROOT/'var/desktop_qa/research.sqlite3'
    assert source.exists(),'Run tools/desktop_qa.py first for cached real-data samples'
    with sqlite3.connect(source) as original,sqlite3.connect(output/'research.sqlite3') as target:
        original.backup(target)
    store=Store(output)
    store.set_setting('auto_check',False)
    store.set_setting('theme','system')
    app=QApplication([])
    window=MainWindow(ROOT,output)
    window.resize(1440,1000)
    window.show()
    until=time.perf_counter()+15
    while (window.jobs or not window.displayed_report) and time.perf_counter()<until:
        app.processEvents();time.sleep(.01)
    assert window.displayed_report and window.chart.rows and not window.jobs
    window.notice.setText('主题预览 · 真实本地行情 / 验收模拟持仓 · 与正式关注清单独立')
    instrument=window.current
    report_id=window.displayed_report['id']
    quote=window.quote_cards['close'].value.text()
    samples={}
    for mode in ('dark','light','dark'):
        window.theme_select.setCurrentIndex(window.theme_select.findData(mode))
        for _ in range(4):app.processEvents()
        assert window.resolved_theme==mode
        assert window.store.setting('theme')==mode
        assert window.chart.colors is PALETTES[mode]
        assert window.current==instrument and window.displayed_report['id']==report_id
        assert window.quote_cards['close'].value.text()==quote
        assert PALETTES[mode]['text'] in window.quote_cards['close'].value.styleSheet()
        assert window.tabs.widget(0).horizontalScrollBar().maximum()==0
        shot=window.grab()
        assert shot.toImage().pixelColor(4,4).name()==PALETTES[mode]['background']
        assert shot.save(str(output/f'{mode}.png'))
        window.reference_toggle.setChecked(True)
        app.processEvents()
        assert window.grab().save(str(output/f'{mode}_references.png'))
        window.reference_toggle.setChecked(False)
        dialog=TradeDialog(window)
        dialog.show()
        app.processEvents()
        assert dialog.grab().save(str(output/f'{mode}_dialog.png'))
        dialog.close()
        window.tabs.setCurrentIndex(1)
        app.processEvents()
        assert window.grab().save(str(output/f'{mode}_report.png'))
        window.tabs.setCurrentIndex(2)
        app.processEvents()
        assert window.grab().save(str(output/f'{mode}_ledger.png'))
        window.tabs.setCurrentIndex(0)
        window.resize(1020,720)
        app.processEvents()
        assert window.width()==1020
        assert window.tabs.widget(0).horizontalScrollBar().maximum()==0
        assert window.grab().save(str(output/f'{mode}_compact.png'))
        window.resize(1440,1000)
        samples[mode]='passed'
    # Simulate platform appearance notifications without changing Windows settings.
    with patch('dayline_research.desktop.ui.system_theme',return_value='light'):
        window.theme_select.setCurrentIndex(window.theme_select.findData('system'))
        assert window.resolved_theme=='light'
    with patch('dayline_research.desktop.ui.system_theme',return_value='dark'):
        app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
        app.processEvents()
        assert window.resolved_theme=='dark'
    with patch('dayline_research.desktop.ui.system_theme',return_value='light'):
        app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Light)
        app.processEvents()
        assert window.resolved_theme=='light'
    window.theme_select.setCurrentIndex(window.theme_select.findData('dark'))
    app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Light)
    assert window.resolved_theme=='dark','Manual choice must ignore system change'
    window.close()
    again=MainWindow(ROOT,output)
    assert again.theme_preference=='dark' and again.resolved_theme=='dark'
    assert again.theme_select.currentData()=='dark'
    again.auto_timer.stop()
    until=time.perf_counter()+10
    while again.jobs and time.perf_counter()<until:app.processEvents();time.sleep(.01)
    again.close()
    result={'manual_themes':samples,'persistence':'passed','system_change_notification_simulation':'passed',
            'manual_override':'passed','actual_system_detection':system_theme(),'formal_watchlist_untouched':True}
    (output/'acceptance.json').write_text(json.dumps(result,indent=2),'utf8')
    print(json.dumps(result))


if __name__=='__main__':main()
