"""受限子进程全格式媒体探测、自动关键帧封面抽取与浏览器兼容性研判（基于 PyAV + Pillow）。"""
import json
import math
import os
import resource
import sys
import warnings
from pathlib import Path

IMAGE_EXTS = {'jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp', 'tif', 'tiff'}
VIDEO_EXTS = {
    'mp4', 'mov', 'm4v', 'mkv', 'webm',
    'avi', 'mpg', 'mpeg', 'vob', 'flv', 'f4v',
    'wmv', 'asf', 'mts', 'm2ts', 'ts', '3gp',
    'rmvb', 'rm', 'dv', 'mxf', 'ogv',
}
AUDIO_EXTS = {'wav', 'mp3', 'aac', 'flac', 'm4a', 'ogg', 'opus', 'wma', 'aiff', 'aif'}


def _aspect_info(width, height):
    if not width or not height:
        return '', ''
    ratio = width / height
    if ratio > 1.05:
        orientation = '横屏'
    elif ratio < 0.95:
        orientation = '竖屏'
    else:
        orientation = '方画幅'
    g = math.gcd(int(width), int(height)) or 1
    rw, rh = int(width) // g, int(height) // g
    if rw > 32 or rh > 32:
        if abs(ratio - 16 / 9) < 0.08:
            ar = '16:9'
        elif abs(ratio - 9 / 16) < 0.05:
            ar = '9:16'
        elif abs(ratio - 4 / 3) < 0.06:
            ar = '4:3'
        elif abs(ratio - 2.39) < 0.12:
            ar = '2.39:1'
        else:
            ar = f'{ratio:.2f}:1'
    else:
        ar = f'{rw}:{rh}'
    return ar, orientation


def _save_jpeg(im, dest, max_side=960, quality=84):
    from PIL import Image
    rgb = im.convert('RGB')
    rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    tmp = str(dest) + '.tmp'
    rgb.save(tmp, format='JPEG', quality=quality, optimize=True)
    os.replace(tmp, dest)


def _is_too_dark(im):
    try:
        small = im.convert('L').resize((32, 18))
        pixels = list(small.getdata())
        return (sum(pixels) / max(len(pixels), 1)) < 14
    except Exception:
        return False


def _has_mpegts_sync(hdr):
    if not hdr:
        return False
    for stride in (188, 192, 204):
        for off in (0, 4):
            if len(hdr) > off and hdr[off] == 0x47:
                if len(hdr) >= off + stride * 2 + 1:
                    if hdr[off + stride] == 0x47 and hdr[off + stride * 2] == 0x47:
                        return True
                elif len(hdr) >= off + stride + 1:
                    if hdr[off + stride] == 0x47:
                        return True
                elif len(hdr) >= 188:
                    return True
    return False


def _stream_rotation(st):
    rot = 0
    try:
        raw_rot = (st.metadata or {}).get('rotate')
        if raw_rot is not None:
            rot = int(round(float(raw_rot))) % 360
    except Exception:
        rot = 0
    if rot == 0:
        for sd in getattr(st, 'side_data', []) or []:
            val = getattr(sd, 'rotation', None)
            if val is not None:
                try:
                    rot = (-int(round(float(val)))) % 360
                    break
                except Exception:
                    pass
    return rot if rot in (90, 180, 270) else 0


def _rotate_pil(img, rot):
    from PIL import Image
    if rot == 90:
        return img.transpose(Image.Transpose.ROTATE_270)
    if rot == 180:
        return img.transpose(Image.Transpose.ROTATE_180)
    if rot == 270:
        return img.transpose(Image.Transpose.ROTATE_90)
    return img


def identify(file_path, suffix, poster_dest=None):
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (90, 90))
    except (OSError, ValueError):
        pass
    suffix = suffix.lower().lstrip('.')
    fpath = Path(file_path)
    if not fpath.is_file() or fpath.is_symlink():
        raise ValueError('待探测文件不存在或非法')

    if suffix in IMAGE_EXTS:
        from PIL import Image, ImageOps
        Image.MAX_IMAGE_PIXELS = 64_000_000
        fmt_map = {
            'jpg': 'JPEG', 'jpeg': 'JPEG', 'png': 'PNG', 'webp': 'WEBP',
            'gif': 'GIF', 'bmp': 'BMP', 'tif': 'TIFF', 'tiff': 'TIFF',
        }
        with Image.open(fpath, formats=['JPEG', 'PNG', 'WEBP', 'GIF', 'BMP', 'TIFF']) as raw_im:
            if raw_im.format != fmt_map[suffix] or raw_im.width * raw_im.height > 64_000_000:
                raise ValueError('图像格式或像素超限')
            im = raw_im if suffix == 'gif' else ImageOps.exif_transpose(raw_im)
            ar, orient = _aspect_info(im.width, im.height)
            desc = {
                'type': '图像',
                'format': im.format or fmt_map[suffix],
                'width': im.width,
                'height': im.height,
                'aspect_ratio': ar,
                'orientation': orient,
                'needs_proxy': False,
                'proxy_kind': '',
                'proxy_state': 'none',
                'partial_direct_ok': True,
            }
            if poster_dest:
                _save_jpeg(im, poster_dest, max_side=960, quality=84)
                desc['poster'] = True
                if suffix in ('bmp', 'tif', 'tiff'):
                    preview_dest = Path(poster_dest).with_name('web_preview.jpg')
                    _save_jpeg(im, preview_dest, max_side=2560, quality=88)
                    desc['web_preview'] = 'web_preview.jpg'
            else:
                raw_im.verify()
        return desc

    if suffix not in VIDEO_EXTS and suffix not in AUDIO_EXTS:
        raise ValueError(f'不支持的媒体后缀: {suffix}')

    with fpath.open('rb') as inp:
        header = inp.read(2048)

    if suffix in ('ts', 'mts', 'm2ts') and not _has_mpegts_sync(header):
        raise ValueError('非有效的 MPEG-TS 视频流')
    if suffix in ('mp4', 'mov', 'm4v', '3gp') and len(header) >= 8 and header[4:8] not in (
        b'ftyp', b'moov', b'wide', b'mdat', b'free', b'skip', b'pnot', b'uuid'
    ):
        raise ValueError('视频容器头异常')
    if suffix in ('mkv', 'webm') and not header.startswith(b'\x1a\x45\xdf\xa3'):
        raise ValueError('Matroska/WebM 容器头异常')
    if suffix == 'avi' and not (header[:4] == b'RIFF' and header[8:12] in (b'AVI ', b'AVIX')):
        raise ValueError('AVI 容器头异常')
    if suffix == 'flv' and not header.startswith(b'FLV'):
        raise ValueError('FLV 容器头异常')
    if suffix == 'wav' and not (header[:4] in (b'RIFF', b'RF64') and header[8:12] == b'WAVE'):
        raise ValueError('WAV 头异常')
    if suffix == 'flac' and not header.startswith(b'fLaC'):
        raise ValueError('FLAC 头异常')

    import av
    is_video = suffix in VIDEO_EXTS
    opts = {'protocol_whitelist': 'file,crypto,data'}
    if suffix in ('mp4', 'mov', 'm4v', '3gp'):
        opts.update({'enable_drefs': '0', 'use_absolute_path': '0'})

    open_kwargs = {
        'mode': 'r',
        'options': opts,
        'timeout': 60,
    }
    if suffix in ('wav', 'mp3', 'flac'):
        open_kwargs['format'] = suffix

    with av.open(str(fpath), **open_kwargs) as media:
        if is_video:
            v_streams = list(media.streams.video)
            if not v_streams:
                raise ValueError('未发现有效视频流')
            real_v = [s for s in v_streams if not (int(getattr(s, 'disposition', 0) or 0) & 0x0400)]
            st = real_v[0] if real_v else v_streams[0]
        else:
            if not media.streams.audio:
                raise ValueError('未发现有效音频流')
            st = media.streams.audio[0]

        codec = st.codec_context
        duration = None
        if media.duration and media.duration > 0:
            duration = media.duration / av.time_base
        elif st.duration and st.time_base and st.duration > 0:
            duration = float(st.duration * st.time_base)

        has_packet = False
        first_pts = None
        last_pts = None
        for idx, packet in enumerate(media.demux(st)):
            if packet.size > 0:
                has_packet = True
                if packet.pts is not None and st.time_base:
                    pt = float(packet.pts * st.time_base)
                    if first_pts is None:
                        first_pts = pt
                    last_pts = pt
                if idx >= 12 and (duration is not None or idx >= 64):
                    break
            if idx >= 120:
                break
        if not has_packet:
            raise ValueError('媒体流无有效数据包')

        if duration is None or duration <= 0:
            if media.bit_rate and media.bit_rate > 0:
                duration = round(fpath.stat().st_size * 8.0 / media.bit_rate, 3)
            elif first_pts is not None and last_pts is not None and last_pts > first_pts:
                duration = round(last_pts - first_pts, 3)
            else:
                duration = 0.0

        if duration > 86400:
            raise ValueError('媒体时长异常')

        vcodec = (codec.name or '').lower() if is_video else ''
        pix_fmt = (codec.pix_fmt or '').lower() if is_video else ''
        acodec = (media.streams.audio[0].codec_context.name or '').lower() if media.streams.audio else ''

        desc = {
            'format': suffix.upper(),
            'type': '视频' if is_video else '声音',
            'seconds': round(float(duration), 3),
            'codec': vcodec if is_video else acodec,
        }
        if acodec:
            desc['audio_codec'] = acodec

        if is_video:
            if not 0 < codec.width * codec.height <= 100_000_000:
                raise ValueError('视频分辨率异常')
            rot = _stream_rotation(st)
            disp_w, disp_h = (codec.height, codec.width) if rot in (90, 270) else (codec.width, codec.height)
            ar, orient = _aspect_info(disp_w, disp_h)
            fps = None
            try:
                rate = st.guessed_rate or st.average_rate or st.base_rate
                if rate and 1.0 <= float(rate) <= 240.0:
                    fps = round(float(rate), 2)
            except Exception:
                fps = None

            is_universal_mp4 = (
                suffix in ('mp4', 'm4v', 'mov')
                and vcodec == 'h264'
                and pix_fmt in ('yuv420p', 'yuvj420p', '')
                and acodec in ('', 'aac', 'mp3', 'mp3float')
            )
            is_universal_webm = (
                suffix == 'webm'
                and vcodec in ('vp8', 'vp9', 'av1')
                and pix_fmt in ('yuv420p', '')
                and acodec in ('', 'vorbis', 'opus')
            )
            needs_proxy = not (is_universal_mp4 or is_universal_webm)
            partial_direct_ok = bool(suffix in ('mp4', 'm4v', 'mov', 'mkv') and vcodec in ('h264', 'hevc'))

            desc.update(
                width=disp_w,
                height=disp_h,
                aspect_ratio=ar,
                orientation=orient,
                fps=fps,
                pix_fmt=pix_fmt,
                rotation=rot,
                needs_proxy=needs_proxy,
                proxy_kind='video' if needs_proxy else '',
                partial_direct_ok=partial_direct_ok,
            )

            if poster_dest:
                poster_ok = False
                targets = (
                    [min(max(duration * 0.15, 0.5), 30.0), min(duration * 0.4, 60.0), 0.0]
                    if duration > 1.0
                    else [0.0]
                )
                best_img = None
                for t in targets:
                    try:
                        media.seek(int(t * av.time_base), any_frame=False, backward=True)
                        for frame in media.decode(st):
                            img = _rotate_pil(frame.to_image(), rot)
                            best_img = img
                            if not _is_too_dark(img):
                                _save_jpeg(img, poster_dest, max_side=960, quality=84)
                                poster_ok = True
                                break
                        if poster_ok:
                            break
                    except Exception:
                        continue
                if not poster_ok and best_img is not None:
                    _save_jpeg(best_img, poster_dest, max_side=960, quality=84)
                    poster_ok = True
                if not poster_ok:
                    try:
                        media.seek(0)
                        for frame in media.decode(st):
                            img = _rotate_pil(frame.to_image(), rot)
                            _save_jpeg(img, poster_dest, max_side=960, quality=84)
                            poster_ok = True
                            break
                    except Exception:
                        pass
                desc['poster'] = poster_ok
        else:
            is_universal_audio = (
                suffix in ('mp3', 'wav', 'm4a', 'aac', 'flac', 'ogg', 'opus')
                and acodec in ('mp3', 'mp3float', 'aac', 'pcm_s16le', 'pcm_s24le', 'pcm_f32le', 'pcm_u8', 'flac', 'vorbis', 'opus')
            )
            needs_proxy = not is_universal_audio
            desc.update(
                needs_proxy=needs_proxy,
                proxy_kind='audio' if needs_proxy else '',
                partial_direct_ok=not needs_proxy,
            )
        return desc


if __name__ == '__main__':
    warnings.filterwarnings('ignore', category=DeprecationWarning)
    try:
        file_arg = sys.argv[1]
        ext_arg = sys.argv[2]
        poster_arg = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else None
        print(json.dumps(identify(file_arg, ext_arg, poster_arg), ensure_ascii=False))
    except Exception as exc:
        sys.stderr.write(f'{type(exc).__name__}: {exc}\n')
        sys.exit(2)
