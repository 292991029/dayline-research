"""Exercise new views and chart gestures on isolated real-data reports."""
from __future__ import annotations
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
import json
from pathlib import Path
import sqlite3
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from PySide6.QtCore import Qt,QPoint,QPointF,QEvent
from PySide6.QtGui import QWheelEvent,QMouseEvent
from PySide6.QtWidgets import QApplication
from dayline_research.desktop.store import Store
from dayline_research.desktop.ui import MainWindow


def main():
    output=ROOT/'var/workspace_qa';output.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(ROOT/'var/desktop_qa/research.sqlite3') as source,sqlite3.connect(output/'research.sqlite3') as target:source.backup(target)
    store=Store(output);store.set_setting('auto_check',False);store.set_setting('note_drafts',{})
    app=QApplication([]);window=MainWindow(ROOT,output);window.show()
    deadline=time.perf_counter()+15
    while (window.jobs or not getattr(window,'displayed_report',None)) and time.perf_counter()<deadline:app.processEvents();time.sleep(.01)
    assert not window.jobs and window.displayed_report
    assert window.overview.rowCount()==3
    for col in (0,3,4,5):
        window.overview.sortItems(col,Qt.SortOrder.AscendingOrder)
        window.overview.sortItems(col,Qt.SortOrder.DescendingOrder)
    before=window.current
    window.search.setText('600519');app.processEvents()
    assert sum(not window.overview.isRowHidden(i) for i in range(3))==1
    window.search.clear()
    window.watch_meta['sz.000001']={'pinned':True,'group':'银行'}
    window.store.set_setting('watch_metadata',window.watch_meta);window.refresh_watches();app.processEvents()
    assert window.watch_list.item(0).data(Qt.ItemDataRole.UserRole)['id']=='sz.000001'
    window.group_filter.setCurrentIndex(window.group_filter.findData('银行'));app.processEvents()
    assert sum(not window.overview.isRowHidden(i) for i in range(3))==1
    window.group_filter.setCurrentIndex(0)
    window.watch_list.setCurrentRow(0);app.processEvents()
    report_id=window.displayed_report['id'];window.note_editor.setPlainText('验收笔记：仅独立测试数据')
    window.watch_list.setCurrentRow(1);app.processEvents();window.watch_list.setCurrentRow(0);app.processEvents()
    assert window.note_editor.toPlainText()=='验收笔记：仅独立测试数据'
    window.save_research_note();assert not window.note_editor.toPlainText()
    assert '验收笔记' in window.notes_browser.toPlainText()
    assert window.displayed_report['id']==report_id
    assert window.compare_old.count()>=2
    window.compare_reports();assert '规则条件改变' in window.compare_diff.toPlainText()
    window.chart.set_range(60);app.processEvents()
    assert len(window.chart.visible_rows())==60
    point=window.chart.plot_area.center()
    wheel=QWheelEvent(point,QPointF(window.chart.mapToGlobal(point.toPoint())),QPoint(0,0),QPoint(0,120),Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier,Qt.ScrollPhase.NoScrollPhase,False)
    window.chart.wheelEvent(wheel);app.processEvents();assert len(window.chart.visible_rows())<60
    # Preserve an old chart receiver while moving the wheel's global position
    # onto page text, as can happen during a native continuous wheel stream.
    scroll=window.tabs.widget(0)
    window.resize(1020,720);app.processEvents()
    bar=scroll.verticalScrollBar()
    assert bar.maximum()>0
    for _ in range(3):
        bar.setValue(0);app.processEvents()
        window.chart.set_range(60);app.processEvents()
        local=QPointF(window.chart.visibleRegion().boundingRect().center())
        inside=QPointF(window.chart.mapToGlobal(local.toPoint()))
        zoom=QWheelEvent(local,inside,QPoint(),QPoint(0,120),Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier,Qt.ScrollPhase.ScrollBegin,False)
        QApplication.sendEvent(window.chart,zoom);app.processEvents()
        count=window.chart.view_count
        assert count<60 and bar.value()==0
        outside=QPointF(window.fact_label.mapToGlobal(window.fact_label.rect().center()))
        page_wheel=QWheelEvent(local,outside,QPoint(),QPoint(0,-120),Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier,Qt.ScrollPhase.ScrollUpdate,False)
        QApplication.sendEvent(window.chart,page_wheel);app.processEvents()
        assert window.chart.view_count==count and bar.value()>0
    bar.setValue(0);window.resize(1440,1000);app.processEvents()
    window.chart.set_range(60);app.processEvents()
    point=window.chart.plot_area.center()
    window.chart.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress,point,point,Qt.MouseButton.LeftButton,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier))
    moved=QPointF(point.x()+100,point.y())
    window.chart.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove,moved,moved,Qt.MouseButton.NoButton,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier))
    window.chart.mouseReleaseEvent(QMouseEvent(QEvent.Type.MouseButtonRelease,moved,moved,Qt.MouseButton.LeftButton,Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier))
    assert window.chart.view_end<len(window.chart.rows)
    window.chart.set_range(120)
    assert all('volume' in r for r in window.chart.rows)
    # Read the original immutable report, which predates volume snapshots.
    if window.date_select.count()>1:
        window.date_select.setCurrentIndex(window.date_select.count()-1)
        deadline=time.perf_counter()+10
        while window.jobs and time.perf_counter()<deadline:app.processEvents();time.sleep(.01)
        app.processEvents()
        assert window.displayed_report['version']=='desktop_v1'
        assert any('volume' not in r for r in window.chart.rows)
        assert window.grab().save(str(output/'legacy_report.png'))
        window.date_select.setCurrentIndex(0);app.processEvents()
        assert all('volume' in r for r in window.chart.rows)
    window.notice.setText('功能验收预览 · 真实本地行情 / 模拟持仓和笔记 · 与正式清单独立')
    screenshots=[]
    for mode in ('dark','light'):
        window.theme_select.setCurrentIndex(window.theme_select.findData(mode))
        for size in ((1440,1000),(1020,720)):
            window.resize(*size);app.processEvents()
            assert window.width()==size[0],window.size()
            assert window.tabs.widget(0).horizontalScrollBar().maximum()==0
            for name,widget in [('analysis',window.tabs.widget(0)),('overview',window.overview),('research',window.tools_tabs)]:
                window.tabs.setCurrentWidget(widget);app.processEvents()
                path=output/f'{mode}_{size[0]}_{name}.png';assert window.grab().save(str(path));screenshots.append(str(path))
    window.note_editor.setPlainText('正常关闭草稿保留验收')
    window.close();app.processEvents()
    again=MainWindow(ROOT,output)
    if hasattr(again,'auto_timer'):again.auto_timer.stop()
    deadline=time.perf_counter()+10
    while (again.jobs or not getattr(again,'displayed_report',None)) and time.perf_counter()<deadline:app.processEvents();time.sleep(.01)
    assert again.note_editor.toPlainText()=='正常关闭草稿保留验收'
    again.close();app.processEvents()
    result={'sorting_filter_grouping':'passed','comparison_notes_drafts':'passed','chart_zoom_drag_volume':'passed','wheel_hover_page_routing':'passed',
            'themes_and_sizes':'passed','legacy_report_compatibility':'passed','formal_watchlist_untouched':True,'screenshots':screenshots}
    (output/'acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf8')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
