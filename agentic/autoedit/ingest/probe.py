# SPDX-FileCopyrightText: 2026 huy-ha
# SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
"""Stage a: container and stream facts, camera metadata.

Sony cameras (XAVC S / XAVC HS / XAVC) write two things we read:
  - a NonRealTimeMeta XML atom (near the start or the end of the file): model, capture time with UTC offset,
    capture / format frame rate, timecode;
  - a per-frame "rtmd" data track of 1024-byte KLV packets: gamma / gamut, ISO, gain, shutter, iris (absent when the
    lens has no electronic contacts), white-balance mode and colour temperature, focus position.
Other cameras: ffprobe tags only (creation_time, colour tags, Apple QuickTime keys); the log format is then reported
as unknown instead of guessed.
"""
import json
import os
import re
import struct
import uuid

from . import proc

GAMMA = {0x01010604: 'S-Gamut3/S-Log3', 0x01010605: 'S-Gamut3.Cine/S-Log3', 0x01010508: 'S-Log2',
         0x01010705: 'S-Cinetone', 0x01020000: 'BT.709', 0x01010602: 'NXCAM Still', 0x01010601: 'NXCAM Standard',
         0x01010608: 'HLG', 0x01010606: 'BT.2020'}
AWB = {0: 'preset', 1: 'auto', 2: 'hold', 3: 'one-push'}
KLV = b'\x06\x0e\x2b\x34'
PACKET = 1024


def ffprobe(ffprobe_bin, path):
    r = proc.run([ffprobe_bin, '-v', 'error', '-show_entries',
                        'format=duration,size,bit_rate,format_name:format_tags:stream=index,codec_name,codec_type,codec_tag_string,'
                        'profile,width,height,r_frame_rate,avg_frame_rate,nb_frames,pix_fmt,color_range,color_space,color_transfer,'
                        'color_primaries,sample_aspect_ratio,display_aspect_ratio,channels,sample_rate,bit_rate,field_order:'
                        'stream_tags:stream_side_data=rotation',
                        '-of', 'json', path], timeout=60, text=True)
    if r[0] != 0:
        raise RuntimeError('ffprobe failed: ' + r[2].strip()[-300:])
    return json.loads(r[1] or '{}')


def sony_xml(path):
    """The NonRealTimeMeta XML atom, or '' (searched in the first and last 4 MiB)."""
    sz = os.path.getsize(path)
    with open(path, 'rb') as f:
        head = f.read(4 << 20)
        tail = b''
        if sz > (4 << 20):
            f.seek(max(0, sz - (4 << 20)))
            tail = f.read()
    for blob in (head, tail):
        i = blob.find(b'<NonRealTimeMeta')
        if i >= 0:
            j = blob.find(b'</NonRealTimeMeta>', i)
            if j > i:
                return blob[i:j + 18].decode('utf8', 'replace')
    return ''


def parse_sony_xml(x):
    def g(pat):
        m = re.search(pat, x)
        return m.group(1) if m else None
    if not x:
        return {}
    d = {'manufacturer': g(r'<Device[^>]*manufacturer="([^"]*)"'), 'model': g(r'<Device[^>]*modelName="([^"]*)"'),
         'serial': g(r'<Device[^>]*serialNo="([^"]*)"'), 'capture_local': g(r'<CreationDate value="([^"]*)"'),
         'capture_fps': g(r'captureFps="([^"]*)"'), 'format_fps': g(r'formatFps="([^"]*)"'),
         'video_codec': g(r'videoCodec="([^"]*)"'), 'aspect': g(r'aspectRatio="([^"]*)"'),
         'lens_model': g(r'<Lens[^>]*modelName="([^"]*)"'), 'tc_start': g(r'<LtcChange frameCount="0" value="([0-9]{8})"'),
         'rec_mode': g(r'<RecordingMode type="([^"]*)"')}
    if d['tc_start']:   # stored as FFSSMMHH (BCD, reversed)
        t = d['tc_start']
        d['tc_start'] = '%s:%s:%s:%s' % (t[6:8], t[4:6], t[2:4], t[0:2])
    return {k: v for k, v in d.items() if v is not None}


def klv_tags(pk):
    i = pk.find(KLV)
    tags = {}
    while 0 <= i and i + 17 <= len(pk) and pk[i:i + 4] == KLV:
        i += 16
        ln = pk[i]
        i += 1
        if ln & 0x80:
            n = ln & 0x7f
            ln = int.from_bytes(pk[i:i + n], 'big')
            i += n
        body = pk[i:i + ln]
        i += ln
        j = 0
        while j + 4 <= len(body):
            tag, tl = struct.unpack('>HH', body[j:j + 4])
            tags[tag] = body[j + 4:j + 4 + tl]
            j += 4 + tl
    return tags


def decode_rtmd(t):
    d = {}
    if 0x8000 in t and len(t[0x8000]) == 2:
        d['f_number'] = round(2 ** (8 * (1 - int.from_bytes(t[0x8000], 'big') / 65536.0)), 2)
    if 0x8001 in t:
        d['focus_raw'] = int.from_bytes(t[0x8001], 'big')
    if 0x8109 in t and len(t[0x8109]) == 8:
        n, den = struct.unpack('>II', t[0x8109])
        if den:
            d['shutter'] = '%d/%d' % (n, den)
            d['shutter_s'] = n / den
    if 0x810a in t:
        # a SIGNED 16-bit number of 1/100 dB: below the base ISO the camera writes negative gain (ISO 160 on the FX3
        # family = -12 dB = 0xFB50, which read unsigned is "643.36 dB")
        d['gain_db'] = int.from_bytes(t[0x810a], 'big', signed=True) / 100.0
    if 0x810b in t:
        d['iso'] = int.from_bytes(t[0x810b], 'big')
        if d['iso'] >= ISO_SATURATED and 'gain_db' in d:
            # the field is 16 bits: above ISO 65535 it reads 65535. The gain is exact: ISO from it (iso_from_gain)
            d['iso_field'] = d['iso']
            d['iso'] = iso_from_gain(d['gain_db'])
    if 0x810d in t and t[0x810d]:
        d['wb_mode'] = AWB.get(t[0x810d][0], str(t[0x810d][0]))
    if 0x810e in t:
        d['wb_kelvin'] = int.from_bytes(t[0x810e], 'big')
    if 0x3210 in t and len(t[0x3210]) == 16:
        g = int.from_bytes(t[0x3210][-4:], 'big')
        d['gamma'] = GAMMA.get(g, hex(g))
    return d


ISO_SATURATED = 65535
ISO_AT_0DB = 640.0      # Sony FX3 / FX3A / FX6 / a7S III in S-Log3: ISO = 640 x 10^(gain dB / 20) (8 dB 1600, 20 dB 6400,
                        # 26 dB 12800, 32 dB 25600); a file's own unsaturated pairs override it (fix_iso_series)


def signed_gain(v):
    """A gain_db value from a library probed before decode_rtmd read the field as signed: 655.36 - x read unsigned
    is -x dB (643.36 = -12 dB = ISO 160 at base 640). None and real gains pass through."""
    if isinstance(v, (int, float)) and v > 327.67:
        return round(float(v) - 655.36, 2)
    return v


def iso_from_gain(gain_db, at_0db=ISO_AT_0DB):
    return int(round(at_0db * 10 ** (float(gain_db) / 20.0)))


def iso_base(pairs):
    """ISO at 0 dB from (iso, gain_db) pairs that are not saturated (median), else the default."""
    v = sorted(i / 10 ** (g / 20.0) for i, g in pairs if i and i < ISO_SATURATED and g is not None)
    return v[len(v) // 2] if v else ISO_AT_0DB


def fix_iso_series(series):
    """In place: saturated ISO entries (65535) of an rtmd series (libraries made before decode_rtmd derived it) replaced
    by the ISO derived from the gain, at every gain change inside a saturated stretch. Nulls are dropped."""
    if series.get('gain_db'):
        series['gain_db'] = [[f, signed_gain(v)] for f, v in series['gain_db']]
    iso = [[f, v] for f, v in series.get('iso') or [] if v is not None]
    gain = [[f, v] for f, v in series.get('gain_db') or [] if v is not None]
    if not iso or not gain or not any(v >= ISO_SATURATED for _, v in iso):
        return series
    def at(s, p):
        x = None
        for f, v in s:
            if f > p:
                break
            x = v
        return x
    # pairs written in the same packet only (the two tags can change a packet apart: pairing across that gap mixes
    # neighbouring 1 dB steps)
    gset = dict(gain)
    base = iso_base([(v, gset[f]) for f, v in iso if f in gset])
    out = []
    for p in sorted(set(f for f, _ in iso) | set(f for f, _ in gain)):
        v, g = at(iso, p), at(gain, p)
        if v is not None and v >= ISO_SATURATED and g is not None:
            v = iso_from_gain(g, base)
        if v is not None and (not out or out[-1][1] != v):
            out.append([p, v])
    series['iso'] = out
    return series


def _rotation(v):
    """The stream's rotation flag in degrees (display matrix side data, or the old 'rotate' tag), 0 when none."""
    for sd in v.get('side_data_list') or []:
        if 'rotation' in sd:
            try:
                return int(round(float(sd['rotation']))) % 360
            except (TypeError, ValueError):
                pass
    try:
        return int(round(float((v.get('tags') or {}).get('rotate', 0)))) % 360
    except (TypeError, ValueError):
        return 0


def rtmd_stream_index(info):
    for s in info.get('streams', []):
        if s.get('codec_type') == 'data' and (s.get('codec_tag_string') == 'rtmd' or s.get('tags', {}).get('handler_name', '').lower().startswith('timed metadata')):
            return s['index']
    return None


def rtmd_first(ffmpeg_bin, path, stream_index):
    rc, b, _ = proc.run([ffmpeg_bin, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:%d' % stream_index, '-c', 'copy',
                         '-frames:d', '1', '-f', 'data', '-'], timeout=60)
    return decode_rtmd(klv_tags(b[:PACKET])) if b else {}


def rtmd_series(ffmpeg_bin, path, stream_index, duration_s=600.0):
    """Run-length series: {key: [[frame, value], ...]}; a value holds until the next entry. The track goes to a temporary
    file and is read packet by packet (1 KiB per frame: ~90 MB for an hour, never held in memory)."""
    tmp = os.path.join(proc.tmpdir(), uuid.uuid4().hex + '.rtmd')
    try:
        rc, _, err = proc.run([ffmpeg_bin, '-hide_banner', '-loglevel', 'error', '-i', path, '-map', '0:%d' % stream_index,
                               '-c', 'copy', '-f', 'data', '-'], timeout=duration_s + 120, stdout_path=tmp)
        if rc != 0 and not os.path.getsize(tmp):
            raise RuntimeError('rtmd: ' + err.strip()[-300:])
        series, last, n = {}, {}, 0
        with open(tmp, 'rb') as f:
            while True:
                pk = f.read(PACKET)
                if len(pk) < PACKET:
                    break
                d = decode_rtmd(klv_tags(pk))
                # a tag absent from a packet holds its last value: the camera writes the settings in the first packet of
                # each frame only (about 1 in 29); writing a null there made every setting look "changed during clip"
                for key, v in d.items():
                    if v is not None and last.get(key, '__none__') != v:
                        series.setdefault(key, []).append([n, v])
                        last[key] = v
                n += 1
        fix_iso_series(series)
        return n, series
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _rate(s):
    try:
        a, b = s.split('/')
        return float(a) / float(b) if float(b) else None
    except (ValueError, AttributeError):
        return None


def _ratio(s):
    try:
        a, b = s.split(':')
        return float(a) / float(b) if float(b) else None
    except (ValueError, AttributeError):
        return None


def facts(ffprobe_bin, ffmpeg_bin, path):
    """Everything stage a knows about one file (fast: no full read)."""
    info = ffprobe(ffprobe_bin, path)
    fmt = info.get('format', {})
    streams = info.get('streams', [])
    vids = [s for s in streams if s.get('codec_type') == 'video' and s.get('codec_name') not in ('mjpeg', 'png')]
    auds = [s for s in streams if s.get('codec_type') == 'audio']
    if not vids:
        raise RuntimeError('no video stream')
    v = vids[0]
    fps = _rate(v.get('r_frame_rate')) or _rate(v.get('avg_frame_rate'))
    dur = float(fmt.get('duration') or v.get('duration') or 0)
    tags = {k.lower(): val for k, val in fmt.get('tags', {}).items()}
    out = {
        'container': fmt.get('format_name'), 'size_bytes': int(fmt.get('size') or os.path.getsize(path)),
        'duration_s': round(dur, 3), 'bit_rate': int(fmt.get('bit_rate') or 0),
        'video': {'codec': v.get('codec_name'), 'profile': v.get('profile'), 'width': v.get('width'), 'height': v.get('height'),
                  'fps': round(fps, 4) if fps else None, 'fps_rational': v.get('r_frame_rate'),
                  'frames': int(v.get('nb_frames') or round(dur * (fps or 0))), 'pix_fmt': v.get('pix_fmt'),
                  'rotation_flag': _rotation(v), 'sar': _ratio(v.get('sample_aspect_ratio')) or 1.0, 'field_order': v.get('field_order'),
                  'color': {k: v.get(k) for k in ('color_range', 'color_space', 'color_transfer', 'color_primaries')},
                  'bit_rate': int(v.get('bit_rate') or 0)},
        'audio': ({'codec': auds[0].get('codec_name'), 'channels': auds[0].get('channels'),
                   'sample_rate': int(auds[0].get('sample_rate') or 0), 'streams': len(auds)} if auds else None),
        'creation_time_utc': tags.get('creation_time'),
        'timecode': next((s.get('tags', {}).get('timecode') for s in streams if s.get('tags', {}).get('timecode')), None),
    }
    cam = {'make': tags.get('com.apple.quicktime.make') or tags.get('make'),
           'model': tags.get('com.apple.quicktime.model') or tags.get('model'),
           'source': 'tags'}
    xml = parse_sony_xml(sony_xml(path))
    if xml:
        cam.update({'make': xml.get('manufacturer'), 'model': xml.get('model'), 'serial': xml.get('serial'), 'source': 'sony-xml'})
        out['capture_local'] = xml.get('capture_local')
        out['capture_fps'] = xml.get('capture_fps')
        if xml.get('lens_model'):
            cam['lens_model'] = xml['lens_model']
        if not out['timecode'] and xml.get('tc_start'):
            out['timecode'] = xml['tc_start']
    if not out.get('capture_local'):
        out['capture_local'] = tags.get('com.apple.quicktime.creationdate')
    rix = rtmd_stream_index(info)
    settings = rtmd_first(ffmpeg_bin, path, rix) if rix is not None else {}
    if settings:
        cam['source'] = 'sony-rtmd'
        cam['rtmd_stream'] = rix
        settings.pop('focus_raw', None)
    cam['settings'] = settings
    out['camera'] = {k: val for k, val in cam.items() if val not in (None, '')}
    out['log'] = log_format(settings, v)
    if settings.get('f_number') and settings.get('shutter_s') and settings.get('iso'):
        import math
        out['ev100'] = round(math.log2(settings['f_number'] ** 2 / settings['shutter_s']) - math.log2(settings['iso'] / 100.0), 2)
    else:
        out['ev100'] = None
    return out


def log_format(settings, v):
    """{gamma, gamut, source, known}; never a guess: 'unknown' when neither metadata nor tags say it."""
    g = settings.get('gamma')
    if g:
        if 'S-Log3' in g:
            return {'gamma': 'S-Log3', 'gamut': 'S-Gamut3.Cine' if 'Cine' in g else 'S-Gamut3', 'source': 'rtmd', 'known': True, 'is_log': True}
        if g == 'S-Log2':
            return {'gamma': 'S-Log2', 'gamut': 'S-Gamut', 'source': 'rtmd', 'known': True, 'is_log': True}
        return {'gamma': g, 'gamut': None, 'source': 'rtmd', 'known': True, 'is_log': False}
    tr = (v.get('color_transfer') or '').lower()
    if tr in ('arib-std-b67',):
        return {'gamma': 'HLG', 'gamut': 'Rec.2020', 'source': 'stream-tags', 'known': True, 'is_log': False}
    if tr in ('smpte2084',):
        return {'gamma': 'PQ', 'gamut': 'Rec.2020', 'source': 'stream-tags', 'known': True, 'is_log': False}
    if tr in ('bt709', 'smpte170m', 'bt470bg', 'iec61966-2-1'):
        # A camera that records log usually still tags its stream bt709: only call this display-referred if the stream says so
        # AND nothing else is known; flag it so the agent can look at the picture.
        return {'gamma': 'Rec.709 (tagged)', 'gamut': 'Rec.709', 'source': 'stream-tags', 'known': False, 'is_log': None}
    return {'gamma': 'unknown', 'gamut': None, 'source': None, 'known': False, 'is_log': None}
