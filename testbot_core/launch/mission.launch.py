import os

from ament_index_python.packages import PackageNotFoundError, get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, ExecuteProcess, LogInfo
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    share = get_package_share_directory('testbot_core')
    use_sim_time = ParameterValue(LaunchConfiguration('use_sim_time'), value_type=bool)

    actions = [
        DeclareLaunchArgument('mission_file',
                              default_value='auto'),
        DeclareLaunchArgument('autostart', default_value='false'),
        # 웹 지도 패널이 그릴 지도. Nav2가 쓰는 지도(testbot_nav2 기본값)와 같아야 화면이 실제와 맞습니다.
        DeclareLaunchArgument(
            'map_yaml_file',
            default_value=PathJoinSubstitution(
                [FindPackageShare('testbot_cartographer'), 'map', 'room_map.yaml'])),
        DeclareLaunchArgument('use_sim_time', default_value='true'),
        DeclareLaunchArgument('web', default_value='true',
                              description='웹 콘솔(rosbridge + 정적 웹서버) 함께 실행'),
        # rosbridge에는 인증이 없습니다. 기본은 이 컴퓨터에서만 접속되게 127.0.0.1로 묶고,
        # 같은 공유기 안의 다른 기기에서 보려면 bind_address:=0.0.0.0 으로 바꾸세요.
        DeclareLaunchArgument('bind_address', default_value='127.0.0.1'),
        DeclareLaunchArgument('rosbridge_port', default_value='9090'),
        DeclareLaunchArgument('web_port', default_value='8000'),

        Node(package='testbot_core', executable='mission_node', name='mission_node',
             output='screen',
             parameters=[{'mission_file': LaunchConfiguration('mission_file'),
                          'map_yaml_file': LaunchConfiguration('map_yaml_file'),
                          'autostart': ParameterValue(LaunchConfiguration('autostart'),
                                                      value_type=bool),
                          'use_sim_time': use_sim_time}]),
    ]

    try:
        get_package_share_directory('rosbridge_server')
        actions.append(Node(
            package='rosbridge_server', executable='rosbridge_websocket',
            name='rosbridge_websocket', output='log', condition=IfCondition(LaunchConfiguration('web')),
            parameters=[{'port': ParameterValue(LaunchConfiguration('rosbridge_port'), value_type=int),
                         'address': LaunchConfiguration('bind_address'),
                         'use_sim_time': use_sim_time}]))
    except PackageNotFoundError:
        actions.append(LogInfo(msg='rosbridge_server가 없어 웹 콘솔 연결은 건너뜁니다. '
                                   '설치: sudo apt install ros-humble-rosbridge-suite'))

    actions.append(ExecuteProcess(
        cmd=['python3', '-m', 'http.server', LaunchConfiguration('web_port'),
             '--bind', LaunchConfiguration('bind_address'),
             '--directory', os.path.join(share, 'web')],
        output='log', condition=IfCondition(LaunchConfiguration('web'))))

    return LaunchDescription(actions)
