"""Relocate public source plus a QA backup; never copy API/private config."""
from __future__ import annotations
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from dayline_research.desktop.paths import market_paths,configure_source
from dayline_research.desktop.store import Store


def main():
    output=ROOT/'var/portability_qa';output.mkdir(parents=True,exist_ok=True)
    source=Store(ROOT/'var/workspace_qa')
    archive=source.backup(output/'qa_research.zip')
    with tempfile.TemporaryDirectory(dir=output) as temp:
        relocated=Path(temp)/'迁移 副本';relocated.mkdir()
        for name in ('src','tools'):shutil.copytree(ROOT/name,relocated/name,ignore=shutil.ignore_patterns('__pycache__'))
        (relocated/'config').mkdir()
        for name in ('project.toml','experiment_v1.toml'):shutil.copy2(ROOT/'config'/name,relocated/'config'/name)
        reference=relocated/'var/research/references';reference.mkdir(parents=True)
        shutil.copy2(ROOT/'var/research/references/gbbq_reader.py.reference',reference/'gbbq_reader.py.reference')
        original_source,_=market_paths(ROOT);configure_source(relocated,original_source)
        recovered=Store(relocated/'var/desktop');recovered.restore(archive)
        counts={w['id']:len(recovered.history(w['id'])) for w in recovered.watches()}
        for flag in ('--doctor','--batch'):
            run=subprocess.run([sys.executable,'-B',str(relocated/'tools/desktop_app.py'),flag],cwd=relocated,
                               capture_output=True,text=True,encoding='utf8',env=dict(__import__('os').environ,PYTHONIOENCODING='utf-8'),timeout=45)
            assert run.returncode==0,(flag,run.stderr,run.stdout)
            if flag=='--doctor':assert all(json.loads(run.stdout)['required_files'].values())
        assert counts=={w['id']:len(recovered.history(w['id'])) for w in recovered.watches()}
        assert recovered.setting('watch_metadata')==source.setting('watch_metadata')
        assert recovered.research_notes('sz.000001')==source.research_notes('sz.000001')
        assert not list((relocated/'config').glob('*.local.toml'))
        check=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(relocated/'tools/launch_desktop.ps1'),'-CheckOnly'],
                             cwd=relocated,capture_output=True,text=True,timeout=30)
        assert check.returncode==0,check.stderr
    result={'relocated_path_with_chinese_and_spaces':'passed','backup_report_notes_groups':'passed',
            'doctor_batch_launcher':'passed','same_machine_runtime':'existing tested interpreter',
            'fresh_machine_or_other_os':'not tested','private_api_configs_copied':False}
    (output/'acceptance.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf8')
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
