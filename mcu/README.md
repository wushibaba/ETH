# N32H497 ZHM22 MCU 工程

这是本仓库 MCU 学习工程入口。项目自己的 Modbus TCP 应用代码在 `mcu/app/`，N32 芯片启动、外设库、LwIP 与 YT8512H 板级以太网代码继续从本机 N32 SDK 引用。Keil 工程文件从已安装 SDK 的官方示例在本机生成；模板文件本身不放进 Git。

```text
PC 网页/采集器
   │ Modbus TCP · TCP 8081
   ▼
LwIP raw TCP API（裸机轮询，NO_SYS=1）
   │
mcu/app/modbus_tcp.c（MBAP/PDU、寄存器表、模拟量）
   │
N32 ETH MAC/DMA ─ RMII ─ YT8512H ─ 网线
```

## 目录和文件归属

| 路径 | 内容 | 归属 |
|---|---|---|
| `mcu/scripts/Generate-KeilProject.ps1` | 从本机 SDK 示例生成独立 Keil 工程文件，并改写应用源码路径 | 本项目工程脚本 |
| `mcu/N32H497_ETH.uvprojx` | 上述脚本本机生成的 Keil 项目，编译列表可按分组查看 | 本地生成文件，已加入 Git 忽略 |
| `mcu/app/modbus_tcp.c` | ZHM22 Modbus TCP 服务、寄存器映射、随机遥测 | 本项目应用代码，含逐段中文注释 |
| `mcu/app/modbus_tcp.h` | 初始化、采样调用和调试计数器接口 | 本项目应用代码 |
| `vendor/N32H49x_Library/.../src/main.c` | 系统时钟、LwIP 网卡和 Modbus 服务初始化；主循环收包和超时处理 | N32 官方 SDK 示例文件 |
| `vendor/N32H49x_Library/.../src/n32h49x_it.c` | SysTick 1 ms 节拍和以太网中断标志 | N32 官方 SDK 示例文件 |
| `vendor/N32H49x_Library/.../bsp/bsp_eth.c` | GPIO/时钟、RMII、YT8512H、ETH MAC/DMA 初始化 | N32 官方板级示例文件 |
| `vendor/N32H49x_Library/.../bsp/ethernetif.c` | ETH 帧缓冲和 LwIP `netif` 的衔接 | N32 官方板级示例文件 |
| `vendor/N32H49x_Library/.../bsp/lwipopts.h` | LwIP 裁剪与缓冲区配置，当前 `NO_SYS=1` | N32 示例配置 |
| `vendor/N32H49x_Library/.../inc/n32eth_cfg.h` | 板端 IP、网关、端口、Unit ID、PHY 地址等宏 | N32 示例配置，含本板参数 |
| `vendor/N32H49x_Library/firmware/` | CMSIS、启动文件和 N32 外设驱动 | N32 官方 SDK 依赖 |
| `vendor/N32H49x_Library/middlewares/lwip-2.2.0/` | LwIP 2.2.0 协议栈 | 第三方 SDK 依赖 |

Keil 工程按 `N32 SDK`、`LwIP`、`Board Ethernet`、`main and interrupts`、`Application - ZHM22 Modbus TCP` 等组列出代码。打开工程后展开 **Application - ZHM22 Modbus TCP** 就能直接阅读本项目的 Modbus 实现。

N32 SDK 的文件保留在 `vendor/` 外部依赖目录，仓库不会复制或重新发布其中带厂商版权声明的源文件。首次从仓库取得代码时，请从你有权使用的官方 SDK 来源获取兼容版本，并放到：

```text
vendor/N32H49x_Library/
```

该目录需要包含 SDK 中的 `firmware/`、`middlewares/`、`projects/n32h49x_EVAL/`，以及 `projects/n32h49x_EVAL/bsp/`。当前工作区已有该依赖；Git 忽略规则不会把它提交到仓库。

## 在 Keil 中打开和编译

1. 安装 Keil MDK（此工作区用 Arm Compiler 6.16 构建）和 N32H497 器件支持包。
2. 准备上节列出的 N32 SDK 目录结构。
3. 在仓库根目录执行工程生成脚本：

   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'mcu/scripts/Generate-KeilProject.ps1'
   ```

4. 在 Keil 中打开本机生成的 `mcu/N32H497_ETH.uvprojx`。
5. 选择目标 `N32H49X`，执行 **Rebuild**。输出在 `mcu/Objects/`，列表文件在 `mcu/Listings/`。

也可以在仓库根目录运行命令行构建（按本机安装路径调整 `uVision.com`）：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'mcu/scripts/Generate-KeilProject.ps1'
& 'C:/Keil_v5/UV4/uVision.com' -r 'mcu/N32H497_ETH.uvprojx' -t'N32H49X' -j0 -o'mcu/keil_build.log'
```

该工程包含完整的固件源文件编译列表；SDK 不在 Git 仓库中时，Keil 会报告缺少对应源文件或头文件。构建成功只表示代码通过编译和链接。板子目前不在手边，因此本次整理不包含下载、烧录或新的实板验收。

## 当前网络和协议参数

实际参数存放在 SDK 示例配置文件 `vendor/N32H49x_Library/projects/n32h49x_EVAL/examples/ETH/Modbus_TCP/inc/n32eth_cfg.h`。调整后重新编译 MCU 工程。

| 参数 | 当前值 | 配置位置 |
|---|---:|---|
| MCU IP | `192.168.50.10` | `IP_ADDR0..3` |
| 子网掩码 | `255.255.255.0` | `NETMASK_ADDR0..3` |
| 网关 | `192.168.50.1` | `GW_ADDR0..3` |
| Modbus TCP 端口 | `8081` | `ZHM22_TCP_PORT` |
| Unit ID | `1` | `ZHM22_UNIT_ID` |
| PHY 地址 | `0` | `bsp/bsp_eth.h` 中 `PHY_ADDR` |
| 采样间隔 | `1000 ms` | `mcu/app/modbus_tcp.c` 中 `ZHM22_SAMPLE_MS` |

PC 需要使用同一网段中未冲突的地址，例如 `192.168.50.2/24`。浏览器网页通过本机 Python 服务访问 MCU；浏览器自身不直接创建到 MCU 的 Modbus TCP 连接。

## 源码阅读顺序

1. `mcu/app/modbus_tcp.h`：三个对外函数分别用于监听初始化、毫秒计时和主循环采样。
2. `vendor/.../src/main.c`：查看 `NetworkInitialize()`、`ModbusTcp_Init()`，再跟踪主循环调用 `ethernetif_input()`、`sys_check_timeouts()` 和 `ModbusSim_Process()`。
3. `vendor/.../src/n32h49x_it.c`：查看 SysTick 如何只设置采样标志，避免在中断里生成整组遥测。
4. `mcu/app/modbus_tcp.c`：从常量和寄存器数组开始，依次阅读随机快照、寄存器读写、PDU 处理和 TCP 接收回调。
5. `vendor/.../bsp/bsp_eth.c` 与 `ethernetif.c`：查看 RMII/PHY/MAC/DMA 如何把收发帧交给 LwIP。
6. `vendor/.../bsp/lwipopts.h` 与 `n32eth_cfg.h`：查看裸机模式、缓冲资源和网络地址。

## Modbus TCP 行为

- 支持 FC03 读取保持寄存器，数量范围 1–125；一次请求的全部地址都必须存在。
- 支持 FC06 写单个寄存器；只允许写 `0x5000`、`0x5001`、`0x5002`。
- 不支持 FC16；不支持的功能码返回异常 `01`，非法地址返回 `02`，非法数量或数值返回 `03`。
- 当前只接受一个 TCP 客户端；额外并发连接会被拒绝。Unit ID 不匹配的请求会被丢弃。
- 稀疏寄存器范围为 `0x1100–0x1138`、`0x1200–0x1207`、`0x1400–0x140D`、`0x2200–0x223A` 和 `0x5000–0x5002`。
- 遥测量由伪随机数生成，每秒更新一次，用于网页联调。它们不代表真实传感器读数或 ATS 运行状态。

详细寄存器单位、协议背景和历史实板验收记录见 [MCU 程序设计说明](../docs/MCU_设计说明.md)。本地协议验收脚本为 `tools/acceptance_zhm22.py`；运行它会临时写入并恢复三个 MCU 设定寄存器，只有实板重新接入时才应执行。

