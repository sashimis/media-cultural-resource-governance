"""Rust 高速治理与流式内核（sacm-core-rs）轻量 HTTP 客户端（带零停机自动 Python 回退）。

所有调用均设短超时并吞掉连接/超时异常返回 None；调用方收到 None 时无缝退回原纯 Python 实现，
确保即便 Rust 内核维护或重启，主站 (:8090 / :8091) 仍 100% 正常可用。
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request


def get_core_url():
    return (os.environ.get('SACM_CORE_URL') or '').strip().rstrip('/')


def _post_json(path, payload, timeout=10.0):
    base = get_core_url()
    if not base:
        return None
    try:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(
            f'{base}{path}',
            data=data,
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode('utf-8'))
    except Exception:
        return None


def core_health(timeout=1.5):
    base = get_core_url()
    if not base:
        return {'configured': False, 'ok': False}
    try:
        with urllib.request.urlopen(f'{base}/core/health', timeout=timeout) as resp:
            if resp.status == 200:
                return {'configured': True, **json.loads(resp.read().decode('utf-8'))}
    except Exception as exc:
        return {'configured': True, 'ok': False, 'error': str(exc)[:120]}
    return {'configured': True, 'ok': False}


def core_scan_pii(text, filename='', title='', summary_note='', timeout=2.0):
    return _post_json(
        '/core/pii/scan',
        {
            'text': str(text or ''),
            'filename': str(filename or ''),
            'title': str(title or ''),
            'summary_note': str(summary_note or ''),
        },
        timeout=timeout,
    )


def core_scan_pii_batch(items, only_hits=True, timeout=15.0):
    return _post_json(
        '/core/pii/scan_batch',
        {'items': items, 'only_hits': bool(only_hits)},
        timeout=timeout,
    )


def core_near_duplicates(docs, min_sim=0.55, max_clusters=120, timeout=20.0):
    return _post_json(
        '/core/dedup/clusters',
        {'docs': docs, 'min_sim': float(min_sim), 'max_clusters': int(max_clusters)},
        timeout=timeout,
    )


def core_sha256(path, sampled_64m=False, timeout=20.0):
    res = _post_json(
        '/core/fs/sha256',
        {'path': str(path), 'sampled_64m': bool(sampled_64m)},
        timeout=timeout,
    )
    if isinstance(res, dict) and res.get('ok') and res.get('sha256'):
        return res['sha256']
    return None


def core_write_chunk(path, offset, total, data_bytes, truncate_end=True, timeout=15.0):
    base = get_core_url()
    if not base:
        return None
    try:
        qs = urllib.parse.urlencode({
            'path': str(path),
            'offset': int(offset),
            'total': int(total),
            'truncate_end': 'true' if truncate_end else 'false',
        })
        req = urllib.request.Request(
            f'{base}/core/upload/chunk?{qs}',
            data=data_bytes,
            headers={'Content-Type': 'application/octet-stream'},
            method='PUT',
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode('utf-8'))
    except Exception:
        return None
    return None
