"""后台独立子进程：为历史/非通用格式生成全浏览器兼容的 H.264/AAC Web 播放流（保留原片母本不动）。"""
from fractions import Fraction
import json
import os
import shutil
import subprocess
import sys
import warnings
from pathlib import Path

import av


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


def _pick_video_stream(inp):
    v_streams = list(inp.streams.video)
    if not v_streams:
        raise ValueError('未发现可转码视频流')
    real_v = [s for s in v_streams if not (int(getattr(s, 'disposition', 0) or 0) & 0x0400)]
    return real_v[0] if real_v else v_streams[0]


def _try_remux_h264(src_path, tmp_path):
    """当源片已是 8-bit H.264（如 MKV/FLV/MOV）时，无损直拷视频流、仅音频转 AAC 并写入 faststart。"""
    with av.open(str(src_path), mode='r') as inp:
        in_v = _pick_video_stream(inp)
        vcodec = (in_v.codec_context.name or '').lower()
        pix_fmt = (in_v.codec_context.pix_fmt or '').lower()
        if vcodec != 'h264' or pix_fmt not in ('yuv420p', 'yuvj420p') or _stream_rotation(in_v) != 0:
            return False
        ext = Path(src_path).suffix.lstrip('.').lower()
        if ext not in ('mkv', 'flv', 'f4v', 'mov', 'mp4', 'm4v'):
            return False

        in_a = inp.streams.audio[0] if inp.streams.audio else None
        out = av.open(str(tmp_path), mode='w', format='mp4', options={'movflags': 'faststart'})
        try:
            out_v = out.add_stream_from_template(in_v)
            out_a = None
            resampler = None
            if in_a:
                out_a = out.add_stream('aac', rate=48000, options={'b': '128k'})
                out_a.codec_context.layout = 'stereo'
                resampler = av.AudioResampler(format='fltp', layout='stereo', rate=48000)

            streams = [in_v] + ([in_a] if in_a else [])
            v_packets = 0
            for pkt in inp.demux(streams):
                if pkt.dts is None:
                    continue
                if pkt.stream == in_v:
                    pkt.stream = out_v
                    out.mux(pkt)
                    v_packets += 1
                elif in_a and pkt.stream == in_a and out_a and resampler:
                    try:
                        for af in pkt.decode():
                            af.pts = None
                            for rf in resampler.resample(af):
                                for op in out_a.encode(rf):
                                    out.mux(op)
                    except av.FFmpegError:
                        continue
            if out_a and resampler:
                for rf in resampler.resample(None):
                    for op in out_a.encode(rf):
                        out.mux(op)
                for op in out_a.encode():
                    out.mux(op)
            out.close()
            return v_packets > 0 and Path(tmp_path).is_file() and Path(tmp_path).stat().st_size > 1024
        except Exception:
            try:
                out.close()
            except Exception:
                pass
            Path(tmp_path).unlink(missing_ok=True)
            return False


def _try_vaapi_transcode(src_path, tmp_path):
    """利用 Intel 核显（/dev/dri/renderD128）通过 FFmpeg h264_vaapi 硬编码生成全兼容播放流。"""
    if os.environ.get('DISABLE_HWACCEL', '').lower() in ('1', 'true', 'yes'):
        return False
    dri_dev = '/dev/dri/renderD128'
    ff_bin = shutil.which('ffmpeg')
    if not ff_bin or not os.path.exists(dri_dev):
        return False
    rot = 0
    try:
        with av.open(str(src_path), mode='r') as inp:
            rot = _stream_rotation(_pick_video_stream(inp))
    except Exception:
        rot = 0

    env = dict(os.environ)
    env.setdefault('LIBVA_DRIVER_NAME', 'iHD')

    attempts = []
    if rot == 0:
        # 阶段 1：全硬件解码 + 硬件缩放 + h264_vaapi 硬件编码
        attempts.append([
            ff_bin, '-y', '-hide_banner', '-loglevel', 'error',
            '-hwaccel', 'vaapi', '-hwaccel_device', dri_dev, '-hwaccel_output_format', 'vaapi',
            '-i', str(src_path),
            '-map', '0:v:0', '-map', '0:a:0?',
            '-vf', "scale_vaapi=w='min(1920,iw)':h='min(1920,ih)':force_original_aspect_ratio=decrease:format=nv12",
            '-c:v', 'h264_vaapi', '-qp', '23',
            '-c:a', 'aac', '-b:a', '128k', '-ac', '2', '-ar', '48000',
            '-movflags', '+faststart',
            '-f', 'mp4', str(tmp_path),
        ])
    # 阶段 2：软件解码（兼容 WMV/RMVB/旋转视频）+ 核显 h264_vaapi 硬件编码
    attempts.append([
        ff_bin, '-y', '-hide_banner', '-loglevel', 'error',
        '-vaapi_device', dri_dev,
        '-i', str(src_path),
        '-map', '0:v:0', '-map', '0:a:0?',
        '-vf', "scale='min(1920,iw)':'min(1920,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2,format=nv12,hwupload",
        '-c:v', 'h264_vaapi', '-qp', '23',
        '-c:a', 'aac', '-b:a', '128k', '-ac', '2', '-ar', '48000',
        '-movflags', '+faststart',
        '-f', 'mp4', str(tmp_path),
    ])

    for cmd in attempts:
        Path(tmp_path).unlink(missing_ok=True)
        try:
            res = subprocess.run(cmd, env=env, capture_output=True, timeout=3600)
            if res.returncode == 0 and Path(tmp_path).is_file() and Path(tmp_path).stat().st_size > 1024:
                with av.open(str(tmp_path), mode='r') as chk:
                    if chk.streams.video:
                        return True
        except Exception:
            pass
    Path(tmp_path).unlink(missing_ok=True)
    return False


def _transcode_video(src_path, tmp_path):
    """全兼容转码：libx264 (yuv420p) + AAC 48kHz stereo + faststart，支持 VFR 音画同步与自动旋转。"""
    from PIL import Image

    with av.open(str(src_path), mode='r') as inp:
        in_v = _pick_video_stream(inp)
        in_v.codec_context.thread_type = 'AUTO'
        in_a = inp.streams.audio[0] if inp.streams.audio else None
        rot = _stream_rotation(in_v)

        raw_w = in_v.codec_context.width
        raw_h = in_v.codec_context.height
        disp_w, disp_h = (raw_h, raw_w) if rot in (90, 270) else (raw_w, raw_h)
        max_side = max(disp_w, disp_h)
        if max_side > 1920:
            scale = 1920.0 / max_side
            disp_w = int(round(disp_w * scale))
            disp_h = int(round(disp_h * scale))
        target_w = max(2, (disp_w // 2) * 2)
        target_h = max(2, (disp_h // 2) * 2)

        fps = 25.0
        for cand in (in_v.guessed_rate, in_v.average_rate):
            if cand:
                try:
                    fv = float(cand)
                    if 10.0 <= fv <= 60.0:
                        fps = fv
                        break
                except Exception:
                    pass
        rate_frac = Fraction(fps).limit_denominator(1001)

        out = av.open(str(tmp_path), mode='w', format='mp4', options={'movflags': 'faststart'})
        try:
            out_v = out.add_stream(
                'libx264',
                rate=rate_frac,
                options={'preset': 'veryfast', 'crf': '22', 'threads': '4'},
            )
            out_v.codec_context.width = target_w
            out_v.codec_context.height = target_h
            out_v.codec_context.pix_fmt = 'yuv420p'
            out_v.codec_context.time_base = Fraction(1, int(round(fps * 1000)))

            out_a = None
            resampler = None
            if in_a:
                out_a = out.add_stream('aac', rate=48000, options={'b': '128k'})
                out_a.codec_context.layout = 'stereo'
                resampler = av.AudioResampler(format='fltp', layout='stereo', rate=48000)

            streams = [in_v] + ([in_a] if in_a else [])
            last_v_pts = -1
            first_src_t = None
            tb_scale = float(1.0 / out_v.codec_context.time_base)
            step_pts = max(1, int(round(tb_scale / fps)))

            for pkt in inp.demux(streams):
                if pkt.dts is None:
                    continue
                if pkt.stream == in_v:
                    try:
                        frames = pkt.decode()
                    except av.FFmpegError:
                        continue
                    for frame in frames:
                        src_t = None
                        if frame.pts is not None and in_v.time_base:
                            src_t = float(frame.pts * in_v.time_base)
                            if first_src_t is None:
                                first_src_t = src_t
                        if rot != 0:
                            img = frame.to_image()
                            if rot == 90:
                                img = img.transpose(Image.Transpose.ROTATE_270)
                            elif rot == 180:
                                img = img.transpose(Image.Transpose.ROTATE_180)
                            elif rot == 270:
                                img = img.transpose(Image.Transpose.ROTATE_90)
                            if img.size != (target_w, target_h):
                                img = img.resize((target_w, target_h), Image.Resampling.LANCZOS)
                            out_frame = av.VideoFrame.from_image(img).reformat(format='yuv420p')
                        else:
                            out_frame = frame.reformat(width=target_w, height=target_h, format='yuv420p')

                        if src_t is not None and first_src_t is not None:
                            rel_t = max(0.0, src_t - first_src_t)
                            cand_pts = int(round(rel_t * tb_scale))
                            pts = max(last_v_pts + 1, cand_pts)
                        else:
                            pts = last_v_pts + step_pts
                        last_v_pts = pts
                        out_frame.pts = pts
                        out_frame.time_base = out_v.codec_context.time_base
                        for op in out_v.encode(out_frame):
                            out.mux(op)
                elif in_a and pkt.stream == in_a and out_a and resampler:
                    try:
                        for af in pkt.decode():
                            af.pts = None
                            for rf in resampler.resample(af):
                                for op in out_a.encode(rf):
                                    out.mux(op)
                    except av.FFmpegError:
                        continue

            for op in out_v.encode():
                out.mux(op)
            if out_a and resampler:
                for rf in resampler.resample(None):
                    for op in out_a.encode(rf):
                        out.mux(op)
                for op in out_a.encode():
                    out.mux(op)
        finally:
            out.close()


def _transcode_audio(src_path, tmp_path):
    """非通用音频（如 WMA / AIFF）转码为全浏览器兼容 AAC (.m4a)。"""
    with av.open(str(src_path), mode='r') as inp:
        if not inp.streams.audio:
            raise ValueError('未发现可转码音频流')
        in_a = inp.streams.audio[0]
        out = av.open(str(tmp_path), mode='w', format='ipod', options={'movflags': 'faststart'})
        try:
            out_a = out.add_stream('aac', rate=48000, options={'b': '160k'})
            out_a.codec_context.layout = 'stereo'
            resampler = av.AudioResampler(format='fltp', layout='stereo', rate=48000)
            for pkt in inp.demux(in_a):
                if pkt.dts is None:
                    continue
                try:
                    for af in pkt.decode():
                        af.pts = None
                        for rf in resampler.resample(af):
                            for op in out_a.encode(rf):
                                out.mux(op)
                except av.FFmpegError:
                    continue
            for rf in resampler.resample(None):
                for op in out_a.encode(rf):
                    out.mux(op)
            for op in out_a.encode():
                out.mux(op)
        finally:
            out.close()


def build_proxy(src_path, dst_path, proxy_kind='video'):
    try:
        os.nice(10)
    except OSError:
        pass
    src = Path(src_path)
    dst = Path(dst_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + '.tmp')
    tmp.unlink(missing_ok=True)
    mode = 'transcode'
    try:
        if proxy_kind == 'audio':
            _transcode_audio(src, tmp)
            mode = 'audio_aac'
        else:
            if _try_remux_h264(src, tmp):
                mode = 'remux_h264'
            elif _try_vaapi_transcode(src, tmp):
                mode = 'transcode_h264_vaapi'
            else:
                _transcode_video(src, tmp)
                mode = 'transcode_h264'
        if not tmp.is_file() or tmp.stat().st_size < 256:
            raise RuntimeError('生成兼容播放流为空')
        os.replace(tmp, dst)
        drift_ms = None
        try:
            with av.open(str(src), mode='r') as s_in, av.open(str(dst), mode='r') as d_in:
                s_dur = float(s_in.duration) / 1_000_000.0 if s_in.duration else None
                d_dur = float(d_in.duration) / 1_000_000.0 if d_in.duration else None
                if s_dur and d_dur:
                    drift_ms = abs(int(round((d_dur - s_dur) * 1000)))
        except Exception:
            drift_ms = None
        return {'ok': True, 'mode': mode, 'bytes': dst.stat().st_size, 'proxy_drift_ms': drift_ms}
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


if __name__ == '__main__':
    warnings.filterwarnings('ignore', category=DeprecationWarning)
    try:
        src_arg = sys.argv[1]
        dst_arg = sys.argv[2]
        kind_arg = sys.argv[3] if len(sys.argv) > 3 else 'video'
        print(json.dumps(build_proxy(src_arg, dst_arg, kind_arg), ensure_ascii=False))
    except Exception as exc:
        sys.stderr.write(f'{type(exc).__name__}: {exc}\n')
        sys.exit(2)
