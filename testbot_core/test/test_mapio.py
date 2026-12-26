import base64
import os
import struct
import zlib

import pytest

from testbot_core import mapio

W, H = 6, 4
# 위에서 아래로 한 줄씩: 흰색(254) / 검정(0) / 회색(205) 섞은 작은 지도
PIXELS = bytes([
    205, 205, 205, 205, 205, 205,
    205, 0, 0, 0, 0, 205,
    205, 254, 254, 254, 254, 205,
    205, 205, 205, 205, 205, 205,
])


def write_map(tmp_path, pixels=PIXELS, yaml_extra='', pgm_header=None):
    pgm = tmp_path / 'm.pgm'
    header = pgm_header if pgm_header is not None else f'P5\n# comment line\n{W} {H}\n255\n'.encode()
    pgm.write_bytes(header + pixels)
    y = tmp_path / 'm.yaml'
    y.write_text('image: m.pgm\nmode: trinary\nresolution: 0.05\norigin: [-1.5, -2.0, 0]\n'
                 'negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.25\n' + yaml_extra)
    return str(y)


def decode_png_gray(png):
    assert png[:8] == b'\x89PNG\r\n\x1a\n'
    pos, idat, ihdr = 8, b'', None
    while pos < len(png):
        n = struct.unpack('>I', png[pos:pos + 4])[0]
        tag, data, crc = png[pos + 4:pos + 8], png[pos + 8:pos + 8 + n], png[pos + 8 + n:pos + 12 + n]
        assert struct.unpack('>I', crc)[0] == zlib.crc32(tag + data) & 0xFFFFFFFF
        if tag == b'IHDR':
            ihdr = struct.unpack('>IIBBBBB', data)
        elif tag == b'IDAT':
            idat += data
        pos += 12 + n
    w, h, depth, ctype = ihdr[0], ihdr[1], ihdr[2], ihdr[3]
    assert (depth, ctype) == (8, 0)
    raw = zlib.decompress(idat)
    rows = []
    for r in range(h):
        assert raw[r * (w + 1)] == 0                      # 필터 없음
        rows.append(raw[r * (w + 1) + 1:(r + 1) * (w + 1)])
    return w, h, b''.join(rows)


def test_load_map_classifies_cells_and_keeps_geometry(tmp_path):
    m = mapio.load_map(write_map(tmp_path))
    assert (m['width'], m['height'], m['resolution']) == (W, H, 0.05)
    assert m['origin'] == [-1.5, -2.0, 0.0]
    assert m['cells'] == PIXELS.replace(bytes([254]), bytes([mapio.FREE]))   # 이미 표준값이라 그대로


def test_thresholds_follow_map_server_rules(tmp_path):
    # 값 0=확률 1.0(점유), 128=확률 0.5(미지), 250=확률 0.02(자유)
    px = bytes([0, 128, 250, 255, 100, 230]) + bytes(18)
    m = mapio.load_map(write_map(tmp_path, px))
    assert m['cells'][:6] == bytes([mapio.OCC, mapio.UNK, mapio.FREE, mapio.FREE, mapio.UNK, mapio.FREE])


def test_negate_inverts_meaning(tmp_path):
    px = bytes([255, 0]) + bytes(22)
    y = write_map(tmp_path, px)
    text = open(y).read().replace('negate: 0', 'negate: 1')
    open(y, 'w').write(text)
    m = mapio.load_map(y)
    assert m['cells'][0] == mapio.OCC and m['cells'][1] == mapio.FREE


def test_png_roundtrip_matches_cells(tmp_path):
    msg = mapio.map_message(write_map(tmp_path))
    w, h, gray = decode_png_gray(base64.b64decode(msg['png_base64']))
    assert (w, h) == (W, H)
    assert gray == mapio.load_map(write_map(tmp_path))['cells']
    assert msg['origin'] == [-1.5, -2.0, 0.0] and msg['resolution'] == 0.05


def test_pgm_header_with_comment_and_relative_image_path(tmp_path):
    sub = tmp_path / 'maps'
    sub.mkdir()
    y = write_map(sub)
    assert mapio.load_map(y)['width'] == W


def test_errors_are_reported_as_maperror(tmp_path):
    with pytest.raises(mapio.MapError):
        mapio.load_map(str(tmp_path / 'nope.yaml'))
    bad = write_map(tmp_path, pgm_header=b'P6\n6 4\n255\n')
    with pytest.raises(mapio.MapError):
        mapio.load_map(bad)
    short = write_map(tmp_path, PIXELS[:10])
    with pytest.raises(mapio.MapError):
        mapio.load_map(short)


def test_real_room_map_if_present():
    path = os.path.expanduser('~/ros2_ws/src/testbot/testbot_cartographer/map/room_map.yaml')
    if not os.path.exists(path):
        pytest.skip('room_map 없음')
    m = mapio.load_map(path)
    assert (m['width'], m['height']) == (166, 146)
    assert m['cells'].count(mapio.OCC) == 2152            # make_room.py가 보고한 장애물 픽셀 수와 같아야 함
