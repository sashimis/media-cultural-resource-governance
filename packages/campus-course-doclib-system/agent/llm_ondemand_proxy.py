"""本地 NAS 按需唤醒 3B 轻量大模型代理服务（闲时 0 MB 模型内存，忙时限 2 核 + nice 19，闲置自动卸载）。

对外暴露兼容 Ollama `/api/chat`、`/api/tags` 与 OpenAI `/v1/chat/completions` 的轻量 HTTP 接口（默认端口 11434），
后端按需拉起预编译 `llama-server` 加载 `Qwen2.5-3B-Instruct (Q4_K_M)`，无请求超过 `KEEP_ALIVE_SEC`（默认 300 秒）后
自动优雅终止 `llama-server` 释放全部约 2 GB 模型权重内存。
"""
import json
import os
import resource
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from flask import Flask, jsonify, request

LLAMA_BIN = os.environ.get('LLAMA_SERVER_BIN', '/state/llama_bin/llama-server')
LLAMA_LIB_DIR = os.environ.get('LLAMA_LIB_DIR', '/state/llama_bin')
MODEL_PATH = os.environ.get('LLM_MODEL_PATH', '/state/models/qwen2.5-3b-instruct-q4_k_m.gguf')
MODEL_NAME = os.environ.get('LLM_MODEL_NAME', 'qwen2.5-3b-instruct')
INNER_PORT = int(os.environ.get('LLAMA_INNER_PORT', '18080'))
PROXY_PORT = int(os.environ.get('LLM_PROXY_PORT', '11434'))
CPU_THREADS = max(1, min(4, int(os.environ.get('LLM_THREADS', '2'))))
CTX_SIZE = max(1024, min(8192, int(os.environ.get('LLM_CTX_SIZE', '4096'))))
KEEP_ALIVE_SEC = max(30, int(os.environ.get('KEEP_ALIVE_SEC', '300')))

state_lock = threading.RLock()
proc_holder = {'proc': None, 'loaded_at': 0.0, 'last_used': 0.0, 'requests': 0, 'last_error': ''}


def _is_running():
    p = proc_holder['proc']
    return p is not None and p.poll() is None


def _child_rss_mb():
    p = proc_holder['proc']
    if p is None or p.poll() is not None:
        return 0.0
    try:
        st = Path(f'/proc/{p.pid}/status').read_text(encoding='utf-8', errors='ignore')
        for ln in st.splitlines():
            if ln.startswith('VmRSS:'):
                kb = int(ln.split()[1])
                return round(kb / 1024.0, 1)
    except Exception:
        pass
    return 0.0


def _self_rss_mb():
    try:
        st = Path('/proc/self/status').read_text(encoding='utf-8', errors='ignore')
        for ln in st.splitlines():
            if ln.startswith('VmRSS:'):
                return round(int(ln.split()[1]) / 1024.0, 1)
    except Exception:
        pass
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(rss / 1024.0, 1) if sys.platform.startswith('linux') else round(rss / (1024.0 * 1024.0), 1)


def _unload_server():
    with state_lock:
        p = proc_holder['proc']
        if p is None:
            return False
        if p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=8)
            except Exception:
                try:
                    p.kill()
                    p.wait(timeout=3)
                except Exception:
                    pass
        proc_holder['proc'] = None
        proc_holder['loaded_at'] = 0.0
        return True


def _ensure_started(timeout=45.0):
    with state_lock:
        if _is_running():
            proc_holder['last_used'] = time.monotonic()
            return True
        if not Path(LLAMA_BIN).is_file():
            proc_holder['last_error'] = f'llama-server 二进制缺失: {LLAMA_BIN}'
            raise RuntimeError(proc_holder['last_error'])
        if not Path(MODEL_PATH).is_file():
            proc_holder['last_error'] = f'模型权重缺失: {MODEL_PATH}'
            raise RuntimeError(proc_holder['last_error'])

        env = os.environ.copy()
        ld = env.get('LD_LIBRARY_PATH', '')
        env['LD_LIBRARY_PATH'] = f'{LLAMA_LIB_DIR}:{ld}' if ld else LLAMA_LIB_DIR

        cmd = [
            LLAMA_BIN,
            '-m', MODEL_PATH,
            '--host', '127.0.0.1',
            '--port', str(INNER_PORT),
            '-t', str(CPU_THREADS),
            '-tb', str(CPU_THREADS),
            '-c', str(CTX_SIZE),
            '-ngl', '0',
            '--no-webui',
        ]

        def _preexec():
            try:
                os.nice(19)
            except OSError:
                pass

        p = subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            preexec_fn=_preexec,
        )
        proc_holder['proc'] = p
        proc_holder['last_error'] = ''

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if p.poll() is not None:
                err = ''
                try:
                    err = (p.stderr.read() or b'').decode('utf-8', 'replace')[-400:]
                except Exception:
                    pass
                proc_holder['proc'] = None
                proc_holder['last_error'] = f'llama-server 启动退出({p.returncode}): {err}'
                raise RuntimeError(proc_holder['last_error'])
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{INNER_PORT}/health', timeout=1.5) as resp:
                    if resp.status == 200:
                        j = json.loads(resp.read().decode('utf-8'))
                        if j.get('status') in ('ok', 'ready', None):
                            now_m = time.monotonic()
                            proc_holder['loaded_at'] = now_m
                            proc_holder['last_used'] = now_m
                            return True
            except Exception:
                pass
            time.sleep(0.35)

        _unload_server()
        proc_holder['last_error'] = 'llama-server 启动就绪超时'
        raise RuntimeError(proc_holder['last_error'])


def _watchdog_loop():
    while True:
        time.sleep(15)
        try:
            with state_lock:
                if _is_running() and (time.monotonic() - proc_holder['last_used']) >= KEEP_ALIVE_SEC:
                    _unload_server()
        except Exception:
            pass


def _forward_chat(messages, temperature=0.1, max_tokens=1024, json_mode=False, timeout=90.0):
    _ensure_started()
    payload = {
        'model': MODEL_NAME,
        'messages': messages,
        'temperature': temperature,
        'max_tokens': max_tokens,
        'stream': False,
    }
    if json_mode:
        payload['response_format'] = {'type': 'json_object'}
    req = urllib.request.Request(
        f'http://127.0.0.1:{INNER_PORT}/v1/chat/completions',
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    with state_lock:
        proc_holder['last_used'] = time.monotonic()
        proc_holder['requests'] += 1
    return data


app = Flask(__name__)


@app.get('/health')
def health():
    loaded = _is_running()
    idle = round(time.monotonic() - proc_holder['last_used'], 1) if loaded and proc_holder['last_used'] else 0.0
    model_ok = Path(MODEL_PATH).is_file() and Path(MODEL_PATH).stat().st_size > 500_000_000
    bin_ok = Path(LLAMA_BIN).is_file()
    return jsonify(
        ok=bool(model_ok and bin_ok),
        engine='llama.cpp-ondemand',
        model=MODEL_NAME,
        model_ready=model_ok,
        bin_ready=bin_ok,
        loaded=loaded,
        threads=CPU_THREADS,
        keep_alive_sec=KEEP_ALIVE_SEC,
        idle_sec=idle,
        requests=proc_holder['requests'],
        proxy_rss_mb=_self_rss_mb(),
        model_rss_mb=_child_rss_mb() if loaded else 0.0,
        last_error=proc_holder['last_error'],
    )


@app.get('/api/tags')
def ollama_tags():
    sz = Path(MODEL_PATH).stat().st_size if Path(MODEL_PATH).is_file() else 0
    return jsonify(models=[{'name': MODEL_NAME, 'size': sz, 'details': {'parameter_size': '3B', 'quantization_level': 'Q4_K_M'}}])


@app.post('/unload')
def unload_now():
    was_loaded = _unload_server()
    return jsonify(ok=True, unloaded=was_loaded, loaded=_is_running(), model_rss_mb=0.0)


@app.post('/api/chat')
def ollama_chat():
    p = request.get_json(silent=True) or {}
    messages = p.get('messages') or []
    opts = p.get('options') or {}
    temp = float(opts.get('temperature', p.get('temperature', 0.1)))
    max_tok = int(opts.get('num_predict', p.get('max_tokens', 1024)))
    json_mode = (p.get('format') == 'json')
    try:
        data = _forward_chat(messages, temperature=temp, max_tokens=max_tok, json_mode=json_mode)
        content = ((data.get('choices') or [{}])[0].get('message') or {}).get('content', '')
        return jsonify(
            model=MODEL_NAME,
            message={'role': 'assistant', 'content': content},
            done=True,
            usage=data.get('usage') or {},
        )
    except Exception as exc:
        return jsonify(error=str(exc)), 502


@app.post('/v1/chat/completions')
def openai_chat():
    p = request.get_json(silent=True) or {}
    messages = p.get('messages') or []
    temp = float(p.get('temperature', 0.1))
    max_tok = int(p.get('max_tokens', 1024))
    json_mode = isinstance(p.get('response_format'), dict) and p['response_format'].get('type') == 'json_object'
    try:
        data = _forward_chat(messages, temperature=temp, max_tokens=max_tok, json_mode=json_mode)
        return jsonify(data)
    except Exception as exc:
        return jsonify(error=str(exc)), 502


def _handle_sig(_signum, _frame):
    _unload_server()
    sys.exit(0)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    threading.Thread(target=_watchdog_loop, daemon=True).start()
    from waitress import serve
    serve(app, host='0.0.0.0', port=PROXY_PORT, threads=4)
