"""Launch native workstation or run the same batch engine without its window."""
import argparse
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--batch',action='store_true',help='仅加工关注列表；供未来Codex定时任务调用')
    parser.add_argument('--doctor',action='store_true',help='检查运行环境和必要行情文件，不调用API')
    parser.add_argument('--check-source',action='store_true',help='只读检查日线日期和15:45交易日门槛，不下载')
    parser.add_argument('--update-source',action='store_true',help='仅补沪深基准和关注证券的缺失单日日线，不启动通达信')
    parser.add_argument('--data-dir',type=Path,default=ROOT/'var/desktop',help='独立数据目录（测试/恢复预览）')
    args=parser.parse_args()
    if args.update_source:
        import json
        from dayline_research.desktop.source_update import update_source
        from dayline_research.desktop.store import Store
        store=Store(args.data_dir)
        result=update_source(ROOT,store.watches(),args.data_dir)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        sys.exit(0 if result['status'] in ('skipped','updated') else 1)
    if args.check_source:
        import json
        from dayline_research.desktop.freshness import inspect_project
        result=inspect_project(ROOT)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return
    if args.doctor:
        import json
        from dayline_research.desktop.paths import diagnostics
        result=diagnostics(ROOT)
        print(json.dumps(result,ensure_ascii=False,indent=2))
        sys.exit(0 if all(result['required_files'].values()) and all(v!='未安装' for v in result['packages'].values()) else 1)
    if args.batch:
        import json
        from dayline_research.desktop.store import Store
        from dayline_research.desktop.service import Engine
        print(json.dumps(Engine(ROOT,Store(args.data_dir)).run(print),ensure_ascii=False))
        return
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QLockFile
    from dayline_research.desktop.ui import MainWindow
    app=QApplication(sys.argv[:1])
    args.data_dir.mkdir(parents=True,exist_ok=True)
    instance=QLockFile(str(args.data_dir/'window.lock'))
    instance.setStaleLockTime(0)
    if not instance.tryLock(0):
        from dayline_research.desktop.activation import activate_existing_window
        info=instance.getLockInfo()
        if info and activate_existing_window(int(info[0])):
            return
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.information(None,'日线研究台','这个数据目录的研究台已经打开。请切换到已有窗口。')
        return
    window=MainWindow(ROOT,args.data_dir)
    window.show()
    result=app.exec()
    instance.unlock()
    sys.exit(result)


if __name__=='__main__':
    try:main()
    except SystemExit:raise
    except Exception:
        import traceback
        if any(flag in sys.argv for flag in ('--doctor','--check-source','--update-source')):
            print(traceback.format_exc(),file=sys.stderr)
            sys.exit(1)
        directory=ROOT/'var/desktop'
        directory.mkdir(parents=True,exist_ok=True)
        log=directory/'startup_error.log'
        log.write_text(traceback.format_exc(),'utf8')
        from PySide6.QtWidgets import QApplication,QMessageBox
        app=QApplication.instance() or QApplication([])
        QMessageBox.critical(None,'研究台启动失败',f'启动错误已保存到：{log}\n请将错误文件提供给Codex修复。')
        raise
