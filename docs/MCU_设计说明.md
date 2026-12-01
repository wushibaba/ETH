# N32H497 ZHM22 Modbus TCP 固件设计

## 网络与工程配置

板端 MCU 为 N32H497VGL7，内部 Ethernet MAC/DMA 通过 RMII 连接 YT8512H PHY。静态 IPv4 保持 `192.168.50.10/24`，PC 使用 `192.168.50.2/24`。LwIP 以 `NO_SYS` 模式运行，Modbus TCP 默认监听 8081 端口，默认 Unit ID 为 1；端口和 Unit ID 分别由 `ZHM22_TCP_PORT` 与 `ZHM22_UNIT_ID` 控制。网页采集器的目标 IP、端口、Unit ID 和协议配置保存在本机数据库。

```text
网页 127.0.0.1:8000
      │ HTTP/JSON
本机 Python 采集器
      │ Modbus TCP · FC03/FC06
N32H497 MAC/DMA ─ RMII ─ YT8512H ─ 网线 ─ PC
```

Keil 工程生成脚本：[`mcu/scripts/Generate-KeilProject.ps1`](../mcu/scripts/Generate-KeilProject.ps1)。生成后打开本机的 `mcu/N32H497_ETH.uvprojx`。项目维护的 Modbus TCP 应用代码位于 [`mcu/app/modbus_tcp.c`](../mcu/app/modbus_tcp.c)。工程引用本机 `vendor/N32H49x_Library/` 中的 N32 官方启动/外设文件、ETH 示例和 LwIP；SDK 未纳入 Git，依赖获取和使用说明见 [`mcu/README.md`](../mcu/README.md)。

## 程序结构

- `mcu/app/modbus_tcp.c` / `mcu/app/modbus_tcp.h`：本项目 Modbus TCP 应用源码；包含寄存器读写、FC03/FC06、MBAP/PDU 处理和随机遥测快照，并有分段中文注释。
- SDK 示例 `vendor/N32H49x_Library/projects/n32h49x_EVAL/examples/ETH/Modbus_TCP/src/main.c`：初始化网卡和 Modbus 服务；主循环轮询网卡输入、处理 LwIP 超时，并调用 `ModbusSim_Process()`。
- SDK 示例 `.../src/n32h49x_it.c`：SysTick 提供 1ms 节拍，仅调用 `ModbusSim_Tick1ms()` 设置采样标志。
- SDK 示例 `.../bsp/bsp_eth.c` 与 `.../bsp/ethernetif.c`：MAC/DMA、RMII/PHY 初始化和 LwIP 网卡接口。

周期性随机数据生成在主循环执行，避免在 SysTick 中断里做浮点运算、网络访问或阻塞。寄存器表用静态数组保存；每秒更新一组相互协调的数据，固定模块数 8、支路数 12，故障位保持低概率随机触发。写入的三个设定值保存在 RAM，掉电后恢复默认值。

## Modbus 服务

MBAP 协议号要求为 0，长度需在 2–254 之间。事务 ID、协议号和请求 Unit ID 被复制到响应；错误协议号或非法长度会关闭当前 TCP 会话。不匹配配置 Unit ID 的请求被忽略。当前只保留一个 TCP 客户端会话，第二个并发连接会被拒绝。

FC03 支持数量 1–125，且所请求范围内的每个地址都必须被定义。寄存器使用网络字节序。协议异常码为 `01` 不支持功能、`02` 地址无效、`03` 数量/值无效。读表范围：

| 地址范围 | 内容 |
|---|---|
| `0x1100` | 模块计数，值 8；`0x1101–0x1138` 八个模块，每个 7 个 0.1 单位数据 |
| `0x1200–0x1207` | 八个模块状态位 |
| `0x1400–0x140D` | DC/支路/通信/开关/系统故障位，`0x1406–0x140C` 预留读零 |
| `0x2200–0x223A` | DC 总览、双字电能及 12 个支路数据 |
| `0x5000–0x5002` | 三项可写设定 |

FC06 仅允许以下设置：

| 地址 | 数据 | 约束 |
|---|---|---|
| `0x5000` | 输出电压设定，单位 0.1V | 5400–5940 |
| `0x5001` | 优先工作路 | 0=A、1=B |
| `0x5002` | 模式 | 0=自动、1=手动A、2=手动B |

其它功能码、写入只读区、超范围数值均返回标准 Modbus TCP 异常 PDU；协议不定义 FC16，因此服务不实现 FC16。

双寄存器电能按协议拼接：`整 kWh × 1000 + 余数寄存器 ÷ 10`。例如原始值 `(41, 9985)` 解码为 `41998.5 kWh`。MCU 数据是随机生成的联调数据，不能视为物理传感器实测或真实 ATS 状态。

## PC 采集器与网页

`tools/protocols/zhm22.json` 是网页端的协议点表，`tools/zhm22_profile.py` 负责校验五个 FC03 区块并解码单位、枚举和告警位。采集器按设备的主机/端口/Unit ID 依次读取五块；单设备的轮询和写入共用互斥通道。FC06 写入先确认后读取目标寄存器；如果响应丢失，先读回，只有读值不相同才重发一次。网页展示 8 个模块、12 个支路、告警位和三项设置，写前要求用户确认。

采样快照按设备和协议写入本机 SQLite，保留 7 天并支持 CSV。采集失败会触发重试、降级/离线状态、退避重连与事件记录。操作系统 TCP 栈负责底层分段/重传；界面指标表示应用请求失败、超时、重试、RTT 和漏采，不能当成物理丢包率。

## 验收方式

使用独立 Keil 工程进行构建（仓库根目录下执行）：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'mcu/scripts/Generate-KeilProject.ps1'
& 'C:/Keil_v5/UV4/uVision.com' -r 'mcu/N32H497_ETH.uvprojx' -t'N32H49X' -j0 -o'mcu/keil_zhm22_build.log'
```

2026-12-01，本工作区运行 Keil/ArmClang 6.16 编译独立工程：0 个错误、307 条警告。警告来自官方 SDK、LwIP 和项目既有 C 语言模式/填充检查；本次新增中文注释未产生编译错误。输出 `mcu/Objects/N32H497_ZHM22.hex` 与 `.axf`。板子已由用户取走，本次未烧录也未做新的实板通信验收。

本次整理后使用新工程编译通过；板子已不在手边，未使用新工程重新烧录。此前实板烧录使用 SDK 示例目录中的 Keil 工程和 CMSIS-DAP，SWD 频率设为 1 MHz：10 MHz 曾在擦除后报 `RDDI-DAP Error`，降至 1 MHz 后完成写入和 Verify。未来重新下载时请在 Keil Debug 中选 CMSIS-DAP，并设置 SWD 为 1 MHz：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'mcu/scripts/Generate-KeilProject.ps1'
& 'C:/Keil_v5/UV4/uVision.com' -f 'mcu/N32H497_ETH.uvprojx' -t'N32H49X' -j0 -o'mcu/keil_zhm22_flash.log'
```

以下载日志中的 `Programming Done. Verify OK.` 作为烧录与校验成功的依据。PC 上启动隐藏后台网页服务：

```powershell
python tools/start_background.py --device 192.168.50.10 --modbus-port 8081 --unit 1
```

随后运行 `python tools/acceptance_zhm22.py --host 192.168.50.10 --port 8081 --unit 1`。验收会读取五块、检查异常码、非法地址和畸形 MBAP，并暂时写三项参数后在 `finally` 中还原原值。若读写失败，先检查板端固件/端口、网线链路、PC 与板端网段及 Unit ID。协议及解码器单测运行方式：`python -m unittest discover -s tests -v`。

2026-12-01 使用 Keil/ArmClang 从现有工程重新构建：0 个编译/链接错误，307 条 SDK/标准相关警告。Keil 生成 `Objects/MSP_Board_Modbus.hex`，并另存为 `Objects/MSP_Board_ZHM22_Keil.hex`；旧 HEX 留存为 `Objects/MSP_Board_Modbus_preZHM22.hex`。拖放 HEX 后 DAPLink 一度枚举为 Windows USB 错误码 43；断电 10 秒恢复后，Keil 10 MHz SWD 可擦除但写入报 `RDDI-DAP Error`。将 SWD 降为 1 MHz 后，`keil_zhm22_flash_1mhz.log` 记录 `Erase Done. Programming Done. Verify OK.`，退出码 0。实板 `192.168.50.10:8081, Unit ID 1` 已通过 `tools/acceptance_zhm22.py` 全量验收：五块 FC03 数据读取、三个 FC06 设置写入/读回/恢复、异常码 01/02/03、错误 Unit ID、畸形 MBAP、错误 IP 与端口。隐藏网页在 `127.0.0.1:8000` 返回 HTTP 200，API 报实板在线并读出 8 个模块、12 个支路；2 秒间隔两次遥测值有变化。网页 API 对 `0x5000` 临时写入 5710、回读确认后恢复原值 5600。

