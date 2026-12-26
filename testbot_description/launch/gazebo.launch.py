from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription, SetEnvironmentVariable
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
import os
import xacro
from ament_index_python.packages import get_package_share_directory


def generate_launch_description():
    share_dir = get_package_share_directory('testbot_description')

    xacro_file = os.path.join(share_dir, 'urdf', 'robot.xacro')
    robot_description_config = xacro.process_file(xacro_file)
    robot_urdf = robot_description_config.toxml()

    robot_state_publisher_node = Node(
        package='robot_state_publisher',
        executable='robot_state_publisher',
        name='robot_state_publisher',
        parameters=[
            {'robot_description': robot_urdf}
        ]
    )

    # joint_state_publisher는 여기서 쓰지 않습니다 — 바퀴 조인트(Revolute 12/13) TF는
    # diff_drive 플러그인(publish_wheel_tf: true)이 실제 시뮬레이션 각도로 이미 발행 중이라,
    # 같이 켜두면 같은 프레임을 두 곳에서 발행해 TF가 충돌합니다 (base_footprint 때와 같은 종류의 버그).

    # world/ 폴더 안에 파일이 여러 개 있어도 상관없습니다 — 이 인자로 그중 어떤 걸 쓸지 고르는 것뿐입니다.
    # 기본값은 room.world (testbot_nav2의 기본 지도 room_map과 짝). 다른 걸 쓰고 싶으면 실행할 때
    # world_file:=test.world 처럼 지정하세요. 월드를 바꾸면 Nav2 지도(map_yaml_file)도 그 월드에 맞춰야 합니다.
    world_arg = DeclareLaunchArgument(
        'world_file',
        default_value='room.world',
        description='world/ 폴더 안에서 불러올 world 파일 이름'
    )
    world_file = PathJoinSubstitution([share_dir, 'world', LaunchConfiguration('world_file')])

    # 기본값 false — Gazebo 3D 렌더링(gzclient)을 끄고 RViz로만 봅니다.
    # Nav2/SLAM 같이 돌릴 때 CPU를 아끼기 위함(controller_frequency/bt_loop_duration 경고 완화).
    # 물체 배치처럼 GUI가 꼭 필요할 때만 gui:=true로 실행하세요.
    gui_arg = DeclareLaunchArgument(
        'gui',
        default_value='true',
        description='Gazebo GUI(gzclient) 표시 여부'
    )

    # depth 카메라(RGB-D) 센서를 GPU(D3D12/WSLg)로 렌더링하면 gzserver가 세그폴트로 죽는 걸
    # 확인했습니다(2026-09-15). 소프트웨어 렌더링으로 강제해서 안정적으로 돌립니다 — 매번 손으로
    # export 안 해도 되게 여기 박아둠. (gzclient를 켤 때도 이 환경변수가 그대로 적용됩니다.)
    force_software_rendering = SetEnvironmentVariable('LIBGL_ALWAYS_SOFTWARE', '1')

    gazebo_server = IncludeLaunchDescription(
        PythonLaunchDescriptionSource([
            PathJoinSubstitution([
                FindPackageShare('gazebo_ros'),
                'launch',
                'gzserver.launch.py'
            ])
        ]),
        launch_arguments={
            'pause': 'false',
            'world': world_file
        }.items()
    )

    gazebo_client = IncludeLaunchDescription(
        PythonLaunchDescriptionSource([
            PathJoinSubstitution([
                FindPackageShare('gazebo_ros'),
                'launch',
                'gzclient.launch.py'
            ])
        ]),
        condition=IfCondition(LaunchConfiguration('gui'))
    )

    urdf_spawn_node = Node(
        package='gazebo_ros',
        executable='spawn_entity.py',
        arguments=[
            '-entity', 'robot',
            '-topic', 'robot_description',
            '-timeout', '120'  # WSL에서 gzserver 초기화가 30초보다 오래 걸려 기본값(30s)으로는 타임아웃되던 문제
        ],
        output='screen'
    )

    return LaunchDescription([
        force_software_rendering,
        world_arg,
        gui_arg,
        robot_state_publisher_node,
        gazebo_server,
        gazebo_client,
        urdf_spawn_node,
    ])
