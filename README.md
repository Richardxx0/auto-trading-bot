# Auto-Trading Bot

基于多维度技术分析与动态风控的 Binance Futures（币安 USDT-M 永续合约）自动交易机器人，支持信号监控、评分决策、仓位替换、阶梯移动止盈止损以及实时 Web 监控仪表盘。

> 信号监听 → 市场状态分类 → 技术指标评分 → 动态风控与仓位替换 → 自动执行 → 阶梯移动止盈止损

---

## 核心特性

- **信号采集与去重**：支持 Web 信号源轮询与 Telegram 频道监听，内置信号时效检查与去重服务。
- **市场状态分类（Market Regime）**：结合 ADX 与 ATR 波动率自动区分趋势（TRENDING）、震荡（RANGING）和高波动（VOLATILE）行情，动态匹配市价/限价执行策略与仓位系数。
- **综合评分与仓位替换（V2.1.1）**：使用归一化评分系统（0–10）结合 `tanh` 映射、迟滞阈值（hysteresis）与盈利仓位保护机制，在达到持仓上限时择优替换弱势仓位。
- **阶梯移动止盈止损（Position Monitor）**：后台巡检持仓状态，按浮盈阶梯自动上移止损、支持 Runner 追涨模式与重启状态恢复。
- **实时 Web 监控面板（Dashboard）**：基于 Flask + SocketIO + Tailwind CSS + ECharts 构建，提供实时持仓、盈亏统计、资产曲线、信号追踪与日志流。
- **容器化部署**：提供 `Dockerfile` 与 `docker-compose.yml`，附带 `watchdog.py` 进程守护与 `replay_validator.py` 状态机回放校验工具。

---

## 快速开始

### 1. 环境要求

- Python 3.9+（推荐 Python 3.12+）
- Git

### 2. 安装

```bash
git clone https://github.com/Richardxx0/auto-trading-bot.git
cd auto-trading-bot
python -m venv venv
# Windows
venv\Scripts\activate
# Linux / macOS
source venv/bin/activate
pip install -r requirements.txt
```

### 3. 配置

```bash
cp .env.example .env
```

编辑 `.env` 文件并填入凭据与风控参数。常用配置项如下：

| 变量 | 说明 |
|------|------|
| `YSS_EMAIL` | yss-signal.com 登录邮箱 |
| `YSS_PASSWORD` | yss-signal.com 登录密码 |
| `BINANCE_API_KEY` | Binance Futures API Key |
| `BINANCE_SECRET_KEY` | Binance Futures API Secret |
| `BINANCE_TESTNET` | `true`=测试网（默认），`false`=实盘 / Demo |
| `LEVERAGE` | 杠杆倍数（默认 `10`） |
| `MAX_OPEN_POSITIONS` | 最大同时持仓数（默认 `9`） |
| `TRAILING_STOP_ACTIVATION_PCT` | 移动止损触发阈值（默认 `0.012` = 1.2%） |
| `TRAILING_STOP_DISTANCE_PCT` | 移动止损距离（默认 `0.002` = 0.2%） |
| `REGIME_MIN_CONFIRM_BARS` | 状态确认次数（测试=`1`，生产建议=`2+`） |
| `ENABLE_POSITION_REPLACEMENT` | 是否启用满仓择优替换（默认 `false`） |

### 4. 运行

```bash
# 直接运行主程序
python main.py

# 或使用看门狗同时守护主程序与仪表盘
python watchdog.py
```

使用 Docker Compose 运行：

```bash
docker compose up -d
```

### 5. 仪表盘 / Dashboard

实时监控面板采用 **Flask + SocketIO + Tailwind CSS + ECharts** 构建，支持深色/浅色主题切换。

**当前版本特性：**
- Glassmorphism 毛玻璃界面与深色/浅色主题一键切换
- 实时持仓列表（方向标识、保证金占用、浮动盈亏、平仓操作按钮）
- 等宽字体数字列（Roboto Mono），小数点纵向对齐
- 近一个月资产变化趋势图（每 5 分钟自动记录快照，`equity = totalWalletBalance + totalUnrealizedProfit`）
- ECharts 持仓结构饼图与开仓信号记录表
- 核心信号深度追踪：当日报警币种按符号聚合，展示首次推送价、当前标记价与报警次数
- SocketIO 实时日志流与 Binance 延迟心跳，每 5 秒自动刷新全盘数据
- 一键全额清仓及逐行平仓操作

```bash
# 启动仪表盘
python -m dashboard.app
```

访问 `http://127.0.0.1:5000/`。

---

## 交易流水线说明

`WebSignalListener` 定时轮询信号源并对比报警次数，发现增量后触发 `SignalHandler` 处理流水线：

```text
第1步: 收到信号 → 第2步: 检查信号类型(仅 LONG)
  → 第3步: 币种映射(如 CLO → CLOUSDT)
  → 第4步: 去重与时效检查
  → 第5步: 合约存在检查 → 第6步: 持仓检查(runner 仓位不影响新开)
  → 第7步: 获取余额 → 风控: 最大持仓数(runner 不计入，满仓可触发替换评估)
  → 第8步A: 市场状态分类(ADX + ATR)
  → 第8步A+: 状态确认(confirm >= min_confirm)
  → 第8步B: 技术分析与评分(EMA + RSI + ATR → 综合评分)
  → 第9步: 决策执行(市价/限价开仓)
  → 挂条件止损单并交由 PositionMonitor 持续跟踪
```

### 逐级加严

预警次数越高，入场门槛越严格：

| 次数 | 等级 | 效果 |
|------|------|------|
| 第 1 次 | 0 | 正常 |
| 第 2–5 次 | 1 | `confirm >= 3`，成交量 ×1.5 |
| 第 6–9 次 | 2 | `confirm >= 4`，成交量 ×2.0，拒绝 poor |
| 第 10 次+ | 3 | `confirm >= 5`，成交量 ×2.5，拒绝 poor |

---

## 阶梯移动止盈（Position Monitor）

后台持续巡检持仓，按利润阶梯动态锁定止损：

| 浮盈触发点 | 止损上移目标 | 备注 |
|---|---|---|
| +6% | 保本 +0.2%（`entry * 1.002`） | 确保不亏 |
| +10% | +4%（`entry * 1.04`） | 锁定部分利润 |
| +15% | +10%，取消固定止盈单 | 进入追涨模式 |
| +20% | +20%，标记 `runner=True` | Runner 模式：不计入上限、不阻止同币再开 |

---

## 仓位清理保护机制

系统包含双重状态核对与自动清理逻辑，但均受仓位价值保护：

| 触发条件 | 行为 | 保护条件 |
|---|---|---|
| 交易所查不到该持仓 | `_pre_signal_cleanup()` 清理 | **仓位价值 >= 0.1 USDT 则跳过** |
| 入场价偏差 > 0.5% | PositionMonitor 双重防线核对 | **仓位价值 >= 0.1 USDT 则跳过** |
| 交易所无此持仓 | PositionMonitor 双重防线清理 | **仓位价值 >= 0.1 USDT 则跳过** |

---

## 风控与技术指标

### 风控规则

| 规则 | 说明 |
|------|------|
| 最大持仓 | 默认 9 个（Runner 仓位不计入） |
| 保证金上限 | 每笔最多占用可用余额的 10% |
| 止损 | 入场价下方 2%（支持 ATR 自适应） |
| 成交量过滤 | 当前量低于 MA20 时按评分权重降权或跳过 |
| 连续亏损熔断 | 连亏 3 次暂停 4 小时 |
| 每日亏损上限 | 当日亏损超 3% 停止当日交易 |

### 市场状态分类

| 状态 | 条件 | 执行与风控策略 |
|------|------|------|
| `TRENDING` | `ADX > 25` | 允许市价单 |
| `RANGING` | `ADX <= 25` | 强制限价单（下方 0.5%） |
| `VOLATILE` | `ATR 比值 > 1.5` | 仓位减半（×0.5） |

### 技术指标

| 指标 | 周期 | 用途 |
|------|------|------|
| EMA 20 / 50 | 4h | 趋势方向判断 |
| RSI 14 | 1h | 超买超卖判断（超卖 < 35，超买 > 55） |
| ATR 14 | 4h | 波动衡量与动态止损 |
| ADX | 4h | 趋势强度确认（阈值 25） |

---

## 项目结构

```text
auto-trading-bot/
├── main.py                # 主程序入口
├── watchdog.py            # 主程序与仪表盘进程守护
├── proxy.py               # Binance API HTTP CONNECT 代理
├── replay_validator.py    # 交易路径与状态一致性回放校验器
├── run_scorer.py          # 独立信号评分命令行工具
├── config/                # 配置加载与默认参数
├── core/                  # 交易所服务抽象层
├── src/                   # 信号解析、技术分析、评分、风控、仓位监控与替换
└── dashboard/             # Flask + SocketIO 实时监控面板与存储层
```

---

## 安全建议与免责声明

- 建议先在 Binance 测试网（`BINANCE_TESTNET=true`）或 Demo 环境充分验证策略逻辑。
- API Key 仅开启合约交易权限，切勿开启提币权限，并绑定 IP 白名单。
- 切勿将 `.env` 或包含真实密钥的脚本提交到版本库。
- 本项目仅供学习与研究交流使用，不构成任何投资建议；加密货币合约交易具有高风险，请自行承担实盘风险。

## License

本项目基于 [MIT License](LICENSE) 开源。
