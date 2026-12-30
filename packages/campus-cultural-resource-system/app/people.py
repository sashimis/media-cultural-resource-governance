"""本地补充账号与角色校验工具（兼容中文用户名与既有口令批量导入）。"""
import csv
import getpass
import io
import json
import os
import sys
from pathlib import Path

if __name__ == '__main__':
    wheels = Path(__file__).resolve().parents[1] / 'wheelhouse'
    if wheels.is_dir():
        sys.path[:0] = [str(p) for p in wheels.glob('*.whl') if p.name.startswith(('werkzeug-', 'markupsafe-'))]

from werkzeug.security import generate_password_hash
from qnap_auth import normalize_uid, valid_uid

ROLES = ('teacher', 'inspector', 'admin')
ROLE_LABELS = {
    'teacher': '认证教师（浏览与上传）',
    'inspector': '课程巡检人（可改标与下架）',
    'admin': '系统管理员（全权管理）',
}


def check_seed_accounts(data):
    if not isinstance(data, dict):
        raise ValueError('账号文件格式须为对象')
    cleaned = {}
    for raw_uid, item in data.items():
        uid = normalize_uid(raw_uid)
        if not valid_uid(uid):
            raise ValueError(f'账号名无效：{raw_uid}')
        if not isinstance(item, dict):
            raise ValueError(f'账号配置无效：{uid}')
        role = item.get('role', 'teacher')
        if role not in ROLES:
            raise ValueError(f'无效角色：{role}')
        pw = item.get('pw', '')
        if pw and (not isinstance(pw, str) or not pw.startswith('scrypt:')):
            raise ValueError(f'账号 {uid} 密码须为 scrypt 哈希')
        cleaned[uid] = {
            'display_name': str(item.get('display_name') or uid).strip()[:48] or uid,
            'role': role,
            'pw': pw,
            'disabled': bool(item.get('disabled', False)),
        }
    return cleaned


def parse_csv_accounts(csv_text):
    """解析管理员在网页端或 CLI 批量导入的 CSV 账号表。
    列格式：账号,姓名(可选),角色(teacher/inspector/admin，可选),初始密码(可选，至少6位)
    """
    text = (csv_text or '').lstrip('\ufeff').strip()
    if not text:
        raise ValueError('导入内容为空')
    rows = []
    reader = csv.reader(io.StringIO(text))
    for idx, cols in enumerate(reader, start=1):
        if not cols or not any(c.strip() for c in cols):
            continue
        first = cols[0].strip()
        if idx == 1 and first in ('账号', '用户名', 'uid', 'username'):
            continue
        uid = normalize_uid(first)
        if not valid_uid(uid):
            raise ValueError(f'第 {idx} 行账号名无效：{first}')
        name = (cols[1].strip() if len(cols) > 1 and cols[1].strip() else uid)[:48]
        role_raw = (cols[2].strip().lower() if len(cols) > 2 and cols[2].strip() else 'teacher')
        role_map = {'教师': 'teacher', '巡检': 'inspector', '巡检人': 'inspector', '管理员': 'admin'}
        role = role_map.get(role_raw, role_raw)
        if role not in ROLES:
            raise ValueError(f'第 {idx} 行角色无效：{role_raw}')
        pw_raw = cols[3].strip() if len(cols) > 3 else ''
        pw_hash = ''
        if pw_raw:
            if not (6 <= len(pw_raw) <= 128):
                raise ValueError(f'第 {idx} 行密码长度需在 6–128 字符之间')
            pw_hash = generate_password_hash(pw_raw, method='scrypt')
        rows.append({'uid': uid, 'display_name': name, 'role': role, 'pw_hash': pw_hash})
    if not rows:
        raise ValueError('未解析到有效账号行')
    return rows


def main():
    if len(sys.argv) != 2:
        raise SystemExit('用法：python3 app/people.py <settings/accounts.json 路径>')
    dest = Path(sys.argv[1])
    if dest.is_symlink() or not dest.parent.is_dir():
        raise ValueError('请选择受控目录')
    current = check_seed_accounts(json.loads(dest.read_text(encoding='utf-8'))) if dest.exists() else {}
    print('配置本地补充账号（若已联动本地 NAS 账号，平时可直接在网页后台管理，无需重跑此脚本）。')
    uid = normalize_uid(input('账号名（支持中文或字母数字）：'))
    if not valid_uid(uid):
        raise ValueError('账号名不合法')
    name = input(f'显示姓名（默认 {uid}）：').strip() or uid
    role = input('角色 teacher / inspector / admin（默认 teacher）：').strip() or 'teacher'
    if role not in ROLES:
        raise ValueError('角色无效')
    pw = getpass.getpass('设置本地登录口令（6–128位，留空表示仅经本地 NAS 认证）：')
    pw_hash = ''
    if pw:
        if not (6 <= len(pw) <= 128) or pw != getpass.getpass('再输入一次确认：'):
            raise ValueError('口令长度不符或两次输入不一致')
        pw_hash = generate_password_hash(pw, method='scrypt')
    current[uid] = {'display_name': name, 'role': role, 'pw': pw_hash, 'disabled': False}
    check_seed_accounts(current)
    tmp = dest.with_suffix('.new')
    with tmp.open('w', encoding='utf-8') as f:
        json.dump(current, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, dest)
    print(f'已保存账号 {uid}（{ROLE_LABELS[role]}）。')


if __name__ == '__main__':
    os.umask(0o077)
    main()
