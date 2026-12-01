# 独立 MCU 工程整理设计

## 目标

在仓库中提供一个入口明确、便于学习的 N32H497 + YT8512H MCU 工程。读者能够快速找到本项目的 Modbus TCP 应用逻辑、板级初始化和协议配置，理解请求从网口到寄存器处理的调用路径，并知道如何在 Keil 中打开和编译。

## 现状与边界

- 当前实际验证的 Keil 工程位于 `vendor/N32H49x_Library/projects/n32h49x_EVAL/examples/ETH/Modbus_TCP/MDK-ARM/project.uvprojx`。
- 工程包含 N32 CMSIS、启动文件、外设库、LwIP、示例主程序和板级以太网适配；这些第三方/厂商文件有各自的版权声明。
- `vendor/N32H49x_Library/` 被 Git 忽略，仓库目前没有完整 MCU 工程源码。
- Modbus 应用实现集中在 `src/modbus_tcp.c` 和 `inc/modbus_tcp.h`，但实际源文件处于厂商 SDK 示例目录中。
- 固件采用裸机轮询 LwIP（`NO_SYS=1`），使用静态 IPv4、TCP 8081 端口和 Unit ID 1；模拟量在固件中定时更新。

## 方案

在仓库根目录下新增 `mcu/` 作为用户代码和工程入口。将本项目维护的 Modbus TCP 应用模块放入 `mcu/app/`，增加脚本从本机已安装的 N32 SDK 示例生成独立 Keil 工程文件。生成文件引用本机 N32 SDK 源码；SDK 示例工程模板和带厂商版权的 SDK 文件均不提交到 Git。文档指出具体 SDK 路径、用途和需调整的参数。

`mcu/README.md` 将说明先决条件、Keil 打开步骤、SDK 依赖位置、编译步骤、网络参数和源码阅读顺序。应用代码增加中文注释，重点解释主循环与 LwIP 的配合、Modbus TCP MBAP/PDU 解析、寄存器读写、异常码、模拟数据更新和 TCP 接收缓冲处理。寄存器表/设计说明与源代码保持一致。

## 结构草案

```text
mcu/
  README.md
  app/
    modbus_tcp.c
    modbus_tcp.h
  scripts/
    Generate-KeilProject.ps1
```

脚本在本机生成 `mcu/N32H497_ETH.uvprojx`，并链接 `vendor/N32H49x_Library/` 示例依赖；全新克隆默认不包含 SDK，需要依照文档取得并放置兼容版本。仓库不会包含厂商 SDK、SDK 示例工程副本、编译输出、HEX/AXF 或用户专属 Keil 状态文件。

## 代码阅读路径

1. 从 `mcu/README.md` 查看系统框图、构建条件和目录边界。
2. 从示例 `main.c` 了解网络初始化、主循环收包和超时处理。
3. 查看板级 `bsp_eth.c` / `ethernetif.c` 理解 PHY、MAC/DMA 和 LwIP netif 的连接。
4. 阅读 `mcu/app/modbus_tcp.c` 跟踪 TCP 帧组装、功能码处理和寄存器映射。
5. 查看 SDK 中 `n32eth_cfg.h` 与 `lwipopts.h` 了解静态 IP 和协议栈配置。

## 验收

- Keil 工程生成脚本位于仓库 `mcu/` 入口；运行后可引用现有本机 SDK 完成编译。
- 应用模块可从仓库单独阅读，关键状态、长度校验、字节序、异常处理、定时采样与回调路径均有中文说明。
- 文档给出应用代码与 SDK 文件的清晰边界，以及每个可调整网络参数的实际配置位置。
- 原有已记录的板卡通信验收结果继续标注为历史实板结果；本次无板，不宣称重新完成烧录或硬件验收。

## 不在本次范围

- 修改 ZHM22 寄存器映射或 Modbus 功能行为。
- 重新烧录、调试或做新的实板通信测试。
- 复制或提交 N32 官方 SDK/LwIP 源文件、固件二进制和个人 Keil 调试状态。

