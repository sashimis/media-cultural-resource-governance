"""每晚自动账实巡检与 14 天双库元数据防丢快照模块。

执行项：
1. 对 `:8091` `doclib.sqlite` 与 `:8090` `medialib.sqlite` 执行 `PRAGMA integrity_check`；
2. 对 `:8090` 影像库执行账实一致性巡检（作品主片、封面、附件、metadata.json）；
3. 清理 `:8090` 超过 24 小时未完成的断传临时残片（`uploads` 记录 + `incoming/` 孤儿文件）；
4. 使用 `sqlite3.Connection.backup()` 在线无锁热备双库 SQLite，打包为 `.tar.gz` 快照并校验可读性，自动滚动保留最近 14 天。
"""
import datetime
import hashlib
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path

RETENTION_DAYS = 14
STALE_CHUNK_SEC = 24 * 3600


def _now_cn():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))


def _sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(262144), b''):
            h.update(chunk)
    return h.hexdigest()


def _check_and_hot_backup(src_db, dst_db):
    """使用 SQLite 在线 backup() API 执行 WAL 安全热备并校验完整性。"""
    src_p = Path(src_db)
    if not src_p.is_file():
        return {'exists': False, 'integrity': 'missing', 'bytes': 0}
    src_con = sqlite3.connect(f'file:{src_p}?mode=ro', uri=True, timeout=20)
    try:
        integ = src_con.execute('PRAGMA integrity_check').fetchone()[0]
        dst_con = sqlite3.connect(str(dst_db), timeout=20)
        try:
            src_con.backup(dst_con)
        finally:
            dst_con.close()
    finally:
        src_con.close()
    # 验证备份产物完整性
    ver_con = sqlite3.connect(str(dst_db), timeout=15)
    try:
        ver_integ = ver_con.execute('PRAGMA integrity_check').fetchone()[0]
    finally:
        ver_con.close()
    return {
        'exists': True,
        'integrity': integ,
        'backup_integrity': ver_integ,
        'bytes': Path(dst_db).stat().st_size,
        'sha256': _sha256(dst_db),
    }


def _cleanup_stale_media_chunks(media_db_file, media_vault_dir, max_age_sec=STALE_CHUNK_SEC):
    """清理超过 24 小时未完成的断传临时分块（仅清理未入库且超时残片）。"""
    removed_db = 0
    removed_files = 0
    freed_bytes = 0
    incoming = Path(media_vault_dir) / 'incoming'
    cutoff = int(time.time()) - max_age_sec

    if Path(media_db_file).is_file():
        try:
            con = sqlite3.connect(str(media_db_file), timeout=20)
            con.row_factory = sqlite3.Row
            stale = con.execute(
                'SELECT id, size FROM uploads WHERE used_work IS NULL AND mtime < ?',
                (cutoff,),
            ).fetchall()
            for r in stale:
                fp = incoming / r['id']
                if fp.is_file():
                    try:
                        freed_bytes += fp.stat().st_size
                        fp.unlink(missing_ok=True)
                        removed_files += 1
                    except OSError:
                        pass
                con.execute('DELETE FROM uploads WHERE id=?', (r['id'],))
                removed_db += 1
            active_ids = {r[0] for r in con.execute('SELECT id FROM uploads WHERE used_work IS NULL').fetchall()}
            con.commit()
            con.close()
        except Exception:
            active_ids = set()
    else:
        active_ids = set()

    if incoming.is_dir():
        now_ts = time.time()
        for fp in incoming.iterdir():
            if not fp.is_file() or fp.name.startswith('.') or fp.name in active_ids:
                continue
            try:
                st = fp.stat()
                if now_ts - st.st_mtime > max_age_sec:
                    freed_bytes += st.st_size
                    fp.unlink(missing_ok=True)
                    removed_files += 1
            except OSError:
                pass

    return {
        'removed_upload_records': removed_db,
        'removed_chunk_files': removed_files,
        'freed_bytes': freed_bytes,
    }


def run_nightly_maintenance(doc_state_dir, media_state_dir, media_vault_dir, media_audit_mod=None, retention_days=RETENTION_DAYS):
    """执行完整双库账实巡检、超 24h 残片清理与 14 天滚动元数据快照。"""
    t0 = time.time()
    doc_state = Path(doc_state_dir)
    media_state = Path(media_state_dir)
    media_vault = Path(media_vault_dir)
    backup_dir = doc_state / 'backups'
    backup_dir.mkdir(parents=True, exist_ok=True)

    now_dt = _now_cn()
    ts_tag = now_dt.strftime('%Y%m%d_%H%M%S')
    tar_name = f'dual_library_meta_{ts_tag}.tar.gz'
    tar_path = backup_dir / tar_name

    # 1. 清理超 24h 断传残片
    chunk_clean = _cleanup_stale_media_chunks(media_state / 'medialib.sqlite', media_vault)

    # 2. 影像库账实一致性核验（不含耗时哈希重算）
    media_audit_res = {}
    if media_audit_mod and (media_state / 'medialib.sqlite').is_file() and media_vault.is_dir():
        try:
            media_audit_res = dict(media_audit_mod.inspect(media_state, media_vault, verify=False))
        except Exception as exc:
            media_audit_res = {'error': str(exc)[:160]}

    # 3. 在线热备双库 SQLite 并打包压缩
    tmp_dir = Path(tempfile.mkdtemp(prefix='dual_snap_'))
    try:
        doc_bk = _check_and_hot_backup(doc_state / 'doclib.sqlite', tmp_dir / 'doclib.sqlite')
        media_bk = _check_and_hot_backup(media_state / 'medialib.sqlite', tmp_dir / 'medialib.sqlite')

        manifest = {
            'created_at': now_dt.isoformat(timespec='seconds'),
            'retention_days': retention_days,
            'doclib': doc_bk,
            'medialib': media_bk,
            'media_audit': media_audit_res,
            'stale_chunk_cleanup': chunk_clean,
        }
        (tmp_dir / 'snapshot_manifest.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8'
        )
        tmp_tar = backup_dir / f'.{tar_name}.tmp'
        with tarfile.open(tmp_tar, 'w:gz', compresslevel=6) as tf:
            for fp in sorted(tmp_dir.iterdir()):
                tf.add(fp, arcname=fp.name)
        # 读回校验压缩包可读性
        with tarfile.open(tmp_tar, 'r:gz') as tf:
            members = tf.getnames()
        os.replace(tmp_tar, tar_path)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    # 4. 滚动保留最近 14 天快照（至少保留最近 14 份或 14 天内全部快照）
    cutoff_ts = time.time() - retention_days * 86400
    all_snaps = sorted(backup_dir.glob('dual_library_meta_*.tar.gz'))
    pruned = 0
    for old_f in all_snaps[:-retention_days]:
        try:
            if old_f.stat().st_mtime < cutoff_ts:
                old_f.unlink(missing_ok=True)
                pruned += 1
        except OSError:
            pass

    elapsed = round(time.time() - t0, 2)
    record = {
        'at': now_dt.isoformat(timespec='seconds'),
        'elapsed_sec': elapsed,
        'snapshot_file': tar_name,
        'snapshot_bytes': tar_path.stat().st_size,
        'snapshot_members': members,
        'doclib_integrity': doc_bk.get('integrity', 'missing'),
        'medialib_integrity': media_bk.get('integrity', 'missing'),
        'media_anomalies': media_audit_res.get('异常', 0) if isinstance(media_audit_res, dict) else 0,
        'stale_chunks_cleaned': chunk_clean['removed_chunk_files'] + chunk_clean['removed_upload_records'],
        'pruned_old_snapshots': pruned,
    }

    hist_file = backup_dir / 'patrol_history.json'
    history = []
    if hist_file.is_file():
        try:
            history = json.loads(hist_file.read_text(encoding='utf-8'))
            if not isinstance(history, list):
                history = []
        except Exception:
            history = []
    history.insert(0, record)
    hist_file.write_text(json.dumps(history[:30], ensure_ascii=False, indent=2), encoding='utf-8')
    return record


def list_snapshots_and_history(doc_state_dir):
    backup_dir = Path(doc_state_dir) / 'backups'
    snaps = []
    if backup_dir.is_dir():
        for fp in sorted(backup_dir.glob('dual_library_meta_*.tar.gz'), reverse=True):
            try:
                st = fp.stat()
                snaps.append({
                    'name': fp.name,
                    'bytes': st.st_size,
                    'mtime': datetime.datetime.fromtimestamp(
                        st.st_mtime, tz=datetime.timezone(datetime.timedelta(hours=8))
                    ).isoformat(timespec='seconds'),
                })
            except OSError:
                pass
    hist_file = backup_dir / 'patrol_history.json'
    history = []
    if hist_file.is_file():
        try:
            history = json.loads(hist_file.read_text(encoding='utf-8'))
        except Exception:
            history = []
    return {
        'retention_days': RETENTION_DAYS,
        'snapshot_count': len(snaps),
        'snapshots': snaps[:20],
        'history': history[:15],
        'latest': history[0] if history else None,
    }
