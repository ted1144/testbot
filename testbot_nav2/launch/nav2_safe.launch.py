#!/usr/bin/env python3
# 내비게이션 노드 구성은 nav2_bringup/launch/navigation_launch.py를 복사해 수정했습니다.
# Copyright (c) 2018 Intel Corporation. Licensed under the Apache License, Version 2.0
# http://www.apache.org/licenses/LICENSE-2.0
# nav2.launch.py와 같은 Nav2에 Collision Monitor(충돌 감시기)를 끼운 버전입니다. 기존 nav2.launch.py는 그대로입니다.
#
# 속도 명령이 흐르는 길:
#   controller_server ─┐
#   behavior_server ───┴→ cmd_vel_nav → velocity_smoother → cmd_vel_smoothed → collision_monitor → cmd_vel → 로봇(Gazebo)
#
# nav2_bringup의 navigation_launch.py는 smoother 출력을 바로 cmd_vel로 내보내서 중간에 끼울 수가 없습니다.
# 그래서 위치 추정(map_server+AMCL)은 bringup의 localization_launch.py를 그대로 쓰고,
# 내비게이션 노드들만 여기서 직접 띄우면서 속도 경로만 바꿨습니다(navigation_launch.py를 복사해 수정).
# behavior_server(spin/backup/drive_on_heading)도 smoother -> 감시기를 거치게 해서 상대 이동도 같이 보호됩니다.

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription, SetEnvironmentVariable
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.descriptions import ParameterFile
from launch_ros.substitutions import FindPackageShare
from nav2_common.launch import RewrittenYaml
import os


def generate_launch_description():
    bringup_dir = get_package_share_directory('nav2_bringup')

    start_rviz = LaunchConfiguration('start_rviz')
    use_sim_time = LaunchConfiguration('use_sim_time')
    map_yaml_file = LaunchConfiguration('map_yaml_file')
    params_file = LaunchConfiguration('params_file')
    autostart = LaunchConfiguration('autostart')
    use_respawn = LaunchConfiguration('use_respawn')
    log_level = LaunchConfiguration('log_level')

    lifecycle_nodes = ['controller_server', 'smoother_server', 'planner_server', 'behavior_server',
                       'bt_navigator', 'waypoint_follower', 'velocity_smoother', 'collision_monitor']

    remappings = [('/tf', 'tf'), ('/tf_static', 'tf_static')]

    configured_params = ParameterFile(
        RewrittenYaml(
            source_file=params_file,
            root_key='',
            param_rewrites={'use_sim_time': use_sim_time, 'autostart': autostart},
            convert_types=True),
        allow_substs=True)

    def nav_node(package, executable, name, extra_remaps=()):
        return Node(
            package=package, executable=executable, name=name, output='screen',
            respawn=use_respawn, respawn_delay=2.0, parameters=[configured_params],
            arguments=['--ros-args', '--log-level', log_level],
            remappings=remappings + list(extra_remaps))

    navigation_nodes = [
        nav_node('nav2_controller', 'controller_server', 'controller_server', [('cmd_vel', 'cmd_vel_nav')]),
        nav_node('nav2_smoother', 'smoother_server', 'smoother_server'),
        nav_node('nav2_planner', 'planner_server', 'planner_server'),
        # 기본 bringup과 달리 behavior_server도 cmd_vel_nav로 보내서 smoother -> 감시기를 거치게 합니다
        nav_node('nav2_behaviors', 'behavior_server', 'behavior_server', [('cmd_vel', 'cmd_vel_nav')]),
        nav_node('nav2_bt_navigator', 'bt_navigator', 'bt_navigator'),
        nav_node('nav2_waypoint_follower', 'waypoint_follower', 'waypoint_follower'),
        nav_node('nav2_velocity_smoother', 'velocity_smoother', 'velocity_smoother',
                 [('cmd_vel', 'cmd_vel_nav'), ('cmd_vel_smoothed', 'cmd_vel_smoothed')]),
        # 입력/출력 토픽은 params의 collision_monitor 항목(cmd_vel_in_topic / cmd_vel_out_topic)에서 정합니다
        nav_node('nav2_collision_monitor', 'collision_monitor', 'collision_monitor'),
        Node(package='nav2_lifecycle_manager', executable='lifecycle_manager',
             name='lifecycle_manager_navigation', output='screen',
             arguments=['--ros-args', '--log-level', log_level],
             parameters=[{'use_sim_time': use_sim_time}, {'autostart': autostart},
                         {'node_names': lifecycle_nodes}]),
    ]

    default_map = PathJoinSubstitution([FindPackageShare('testbot_cartographer'), 'map', 'room_map.yaml'])
    default_params = PathJoinSubstitution([FindPackageShare('testbot_nav2'), 'param', 'testbot_nav2.yaml'])
    rviz_config_file = PathJoinSubstitution([FindPackageShare('testbot_cartographer'), 'rviz', 'cartographer.rviz'])

    return LaunchDescription([
        SetEnvironmentVariable('RCUTILS_LOGGING_BUFFERED_STREAM', '1'),
        DeclareLaunchArgument('start_rviz', default_value='true'),
        DeclareLaunchArgument('use_sim_time', default_value='true'),
        DeclareLaunchArgument('map_yaml_file', default_value=default_map),
        DeclareLaunchArgument('params_file', default_value=default_params),
        DeclareLaunchArgument('autostart', default_value='true'),
        DeclareLaunchArgument('use_respawn', default_value='false'),
        DeclareLaunchArgument('log_level', default_value='info'),

        # 위치 추정: map_server + AMCL (bringup 그대로)
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(bringup_dir, 'launch', 'localization_launch.py')),
            launch_arguments={
                'map': map_yaml_file,
                'use_sim_time': use_sim_time,
                'params_file': params_file,
                'autostart': autostart,
                'use_composition': 'False',
                'use_respawn': use_respawn,
            }.items()),

        *navigation_nodes,

        Node(package='rviz2', executable='rviz2', name='rviz2', arguments=['-d', rviz_config_file],
             output='screen', condition=IfCondition(start_rviz)),
    ])
