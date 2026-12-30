"""双引擎在线文档渲染器 V3.0（纯 JSON 富文档 + Word 内嵌图与跨行合并表格 + XLS/XLSX/CSV 在线电子表格 + LibreOffice 1:1 版式 PDF 缓存）。"""
import csv
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

if '/usr/lib/python3/dist-packages' not in sys.path and os.path.isdir('/usr/lib/python3/dist-packages'):
    sys.path.append('/usr/lib/python3/dist-packages')

try:
    import xlrd  # type: ignore
except Exception:
    xlrd = None

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
OFFICE_PDF_EXTS = {'.doc', '.docx', '.ppt', '.pptx', '.xls', '.xlsx', '.rtf', '.wps', '.et'}
SAFE_MEDIA_RE = re.compile(r'^[a-zA-Z0-9._-]+\.(png|jpe?g|gif|webp|bmp)$', re.I)


def soffice_available():
    return bool(shutil.which('soffice') or shutil.which('libreoffice'))


def can_pdf_render(ext):
    e = (ext or '').lower()
    if e == '.pdf':
        return True
    return e in OFFICE_PDF_EXTS and soffice_available()


def convert_office_to_pdf(src_path, cache_pdf_path, sem, timeout=45):
    """使用无头 LibreOffice + 独立用户配置目录将 Office 文档转为 1:1 原版版式 PDF 并持久化缓存。"""
    src = Path(src_path)
    dst = Path(cache_pdf_path)
    if dst.is_file() and dst.stat().st_size > 512:
        return dst
    if not src.is_file():
        raise FileNotFoundError('原始文件不存在')
    bin_path = shutil.which('soffice') or shutil.which('libreoffice')
    if not bin_path:
        raise RuntimeError('当前运行环境未安装 LibreOffice 无头排版引擎')

    dst.parent.mkdir(parents=True, exist_ok=True)
    with sem:
        if dst.is_file() and dst.stat().st_size > 512:
            return dst
        tmp_prof = Path(tempfile.mkdtemp(prefix='lo_prof_'))
        tmp_out = Path(tempfile.mkdtemp(prefix='lo_out_'))
        try:
            cmd = [
                bin_path,
                '--headless', '--nologo', '--nofirststartwizard', '--norestore',
                f'-env:UserInstallation=file://{tmp_prof}',
                '--convert-to', 'pdf',
                '--outdir', str(tmp_out),
                str(src),
            ]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
            pdfs = list(tmp_out.glob('*.pdf'))
            if proc.returncode != 0 or not pdfs or pdfs[0].stat().st_size < 256:
                err = proc.stderr.decode('utf-8', 'ignore').strip()[:200]
                raise RuntimeError(f'版式渲染失败（rc={proc.returncode}）：{err or "文档格式异常"}')
            tmp_target = dst.with_name(dst.name + '.' + secrets.token_hex(4) + '.tmp')
            shutil.copy2(pdfs[0], tmp_target)
            os.replace(tmp_target, dst)
            return dst
        finally:
            shutil.rmtree(tmp_prof, ignore_errors=True)
            shutil.rmtree(tmp_out, ignore_errors=True)


def extract_docx_media(file_path, media_name):
    """安全提取 .docx 内 word/media/<media_name> 字节流。"""
    if not SAFE_MEDIA_RE.match(media_name or ''):
        return None
    target = f'word/media/{media_name}'
    with zipfile.ZipFile(file_path, 'r') as zf:
        if target not in zf.namelist():
            return None
        info = zf.getinfo(target)
        if info.file_size > 12 * 1024 * 1024:
            return None
        return zf.read(target)


def _col_to_idx(col_str):
    idx = 0
    for ch in col_str:
        if 'A' <= ch <= 'Z':
            idx = idx * 26 + (ord(ch) - ord('A') + 1)
    return max(0, idx - 1)


def _cell_ref_to_rc(ref):
    m = re.match(r'^([A-Z]+)(\d+)$', (ref or '').upper())
    if not m:
        return None, None
    return int(m.group(2)) - 1, _col_to_idx(m.group(1))


def _clean_inline(s):
    if not s:
        return ''
    s = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', ' ', s)
    return re.sub(r'[ \t]+', ' ', s).strip()


def _render_docx(file_path, max_blocks=280, max_tbl_rows=90, max_tbl_cols=16):
    blocks = []
    truncated = False
    media_rels = {}
    with zipfile.ZipFile(file_path, 'r') as zf:
        names = set(zf.namelist())
        if 'word/document.xml' not in names:
            return None
        if 'word/_rels/document.xml.rels' in names:
            try:
                rr = ET.fromstring(zf.read('word/_rels/document.xml.rels'))
                for rel in rr:
                    rid = rel.attrib.get('Id', '')
                    tgt = (rel.attrib.get('Target', '') or '').lstrip('/')
                    if rid and 'media/' in tgt:
                        mname = tgt.split('/')[-1]
                        if SAFE_MEDIA_RE.match(mname) and f'word/media/{mname}' in names:
                            media_rels[rid] = mname
            except Exception:
                pass
        root = ET.fromstring(zf.read('word/document.xml'))

    body = next((el for el in root if el.tag.endswith('}body')), None)
    if body is None:
        return None

    for child in body:
        if len(blocks) >= max_blocks:
            truncated = True
            break
        tag = child.tag.rsplit('}', 1)[-1]
        if tag == 'p':
            style = ''
            align = 'left'
            is_list = False
            runs = []
            bold_runs = 0
            total_runs = 0
            imgs_in_p = []

            for sub in child:
                stag = sub.tag.rsplit('}', 1)[-1]
                if stag == 'pPr':
                    for ps in sub:
                        ptag = ps.tag.rsplit('}', 1)[-1]
                        if ptag == 'pStyle':
                            for k, v in ps.attrib.items():
                                if k.endswith('}val') or k == 'val':
                                    style = str(v or '')
                        elif ptag == 'jc':
                            for k, v in ps.attrib.items():
                                if k.endswith('}val') or k == 'val':
                                    if v in ('center', 'right'):
                                        align = v
                        elif ptag == 'numPr':
                            is_list = True
                elif stag in ('r', 'hyperlink'):
                    for el in sub.iter():
                        etag = el.tag.rsplit('}', 1)[-1]
                        if etag == 'blip':
                            for k, v in el.attrib.items():
                                if k.endswith('}embed') and v in media_rels:
                                    imgs_in_p.append(media_rels[v])
                        elif etag == 'imagedata':
                            for k, v in el.attrib.items():
                                if k.endswith('}id') and v in media_rels:
                                    imgs_in_p.append(media_rels[v])
                    r_txt = ''.join(t.text for t in sub.iter() if t.tag.endswith('}t') and t.text)
                    if r_txt:
                        has_b = any(b.tag.endswith('}b') and not any(v in ('0', 'false') for v in b.attrib.values()) for b in sub.iter())
                        if r_txt.strip():
                            total_runs += 1
                            if has_b:
                                bold_runs += 1
                        if runs and runs[-1]['bold'] == has_b:
                            runs[-1]['text'] += r_txt
                        else:
                            runs.append({'text': r_txt, 'bold': has_b})

            for mname in imgs_in_p[:4]:
                blocks.append({'type': 'image', 'media': mname})

            txt = _clean_inline(''.join(r['text'] for r in runs))
            if not txt:
                continue
            low_style = style.lower()
            is_heading = (
                'heading' in low_style
                or 'title' in low_style
                or '标题' in style
                or (total_runs > 0 and bold_runs == total_runs and len(txt) <= 44 and not txt.endswith('。'))
            )
            if is_heading:
                level = 2 if ('1' in low_style or 'title' in low_style or align == 'center') else 3
                blocks.append({'type': 'heading', 'level': level, 'text': txt, 'align': align})
            else:
                blocks.append({'type': 'paragraph', 'text': txt, 'runs': runs[:40], 'align': align, 'list': is_list})

        elif tag == 'tbl':
            rows_out = []
            tbl_trunc = False
            # Track active vMerge anchor cell by logical column index
            vmerge_anchors = {}
            for tr in child:
                if not tr.tag.endswith('}tr'):
                    continue
                if len(rows_out) >= max_tbl_rows:
                    tbl_trunc = True
                    break
                cells_out = []
                col_idx = 0
                for tc in tr:
                    if not tc.tag.endswith('}tc'):
                        continue
                    if col_idx >= max_tbl_cols:
                        break
                    span = 1
                    vmerge = None  # None | 'restart' | 'continue'
                    for el in tc:
                        if el.tag.endswith('}tcPr'):
                            for subp in el:
                                ptag = subp.tag.rsplit('}', 1)[-1]
                                if ptag == 'gridSpan':
                                    for k, v in subp.attrib.items():
                                        if k.endswith('}val') or k == 'val':
                                            try:
                                                span = max(1, min(12, int(v)))
                                            except ValueError:
                                                span = 1
                                elif ptag == 'vMerge':
                                    val = ''
                                    for k, v in subp.attrib.items():
                                        if k.endswith('}val') or k == 'val':
                                            val = str(v or '').lower()
                                    vmerge = 'restart' if val == 'restart' else 'continue'

                    p_lines = []
                    for p in tc.iter():
                        if p.tag.endswith('}p'):
                            line = _clean_inline(''.join(t.text for t in p.iter() if t.tag.endswith('}t') and t.text))
                            if line:
                                p_lines.append(line)
                    cell_text = '\n'.join(p_lines)

                    if vmerge == 'continue' and col_idx in vmerge_anchors:
                        anchor = vmerge_anchors[col_idx]
                        anchor['rowspan'] = anchor.get('rowspan', 1) + 1
                        if cell_text:
                            anchor['text'] = (anchor['text'] + '\n' + cell_text).strip()
                    else:
                        cell_obj = {'text': cell_text, 'colspan': span, 'rowspan': 1}
                        cells_out.append(cell_obj)
                        if vmerge == 'restart':
                            for c_i in range(col_idx, col_idx + span):
                                vmerge_anchors[c_i] = cell_obj
                        else:
                            for c_i in range(col_idx, col_idx + span):
                                vmerge_anchors.pop(c_i, None)
                    col_idx += span
                if cells_out:
                    rows_out.append(cells_out)
            if rows_out:
                blocks.append({'type': 'table', 'rows': rows_out, 'truncated': tbl_trunc})

    if not blocks:
        return None
    return {'kind': 'docx', 'blocks': blocks, 'truncated': truncated}


def _render_xlsx(file_path, max_sheets=8, max_rows=80, max_cols=20):
    sheets_out = []
    with zipfile.ZipFile(file_path, 'r') as zf:
        names = set(zf.namelist())
        if 'xl/workbook.xml' not in names:
            return None
        shared = []
        if 'xl/sharedStrings.xml' in names:
            with zf.open('xl/sharedStrings.xml') as sf:
                for ev, elem in ET.iterparse(sf, events=('end',)):
                    if elem.tag.endswith('}si'):
                        shared.append(_clean_inline(''.join(t.text for t in elem.iter() if t.tag.endswith('}t') and t.text)))
                        elem.clear()
                        if len(shared) >= 40000:
                            break
        rels = {}
        if 'xl/_rels/workbook.xml.rels' in names:
            rr = ET.fromstring(zf.read('xl/_rels/workbook.xml.rels'))
            for rel in rr:
                rid = rel.attrib.get('Id')
                tgt = (rel.attrib.get('Target', '') or '').lstrip('/')
                if rid and tgt:
                    if not tgt.startswith('xl/'):
                        tgt = 'xl/' + tgt
                    rels[rid] = tgt
        wb = ET.fromstring(zf.read('xl/workbook.xml'))
        sheet_defs = []
        for el in wb.iter():
            if el.tag.endswith('}sheet'):
                sname = el.attrib.get('name') or f'工作表{len(sheet_defs) + 1}'
                rid = next((v for k, v in el.attrib.items() if k.endswith('}id') or k == 'id'), '')
                target = rels.get(rid) or f'xl/worksheets/sheet{len(sheet_defs) + 1}.xml'
                if target in names:
                    sheet_defs.append((sname, target))
                if len(sheet_defs) >= max_sheets:
                    break
        for sname, target in sheet_defs:
            grid = {}
            max_r = -1
            max_c = -1
            truncated = False
            with zf.open(target) as shf:
                for ev, elem in ET.iterparse(shf, events=('end',)):
                    if elem.tag.endswith('}row'):
                        r_attr = elem.attrib.get('r')
                        row_idx_fb = int(r_attr) - 1 if (r_attr and r_attr.isdigit()) else (max_r + 1)
                        if row_idx_fb >= max_rows:
                            truncated = True
                            elem.clear()
                            break
                        cur_c = 0
                        for c_el in elem:
                            if not c_el.tag.endswith('}c'):
                                continue
                            ri, ci = _cell_ref_to_rc(c_el.attrib.get('r', ''))
                            if ri is None:
                                ri, ci = row_idx_fb, cur_c
                            cur_c = ci + 1
                            if ri >= max_rows or ci >= max_cols:
                                continue
                            ctype = c_el.attrib.get('t', '')
                            val = ''
                            if ctype == 'inlineStr':
                                val = _clean_inline(''.join(t.text for t in c_el.iter() if t.tag.endswith('}t') and t.text))
                            else:
                                v_el = next((sub for sub in c_el if sub.tag.endswith('}v')), None)
                                if v_el is not None and v_el.text is not None:
                                    raw = v_el.text.strip()
                                    if ctype == 's' and raw.isdigit():
                                        si = int(raw)
                                        val = shared[si] if si < len(shared) else ''
                                    elif ctype == 'b':
                                        val = 'TRUE' if raw == '1' else 'FALSE'
                                    else:
                                        val = raw
                            if val:
                                grid.setdefault(ri, {})[ci] = val
                                max_r = max(max_r, ri)
                                max_c = max(max_c, ci)
                        elem.clear()
            rows_arr = []
            if max_r >= 0 and max_c >= 0:
                cols_n = min(max_cols, max_c + 1)
                for r in range(min(max_rows, max_r + 1)):
                    rmap = grid.get(r, {})
                    if not rmap and r > 0 and not grid.get(r + 1):
                        continue
                    rows_arr.append([rmap.get(c, '') for c in range(cols_n)])
            sheets_out.append({'name': sname, 'rows': rows_arr, 'truncated': truncated})
    return {'kind': 'xlsx', 'sheets': sheets_out} if sheets_out else None


def _render_xls(file_path, max_sheets=8, max_rows=80, max_cols=20):
    if xlrd is None:
        return None
    wb = xlrd.open_workbook(str(file_path))
    sheets_out = []
    for sh in wb.sheets()[:max_sheets]:
        nrows = min(sh.nrows, max_rows)
        ncols = min(sh.ncols, max_cols)
        rows_arr = []
        for r in range(nrows):
            vals = []
            for c in range(ncols):
                v = sh.cell_value(r, c)
                if isinstance(v, float) and v.is_integer():
                    v = int(v)
                vals.append(_clean_inline(str(v)) if v not in (None, '') else '')
            if any(vals) or r == 0:
                rows_arr.append(vals)
        sheets_out.append({'name': sh.name, 'rows': rows_arr, 'truncated': sh.nrows > max_rows or sh.ncols > max_cols})
    return {'kind': 'xlsx', 'sheets': sheets_out} if sheets_out else None


def _render_csv(file_path, max_rows=80, max_cols=20):
    raw = Path(file_path).read_bytes()[:512 * 1024]
    text = None
    for enc in ('utf-8-sig', 'gb18030', 'utf-8'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return None
    rows_arr = []
    reader = csv.reader(text.splitlines())
    for i, row in enumerate(reader):
        if i >= max_rows:
            break
        rows_arr.append([_clean_inline(c) for c in row[:max_cols]])
    return {'kind': 'xlsx', 'sheets': [{'name': 'CSV 数据表', 'rows': rows_arr, 'truncated': len(text.splitlines()) > max_rows}]} if rows_arr else None


def _render_pptx(file_path, max_slides=50):
    slides_out = []
    with zipfile.ZipFile(file_path, 'r') as zf:
        slide_names = [n for n in zf.namelist() if re.match(r'^ppt/slides/slide\d+\.xml$', n)]
        slide_names.sort(key=lambda s: int(re.search(r'(\d+)\.xml$', s).group(1)))
        for idx, sn in enumerate(slide_names[:max_slides], 1):
            root = ET.fromstring(zf.read(sn))
            lines = []
            for p in root.iter():
                if p.tag.endswith('}p'):
                    txt = _clean_inline(''.join(t.text for t in p.iter() if t.tag.endswith('}t') and t.text))
                    if txt:
                        lines.append(txt)
            slides_out.append({'page': idx, 'title': lines[0] if lines else f'第 {idx} 页', 'bullets': lines[1:18]})
    return {'kind': 'pptx', 'slides': slides_out, 'truncated': len(slide_names) > max_slides} if slides_out else None


def _render_markdown(text):
    blocks = []
    lines = (text or '').replace('\r\n', '\n').split('\n')
    i = 0
    while i < len(lines) and len(blocks) < 260:
        ln = lines[i].rstrip()
        s = ln.strip()
        if not s:
            i += 1
            continue
        m_h = re.match(r'^(#{1,4})\s+(.+)$', s)
        if m_h:
            lvl = 2 if len(m_h.group(1)) <= 2 else 3
            blocks.append({'type': 'heading', 'level': lvl, 'text': m_h.group(2).strip(), 'align': 'left'})
            i += 1
            continue
        if s.startswith('|') and s.endswith('|'):
            t_rows = []
            while i < len(lines) and lines[i].strip().startswith('|'):
                row_s = lines[i].strip().strip('|')
                if not re.match(r'^[\s|:-]+$', row_s):
                    t_rows.append([{'text': c.strip(), 'colspan': 1, 'rowspan': 1} for c in row_s.split('|')[:16]])
                i += 1
            if t_rows:
                blocks.append({'type': 'table', 'rows': t_rows, 'truncated': False})
            continue
        if re.match(r'^[-*+]\s+', s):
            blocks.append({'type': 'paragraph', 'text': re.sub(r'^[-*+]\s+', '', s), 'list': True, 'align': 'left'})
            i += 1
            continue
        if s.startswith('>'):
            blocks.append({'type': 'quote', 'text': s.lstrip('> ').strip()})
            i += 1
            continue
        blocks.append({'type': 'paragraph', 'text': s, 'align': 'left'})
        i += 1
    return {'kind': 'docx', 'blocks': blocks, 'truncated': len(lines) > 260} if blocks else None


def _render_text_fallback(extracted_text):
    raw = (extracted_text or '').strip()
    if not raw:
        return {'kind': 'unsupported', 'blocks': []}
    blocks = []
    for ln in raw.split('\n')[:260]:
        s = ln.strip()
        if not s:
            continue
        if ' | ' in s and s.count(' | ') >= 2:
            cells = [{'text': c.strip(), 'colspan': 1, 'rowspan': 1} for c in s.split(' | ')[:16]]
            if blocks and blocks[-1]['type'] == 'table':
                blocks[-1]['rows'].append(cells)
            else:
                blocks.append({'type': 'table', 'rows': [cells], 'truncated': False})
        elif len(s) <= 36 and re.match(r'^(第[一二三四五六七八九十\d]+[章节部分条]|[一二三四五六七八九十]+、|\d+\.\d*\s)', s):
            blocks.append({'type': 'heading', 'level': 3, 'text': s, 'align': 'left'})
        else:
            blocks.append({'type': 'paragraph', 'text': s, 'align': 'left'})
    return {'kind': 'text', 'blocks': blocks, 'truncated': len(raw.split('\n')) > 260}


def render_doc_preview(file_path, ext, extracted_text=''):
    """返回安全的纯 JSON 富格式预览对象；损坏或异常文档自动降级，绝不抛 500。"""
    ext = (ext or '').lower()
    fp = Path(file_path) if file_path else None
    if ext == '.pdf':
        return {'kind': 'pdf'}
    if ext in IMAGE_EXTS:
        return {'kind': 'image'}
    if fp and fp.is_file():
        try:
            if ext == '.docx':
                res = _render_docx(fp)
                if res:
                    return res
            elif ext == '.xlsx':
                res = _render_xlsx(fp)
                if res:
                    return res
            elif ext == '.xls':
                res = _render_xls(fp)
                if res:
                    return res
            elif ext == '.csv':
                res = _render_csv(fp)
                if res:
                    return res
            elif ext == '.pptx':
                res = _render_pptx(fp)
                if res:
                    return res
            elif ext == '.md':
                res = _render_markdown(fp.read_text(encoding='utf-8', errors='replace'))
                if res:
                    return res
        except Exception:
            pass
    return _render_text_fallback(extracted_text)
