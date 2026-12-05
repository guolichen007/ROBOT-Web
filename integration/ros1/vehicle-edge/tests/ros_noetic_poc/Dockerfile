# R002-R11 Phase C｜ROS Noetic POC 隔离镜像（仅测试；禁止实车/真实 ROS Master/传感器/硬件）
FROM osrf/ros:noetic-desktop-full

# 环境基线：Ubuntu 20.04 / ROS Noetic / Python 3.8（apt 升级带出 20.04.6）
# git：test_edge_home 的 edge-init 布局测试需要
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3-pip lsb-release git \
    && rm -rf /var/lib/apt/lists/*

# 依赖锁定：与 vehicle-edge/bridge/requirements.txt 对齐（paho-mqtt）+ 测试工具
COPY requirements.lock /tmp/requirements.lock
RUN pip3 install --no-cache-dir -r /tmp/requirements.lock

# 合成自定义消息包（battery_sdk / smog_detect / igk_robot：
# 字段合同与 bridge 一致；catkin_make 生成真实 message class，rospy 真实收发）
COPY ros_ws/src /tmp/ros_ws/src
RUN bash -c "source /opt/ros/noetic/setup.bash && cd /tmp/ros_ws && catkin_make -j2" \
    && echo "source /tmp/ros_ws/devel/setup.bash" >> /root/.bashrc

WORKDIR /workspace
