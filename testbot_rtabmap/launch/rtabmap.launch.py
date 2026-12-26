#!/usr/bin/env python3
import os
from launch import LaunchDescription
from launch.actions import IncludeLaunchDescription, DeclareLaunchArgument
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.substitutions import FindPackageShare
from ament_index_python.packages import get_package_share_directory


def generate_launch_description():
    rtabmap_prefix = get_package_share_directory('rtabmap_launch')

    # 맵 DB 기본 저장 위치: testbot_rtabmap/map/ 안 (testbot_cartographer가 지도를
    # map/robot_map.yaml에 저장하는 것과 같은 패턴). --symlink-install이라 소스 트리에
    # 그대로 남습니다.
    default_db_path = PathJoinSubstitution(
        [FindPackageShare('testbot_rtabmap'), 'map', 'testbot_map.db']
    )

    db_path_arg = DeclareLaunchArgument(
        'database_path',
        default_value=default_db_path,
        description='RTAB-Map DB 파일 경로 (매핑 때 여기 저장되고, 로컬라이제이션 때 여기서 읽음)'
    )

    # false(기본) = 매핑 모드: 새로 지도를 만들고 database_path에 계속 저장.
    # true = 로컬라이제이션 모드: database_path의 기존 지도를 읽기 전용으로 불러와서,
    #        더 이상 지도를 늘리지 않고 그 안에서 "내가 지금 어디 있나"만 계산 (AMCL의 비주얼 버전).
    localization_arg = DeclareLaunchArgument(
        'localization',
        default_value='false',
        description='true면 기존 DB로 로컬라이제이션만, false면 새로 매핑'
    )

    # testbot_description의 depth 카메라(robot.gazebo의 rgbd_camera 센서)를 구독해서
    # RGB-D 비주얼 SLAM을 돌립니다. 라이다 기반 testbot_cartographer와는 완전히 별개 경로.
    rtabmap = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(rtabmap_prefix, 'launch', 'rtabmap.launch.py')
        ),
        launch_arguments={
            # robot.gazebo의 <remapping> 태그가 이 카메라 플러그인에는 적용되지 않아서
            # 실제로는 플러그인 기본 토픽명(/camera/image_raw 등)으로 나옵니다.
            # ros2 node info /rgbd_camera_controller 로 실측 확인한 값입니다.
            'rgb_topic': '/camera/image_raw',
            'depth_topic': '/camera/depth/image_raw',
            'camera_info_topic': '/camera/camera_info',
            'frame_id': 'base_footprint',
            'odom_frame_id': 'odom',
            # Gazebo 카메라 플러그인은 보통 best-effort(SensorDataQoS)로 발행하므로
            # qos를 맞춰주지 않으면 이미지가 조용히 안 들어옵니다.
            'qos': '2',
            'approx_sync': 'true',
            'use_sim_time': 'true',
            'rtabmap_viz': 'true',
            'rviz': 'false',
            'database_path': LaunchConfiguration('database_path'),
            'localization': LaunchConfiguration('localization'),
        }.items(),
    )

    return LaunchDescription([db_path_arg, localization_arg, rtabmap])
