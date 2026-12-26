#!/usr/bin/env python3
"""방 배치도(room_layout.yaml)에서 Gazebo 월드와 2D 지도를 같이 만듭니다.

같은 배치도에서 두 파일을 만들기 때문에 월드와 지도가 정확히 일치합니다.
(월드 좌표 = 지도 좌표. AMCL은 Gazebo 라이다가 본 것을 지도와 비교하므로 이 일치가 중요합니다.)
"""
import argparse
import collections
import math
import os
import struct
import sys
import zlib

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
FREE, OCC, UNK = 254, 0, 205          # trinary 지도 값: 자유 / 점유 / 미지(Nav2 map_saver와 같은 값)


def fail(msg):
    print(f'오류: {msg}', file=sys.stderr)
    sys.exit(1)


def load_layout(path):
    with open(path, encoding='utf-8') as f:
        d = yaml.safe_load(f)
    for key in ('name', 'resolution', 'room', 'boxes'):
        if key not in d:
            fail(f"배치도에 '{key}'가 없습니다")
    shapes = [dict(b, kind='box') for b in d['boxes']] + \
             [dict(c, kind='cylinder') for c in d.get('cylinders', [])]
    names = [s.get('name') for s in shapes]
    if None in names or len(set(names)) != len(names):
        fail('모든 도형에 서로 다른 name이 필요합니다')
    for s in shapes:
        need = ('x', 'y', 'height') + (('w', 'h') if s['kind'] == 'box' else ('r',))
        for k in need:
            if not isinstance(s.get(k), (int, float)):
                fail(f"'{s['name']}'에 숫자 {k}가 필요합니다")
    return d, shapes


def inside(s, x, y):
    dx, dy = x - s['x'], y - s['y']
    if s['kind'] == 'cylinder':
        return dx * dx + dy * dy <= s['r'] ** 2
    a = -math.radians(s.get('yaw', 0.0))
    lx = dx * math.cos(a) - dy * math.sin(a)
    ly = dx * math.sin(a) + dy * math.cos(a)
    return abs(lx) <= s['w'] / 2 and abs(ly) <= s['h'] / 2


def extent(s):
    if s['kind'] == 'cylinder':
        r = s['r']
        return s['x'] - r, s['y'] - r, s['x'] + r, s['y'] + r
    a = math.radians(s.get('yaw', 0.0))
    hx = abs(s['w'] / 2 * math.cos(a)) + abs(s['h'] / 2 * math.sin(a))
    hy = abs(s['w'] / 2 * math.sin(a)) + abs(s['h'] / 2 * math.cos(a))
    return s['x'] - hx, s['y'] - hy, s['x'] + hx, s['y'] + hy


def build_grid(d, shapes):
    res, margin, room = d['resolution'], d.get('margin', 0.5), d['room']
    ex = [extent(s) for s in shapes] + [(room['x0'], room['y0'], room['x1'], room['y1'])]
    ox = math.floor((min(e[0] for e in ex) - margin) / res) * res
    oy = math.floor((min(e[1] for e in ex) - margin) / res) * res
    w = math.ceil((max(e[2] for e in ex) + margin - ox) / res)
    h = math.ceil((max(e[3] for e in ex) + margin - oy) / res)
    grid = []
    for row in range(h):                              # PGM은 위쪽 행이 y가 큰 쪽
        y = oy + (h - 1 - row + 0.5) * res
        line = bytearray(w)
        for col in range(w):
            x = ox + (col + 0.5) * res
            if any(inside(s, x, y) for s in shapes):
                line[col] = OCC
            elif room['x0'] <= x <= room['x1'] and room['y0'] <= y <= room['y1']:
                line[col] = FREE
            else:
                line[col] = UNK
        grid.append(line)
    return grid, w, h, ox, oy


def check(d, grid, w, h, ox, oy):
    res, sp = d['resolution'], d.get('spawn', {'x': 0.0, 'y': 0.0})
    c0 = int((sp['x'] - ox) / res)
    r0 = h - 1 - int((sp['y'] - oy) / res)
    rad = int(0.6 / res)
    for dr in range(-rad, rad + 1):
        for dc in range(-rad, rad + 1):
            if dr * dr + dc * dc <= rad * rad and grid[r0 + dr][c0 + dc] != FREE:
                fail('스폰 위치 0.6m 안에 장애물이 있거나 방 밖입니다. 배치를 옮기세요')
    seen, q = {(r0, c0)}, collections.deque([(r0, c0)])
    while q:
        r, c = q.popleft()
        for nr, nc in ((r + 1, c), (r - 1, c), (r, c + 1), (r, c - 1)):
            if (nr, nc) not in seen and grid[nr][nc] == FREE:
                seen.add((nr, nc))
                q.append((nr, nc))
    free = sum(row.count(FREE) for row in grid)
    occ = sum(row.count(OCC) for row in grid)
    return len(seen), free, occ


def write_map(prefix, d, grid, w, h, ox, oy):
    pgm, yml = prefix + '.pgm', prefix + '.yaml'
    with open(pgm, 'wb') as f:
        f.write(f'P5\n# CREATOR: make_room.py ({d["name"]})\n{w} {h}\n255\n'.encode())
        for line in grid:
            f.write(bytes(line))
    with open(yml, 'w', encoding='utf-8') as f:
        f.write(f'image: {os.path.basename(pgm)}\nmode: trinary\nresolution: {d["resolution"]}\n'
                f'origin: [{ox:.3f}, {oy:.3f}, 0]\nnegate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.25\n')
    return pgm, yml


def write_png(path, grid, w, h):
    """보기용 PNG (8비트 회색조, 1:1). .pgm은 윈도우 이미지 뷰어에서 안 열려서 같이 만듭니다.
    Nav2는 .yaml이 가리키는 .pgm을 읽고, 이 PNG는 사람이 보는 용도입니다."""
    def chunk(tag, data):
        body = tag + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)

    raw = b''.join(b'\x00' + bytes(line) for line in grid)         # 각 행 앞에 필터 종류 0
    png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))
    with open(path, 'wb') as f:
        f.write(png)


def sdf_geometry(s):
    if s['kind'] == 'cylinder':
        return f"<cylinder><radius>{s['r']}</radius><length>{s['height']}</length></cylinder>"
    return f"<box><size>{s['w']} {s['h']} {s['height']}</size></box>"


def write_world(path, d, shapes):
    out = ['<?xml version="1.0" ?>', '<!-- make_room.py가 room_layout.yaml에서 자동 생성. 직접 고치지 말고 배치도를 고치세요. -->',
           '<sdf version="1.7">', f'  <world name="default">',
           '    <include><uri>model://sun</uri></include>',
           '    <include><uri>model://ground_plane</uri></include>',
           # 그림자는 소프트웨어 렌더링(WSL2)에서 카메라 센서 부하를 크게 늘리므로 끕니다.
           '    <scene><ambient>0.5 0.5 0.5 1</ambient><background>0.7 0.7 0.7 1</background><shadows>0</shadows></scene>',
           '    <physics type="ode">',
           '      <max_step_size>0.001</max_step_size>',
           '      <real_time_factor>1</real_time_factor>',
           '      <real_time_update_rate>1000</real_time_update_rate>',
           '    </physics>',
           # 로봇의 실제(정답) 위치를 /gazebo/model_states 토픽으로 발행. 시험/검증용이며
           # `gz model` 명령을 반복 호출하면 gzserver가 죽는 일이 있어서 이 방식을 씁니다.
           '    <plugin name="gazebo_ros_state" filename="libgazebo_ros_state.so">',
           '      <ros><namespace>/gazebo</namespace></ros>',
           '      <update_rate>20.0</update_rate>',
           '    </plugin>']
    for s in shapes:
        geo = sdf_geometry(s)
        yaw = math.radians(s.get('yaw', 0.0))
        out += [f"    <model name='{s['name']}'>", '      <static>true</static>',
                f"      <pose>{s['x']} {s['y']} {s['height'] / 2} 0 0 {yaw:.6f}</pose>",
                "      <link name='link'>",
                f"        <collision name='collision'><geometry>{geo}</geometry></collision>",
                f"        <visual name='visual'><geometry>{geo}</geometry><material><script>"
                f"<uri>file://media/materials/scripts/gazebo.material</uri>"
                f"<name>{s.get('material', 'Gazebo/Grey')}</name></script></material></visual>",
                '      </link>', '    </model>']
    out += ['  </world>', '</sdf>', '']
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(out))


def ascii_preview(grid, w, h, step=4):
    print(f'\n지도 미리보기 (# 장애물, . 자유, 공백 미지; {step}칸당 1글자)')
    for r in range(0, h, step):
        row = ''
        for c in range(0, w, step):
            vals = [grid[rr][cc] for rr in range(r, min(r + step, h)) for cc in range(c, min(c + step, w))]
            row += '#' if OCC in vals else '.' if FREE in vals else ' '
        print(row)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--layout', default=os.path.join(HERE, '..', 'world', 'room_layout.yaml'))
    p.add_argument('--world-out', default=os.path.join(HERE, '..', 'world', 'room.world'))
    p.add_argument('--map-out', default=os.path.join(HERE, '..', '..', 'testbot_cartographer', 'map', 'room_map'),
                   help='확장자 없는 경로 (.pgm/.yaml이 붙음)')
    a = p.parse_args()

    d, shapes = load_layout(a.layout)
    grid, w, h, ox, oy = build_grid(d, shapes)
    reach, free, occ = check(d, grid, w, h, ox, oy)
    write_world(a.world_out, d, shapes)
    pgm, yml = write_map(a.map_out, d, grid, w, h, ox, oy)
    png = a.map_out + '.png'
    write_png(png, grid, w, h)

    res = d['resolution']
    print(f'월드: {os.path.abspath(a.world_out)}')
    print(f'지도: {os.path.abspath(pgm)}  ({w}x{h}px = {w*res:.1f}x{h*res:.1f}m, origin [{ox:.2f}, {oy:.2f}])')
    print(f'보기용 이미지: {os.path.abspath(png)}')
    print(f'도형 {len(shapes)}개 / 장애물 {occ}px = {occ*res*res:.2f}m² / 자유 {free}px = {free*res*res:.1f}m²')
    print(f'스폰에서 도달 가능한 자유 공간: {reach/free*100:.1f}%')
    ascii_preview(grid, w, h)


if __name__ == '__main__':
    main()
