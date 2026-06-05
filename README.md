# 全天候电源监控中心

基于 **LibreHardwareMonitor** 和 **psutil** 的 Windows 电源实时监控工具，提供 CPU/GPU/整机功耗曲线、断电检测日志、12 小时电池功率趋势和 **3 天历史统计**。

## 功能

- **实时功耗监控** — 60 秒滚动曲线，同时显示 CPU、GPU、整机功耗，每秒采集更新
- **电池状态检测** — 自动识别 AC 供电 / 电池放电 / 充电 / 混合供电状态，并绘制电池功率曲线
- **混合供电预警** — 当电源功率不足、电池辅助供电时自动提示
- **停电日志** — 自动记录断电开始时间、恢复时间及持续时间，数据持久化存储
- **3 天历史趋势** — 整机功耗历史曲线，每分钟持久化到 SQLite，保留 3 天
- **12 小时电池趋势** — 电池充放电功率历史曲线
- **自动数据清理** — 超过 3 天 / 12 小时的历史数据自动删除

## 界面预览

四个图表区（从上到下）：
1. **实时 60 秒功耗** — CPU + GPU + 整机总和，显示当前实时数值
2. **3 天 (72h) 历史统计** — 整机功耗长期趋势
3. **60 秒电池实时功率** — 电池充放电瞬时功率
4. **12 小时电池功率趋势** — 电池功率长期变化

右侧面板显示断电日志记录表格。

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
pip install psutil matplotlib
```

> `tkinter` 通常随 Python 自带，无需单独安装。

## 使用

1. 启动 **LibreHardwareMonitor**，在 **File** 菜单中开启 **Web Server**（默认 `http://localhost:8085`）
2. 运行监控程序：
   ```bash
   python power_monitor.py
   ```
3. 观察四个图表和右侧断电日志

## 数据存储

程序在同目录下自动创建 SQLite 数据库 `power_monitor.db`，包含三张表：

| 表名 | 说明 |
|------|------|
| `power_history` | 整机功耗历史（保留 **3 天**） |
| `battery_history` | 电池功率历史（保留 12 小时） |
| `outage_log` | 断电事件日志（永久保留） |

### 数据清理策略

- 整机功耗：超过 3 天（72 小时）自动删除
- 电池功率：超过 12 小时自动删除
- 断电日志：永久保留

## 技术细节

- **数据采集**：每秒通过 LibreHardwareMonitor HTTP API 获取传感器数据
- **持久化**：每分钟写入 SQLite，避免频繁 I/O
- **图表刷新**：每 2 秒更新 Matplotlib 图表，平衡性能与实时性
- **断电检测**：通过 `psutil.sensors_battery()` 的 `power_plugged` 状态变化判断

## License

MIT
