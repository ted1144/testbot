# testbot

ROS2 Humble + Gazebo Classic로 만든 작은 차동구동 로봇과, Nav2 위에서 동작하는 웹 임무 콘솔입니다.
지금까지의 검증은 모두 시뮬레이션이며 실물 로봇에서는 돌려 보지 않았습니다.

## 패키지

| 패키지 | 내용 |
|---|---|
| `testbot_description` | URDF, 메시, Gazebo 월드, 월드+지도 생성기(`tools/make_room.py`) |
| `testbot_cartographer` | 2D SLAM, 저장한 지도 |
| `testbot_nav2` | Nav2 파라미터와 launch (`nav2_safe`는 Collision Monitor 포함) |
| `testbot_rtabmap` | RGB-D RTAB-Map launch |
| `testbot_core` | 임무 엔진, 웹 콘솔(임무 편집기, 지도, 상태) |

## 실행

```bash
cd ~/ros2_ws && colcon build --symlink-install && source install/setup.bash
ros2 launch testbot_description gazebo.launch.py
ros2 launch testbot_nav2 nav2.launch.py          # 또는 nav2_safe.launch.py
ros2 launch testbot_core mission.launch.py       # http://localhost:8000
```

웹 콘솔에는 `ros-humble-rosbridge-suite`가 필요합니다. `http://localhost:8000/?mock=1`은 ROS 없이 화면만 확인하는 데모 모드입니다.

## 테스트

```bash
cd ~/ros2_ws/src/testbot/testbot_core && python3 -m pytest -q test
```

## 알려진 한계

- rosbridge에는 인증이 없습니다. 기본값은 `127.0.0.1`에서만 접속됩니다.
- `nav2_safe`의 정지 구역은 방향을 구분하지 않아, 장애물 앞에서 회전·후진까지 막혀 갇힐 수 있습니다.
- AMCL `alpha` 값은 시뮬레이션 전용입니다.
