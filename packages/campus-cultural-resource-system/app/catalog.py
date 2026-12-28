"""学院影像作品媒体库 V2.1 · 六维正交分面元数据字典与双专业培养方案编目规则。"""
import json
import re
import unicodedata as ud
from pathlib import Path

BASE_COURSES = json.loads(Path(__file__).with_name('courses.json').read_text(encoding='utf-8'))

MAJORS = ['广播电视编导', '智能影像艺术']

COURSE_MODULES = [
    '跨课程与通用参考',
    '专业主干与核心课程',
    '专业方向必选课程',
    '“实践共同体”方向班课程',
    '集中实践与毕业创作环节',
    '学科平台与理论拉片课程',
    '自主发展专业选修课程',
    '双创就业与现行延续课程',
    '在线新增与拓展课程',
]

POOLS = {
    'student': {
        'label': '学生作品',
        'folder': '学生作品',
        'is_original': True,
        'origins': ['课程优秀作品', '毕业设计', '十二月影像季', '学科竞赛作品', '跨课工作坊'],
        'default_access': '院内在线播放+允许教师下载',
        'default_ai': '无AI（传统实拍/制作）',
    },
    'teacher': {
        'label': '教师创作',
        'folder': '教师创作',
        'is_original': True,
        'origins': ['教师个人创作', '教师主创项目', '师生共创（教师主导）', '教学竞赛示范'],
        'default_access': '院内在线播放+允许教师下载',
        'default_ai': '无AI（传统实拍/制作）',
    },
    'classic': {
        'label': '经典影视分享',
        'folder': '经典影视分享',
        'is_original': False,
        'origins': ['经典影片全片', '课堂拉片片段', '当代标杆短片', '视听对比案例'],
        'default_access': '仅限院内在线播放（禁下载原片）',
        'default_ai': '不适用（经典参考片）',
    },
}

KINDS = ['虚构叙事', '非虚构纪实', '视听节目与栏目', '实验与跨媒介']

AI_LEVELS = [
    '无AI（传统实拍/制作）',
    'AI局部辅助',
    'AI核心协同（人机混创）',
    '全流程AIGC原生',
    '不适用（经典参考片）',
]

AI_ACTIVE_LEVELS = {'AI局部辅助', 'AI核心协同（人机混创）', '全流程AIGC原生'}

AI_STAGES = [
    '选题与剧本生成',
    '分镜与概念美术',
    '视频画面生成',
    '数字人与角色一致性',
    'AI配音与声音音乐',
    '智能剪辑与特效合成',
    '虚拟制作与动态预览（VP/Previs）',
    '智能审核与媒体内容智控',
]

AI_TOOL_PRESETS = [
    '可灵 Kling', '即梦', 'Sora', 'Runway', 'Midjourney',
    'ComfyUI', 'Suno', 'ElevenLabs', 'DeepSeek', 'Unreal Engine', 'Blender',
]

TEACHING_POINTS = [
    '长镜头调度',
    '蒙太奇与剪辑节奏',
    '光影与色彩构图',
    '同期声与声音设计',
    '剧作结构与人物弧光',
    '非虚构采访伦理',
    'AIGC提示词与角色一致性',
    '竖屏短剧叙事',
    '常见病片诊断案例',
    '虚拟制作与动态预览',
    'VR与交互跨媒介叙事',
    '多讯道导播与演播室调度',
    '融合报道与国际传播',
]

ACCESS_LEVELS = [
    '院内在线播放+允许教师下载',
    '仅限院内在线播放（禁下载原片）',
    '仅内部归档留存（目录隐藏）',
]

MAIN_FORMATS = {
    'mp4': '视频', 'mov': '视频', 'm4v': '视频', 'mkv': '视频', 'webm': '视频',
    'avi': '视频', 'mpg': '视频', 'mpeg': '视频', 'vob': '视频', 'flv': '视频',
    'f4v': '视频', 'wmv': '视频', 'asf': '视频', 'mts': '视频', 'm2ts': '视频',
    'ts': '视频', '3gp': '视频', 'rmvb': '视频', 'rm': '视频', 'dv': '视频',
    'mxf': '视频', 'ogv': '视频',
    'jpg': '图像', 'jpeg': '图像', 'png': '图像', 'webp': '图像',
    'gif': '图像', 'bmp': '图像', 'tif': '图像', 'tiff': '图像',
    'wav': '声音', 'mp3': '声音', 'aac': '声音', 'flac': '声音', 'm4a': '声音',
    'ogg': '声音', 'opus': '声音', 'wma': '声音', 'aiff': '声音', 'aif': '声音',
}

ATTACHMENT_FORMATS = {
    'srt': '字幕', 'vtt': '字幕', 'ass': '字幕', 'ssa': '字幕',
    'pdf': '文档', 'docx': '文档', 'doc': '文档', 'md': '文档', 'txt': '文档', 'json': '工作流',
    'jpg': '剧照海报', 'jpeg': '剧照海报', 'png': '剧照海报', 'webp': '剧照海报',
}

CHANNELS = [
    {'id': 'all', 'label': '全部资源'},
    {'id': 'fiction', 'label': '虚构作品'},
    {'id': 'nonfiction', 'label': '非虚构作品'},
    {'id': 'ai', 'label': 'AI 作品专区'},
    {'id': 'teacher', 'label': '教师创作'},
    {'id': 'classic', 'label': '经典影视分享'},
]

LABELS = {
    '纪实': ['纪录片', '纪实', '非虚构', 'documentary'],
    '人物访谈': ['访谈', '人物采访', '专访', 'interview'],
    '口述史': ['口述史', '口述历史', 'oral history'],
    '城市记忆': ['城市记忆', '老城', '城市变迁', '街巷', '旧城'],
    '校园': ['校园', '校史', '大学'],
    '非遗': ['非遗', '非物质文化遗产', '传统技艺'],
    '乡村': ['乡村', '乡土', '乡野', '田野'],
    '文学改编': ['文学改编', '小说改编', '原著改编'],
    '长镜头': ['长镜头', '一镜到底', '调度'],
    '蒙太奇': ['蒙太奇', 'montage', '平行剪辑'],
    '声音设计': ['音效', '声音设计', '拟音', 'foley', '配乐'],
    '新闻': ['新闻', '通讯报道', '深度报道'],
    '动画': ['动画', '定格', 'animation', '三维'],
    '剧情': ['剧情', '故事片', '微电影'],
    '微短剧': ['微短剧', '短剧', '竖屏剧', 'playlet'],
    '实验影像': ['实验影像', '影像实验', '先锋'],
    '虚拟制作': ['虚拟制作', '虚拟制片', 'led虚拟棚', '动态预览', 'previs', 'unreal'],
    '交互与VR': ['vr', 'xr', 'ar', '交互叙事', '跨媒体叙事', '沉浸式'],
    '节目': ['节目', '综艺', '晚会', '栏目'],
    '国际传播': ['国际传播', '跨文化', '出海', '双语报道'],
    '广告与品牌': ['广告', '公益广告', '品牌短片', '物料设计'],
    '广播剧与播客': ['广播剧', '有声剧', '播客', '音频节目'],
    '南京': ['南京', '金陵', '秦淮'],
    '运河': ['运河', '大运河'],
    '生态': ['湿地', '生态', '自然保护'],
    '夜景': ['夜景', '夜拍', '霓虹'],
    '航拍': ['航拍', '无人机'],
    '毕业创作': ['毕业创作', '毕业作品', '毕设'],
    '影像季': ['影像季', '十二月影像季'],
    '家庭伦理': ['家庭', '亲情', '代际'],
    '科幻哲思': ['科幻', '未来', '赛博', '人工智能'],
    '青春成长': ['青春', '成长', '毕业季'],
}

VOTES = {
    '纪实': '非虚构纪实',
    '新闻': '非虚构纪实',
    '口述史': '非虚构纪实',
    '剧情': '虚构叙事',
    '微短剧': '虚构叙事',
    '文学改编': '虚构叙事',
    '实验影像': '实验与跨媒介',
    '虚拟制作': '实验与跨媒介',
    '交互与VR': '实验与跨媒介',
    '节目': '视听节目与栏目',
}

TEACHING_HINTS = {
    '长镜头调度': ['长镜头', '一镜到底', '调度'],
    '蒙太奇与剪辑节奏': ['蒙太奇', '剪辑', '节奏', '跳切'],
    '光影与色彩构图': ['光影', '构图', '色彩', '调色', '布光'],
    '同期声与声音设计': ['同期声', '声音设计', '拟音', '音效', '配乐'],
    '剧作结构与人物弧光': ['剧作', '反转', '叙事结构', '剧本'],
    '非虚构采访伦理': ['口述史', '访谈', '伦理', '纪录片'],
    'AIGC提示词与角色一致性': ['aigc', '提示词', 'prompt', '一致性', '可灵', 'sora', 'comfyui', '即梦'],
    '竖屏短剧叙事': ['竖屏', '短剧', '微短剧', '9:16'],
    '虚拟制作与动态预览': ['虚拟制作', '虚拟制片', '动态预览', 'previs', 'unreal', 'led'],
    'VR与交互跨媒介叙事': ['vr', 'xr', '交互叙事', '跨媒体', '沉浸式'],
    '多讯道导播与演播室调度': ['导播', '多讯道', '演播室', '晚会', '切换台'],
    '融合报道与国际传播': ['融合报道', '融合传播', '国际传播', '跨文化', '出海'],
}


def normal(s):
    return ud.normalize('NFKC', str(s or '')).casefold().strip()


def course_sort_key(code, info=None):
    info = info or {}
    mod = info.get('module', '在线新增与拓展课程')
    mod_idx = COURSE_MODULES.index(mod) if mod in COURSE_MODULES else len(COURSE_MODULES)
    m = re.match(r'^([A-Z]+)(\d+)$', str(code or '').upper())
    code_key = (m.group(1), int(m.group(2))) if m else (str(code or ''), 999999)
    return (mod_idx, info.get('order', 9999), code_key)


def safe_segment(text, fallback='未命名', max_len=48):
    cleaned = ud.normalize('NFKC', str(text or '')).strip()
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', '_', cleaned)
    cleaned = re.sub(r'\s+', '_', cleaned).strip('._ ')
    if not cleaned or cleaned in ('.', '..'):
        return fallback
    return cleaned[:max_len]


def suggest(course, title, note, filename, courses=None):
    cmap = courses or BASE_COURSES
    c = cmap.get(course) or BASE_COURSES['C00']
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in (filename or '') else ''
    evidence = {}
    kinds = {}
    tp_hits = []

    def add(key, val):
        if key and val not in evidence.setdefault(key, []):
            evidence[key].append(val)

    if course and course != 'C00' and c.get('topic'):
        add(c['topic'], '课程方向')
    if ext in MAIN_FORMATS:
        add(MAIN_FORMATS[ext], '文件后缀')
    if c.get('kind'):
        kinds[c['kind']] = ['课程建议']

    joined = normal(' '.join([title or '', note or '', filename or '', c.get('name', '') if course != 'C00' else '']))
    for label, source in [('片名', title), ('说明', note), ('文件名', filename)]:
        text = normal(source)
        if not text:
            continue
        for key, aliases in LABELS.items():
            if any(normal(word) in text for word in aliases):
                add(key, label)
                if key in VOTES:
                    kinds.setdefault(VOTES[key], []).append(label)

    for tp, kws in TEACHING_HINTS.items():
        if any(normal(w) in joined for w in kws):
            tp_hits.append(tp)

    return {
        'suggested_kind': next(iter(kinds)) if len(kinds) == 1 else '',
        'votes': kinds,
        'evidence': evidence,
        'conflict': len(kinds) > 1,
        'teaching_points': tp_hits,
        'rule': '20261228.v2.1',
    }


def channel_match(item, channel):
    if not channel or channel == 'all':
        return True
    if channel == 'fiction':
        return item.get('kind') == '虚构叙事'
    if channel == 'nonfiction':
        return item.get('kind') == '非虚构纪实'
    if channel == 'ai':
        return item.get('ai_level') in AI_ACTIVE_LEVELS
    if channel == 'teacher':
        return item.get('pool') == 'teacher'
    if channel == 'classic':
        return item.get('pool') == 'classic'
    return True


def matches(item, query):
    if not query:
        return True
    media = item.get('media') or {}
    parts = [
        item.get('id', ''),
        item.get('title', ''),
        item.get('note', ''),
        item.get('pool_label', ''),
        item.get('origin_type', ''),
        item.get('kind', ''),
        item.get('ai_level', ''),
        item.get('ai_tools', ''),
        item.get('term_or_year', ''),
        item.get('course', ''),
        item.get('courseName', ''),
        item.get('course_majors_label', ''),
        item.get('course_module', ''),
        item.get('course_nature', ''),
        item.get('creators', ''),
        item.get('instructor', ''),
        item.get('reuse_note', ''),
        media.get('type', ''),
        media.get('format', ''),
        media.get('orientation', ''),
    ]
    parts.extend(item.get('course_majors') or [])
    parts.extend(item.get('course_aliases') or [])
    parts.extend(item.get('tags') or [])
    parts.extend(item.get('ai_stages') or [])
    parts.extend(item.get('teaching_points') or [])
    text = normal(' '.join(str(p) for p in parts if p))
    for word in normal(query).split():
        if word in ('虚构', '虚构叙事'):
            if item.get('kind') != '虚构叙事':
                return False
            continue
        if word in ('非虚构', '非虚构纪实'):
            if item.get('kind') != '非虚构纪实':
                return False
            continue
        if word in text:
            continue
        if not any(
            k in (item.get('tags') or []) and word in [normal(a) for a in aliases]
            for k, aliases in LABELS.items()
        ):
            return False
    return True
