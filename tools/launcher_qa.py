"""Test the actual CMD/PowerShell chain using a disposable empty workstation."""
from __future__ import annotations
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT=Path(__file__).resolve().parents[1]


def main():
    user32=ctypes.WinDLL('user32',use_last_error=True)
    callback_type=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user32.EnumWindows.argtypes=[callback_type,wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    user32.IsWindowVisible.argtypes=[wintypes.HWND]
    user32.IsIconic.argtypes=[wintypes.HWND]
    user32.ShowWindow.argtypes=[wintypes.HWND,ctypes.c_int]
    user32.PostMessageW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]
    kernel32=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel32.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel32.OpenProcess.restype=wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
    kernel32.WaitForSingleObject.restype=wintypes.DWORD
    kernel32.CloseHandle.argtypes=[wintypes.HANDLE]

    def windows(pid):
        result=[]
        @callback_type
        def visit(hwnd,param):
            owner=wintypes.DWORD();user32.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
            if owner.value==pid:
                title=ctypes.create_unicode_buffer(512);user32.GetWindowTextW(hwnd,title,len(title))
                if title.value.startswith('日线研究台'):result.append(hwnd)
            return True
        user32.EnumWindows(visit,0)
        return result

    output=ROOT/'var/launcher_qa';output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        project=Path(temp)/'启动 测试';project.mkdir()
        shutil.copytree(ROOT/'src',project/'src',ignore=shutil.ignore_patterns('__pycache__'))
        (project/'tools').mkdir()
        for name in ('desktop_app.py','launch_desktop.ps1'):shutil.copy2(ROOT/'tools'/name,project/'tools'/name)
        entry=project/'启动研究台.cmd';shutil.copy2(ROOT/entry.name,entry)
        lock=project/'var/desktop/window.lock'
        env=dict(os.environ,DAYLINE_PYTHON=sys.executable)
        env.pop('QT_QPA_PLATFORM',None)
        handles=[]
        process_handle=None
        try:
            def launch():
                subprocess.run(['cmd.exe','/d','/c',str(entry)],cwd=project,env=env,check=True,
                               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25)
            launch()
            deadline=time.monotonic()+15
            while time.monotonic()<deadline:
                if lock.exists():
                    pid=int(lock.read_text('utf8').splitlines()[0]);handles=windows(pid)
                    if handles:break
                time.sleep(.1)
            assert handles,'Cold launch did not create a workstation window'
            hwnd=handles[0]
            process_handle=kernel32.OpenProcess(0x00100000,False,pid)
            assert user32.IsWindowVisible(hwnd),'Launcher hid the workstation'
            user32.ShowWindow(hwnd,6)
            assert user32.IsIconic(hwnd)
            launch()
            deadline=time.monotonic()+10
            while user32.IsIconic(hwnd) and time.monotonic()<deadline:time.sleep(.1)
            assert user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd),'Second launch did not restore existing window'
            assert int(lock.read_text('utf8').splitlines()[0])==pid
        finally:
            for hwnd in handles:user32.PostMessageW(hwnd,0x0010,0,0)
            deadline=time.monotonic()+10
            while lock.exists() and time.monotonic()<deadline:time.sleep(.1)
            assert not lock.exists(),'Test workstation did not close cleanly'
            if process_handle:
                try:assert kernel32.WaitForSingleObject(process_handle,10000)==0,'Test process did not exit'
                finally:kernel32.CloseHandle(process_handle)
            # The short-lived second-launch process may still be exiting.
            time.sleep(.5)
    result={'cmd_cold_start_visible':'passed','second_launch_restores_minimized_window':'passed',
            'same_instance':'passed','chinese_space_path':'passed','formal_data_untouched':True}
    (output/'acceptance.json').write_text(json.dumps(result,indent=2),'utf8')
    print(json.dumps(result))


if __name__=='__main__':main()
