"""本地 NAS  Qu805 免重启部署配置生成器（离线生成 compose.yaml 与目录结构，不连接设备）。"""
import argparse
import os
import re
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent


def validate(vals):
    if not re.fullmatch(r'/share/[A-Za-z0-9_\-\u4e00-\u9fff]+(?:/[A-Za-z0-9_\-\u4e00-\u9fff]+)*', vals['ROOT']) or '..' in vals['ROOT']:
        raise ValueError('ROOT 须为本地 NAS 共享卷子目录，例如 /share/Container/MediaLibV2')
    if not re.fullmatch(r'[A-Za-z0-9\u4e00-\u9fff—\- ]{2,32}', vals['TERM']):
        raise ValueError('学期格式无效')
    for k in ('PORT', 'FILEMB', 'QUOTAMB'):
        if not re.fullmatch(r'[1-9]\d{0,8}', vals[k]):
            raise ValueError(f'{k} 须为正整数')
    if not (1024 <= int(vals['PORT']) < 65536):
        raise ValueError('端口须在 1024–65535 之间（建议 8090，避开 8080/5001）')
    if int(vals['FILEMB']) > int(vals['QUOTAMB']):
        raise ValueError('单件上限不能超过总配额')
    auth_url = vals['QNAP_AUTH_URL']
    if auth_url and not re.fullmatch(r'https?://[A-Za-z0-9._:\-]+', auth_url):
        raise ValueError('QNAP_AUTH_URL 格式无效，示例：http://host.docker.internal:8080')


def render(vals):
    validate(vals)
    text = (HERE / 'compose.template.yaml').read_text(encoding='utf-8')
    for k, v in vals.items():
        text = text.replace(f'__{k}__', v)
    if re.search(r'__[A-Z_]+__', text):
        raise ValueError('模板存在未替换占位符')
    return text


def main():
    os.umask(0o027)
    ap = argparse.ArgumentParser(description='生成本地 NAS  Container Station 免重启部署目录与 compose.yaml')
    ap.add_argument('output', help='本地输出目录（须在程序目录外新建）')
    ap.add_argument('--root', default='/share/Container/MediaLibV2', help='本地 NAS 上的目标存储根路径')
    ap.add_argument('--term', default='2026—2027 秋季', help='默认学年学期')
    ap.add_argument('--port', default='8090', help='对外访问端口（避开 8080/5001）')
    ap.add_argument('--qnap-auth-url', default='http://host.docker.internal:8080', help='本机本地 NAS 账号核验地址')
    ap.add_argument('--admin-users', default='', help='初始管理员账号列表（逗号分隔，支持中文账号）')
    ap.add_argument('--filemb', default='24576', help='单件上限 MiB（默认 24 GiB）')
    ap.add_argument('--quotamb', default='10485760', help='总配额 MiB（默认 10 TiB）')
    a = ap.parse_args()

    out_dir = Path(a.output).resolve()
    if out_dir == HERE or HERE in out_dir.parents:
        raise ValueError('输出目录必须位于程序目录之外')

    vals = {
        'ROOT': a.root,
        'TERM': a.term,
        'PORT': a.port,
        'QNAP_AUTH_URL': a.qnap_auth_url,
        'ADMIN_USERS': a.admin_users,
        'FILEMB': a.filemb,
        'QUOTAMB': a.quotamb,
    }
    yaml_text = render(vals)
    out_dir.mkdir(parents=True, exist_ok=False)
    for d in ('state', 'vendor', 'settings', 'package', 'vault/incoming', 'vault/archive', 'vault/import_inbox', 'vault/trash', 'vault/_db_backups'):
        (out_dir / d).mkdir(parents=True, exist_ok=True)
    for d in ('app', 'wheelhouse'):
        shutil.copytree(HERE / d, out_dir / 'package' / d, ignore=shutil.ignore_patterns('.*', '__pycache__', '*.pyc', '*.sqlite*'))
    shutil.copyfile(HERE / 'requirements-linux.txt', out_dir / 'package/requirements-linux.txt')
    (out_dir / 'compose.yaml').write_text(yaml_text, encoding='utf-8')
    print(f'已生成免重启部署目录：{out_dir}')
    print('请将 package/、settings/、vendor/、state/、vault/ 上传至本地 NAS 对应目录，在 Container Station 导入 compose.yaml 即可启动。')


if __name__ == '__main__':
    main()
