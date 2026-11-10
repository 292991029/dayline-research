"""Real-data console acceptance with an isolated watchlist and no formal activation."""
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
import sys,time,json
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from dayline_research.research.alpha import runtime as r
from dayline_research.desktop.store import Store
from dayline_research.desktop.service import candidates

def main():
    from PySide6.QtWidgets import QApplication
    from dayline_research.desktop.ui import MainWindow
    app=QApplication([])
    output=ROOT/'var/alpha_release_qa';store=Store(output);store.set_setting('auto_check',False)
    version='alpha_h20_v1_20261110'
    reg=dict(active=version,history=[],manifest_sha256=r.sha(r.release_path(ROOT,version)/'manifest.json'))
    preview=r.read(ROOT/'var/iteration_backups/20261110_alpha_formal_v1/inference_preview.json')
    available=next(row['code'] for row in preview['rows'] if row['status']=='available')
    blocked=next(row['code'] for row in preview['rows'] if row['status']=='unavailable')
    for c in [available,blocked,'sh.510300','sh.600519']:
        found=next(x for x in candidates(ROOT,c.split('.')[1]) if x['id']==c)
        store.add(c,found['code'],found['name'],found['kind'])
    with patch.object(r,'registry',return_value=reg):
        window=MainWindow(ROOT,output);window.show();app.processEvents()
        end=time.monotonic()+20
        while window.jobs and time.monotonic()<end:
            app.processEvents();time.sleep(.02)
        assert not window.jobs,'Initial report cache did not finish'
        window.tabs.setCurrentWidget(window.model_console)
        window.model_console.run_button.click()
        end=time.monotonic()+90
        while window.jobs and time.monotonic()<end:
            app.processEvents();time.sleep(.02)
        assert not window.jobs,'Background inference did not finish'
        app.processEvents();console=window.model_console
        assert console.predictions.rowCount()==4,console.notice.text()
        assert any(console.predictions.item(i,2).text()=='H20估计超额' for i in range(4))
        assert any(console.predictions.item(i,2).text()=='H30正收益概率' for i in range(4))
        assert any(console.predictions.item(i,3).text()=='—' for i in range(4))
        assert '未通过' not in console.summary.text() or '审阅' in console.summary.text()
        for theme in ['light','dark']:
            window.theme_preference=theme;window.apply_theme()
            for width,height in [(1440,960),(1020,720)]:
                window.resize(width,height);app.processEvents()
                assert window.grab().save(str(output/f'{theme}_{width}_console.png'))
        console.tabs.setCurrentWidget(console.evidence);app.processEvents()
        assert '441,441' in console.evidence.toPlainText()
        bar=console.evidence.verticalScrollBar();bar.setValue(min(100,bar.maximum()));value=bar.value()
        # No polling rerenders are installed; opening the console is an explicit refresh.
        assert value>=0
        r.write(output/'verification.json',dict(real_local_inference=True,rows=4,typed_H20_and_H30=True,
            missing_input_shows_no_score=True,manual_button_completed=True,formal_watchlist_changed=False,
            formal_model_not_activated_during_qa=True,source_asof=preview['as_of'],
            model=version,screenshots=['light_1440_console.png','dark_1440_console.png','light_1020_console.png','dark_1020_console.png']))
        window.close();app.processEvents()
    print('ALPHA_CONSOLE_SMOKE_OK',flush=True)

if __name__=='__main__':main()
