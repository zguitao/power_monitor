# 全天候电源监控中心

基于 **LibreHardwareMonitor** 和 **psutil** 的 Windows 电源实时监控工具，提供 CPU/GPU/整机功耗曲线、断电检测日志、12 小时电池功率趋势和 24 小时历史统计。

## 功能

- **实时功耗监控** — 60 秒滚动曲线，同时显示 CPU、GPU、整机功耗
- **电池状态检测** — 自动识别 AC 供电 / 电池放电 / 充电状态，并绘制电池功率曲线
- **停电日志** — 自动记录断电开始时间、恢复时间及持续时间，数据持久化存储
- **24 小时趋势** — 整机功耗历史曲线，每分钟持久化到 SQLite
- **12 小时电池趋势** — 电池充放电功率历史曲线
- **自动数据清理** — 超过 24 小时 / 12 小时的历史数据自动删除

## 环境要求

- Windows 操作系统
- Python 3.8+
- [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor)（需开启 Web 服务器，默认端口 8085）

## 安装

```bash
# 克隆仓库
git clone https://github.com/zguitao/power_monitor.git
cd power_monitor

# 安装 Python 依赖
pip install tkinter psutil matplotlib
```

## 使用

1. 启动 **LibreHardwareMonitor**，在 **File** 菜单中开启 **Web Server**（默认 `http://localhost:8085`）
2. 运行监控程序：
   ```bash
   python power_monitor.py
   ```
3. 界面包含四个图表区（从上到下）：
   - 实时 60 秒功耗（CPU + GPU + 整机）
   - 24 小时历史统计
   - 60 秒电池实时功率
   - 12 小时电池功率趋势
4. 右侧面板显示断电日志记录

## 数据存储

程序在同目录下自动创建 SQLite 数据库 `power_monitor.db`，包含三张表：

| 表名 | 说明 |
|------|------|
| `power_history` | 整机功耗历史（保留 24 小时） |
| `battery_history` | 电池功率历史（保留 12 小时） |
| `outage_log` | 断电事件日志（永久保留） |

## 数据库迁移

如果已有旧版数据库文件（`ping_history.db`），可直接删除，程序会自动创建新表。

## License

MIT
