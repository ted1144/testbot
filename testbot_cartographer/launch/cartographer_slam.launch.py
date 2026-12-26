#!/usr/bin/env python3
# tedbot_cartographer/launch/cartographer_slam.launch.py를 참고해 만든 SLAM 런치 파일입니다.
# rviz/cartographer.rviz(Map 디스플레이 포함)를 자동으로 같이 띄웁니다.

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch.substitutions import PathJoinSubstitution

from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    cartographer_config_dir = PathJoinSubstitution(
        [
            FindPackageShare('testbot_cartographer'),
            'config',
        ]
    )

    rviz_config_file = PathJoinSubstitution(
        [
            FindPackageShare('testbot_cartographer'),
            'rviz',
            'cartographer.rviz'
        ]
    )

    configuration_basename = LaunchConfiguration('configuration_basename')
    resolution = LaunchConfiguration('resolution')
    use_sim_time = LaunchConfiguration('use_sim_time')
    start_rviz = LaunchConfiguration('start_rviz')

    cartographer_node = Node(
        package='cartographer_ros',
        executable='cartographer_node',
        output='screen',
        parameters=[{'use_sim_time': use_sim_time}],
        arguments=['-configuration_directory', cartographer_config_dir,
                   '-configuration_basename', configuration_basename])

    cartographer_occupancy_grid_node = Node(
        package='cartographer_ros',
        executable='cartographer_occupancy_grid_node',
        output='screen',
        parameters=[{'use_sim_time': use_sim_time}],
        arguments=['-resolution', resolution])

    rviz_node = Node(
        package='rviz2',
        executable='rviz2',
        arguments=['-d', rviz_config_file],
        output='screen',
        condition=IfCondition(start_rviz))

    return LaunchDescription([
        DeclareLaunchArgument(
            'configuration_basename',
            default_value='cartographer_2d.lua',
            description='Cartographer 설정 파일 이름'),

        DeclareLaunchArgument(
            'resolution',
            default_value='0.05',
            description='Occupancy Grid 해상도(m/cell)'),

        DeclareLaunchArgument(
            'use_sim_time',
            default_value='true',
            description='Gazebo 시뮬레이션이면 true'),

        DeclareLaunchArgument(
            'start_rviz',
            default_value='true',
            description='RViz를 자동으로 같이 띄울지 여부 (이미 다른 RViz를 띄워뒀다면 false로)'),

        cartographer_node,
        cartographer_occupancy_grid_node,
        rviz_node,
    ])
