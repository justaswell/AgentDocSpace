"""跨平台管理本项目开发服务；只终止已记录且工作目录匹配的进程。"""
import argparse
import errno
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOGS = ROOT / '.smoke'
sys.path.insert(0,str(ROOT / 'src'))
os.chdir(ROOT)
from docspace.config import settings


def alive(pid):
    try:
        os.kill(pid,0)
        return True
    except (ProcessLookupError,PermissionError):
        return False


def process_root(pid):
    proc = Path(f'/proc/{pid}/cwd')
    if proc.exists():
        return proc.resolve()
    result = subprocess.run(['lsof','-a','-p',str(pid),'-d','cwd','-Fn'],capture_output=True,text=True)
    for line in result.stdout.splitlines():
        if line.startswith('n'):
            return Path(line[1:]).resolve()
    return None


def occupied(port):
    with socket.socket() as sock:
        result = sock.connect_ex(('127.0.0.1',port))
        if result in (errno.EACCES, errno.EPERM):
            raise PermissionError('当前沙箱不允许探测端口，需要在有本机网络权限的终端执行')
        return result == 0


def saved_pid(name):
    path = LOGS / f'{name}.pid'
    if not path.exists():
        return None
    try:
        pid=int(path.read_text().strip())
        if not alive(pid) or process_root(pid) not in (ROOT, ROOT / "web"):
            return None
        command = subprocess.check_output(['ps','-p',str(pid),'-o','command='],text=True)
        marker = {'backend':'uvicorn docspace.main:app', 'account':'uvicorn docspace.account_app:app', 'vite':'npm run dev'}[name]
        return pid if marker in command else None
    except ValueError:
        return None


def stop(name):
    pid=saved_pid(name)
    if not pid:
        return
    pgid=os.getpgid(pid)
    if pgid!=pid:
        raise RuntimeError(f'{name} 不是独立进程组，拒绝批量终止')
    os.killpg(pgid,signal.SIGTERM)
    for _ in range(50):
        if not alive(pid):
            break
        time.sleep(.1)
    (LOGS / f'{name}.pid').unlink(missing_ok=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['start','restart','stop','status'],nargs='?',default='start')
    action=parser.parse_args().action
    LOGS.mkdir(exist_ok=True)
    python=str(ROOT / '.venv/bin/python')
    npm=shutil.which('npm')
    services={
        'backend':(54930,[python,'-m','uvicorn','docspace.main:app','--host','127.0.0.1','--port','54930']),
        'vite':(54931,[npm or 'npm','run','dev','--','--host','127.0.0.1','--port','54931','--strictPort']),
        'account':(settings.account_port,[python,'-m','uvicorn','docspace.account_app:app','--host','127.0.0.1','--port',str(settings.account_port)]),
    }
    if action in ('stop','restart'):
        for name in services:
            stop(name)
    if action=='stop':
        print('本项目开发服务已停止。');return
    if action!='status':
        from docspace.credentials import cipher
        cipher()
        if not settings.account_tenant_id:
            raise RuntimeError('请先在 .env 设置 DOCSPACE_ACCOUNT_TENANT_ID')
        if not (ROOT/'web/dist-account/index.html').exists():
            if not npm:raise RuntimeError('缺少 npm')
            subprocess.run([npm,'run','build:account'],cwd=ROOT/'web',check=True)
        environment=os.environ.copy()
        environment['PYTHONPATH']=str(ROOT/'src')
        environment['VITE_API_TARGET']='http://127.0.0.1:54930'
        for name,(port,command) in services.items():
            if saved_pid(name):continue
            if occupied(port):
                raise RuntimeError(f'{name} 端口 {port} 已被未纳管进程占用；请检查，不自动终止')
            with (LOGS/f'{name}.log').open('ab') as output:
                process=subprocess.Popen(command,cwd=ROOT/'web' if name=='vite' else ROOT,env=environment,
                    stdout=output,stderr=subprocess.STDOUT,start_new_session=True)
            (LOGS/f'{name}.pid').write_text(str(process.pid))
            for _ in range(100):
                if process.poll() is not None:raise RuntimeError(f'{name} 启动失败，请查看 .smoke/{name}.log')
                if occupied(port):break
                time.sleep(.1)
            else:raise RuntimeError(f'{name} 未就绪，请查看 .smoke/{name}.log')
    for name,(port,_) in services.items():
        print(f'{name}: {"运行中" if occupied(port) else "未运行"} http://127.0.0.1:{port}')


if __name__=='__main__':
    main()
