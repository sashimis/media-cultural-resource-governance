"""本地 NAS 影像作品媒体库 V2.0 · 只读账实盘点与 SHA-256 核验工具。"""
import argparse
import hashlib
import json
import sqlite3
import time
from collections import Counter
from pathlib import Path


def inspect(state, vault, verify=False):
    state = Path(state)
    vault = Path(vault)
    db = state / 'medialib.sqlite'
    if not db.is_file() or not all((vault / x).is_dir() for x in ('incoming', 'archive', 'import_inbox')):
        raise ValueError('状态库或受管存储目录不完整')

    con = sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    try:
        out = Counter({
            '异常': 0,
            '作品总数': 0,
            '本院原创数': 0,
            '经典参考数': 0,
            '附件数': 0,
            '已核校验值': 0,
            '缺失元数据卡': 0,
            '未完成上传': 0,
            '超时残片24h': 0,
            '孤儿暂存文件': 0,
            '兼容流就绪数': 0,
            '回收站条目数': 0,
        })
        out['异常'] += int(con.execute('PRAGMA integrity_check').fetchone()[0] != 'ok')
        out['异常'] += len(con.execute('PRAGMA foreign_key_check').fetchall())

        for w in con.execute('SELECT * FROM works'):
            out['作品总数'] += 1
            if w['pool'] == 'classic':
                out['经典参考数'] += 1
            else:
                out['本院原创数'] += 1

            main_p = vault / w['main_rel']
            if main_p.is_symlink() or not main_p.is_file() or main_p.stat().st_size != w['bytes']:
                out['异常'] += 1
            elif verify:
                with main_p.open('rb') as fh:
                    if hashlib.file_digest(fh, 'sha256').hexdigest() != w['sha256']:
                        out['异常'] += 1
                out['已核校验值'] += 1

            sidecar = vault / w['folder_rel'] / 'metadata.json'
            if not sidecar.is_file():
                out['缺失元数据卡'] += 1
                out['异常'] += 1

            if w['poster_rel'] and not (vault / w['poster_rel']).is_file():
                out['异常'] += 1

            try:
                wdata = json.loads(w['data'] or '{}')
                m = wdata.get('media') or {}
                if m.get('proxy_state') == 'ready':
                    pfile = m.get('proxy_file') or ('play_proxy.m4a' if m.get('type') == '声音' else 'play_proxy.mp4')
                    if (vault / w['folder_rel'] / pfile).is_file():
                        out['兼容流就绪数'] += 1
                    else:
                        out['异常'] += 1
            except Exception:
                out['异常'] += 1

        for a in con.execute('SELECT * FROM attachments'):
            out['附件数'] += 1
            ap = vault / a['rel_path']
            if ap.is_symlink() or not ap.is_file() or ap.stat().st_size != a['bytes']:
                out['异常'] += 1
            elif verify:
                with ap.open('rb') as fh:
                    if hashlib.file_digest(fh, 'sha256').hexdigest() != a['sha256']:
                        out['异常'] += 1
                out['已核校验值'] += 1

        now_ts = time.time()
        known_uploads = set()
        for u in con.execute('SELECT * FROM uploads WHERE used_work IS NULL'):
            known_uploads.add(u['id'])
            out['未完成上传'] += 1
            if now_ts - u['mtime'] > 24 * 3600:
                out['超时残片24h'] += 1

        inc_dir = vault / 'incoming'
        if inc_dir.is_dir():
            for fp in inc_dir.iterdir():
                if fp.is_file() and not fp.name.startswith('.') and fp.name not in known_uploads:
                    out['孤儿暂存文件'] += 1
                    out['异常'] += 1

        has_trash = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trashed_works'").fetchone()
        if has_trash:
            for tr in con.execute('SELECT trash_rel FROM trashed_works'):
                out['回收站条目数'] += 1
                tp = vault / tr['trash_rel']
                if tp.is_symlink() or not tp.is_dir():
                    out['异常'] += 1

        return dict(out)
    finally:
        con.close()


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('state', type=Path)
    ap.add_argument('vault', type=Path)
    ap.add_argument('--verify', action='store_true')
    args = ap.parse_args()
    report = inspect(args.state, args.vault, verify=args.verify)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(1 if report['异常'] else 0)
