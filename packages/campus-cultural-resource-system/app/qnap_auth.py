"""本地 NAS  QTS 本机账号实时核验适配器（不落盘明文密码，核验后立即注销临时 SID）。"""
import base64
import re
import ssl
import unicodedata as ud
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


def normalize_uid(uid):
    return ud.normalize('NFKC', str(uid or '')).strip()


def valid_uid(uid):
    u = normalize_uid(uid)
    if not (1 <= len(u) <= 48):
        return False
    if u in ('.', '..'):
        return False
    if re.search(r'[\\/\x00-\x1f\x7f]', u):
        return False
    return bool(re.fullmatch(r'[\u4e00-\u9fffA-Za-z0-9._\- ]+', u))


def _qnap_encode_pwd(password):
    return base64.b64encode(str(password).encode('utf-8')).decode('ascii')


def _build_ssl_context(verify_tls):
    if verify_tls:
        return ssl.create_default_context()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _logout_sid(base_url, sid, ssl_ctx, timeout):
    if not sid:
        return
    try:
        q = urllib.parse.urlencode({'logout': '1', 'sid': sid})
        req = urllib.request.Request(f'{base_url}/cgi-bin/authLogout.cgi?{q}', method='GET')
        with urllib.request.urlopen(req, timeout=min(timeout, 3), context=ssl_ctx):
            pass
    except Exception:
        pass


def verify_qnap_login(auth_url, username, password, verify_tls=False, timeout=12):
    """通过本地 NAS  /cgi-bin/authLogin.cgi 实时核验账号口令。

    返回 dict:
      - ok: bool
      - reachable: bool
      - is_admin: bool
      - groups: list[str]
      - display_name: str
      - reason: str
    """
    base = (auth_url or '').strip().rstrip('/')
    if not base:
        return {'ok': False, 'reachable': False, 'is_admin': False, 'groups': [], 'display_name': '', 'reason': 'unconfigured'}

    uid = normalize_uid(username)
    if not valid_uid(uid) or not password:
        return {'ok': False, 'reachable': True, 'is_admin': False, 'groups': [], 'display_name': '', 'reason': 'invalid_input'}

    ssl_ctx = _build_ssl_context(verify_tls) if base.startswith('https://') else None
    form = urllib.parse.urlencode({
        'user': uid,
        'pwd': _qnap_encode_pwd(password),
        'serviceKey': '1',
    }).encode('utf-8')
    req = urllib.request.Request(
        f'{base}/cgi-bin/authLogin.cgi',
        data=form,
        method='POST',
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
    )

    sid = ''
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as resp:
            raw = resp.read(262144)
    except (urllib.error.URLError, TimeoutError, OSError):
        return {'ok': False, 'reachable': False, 'is_admin': False, 'groups': [], 'display_name': '', 'reason': 'unreachable'}

    try:
        # 防范 DTD/实体注入：本地 NAS 正常 XML 不含 DOCTYPE/ENTITY
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            return {'ok': False, 'reachable': True, 'is_admin': False, 'groups': [], 'display_name': '', 'reason': 'unsafe_xml'}
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {'ok': False, 'reachable': True, 'is_admin': False, 'groups': [], 'display_name': '', 'reason': 'malformed_xml'}

    def text_of(tag):
        el = root.find(tag)
        return (el.text or '').strip() if el is not None else ''

    passed = text_of('authPassed') == '1'
    sid = text_of('authSid')
    if sid:
        _logout_sid(base, sid, ssl_ctx, timeout)

    # 显式拦截被本地 NAS 停用或账号本身已过期的账号
    if text_of('user_enable') == '0' or text_of('user_account_expiry') == '1':
        return {'ok': False, 'reachable': True, 'is_admin': False, 'groups': [], 'display_name': '', 'reason': 'account_disabled_or_expired'}

    # 兼容仅使用 SMB、尚未登录 QTS 网页桌面修改初始密码的合法教师账号：
    # 本地 NAS  QTS 仅在口令校验通过后才返回 user_pw_expiry=1 / pw_status=1 + errorValue=-4 + 匹配的 username；
    # 错误口令返回 errorValue=-1 且无 username。
    if not passed:
        pw_expiry = text_of('user_pw_expiry') == '1' or text_of('pw_status') == '1'
        err_val = text_of('errorValue')
        echoed_user = normalize_uid(text_of('username'))
        if pw_expiry and err_val in ('-4', '') and echoed_user and echoed_user.casefold() == uid.casefold():
            passed = True

    if not passed:
        return {'ok': False, 'reachable': True, 'is_admin': False, 'groups': [], 'display_name': '', 'reason': 'rejected'}

    group_raw = text_of('groupname')
    groups = [g.strip() for g in re.split(r'[,;\s]+', group_raw) if g.strip()]
    is_admin = text_of('isAdmin') == '1' or any(g.lower() == 'administrators' for g in groups)
    display_name = text_of('username') or uid
    return {
        'ok': True,
        'reachable': True,
        'is_admin': is_admin,
        'groups': groups,
        'display_name': display_name,
        'reason': 'ok',
    }
