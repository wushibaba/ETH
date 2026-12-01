# FIELDLINK 动环监控与 Modbus TCP 学习工程

面向 N32H497 + YT8512H MSP Board 的单机动环演示平台。一台实板通过 Modbus TCP 接入，另带 UPS、空调和环境模拟设备，用于练习多设备巡检、告警、离线恢复、寄存器写入和数据导出。

## 当前硬件

- MCU：N32H497VGL7，静态地址 `192.168.50.10/24`
- PHY：YT8512H，RMII，ZHM22 Modbus TCP 端口 8081，Unit ID 1
- PC：以太网地址 `192.168.50.2/24`
- 浏览器访问本机 Python 服务；浏览器本身不直接连接 MCU

## 启动

在工程目录打开**管理员 PowerShell**并以隐藏后台方式启动。Windows 普通权限进程可能无法访问实板网卡，表现为 `WinError 10013`；服务仍只绑定 `127.0.0.1`，网页不对局域网开放：

```powershell
python tools/start_background.py --device 192.168.50.10 --modbus-port 8081 --unit 1
```

浏览器打开 <http://127.0.0.1:8000/>。后台服务只绑定本机回环地址；日志写入系统临时目录。开发调试时也可直接运行 `python tools/web_bridge.py --device 192.168.50.10` 前台启动。采集周期支持 500、1000、2000、5000、10000 毫秒。页面若仍显示旧版，强制刷新（Ctrl+F5）。

ZHM22 固件已通过本机 Keil/ArmClang 工程重新构建并写入实板：0 个编译/链接错误，307 条 SDK 与语言标准警告。DAPLink 拖放 HEX 后出现 Windows USB 错误码 43；Keil 使用 10 MHz SWD 时可擦除但编程报 `RDDI-DAP Error`。将 CMSIS-DAP 速率降至 1 MHz 后，Keil 日志报告 `Erase Done. Programming Done. Verify OK.`。新 HEX 为 `Objects/MSP_Board_ZHM22_Keil.hex`，旧 HEX 留存为 `Objects/MSP_Board_Modbus_preZHM22.hex`。实板已通过 ZHM22 Modbus TCP 完整验收，隐藏网页服务读取到 8 个模块和 12 个支路的动态遥测，网页 API 写入与回读也通过，原设置已恢复。

本地 SQLite 历史库位于 `data/fieldlink.db`，保存最近 7 天遥测和事件；数据库与 Python 缓存不提交到 Git。

## 功能

- 多设备总览：实板与模拟设备明确区分，在线、降级、离线、暂停和告警状态一览。
- 支持添加模拟设备或其它 Modbus TCP 设备；设备配置、采集周期、暂停状态和告警阈值保存在本机数据库，重复登记相同主机、端口和 Unit ID 会被拒绝。移除自定义设备只移出采集列表，历史样本和事件保留。
- 每台设备可继承全局采集周期或单独设置，也可暂停/恢复采集。
- 模拟设备可注入离线、延迟、丢弃响应/超时，随后恢复；真实设备不能注入故障。
- 展示最后成功时间、请求 RTT、连续失败、重试、超时和漏采数。
- 按中恒 ZHM22 协议轮询 8 个模块、12 个负载支路、DC 总览和告警位；实板与模拟设备都提供有界随机遥测值。
- 协议配置可在网页切换；实板 IP、端口和 Unit ID 可编辑并保存在本机配置中。板端默认 IP 仍为 `192.168.50.10/24`。
- 仅开放协议定义的 3 项 FC06：输出电压设定 `0x5000`（5400–5940，0.1V）、优先路 `0x5001`（0/1）、自动/手动模式 `0x5002`（0/1/2）。每次写入需确认并以 FC03 回读。
- 按设备保存协议遥测快照；可以按设备和时间范围导出 CSV（最多 7 天）。

## 通讯策略

每台设备独立采集线程和互斥请求通道；同一设备的轮询和写入串行执行，不同设备互不阻塞。读取最多 3 次（首次 + 2 次重试），间隔 0.2 秒和 0.5 秒。失败 1 次显示降级，连续 3 个轮询周期失败转离线，之后按 1、2、5、10 秒退避重连。旧轮询不无限排队，采样拥堵会合并跳过并计数。

TCP 底层丢包重传由操作系统处理。页面展示应用层连接错误、超时、响应时延、重试和漏采数，不把它们称作物理链路丢包统计。模拟“丢弃响应”用来演练超时处理。

## ZHM22 Modbus 地址

MCU 服务仅实现 FC03（读保持寄存器）与 FC06（写单个保持寄存器）；不提供 FC16。轮询五个区块：`0x1100/57`、`0x1200/8`、`0x1400/14`、`0x2200/59`、`0x5000/3`。电压、电流、温度、功率等按协议以 0.1 单位编码；电能使用“千位整 kWh + 0.1kWh 余数”双寄存器格式。

`0x5000` 输出设定电压原始范围 5400–5940；`0x5001` 优先 A/B 路；`0x5002` 自动/手动 A/手动 B。其它地址只读或未定义。详细映射以 [协议 JSON](tools/protocols/zhm22.json) 为准。当前遥测由固件随机生成，用于接入动环平台联调，不代表传感器实测。

## Keil 工程

MCU 工程说明与生成脚本见 [`mcu/README.md`](mcu/README.md) 和 [`Generate-KeilProject.ps1`](mcu/scripts/Generate-KeilProject.ps1)。准备本机 N32 SDK 后运行该脚本，即会生成可在 Keil 打开的 `mcu/N32H497_ETH.uvprojx`；展开 **Application - ZHM22 Modbus TCP** 组可阅读协议处理源码 [`mcu/app/modbus_tcp.c`](mcu/app/modbus_tcp.c)。

工程引用本机的 N32 官方库、板级 ETH 示例和 LwIP 源文件；这些文件有厂商/第三方版权声明，因此不会提交到 Git。首次克隆后按 [MCU 工程说明](mcu/README.md) 获取 SDK 并放到 `vendor/N32H49x_Library/`，再用 Keil 打开新工程。

此前实板烧录验证使用的 HEX 位于本机 SDK 工程的 `Objects/MSP_Board_ZHM22_Keil.hex`。仓库不提交 HEX；新独立工程构建时会在 `mcu/Objects/N32H497_ZHM22.hex` 生成文件。固件基于 N32H49x 外设库和 LwIP 2.2.0，采用无 RTOS 的 `NO_SYS` 主循环。详情见 [MCU 程序设计说明](docs/MCU_设计说明.md)。

## 本机接口

- `GET /api/fleet`：设备快照、状态计数、事件、全局采集周期和阈值
- `POST /api/devices`：添加实板或模拟设备
- `POST /api/polling`：设置全局周期
- `POST /api/device/{id}/polling`、`/enabled`：设备周期与暂停控制
- `POST /api/device/{id}/fault`：模拟设备故障注入
- `POST /api/device/{id}/delete`：移除自定义设备配置（历史保留）
- `POST /api/device/{id}/write`、`/write_multiple`：FC06 / FC16
- `POST /api/device/{id}/ack`：确认本地事件记录（ZHM22 无协议定义的告警确认写寄存器）
- `POST /api/thresholds`：设置温度、湿度和电池告警阈值
- `GET /api/device/{id}/history`：历史采样
- `GET /api/export.csv?kind=telemetry|events`：CSV 下载

实板验收：`python tools/acceptance_zhm22.py --host 192.168.50.10 --port 8081 --unit 1`。此脚本会暂时变更三项协议设置并在退出时回写原值；只在已确认接入测试节点时运行。

