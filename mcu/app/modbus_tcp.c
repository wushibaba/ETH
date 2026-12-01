#include "main.h"
#include "modbus_tcp.h"
#include "lwip/tcp.h"

/*
 * 本文件只实现应用层 Modbus TCP：TCP/IP、ARP、MAC/DMA 和 PHY 由
 * LwIP 与 N32 板级驱动负责。寄存器地址遵循 ZHM22 协议文档。
 */
#define MODBUS_TCP_PORT       ZHM22_TCP_PORT
#define MBAP_SIZE             7U
#define MBAP_MAX_ADU          260U
#define ZHM22_MODULES         8U
#define ZHM22_BRANCHES        12U
#define ZHM22_SAMPLE_MS       1000U

#define REG_MODULE_FIRST      0x1100U
#define REG_MODULE_LAST       0x1138U
#define REG_STATUS_FIRST      0x1200U
#define REG_STATUS_LAST       0x1207U
#define REG_ALARM_FIRST       0x1400U
#define REG_ALARM_LAST        0x140DU
#define REG_DC_FIRST          0x2200U
#define REG_DC_LAST           0x223AU
#define REG_SETTING_FIRST     0x5000U
#define REG_SETTING_LAST      0x5002U

/*
 * 每条 TCP 连接使用的接收状态。TCP 是字节流，不能假设一次回调就
 * 恰好收到一个完整 Modbus 帧，所以先缓存，再按 MBAP 长度逐帧拆包。
 */
typedef struct
{
    struct tcp_pcb *pcb;
    uint8_t buffer[MBAP_MAX_ADU * 2U];
    uint16_t used;
} ModbusClient;

/* 当前示例只允许一个 Modbus TCP 客户端同时连接。 */
static ModbusClient s_client;

/* 采样计时在 SysTick 更新；随机数与寄存器快照只在主循环更新。 */
static volatile uint16_t s_sample_elapsed;
static volatile uint8_t s_sample_due;
static uint32_t s_random_state = 0x4E333248U;

/*
 * 协议定义的寄存器区是稀疏的，因此每个区间用单独数组存储。
 * 数组下标 0 对应各区间的 REG_*_FIRST 地址：
 *   module  0x1100..0x1138，含模块数量及 8 个模块的 7 项数据；
 *   status  0x1200..0x1207，8 个模块状态；
 *   alarm   0x1400..0x140D，直流、支路、通信、开关和系统告警；
 *   dc      0x2200..0x223A，总览以及 12 路、每路 4 个寄存器；
 *   setting 0x5000..0x5002，唯一允许写入的三个设定值。
 */
static uint16_t s_module_regs[REG_MODULE_LAST - REG_MODULE_FIRST + 1U];
static uint16_t s_status_regs[REG_STATUS_LAST - REG_STATUS_FIRST + 1U];
static uint16_t s_alarm_regs[REG_ALARM_LAST - REG_ALARM_FIRST + 1U];
static uint16_t s_dc_regs[REG_DC_LAST - REG_DC_FIRST + 1U];
static uint16_t s_setting_regs[REG_SETTING_LAST - REG_SETTING_FIRST + 1U];
static uint32_t s_total_energy_tenths;
static uint32_t s_total_energy_remainder;
static uint32_t s_branch_energy_tenths[ZHM22_BRANCHES];
static uint32_t s_branch_energy_remainder[ZHM22_BRANCHES];

volatile uint32_t g_modbus_request_count;
volatile uint32_t g_modbus_exception_count;

/* Modbus 多字节字段使用大端序（网络字节序）。 */
static uint16_t get_u16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
}

static void put_u16(uint8_t *p, uint16_t value)
{
    p[0] = (uint8_t)(value >> 8);
    p[1] = (uint8_t)value;
}

/* xorshift32 伪随机数：用于无传感器硬件时演示会变化的遥测数据。 */
static uint16_t random_between(uint16_t min_value, uint16_t max_value)
{
    uint32_t value = s_random_state;
    value ^= value << 13;
    value ^= value >> 17;
    value ^= value << 5;
    s_random_state = value;
    return (uint16_t)(min_value + (value % ((uint32_t)max_value - min_value + 1U)));
}

/* 将计算结果限制在协议规定的最小值和最大值之间。 */
static uint16_t clamp_u16(int32_t value, uint16_t min_value, uint16_t max_value)
{
    if (value < (int32_t)min_value) return min_value;
    if (value > (int32_t)max_value) return max_value;
    return (uint16_t)value;
}

/*
 * 电能以 0.1 kWh 为内部单位。协议用两字编码为：高字代表千 kWh
 * 的整数段，低字代表余数段（每个计数为 0.1 kWh）。
 */
static void set_energy_pair(uint16_t *regs, uint32_t energy_tenths)
{
    regs[0] = (uint16_t)(energy_tenths / 10000U);
    regs[1] = (uint16_t)(energy_tenths % 10000U);
}

/*
 * 生成一份互相协调的模拟遥测快照：先生成母线和各支路，再汇总到
 * 模块、告警和直流总览寄存器。调用发生在主循环而非 SysTick 中断。
 * 电流、电压、温度等单位与比例沿用 ZHM22 点表中的 0.1 单位规则。
 */
static void update_random_snapshot(void)
{
    uint16_t branch_current[ZHM22_BRANCHES];
    uint16_t branch_power[ZHM22_BRANCHES];
    uint16_t bus_voltage;
    uint32_t total_current = 0U;
    uint32_t total_power = 0U;
    uint16_t branch_overcurrent = 0U;
    uint16_t module_fault = 0U;
    uint16_t comm_fault = 0U;
    uint16_t dc_fault = 0U;
    uint16_t breaker_fault_1 = 0U;
    uint16_t breaker_fault_2 = 0U;
    uint16_t system_fault = 0U;
    uint16_t input_a;
    uint16_t input_b;
    uint16_t i;
    int32_t voltage_delta;

    /* 设定值是 0.1 V；加入约 ±5.0 V 的小变化，便于网页观察趋势。 */
    voltage_delta = (int32_t)random_between(0U, 100U) - 50;
    bus_voltage = clamp_u16((int32_t)s_setting_regs[0] + voltage_delta, 5400U, 5940U);
    input_a = random_between(5200U, 5800U);
    input_b = random_between(5200U, 5800U);

    /* 12 路支路电流/功率，并累积总量及 0.1 kWh 电能计数。 */
    for (i = 0U; i < ZHM22_BRANCHES; i++)
    {
        /* 电流原始值为 0.1 A，功率寄存器按 0.1 kW 表示。 */
        branch_current[i] = random_between(10U, 110U);
        branch_power[i] = (uint16_t)(((uint32_t)bus_voltage * branch_current[i]) / 10000U);
        total_current += branch_current[i];
        total_power += branch_power[i];
        if (branch_current[i] > 105U) branch_overcurrent |= (uint16_t)(1U << i);
        if (random_between(0U, 511U) == 0U) breaker_fault_2 |= (uint16_t)(1U << i);
        /* 每秒累积一次功率，3600 个“0.1 kW·秒”对应 0.1 kWh。 */
        s_branch_energy_remainder[i] += branch_power[i];
        if (s_branch_energy_remainder[i] >= 3600U)
        {
            s_branch_energy_tenths[i] += s_branch_energy_remainder[i] / 3600U;
            s_branch_energy_remainder[i] %= 3600U;
        }
    }

    s_module_regs[0] = ZHM22_MODULES;

    /* 每个模块 7 个连续点：电压、电流、两路输入、三项温度。 */
    for (i = 0U; i < ZHM22_MODULES; i++)
    {
        /* 0x1100 是模块数量，因此第一个模块数据从数组下标 1 开始。 */
        uint16_t base = (uint16_t)(1U + i * 7U);
        uint16_t module_voltage = clamp_u16((int32_t)bus_voltage + (int32_t)random_between(0U, 40U) - 20, 5400U, 5940U);
        uint16_t module_current = (uint16_t)(total_current / ZHM22_MODULES);
        uint16_t status = 0x0004U;

        if (random_between(0U, 255U) == 0U)
        {
            status |= 0x0002U;
            module_fault = 1U;
        }
        if (random_between(0U, 511U) == 0U)
        {
            status |= 0x0001U;
            comm_fault |= (uint16_t)(1U << 6);
        }
        /* 模块 7 点依次为输出电压/电流、A/B 输入电压、A/B 输入温度和输出温度。 */
        s_module_regs[base] = module_voltage;
        s_module_regs[base + 1U] = module_current;
        s_module_regs[base + 2U] = input_a;
        s_module_regs[base + 3U] = input_b;
        s_module_regs[base + 4U] = random_between(240U, 430U);
        s_module_regs[base + 5U] = random_between(240U, 430U);
        s_module_regs[base + 6U] = random_between(250U, 450U);
        s_status_regs[i] = status;
        if (random_between(0U, 1023U) == 0U) breaker_fault_1 |= (uint16_t)(1U << (i * 2U));
        if (random_between(0U, 1023U) == 0U) breaker_fault_1 |= (uint16_t)(1U << (i * 2U + 1U));
    }

    if (random_between(0U, 511U) == 0U) comm_fault |= (uint16_t)(1U << 2);
    if (random_between(0U, 511U) == 0U) comm_fault |= (uint16_t)(1U << 3);
    if (random_between(0U, 511U) == 0U) comm_fault |= (uint16_t)(1U << 8);
    if (random_between(0U, 511U) == 0U) dc_fault |= (uint16_t)(1U << random_between(0U, 5U));

    /* 告警区先写明细故障位，最后合成系统告警字。 */
    s_alarm_regs[0] = (uint16_t)(total_current > 1200U);
    s_alarm_regs[1] = branch_overcurrent;
    s_alarm_regs[2] = comm_fault;
    s_alarm_regs[3] = dc_fault;
    s_alarm_regs[4] = breaker_fault_1;
    s_alarm_regs[5] = breaker_fault_2;
    for (i = 6U; i <= 12U; i++) s_alarm_regs[i] = 0U;
    if (module_fault) system_fault |= (uint16_t)(1U << 0);
    if (dc_fault) system_fault |= (uint16_t)(1U << 2);
    if (breaker_fault_1 || breaker_fault_2) system_fault |= (uint16_t)(1U << 5);
    if (module_fault || dc_fault || breaker_fault_1 || breaker_fault_2 || s_alarm_regs[0] || branch_overcurrent) system_fault |= (uint16_t)(1U << 6);
    s_alarm_regs[13] = system_fault;

    /* 总电能使用与支路相同的 0.1 kWh 内部累积单位。 */
    s_total_energy_remainder += total_power;
    if (s_total_energy_remainder >= 3600U)
    {
        s_total_energy_tenths += s_total_energy_remainder / 3600U;
        s_total_energy_remainder %= 3600U;
    }
    /* DC 总览从 0x2200 开始，后续 12 路支路各占 4 个寄存器。 */
    s_dc_regs[0] = random_between(0U, 1U);
    s_dc_regs[1] = bus_voltage;
    /* Rated power is 15.0 kW per module x 8 modules = 120.0 kW. */
    /* 每模块额定 15.0 kW，共 120.0 kW；负载率编码为 0.1%。 */
    s_dc_regs[2] = (uint16_t)((total_power * 1000U) / 1200U);
    if (s_dc_regs[2] > 1000U) s_dc_regs[2] = 1000U;
    s_dc_regs[3] = input_a;
    s_dc_regs[4] = input_b;
    s_dc_regs[5] = 150U;
    s_dc_regs[6] = ZHM22_BRANCHES;
    s_dc_regs[7] = (uint16_t)total_current;
    s_dc_regs[8] = (uint16_t)total_power;
    set_energy_pair(&s_dc_regs[9], s_total_energy_tenths);

    /* 支路区每路 4 字：电流、功率、电能高字、电能余数字。 */
    for (i = 0U; i < ZHM22_BRANCHES; i++)
    {
        uint16_t offset = (uint16_t)(11U + i * 4U);
        s_dc_regs[offset] = branch_current[i];
        s_dc_regs[offset + 1U] = branch_power[i];
        set_energy_pair(&s_dc_regs[offset + 2U], s_branch_energy_tenths[i]);
    }
}

/*
 * 由 SysTick 每毫秒调用。这里只置位标志，不在中断中执行随机数计算。
 * s_sample_due 是合并标志：主循环繁忙时多个周期合并为一次快照更新。
 */
void ModbusSim_Tick1ms(void)
{
    if (++s_sample_elapsed >= ZHM22_SAMPLE_MS)
    {
        s_sample_elapsed = 0U;
        s_sample_due = 1U;
    }
}

void ModbusSim_Process(void)
{
    /* 主循环看到标志后生成新快照；寄存器读回始终访问同一组静态数据。 */
    if (s_sample_due)
    {
        s_sample_due = 0U;
        update_random_snapshot();
    }
}

/* 将一个协议地址映射到对应数组；没有映射的空洞地址返回失败。 */
static uint8_t read_register(uint16_t address, uint16_t *value)
{
    /* 每个区间独立判断，地址空洞不会被误当成相邻数组的有效数据。 */
    if (address >= REG_MODULE_FIRST && address <= REG_MODULE_LAST)
        *value = s_module_regs[address - REG_MODULE_FIRST];
    else if (address >= REG_STATUS_FIRST && address <= REG_STATUS_LAST)
        *value = s_status_regs[address - REG_STATUS_FIRST];
    else if (address >= REG_ALARM_FIRST && address <= REG_ALARM_LAST)
        *value = s_alarm_regs[address - REG_ALARM_FIRST];
    else if (address >= REG_DC_FIRST && address <= REG_DC_LAST)
        *value = s_dc_regs[address - REG_DC_FIRST];
    else if (address >= REG_SETTING_FIRST && address <= REG_SETTING_LAST)
        *value = s_setting_regs[address - REG_SETTING_FIRST];
    else
        return 0U;
    return 1U;
}

/*
 * 当前协议只允许写 0x5000–0x5002 三个设定寄存器。
 * 非法地址返回异常 02，值超出该点允许范围返回异常 03。
 */
static uint8_t write_register(uint16_t address, uint16_t value, uint8_t *exception_code)
{
    if (address < REG_SETTING_FIRST || address > REG_SETTING_LAST)
    {
        *exception_code = 2U;
        return 0U;
    }
    /* 0x5000=输出电压(0.1V)，0x5001=优先路(A/B)，0x5002=模式。 */
    if ((address == 0x5000U && (value < 5400U || value > 5940U)) ||
        (address == 0x5001U && value > 1U) ||
        (address == 0x5002U && value > 2U))
    {
        *exception_code = 3U;
        return 0U;
    }
    s_setting_regs[address - REG_SETTING_FIRST] = value;
    *exception_code = 0U;
    return 1U;
}

/* Modbus 异常响应的功能码最高位置 1，随后跟一个异常码字节。 */
static uint8_t exception_response(const uint8_t *request, uint8_t *response, uint8_t code)
{
    response[0] = (uint8_t)(request[0] | 0x80U);
    response[1] = code;
    g_modbus_exception_count++;
    return 2U;
}

/*
 * 只解析 PDU，不读写 MBAP。支持 FC03（读保持寄存器）和 FC06
 * （写单个保持寄存器）；其他功能码按标准返回异常 01。
 */
static uint8_t process_pdu(const uint8_t *request, uint16_t request_len, uint8_t *response)
{
    uint8_t function;
    uint8_t exception_code;
    uint16_t address;
    uint16_t quantity;
    uint16_t i;
    uint16_t value;
    uint32_t end_address;

    if (request_len == 0U) return 0U;
    function = request[0];
    g_modbus_request_count++;
    if (function == 3U)
    {
        /* FC03 请求 PDU 固定为功能码、起始地址、寄存器数量，共 5 字节。 */
        if (request_len != 5U) return exception_response(request, response, 3U);
        address = get_u16(&request[1]);
        quantity = get_u16(&request[3]);
        /* Modbus TCP FC03 最大读取 125 个保持寄存器。 */
        if (quantity == 0U || quantity > 125U) return exception_response(request, response, 3U);
        /* 先确认整段地址都已定义，避免返回部分数据后才发现空洞。 */
        end_address = (uint32_t)address + quantity;
        for (i = 0U; i < quantity; i++)
        {
            if (!read_register((uint16_t)((uint32_t)address + i), &value))
                return exception_response(request, response, 2U);
        }
        /* 校验通过后再读取第二遍并编码，确保不会产生部分成功响应。 */
        response[0] = function;
        response[1] = (uint8_t)(quantity * 2U);
        for (i = 0U; i < quantity; i++)
        {
            (void)read_register((uint16_t)((uint32_t)address + i), &value);
            put_u16(&response[2U + i * 2U], value);
        }
        (void)end_address;
        return (uint8_t)(2U + quantity * 2U);
    }
    if (function == 6U)
    {
        /* FC06 成功时回显原始 5 字节 PDU，客户端据此确认写入。 */
        if (request_len != 5U) return exception_response(request, response, 3U);
        address = get_u16(&request[1]);
        value = get_u16(&request[3]);
        if (!write_register(address, value, &exception_code))
            return exception_response(request, response, exception_code);
        memcpy(response, request, 5U);
        return 5U;
    }
    return exception_response(request, response, 1U);
}

/* 把完整 Modbus TCP ADU 交给 LwIP 发送并立即触发输出。 */
static err_t send_modbus(struct tcp_pcb *pcb, const uint8_t *frame, uint16_t frame_len)
{
    err_t err = tcp_write(pcb, frame, frame_len, TCP_WRITE_FLAG_COPY);
    /* COPY 允许本地 response 栈缓冲在本函数返回后立即复用。 */
    if (err == ERR_OK) tcp_output(pcb);
    return err;
}

/* 消费已处理帧，并把缓冲区中紧随其后的字节移到缓冲区开头。 */
static void consume_frame(ModbusClient *client, uint16_t total)
{
    client->used = (uint16_t)(client->used - total);
    if (client->used != 0U) memmove(client->buffer, &client->buffer[total], client->used);
}

/*
 * LwIP raw TCP 接收回调。pbuf 可能只含帧的一部分，也可能包含多帧；
 * 本函数复制到持久缓存后，按 MBAP 长度循环提取完整 ADU。
 */
static err_t client_recv(void *arg, struct tcp_pcb *pcb, struct pbuf *p, err_t err)
{
    ModbusClient *client = (ModbusClient *)arg;
    uint8_t response[MBAP_MAX_ADU];
    uint16_t total;
    uint16_t mbap_len;
    uint16_t pdu_len;
    uint8_t response_pdu_len;

    if (p == NULL)
    {
        /* p == NULL 表示对端已正常关闭发送方向。 */
        tcp_close(pcb);
        if (client != NULL) { client->pcb = NULL; client->used = 0U; }
        return ERR_OK;
    }
    if (err != ERR_OK) { pbuf_free(p); return err; }
    /* 一次 TCP 回调可以带多个 pbuf；tot_len 是链表总字节数。 */
    if ((uint32_t)client->used + p->tot_len > sizeof(client->buffer))
    {
        /* 缓冲区只容纳两条最大 ADU；继续接收会造成越界，因此中止连接。 */
        pbuf_free(p);
        tcp_abort(pcb);
        client->pcb = NULL;
        client->used = 0U;
        return ERR_ABRT;
    }
    /* pbuf 由 LwIP 管理，复制完成后即可释放，并告知 TCP 栈已收取字节。 */
    pbuf_copy_partial(p, &client->buffer[client->used], p->tot_len, 0U);
    client->used = (uint16_t)(client->used + p->tot_len);
    tcp_recved(pcb, p->tot_len);
    pbuf_free(p);

    while (client->used >= MBAP_SIZE)
    {
        /* MBAP 的长度字段从 Unit ID 开始计数，不包含前 6 字节头部。 */
        mbap_len = get_u16(&client->buffer[4]);
        /* 协议号必须为 0；长度包含 Unit ID 与 PDU，合法范围 2..254。 */
        if (get_u16(&client->buffer[2]) != 0U || mbap_len < 2U || mbap_len > 254U)
        {
            tcp_abort(pcb);
            client->pcb = NULL;
            client->used = 0U;
            return ERR_ABRT;
        }
        total = (uint16_t)(6U + mbap_len);
        /* TCP 分段造成半帧时保留缓存，等下一次回调再继续解析。 */
        if (client->used < total) break;
        if (client->buffer[6] != ZHM22_UNIT_ID)
        {
            /* 其他 Unit ID 不属于本设备：丢弃该帧，不生成响应。 */
            consume_frame(client, total);
            continue;
        }
        pdu_len = (uint16_t)(mbap_len - 1U);
        /* 复制事务 ID、协议 ID、Unit ID；之后只需更新响应长度字段。 */
        memcpy(response, client->buffer, MBAP_SIZE);
        response_pdu_len = process_pdu(&client->buffer[7], pdu_len, &response[7]);
        if (response_pdu_len == 0U)
        {
            tcp_abort(pcb);
            client->pcb = NULL;
            client->used = 0U;
            return ERR_ABRT;
        }
        put_u16(&response[4], (uint16_t)(response_pdu_len + 1U));
        /* 事务号和 Unit ID 保持请求值；MBAP 长度按响应 PDU 重算。 */
        if (send_modbus(pcb, response, (uint16_t)(MBAP_SIZE + response_pdu_len)) != ERR_OK)
        {
            tcp_abort(pcb);
            client->pcb = NULL;
            client->used = 0U;
            return ERR_ABRT;
        }
        consume_frame(client, total);
    }
    return ERR_OK;
}

static void client_err(void *arg, err_t err)
{
    ModbusClient *client = (ModbusClient *)arg;
    (void)err;
    /* LwIP 报告连接异常后 PCB 已由协议栈释放，只清理应用状态。 */
    if (client != NULL) { client->pcb = NULL; client->used = 0U; }
}

/* 新连接回调：保存 PCB 并注册后续接收/错误回调。 */
static err_t client_accept(void *arg, struct tcp_pcb *pcb, err_t err)
{
    (void)arg;
    if (err != ERR_OK || pcb == NULL) return ERR_VAL;
    if (s_client.pcb != NULL)
    {
        /* 该学习固件只维护单个客户端上下文，第二条连接直接拒绝。 */
        tcp_abort(pcb);
        return ERR_ABRT;
    }
    s_client.pcb = pcb;
    s_client.used = 0U;
    tcp_arg(pcb, &s_client);
    tcp_recv(pcb, client_recv);
    tcp_err(pcb, client_err);
    return ERR_OK;
}

void ModbusTcp_Init(void)
{
    struct tcp_pcb *pcb;
    /* 上电默认值：输出电压 560.0 V，优先 A 路，自动模式。 */
    s_setting_regs[0] = 5600U;
    s_setting_regs[1] = 0U;
    s_setting_regs[2] = 0U;
    update_random_snapshot();
    /* Raw API 监听器无需 RTOS 线程，随主循环中的 LwIP 输入被驱动。 */
    pcb = tcp_new();
    if (pcb == NULL) { log_error("ZHM22: tcp_new failed\r\n"); return; }
    if (tcp_bind(pcb, IP_ADDR_ANY, MODBUS_TCP_PORT) != ERR_OK)
    {
        tcp_abort(pcb);
        log_error("ZHM22: bind port %u failed\r\n", (unsigned int)MODBUS_TCP_PORT);
        return;
    }
    pcb = tcp_listen(pcb);
    if (pcb == NULL) { log_error("ZHM22: listen failed\r\n"); return; }
    /* 开始监听；raw API 回调由 ethernetif_input()/LwIP 主循环驱动。 */
    tcp_accept(pcb, client_accept);
    log_info("ZHM22 Modbus TCP listening on port %u, Unit ID %u\r\n",
             (unsigned int)MODBUS_TCP_PORT, (unsigned int)ZHM22_UNIT_ID);
}

