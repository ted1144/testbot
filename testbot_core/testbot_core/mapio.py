"""Nav2 지도 파일(.yaml + .pgm)을 웹이 그릴 수 있는 형태로 바꿉니다. ROS에 의존하지 않습니다.

지도 서버(map_server)와 같은 규칙으로 픽셀을 자유/점유/미지로 나눠서, 어떤 지도든(SLAM으로 만든 것,
make_room.py로 만든 것) 같은 모양의 PNG로 내보냅니다.
"""
import base64
import os
import re
import struct
import zlib

import yaml

FREE, OCC, UNK = 254, 0, 205          # 내보내는 PNG의 값: 자유(흰색) / 점유(검정) / 미지(회색)


class MapError(ValueError):
    pass


def read_pgm(path):
    with open(path, 'rb') as f:
        raw = f.read()
    m = re.match(rb'P5\s+(?:#[^\n]*\n\s*)*(\d+)\s+(\d+)\s+(\d+)\s', raw)
    if not m:
        raise MapError(f'{os.path.basename(path)}: P5 형식의 PGM이 아닙니다')
    w, h, maxval = (int(g) for g in m.groups())
    if maxval > 255:
        raise MapError('16비트 PGM은 지원하지 않습니다')
    pixels = raw[m.end():m.end() + w * h]
    if len(pixels) != w * h:
        raise MapError('PGM 데이터가 헤더의 크기보다 짧습니다')
    return w, h, pixels


def load_map(yaml_path):
    """지도 yaml을 읽어 dict(resolution, origin, width, height, cells)로 돌려줍니다.
    cells는 위쪽 행부터 한 줄씩 이어 붙인 bytes(FREE/OCC/UNK)입니다."""
    try:
        with open(yaml_path, encoding='utf-8') as f:
            cfg = yaml.safe_load(f)
    except OSError as exc:
        raise MapError(f'지도 파일을 열 수 없습니다: {exc}') from exc
    if not isinstance(cfg, dict) or 'image' not in cfg or 'resolution' not in cfg:
        raise MapError("지도 yaml에는 'image'와 'resolution'이 필요합니다")

    image = cfg['image']
    if not os.path.isabs(image):
        image = os.path.join(os.path.dirname(os.path.abspath(yaml_path)), image)
    w, h, pixels = read_pgm(image)

    negate = bool(cfg.get('negate', 0))
    occ_th = float(cfg.get('occupied_thresh', 0.65))
    free_th = float(cfg.get('free_thresh', 0.25))
    # map_server와 같은 계산: 점유 확률 p = (255 - 값) / 255 (negate면 값 / 255).
    # 단, 205는 ROS 지도에서 '미지'를 뜻하는 관례 값인데 free_thresh가 0.25면 p=0.196이라 자유로
    # 계산되므로, 화면에서는 미지를 구분해서 보여주려고 205는 미지로 따로 처리합니다(표시용 규칙).
    lut = bytearray(256)
    for v in range(256):
        p = v / 255.0 if negate else (255 - v) / 255.0
        lut[v] = OCC if p > occ_th else UNK if v == 205 and not negate else FREE if p < free_th else UNK
    cells = bytes(lut[v] for v in pixels)

    origin = cfg.get('origin', [0.0, 0.0, 0.0])
    return {'resolution': float(cfg['resolution']), 'origin': [float(o) for o in origin],
            'width': w, 'height': h, 'cells': cells, 'image': image}


def to_png(cells, width, height):
    def chunk(tag, data):
        body = tag + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)

    raw = b''.join(b'\x00' + cells[r * width:(r + 1) * width] for r in range(height))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


def map_message(yaml_path):
    """웹으로 보낼 JSON 호환 dict. 좌표 변환에 필요한 해상도/원점/크기와 PNG(base64)를 담습니다."""
    m = load_map(yaml_path)
    return {'resolution': m['resolution'], 'origin': m['origin'],
            'width': m['width'], 'height': m['height'],
            'png_base64': base64.b64encode(to_png(m['cells'], m['width'], m['height'])).decode('ascii')}
