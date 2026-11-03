"""Real-data native UI acceptance in an isolated workspace. No formal watchlist."""
from __future__ import annotations
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
import sys,time,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from dayline_research.desktop.store import Store
from dayline_research.desktop.service import Engine,candidates


def main():
    data=ROOT/'var/desktop_qa'
    store=Store(data)
    for code in ['600519','510300','000001']:
        match=candidates(ROOT,code)[0]
        store.add(match['id'],code,match['name'],match['kind'])
    start=time.perf_counter()
    result=Engine(ROOT,store).run(print)
    elapsed=time.perf_counter()-start
    assert result['failed']==0,result
    before={w['id']:len(store.history(w['id'])) for w in store.watches()}
    repeat=Engine(ROOT,store).run(print)
    assert repeat['updated']==0,repeat
    assert before=={w['id']:len(store.history(w['id'])) for w in store.watches()}
    from PySide6.QtWidgets import QApplication
    from dayline_research.desktop.ui import MainWindow
    app=QApplication([])
    window=MainWindow(ROOT,data)
    window.setWindowTitle('验收预览 · 真实本地行情 · 独立测试清单')
    window.show()
    until=time.perf_counter()+15
    while window.jobs and time.perf_counter()<until:
        app.processEvents()
        time.sleep(.01)
    assert not window.jobs,'UI cache warm did not complete'
    for n in range(15):
        window.watch_list.setCurrentRow(n%3)
        app.processEvents()
    assert window.displayed_report and window.displayed_report['payload']['chart']
    # Exercise real UI ledger paths using explicitly simulated trades in QA only.
    window.watch_list.setCurrentRow(0)
    app.processEvents()
    market=window.cache[window.current]
    old_report=market['id']
    payload=market['payload']
    sample={'day':payload['calendar'][-3],'side':'buy','quantity':100,'price':str(payload['chart'][-3]['close']),'fees':'5','note':'验收模拟记账，不是用户实际持仓'}
    window.commit_trades([sample],'qa_add')
    assert '持仓 100' in window.holding_label.text()
    window.clear_trades()
    assert window.store.trades(window.current)==[]
    window.undo_trades()
    assert len(window.store.trades(window.current))==1
    assert window.store.report(window.current)['id']==old_report
    until=time.perf_counter()+20
    while window.jobs and time.perf_counter()<until:
        app.processEvents();time.sleep(.01)
    assert not window.jobs
    switches=window.switch_ms[-12:]
    assert max(switches)<200,f'Slow cached switching: {switches}'
    window.watch_list.setCurrentRow(0)
    app.processEvents()
    window.notice.setText('验收预览：真实本地行情，模拟持仓记账；不属于你的正式关注清单。')
    image=data/'desktop_preview.png'
    assert window.grab().save(str(image))
    metrics={'real_data_run':result,'repeat_run':repeat,'initial_batch_seconds':elapsed,
             'cached_switch_ms':switches,'max_cached_switch_ms':max(switches),
             'screenshot':str(image),'formal_watchlist_untouched':True,'qt':'native/offscreen acceptance'}
    (data/'acceptance.json').write_text(json.dumps(metrics,ensure_ascii=False,indent=2),'utf8')
    window.close()
    app.processEvents()
    print(json.dumps(metrics,ensure_ascii=False))


if __name__=='__main__':main()
