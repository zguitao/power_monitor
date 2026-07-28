import tkinter as tk
from tkinter import messagebox, ttk
import time
import json
import urllib.request
import psutil
import sqlite3
import os
from datetime import datetime, timedelta
from collections import deque
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

# 设置中文字体
plt.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'Arial Unicode MS']
plt.rcParams['axes.unicode_minus'] = False


class PowerMonitorApp:
    def __init__(self, root):
        self.root = root
        self.root.title("全天候电源监控中心 (12小时深度休眠监控版)")
        self.root.geometry("1400x850")

        # 数据库路径
        self.db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'power_monitor.db')
        self.init_database()

        # --- 内存队列初始化 ---
        # 60秒实时队列 (每秒采集)
        self.time_60s = deque(maxlen=60)
        self.total_60s = deque(maxlen=60)
        self.cpu_60s = deque(maxlen=60)
        self.gpu_60s = deque(maxlen=60)
        self.batt_signed_60s = deque(maxlen=60)

        # 12小时电池历史 (每60秒存一条 → 720条)
        self.time_12h_batt = deque(maxlen=720)
        self.batt_signed_12h = deque(maxlen=720)

        # 3天(72小时)整机功耗历史 (每60秒存一条 → 4320条)
        self.time_3d = deque(maxlen=4320)
        self.total_3d = deque(maxlen=4320)

        self.last_plugged_state = None
        self.outage_start_time = None
        self.outage_pre_powers = []
        self.last_valid_ac_powers = deque(maxlen=3)
        self.last_db_save_time = 0
        self.current_outage_item = None
        self._chart_update_counter = 0  # 图表刷新节流计数器

        self.setup_ui()
        self.load_historical_data()
        self.update_data()

    # ==================== 数据库 ====================

    def init_database(self):
        self.conn = sqlite3.connect(self.db_path)
        self.cursor = self.conn.cursor()
        # 整机功耗表 (保留3天)
        self.cursor.execute('''CREATE TABLE IF NOT EXISTS power_history (timestamp DATETIME, total_w REAL)''')
        # 断电日志表
        self.cursor.execute('''CREATE TABLE IF NOT EXISTS outage_log (
            start_time DATETIME,
            end_time DATETIME,
            duration_sec REAL,
            pre_outage_powers TEXT
        )''')
        outage_columns = {column[1] for column in self.cursor.execute("PRAGMA table_info(outage_log)")}
        if "pre_outage_powers" not in outage_columns:
            self.cursor.execute("ALTER TABLE outage_log ADD COLUMN pre_outage_powers TEXT")
        # 电池功率表 (保留12小时)
        self.cursor.execute('''CREATE TABLE IF NOT EXISTS battery_history (timestamp DATETIME, batt_w REAL)''')
        self.conn.commit()

    # ==================== UI 搭建 ====================

    def setup_ui(self):
        self._setup_right_panel()
        self._setup_left_panel()

    def _setup_right_panel(self):
        """右侧：断电记录表格"""
        right_frame = tk.Frame(self.root, width=460, bg="#F3F3F3")
        right_frame.pack(side=tk.RIGHT, fill=tk.Y, padx=10, pady=10)
        right_frame.pack_propagate(False)

        log_header = tk.Frame(right_frame, bg="#F3F3F3")
        log_header.pack(side=tk.TOP, fill=tk.X, pady=(10, 10), padx=5)
        log_label = tk.Label(log_header, text="⚡ 电源断电记录", font=("微软雅黑", 12, "bold"), bg="#F3F3F3")
        log_label.pack(side=tk.LEFT)
        clear_button = ttk.Button(log_header, text="清除记录", command=self.clear_outage_records)
        clear_button.pack(side=tk.RIGHT)

        style = ttk.Style()
        style.configure("Treeview.Heading", font=("微软雅黑", 10, "bold"))
        style.configure("Treeview", font=("Consolas", 10), rowheight=25)

        columns = ("start", "end", "duration", "pre_powers")
        self.tree = ttk.Treeview(right_frame, columns=columns, show="headings", height=25)
        self.tree.heading("start", text="断电时间")
        self.tree.heading("end", text="恢复时间")
        self.tree.heading("duration", text="时长(秒)")
        self.tree.heading("pre_powers", text="断电前 3 次功耗(W)")
        self.tree.column("start", width=105, anchor="center")
        self.tree.column("end", width=105, anchor="center")
        self.tree.column("duration", width=65, anchor="center")
        self.tree.column("pre_powers", width=150, anchor="center")

        tree_scroll = ttk.Scrollbar(right_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(5, 0), pady=(0, 10))
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 5), pady=(0, 10))

    def clear_outage_records(self):
        """确认后清空已保存的断电记录和表格显示。"""
        confirmed = messagebox.askyesno(
            "确认清除",
            "这将永久删除所有已保存的断电记录，且无法恢复。是否继续？",
            parent=self.root,
        )
        if not confirmed:
            return

        try:
            self.cursor.execute("DELETE FROM outage_log")
            self.conn.commit()
        except sqlite3.Error as e:
            self.conn.rollback()
            messagebox.showerror("清除失败", f"无法清除断电记录：{e}", parent=self.root)
            return

        for item in self.tree.get_children():
            self.tree.delete(item)

        # 保留正在进行的断电开始时间；供电恢复时会将它记录为清除后的新事件。
        self.current_outage_item = None
        messagebox.showinfo("清除完成", "已清空所有已保存的断电记录。", parent=self.root)

    @staticmethod
    def format_pre_outage_powers(powers):
        """将断电前的功耗采样格式化为表格单元格文本。"""
        if not powers:
            return "无有效数据"
        return " / ".join(f"{power:.1f}" for power in powers)

    @staticmethod
    def parse_pre_outage_powers(value):
        """兼容读取旧日志和新的 JSON 功耗快照。"""
        if not value:
            return []
        try:
            powers = json.loads(value)
            return [float(power) for power in powers]
        except (TypeError, ValueError, json.JSONDecodeError):
            return []

    def _setup_left_panel(self):
        """左侧：信息栏 + 4张图表"""
        left_frame = tk.Frame(self.root)
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 顶部信息栏
        info_frame = tk.Frame(left_frame)
        info_frame.pack(side=tk.TOP, fill=tk.X, pady=(10, 0))
        self.source_label = tk.Label(info_frame, text="检测中...", font=("微软雅黑", 14))
        self.source_label.pack(side=tk.LEFT, padx=20)
        self.current_w_label = tk.Label(info_frame, text="-- W", font=("微软雅黑", 18, "bold"), fg="#0078D7")
        self.current_w_label.pack(side=tk.RIGHT, padx=30)

        # 分隔线
        tk.Frame(left_frame, height=2, bd=1, relief="sunken").pack(side=tk.TOP, fill=tk.X, pady=10, padx=10)

        # 可滚动画布区
        canvas_frame = tk.Frame(left_frame)
        canvas_frame.pack(side=tk.BOTTOM, fill=tk.BOTH, expand=True)
        self.main_canvas = tk.Canvas(canvas_frame, highlightthickness=0)
        self.main_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar = tk.Scrollbar(canvas_frame, orient="vertical", command=self.main_canvas.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.main_canvas.configure(yscrollcommand=scrollbar.set)
        self.scrollable_frame = tk.Frame(self.main_canvas)
        self.main_canvas.create_window((0, 0), window=self.scrollable_frame, anchor="nw")
        self.scrollable_frame.bind("<Configure>", lambda e: self.main_canvas.configure(scrollregion=self.main_canvas.bbox("all")))
        self.root.bind_all("<MouseWheel>", lambda e: self.main_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))

        # 4 张子图
        self.fig, (self.ax1, self.ax2, self.ax3, self.ax4) = plt.subplots(4, 1, figsize=(9, 12))
        self.fig.tight_layout(pad=4.5)

        self.line_total_60s, = self.ax1.plot([], [], color='#0078D7', linewidth=2, label="核心总和")
        self.line_cpu_60s, = self.ax1.plot([], [], color='#D83B01', linewidth=1.5, label="CPU")
        self.line_gpu_60s, = self.ax1.plot([], [], color='#107C10', linewidth=1.5, label="GPU")
        self.ax1.set_title("实时 60 秒功耗 (W)", fontsize=10, fontweight='bold')
        self.ax1.legend(loc="upper left", fontsize=8)

        self.line_3d, = self.ax2.plot([], [], color='#0078D7', linewidth=1.2)
        self.ax2.set_title("3 天 (72小时) 核心功耗历史", fontsize=10, fontweight='bold')

        self.line_batt_60s, = self.ax3.plot([], [], color='#800080', linewidth=2)
        self.ax3.axhline(0, color='red', linewidth=0.8, linestyle='--')
        self.ax3.set_title("60 秒电池实时功率", fontsize=10, fontweight='bold')

        self.line_12h_batt, = self.ax4.plot([], [], color='#742774', linewidth=1.5)
        self.ax4.axhline(0, color='red', linewidth=0.8, linestyle='--')
        self.ax4.set_title("12 小时电池功率趋势", fontsize=10, fontweight='bold')

        for ax in [self.ax1, self.ax2, self.ax3, self.ax4]:
            ax.grid(True, linestyle=':', alpha=0.6)
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%H:%M'))

        self.canvas_plot = FigureCanvasTkAgg(self.fig, master=self.scrollable_frame)
        self.canvas_plot.get_tk_widget().pack(fill=tk.BOTH, expand=True)

    # ==================== 数据加载 ====================

    def load_historical_data(self):
        """从数据库恢复历史数据到内存队列"""
        now = datetime.now()

        # 1. 加载 3 天整机功耗
        cutoff_3d = now - timedelta(hours=72)
        try:
            self.cursor.execute(
                "SELECT timestamp, total_w FROM power_history WHERE timestamp >= ? ORDER BY timestamp ASC",
                (cutoff_3d.strftime('%Y-%m-%d %H:%M:%S'),)
            )
            for row in self.cursor.fetchall():
                self.time_3d.append(datetime.strptime(row[0], '%Y-%m-%d %H:%M:%S'))
                self.total_3d.append(row[1])
        except Exception as e:
            print(f"[错误] 加载整机功耗历史失败: {e}")

        # 2. 加载 12 小时电池功耗
        cutoff_12h = now - timedelta(hours=12)
        try:
            self.cursor.execute(
                "SELECT timestamp, batt_w FROM battery_history WHERE timestamp >= ? ORDER BY timestamp ASC",
                (cutoff_12h.strftime('%Y-%m-%d %H:%M:%S'),)
            )
            for row in self.cursor.fetchall():
                self.time_12h_batt.append(datetime.strptime(row[0], '%Y-%m-%d %H:%M:%S'))
                self.batt_signed_12h.append(row[1])
        except Exception as e:
            print(f"[错误] 加载电池历史失败: {e}")

        # 3. 加载断电记录表
        try:
            self.cursor.execute(
                "SELECT start_time, end_time, duration_sec, pre_outage_powers "
                "FROM outage_log ORDER BY start_time ASC"
            )
            for out in self.cursor.fetchall():
                st_str = out[0][5:] if out[0] and len(out[0]) > 10 else (out[0] or "")
                et_str = out[1][5:] if out[1] and len(out[1]) > 10 else (out[1] or "")
                dur_str = f"{out[2]:.1f}" if out[2] is not None else ""
                powers_str = self.format_pre_outage_powers(self.parse_pre_outage_powers(out[3]))
                self.tree.insert('', 0, values=(st_str, et_str, dur_str, powers_str))
        except Exception as e:
            print(f"[错误] 加载断电记录失败: {e}")

    # ==================== LHM 数据获取 ====================

    def fetch_lhm_data(self, node, results):
        """递归解析 LibreHardwareMonitor JSON 数据"""
        text = node.get("Text", "")
        value_str = node.get("Value", "")
        sensor_id = node.get("SensorId", "")
        if isinstance(value_str, str) and " W" in value_str:
            try:
                val = float(value_str.replace(" W", "").replace(",", "."))
                is_cpu_power = sensor_id.startswith(("/amdcpu/", "/intelcpu/", "/cpu/")) and "/power/" in sensor_id
                is_gpu_power = sensor_id.startswith("/gpu") and "/power/" in sensor_id
                if is_cpu_power and text in ("Package", "CPU Package"):
                    results["cpu"] = val
                    results["power_data_available"] = True
                elif is_gpu_power and text == "GPU Package":
                    results["gpu"] = val
                    results["power_data_available"] = True
                if "Discharge Rate" in text:
                    results["battery_signed"] = abs(val)
                elif "Charge Rate" in text and "Discharge" not in text:
                    results["battery_signed"] = -abs(val)
                elif "Charge/Discharge Rate" in text:
                    results["battery_signed"] = val
            except ValueError:
                pass  # 数值转换失败，跳过即可
        for child in node.get("Children", []):
            self.fetch_lhm_data(child, results)

    def get_real_power(self):
        """获取实时功耗数据"""
        batt = psutil.sensors_battery()
        is_plugged = batt.power_plugged if batt else True
        res = {"cpu": 0.0, "gpu": 0.0, "battery_signed": 0.0, "power_data_available": False}
        try:
            with urllib.request.urlopen("http://localhost:8085/data.json", timeout=1) as f:
                self.fetch_lhm_data(json.loads(f.read().decode()), res)
        except Exception as e:
            print(f"[警告] LHM 数据获取失败: {e}")

        b_w = res["battery_signed"]
        if not is_plugged:
            mode, col, total = "🔴 纯电池供电", "#E81123", (b_w if b_w > 0 else 0)
        else:
            total = res["cpu"] + res["gpu"]
            if b_w > 0.5:
                mode, col = "⚠️ 混合供电 (电池辅助)", "#FF8C00"
            elif b_w < -0.5:
                mode, col = "🔌 正在充电", "#107C10"
            else:
                mode, col = "🔌 已充满/AC模式", "#107C10"
        return is_plugged, mode, col, res["cpu"], res["gpu"], b_w, total, res["power_data_available"]

    # ==================== 主循环 ====================

    def update_data(self):
        """每秒执行：采集数据 → 断电检测 → 持久化 → 更新图表"""
        now = datetime.now()
        isp, mode, col, cpw, gpw, bw, tw, power_data_available = self.get_real_power()

        # 仅保留交流供电时由 LHM 成功读取到的最近三次核心功耗，
        # 这样电池模式或 LHM 请求失败不会覆盖断电前的有效采样。
        if isp and power_data_available and tw > 0:
            self.last_valid_ac_powers.append(tw)

        # ---- 断电 / 恢复检测 ----
        if self.last_plugged_state is True and isp is False:
            self.outage_start_time = now
            self.outage_pre_powers = list(self.last_valid_ac_powers)
            self.current_outage_item = self.tree.insert(
                '', 0,
                values=(now.strftime('%m-%d %H:%M:%S'), "停电中...", "计算中",
                        self.format_pre_outage_powers(self.outage_pre_powers))
            )
        elif self.last_plugged_state is False and isp is True:
            if self.outage_start_time:
                dur = (now - self.outage_start_time).total_seconds()
                self.cursor.execute(
                    "INSERT INTO outage_log (start_time, end_time, duration_sec, pre_outage_powers) "
                    "VALUES (?, ?, ?, ?)",
                    (self.outage_start_time.strftime('%Y-%m-%d %H:%M:%S'),
                     now.strftime('%Y-%m-%d %H:%M:%S'), dur,
                     json.dumps(self.outage_pre_powers))
                )
                self.conn.commit()
                if self.current_outage_item:
                    self.tree.item(
                        self.current_outage_item,
                        values=(self.outage_start_time.strftime('%m-%d %H:%M:%S'),
                                now.strftime('%m-%d %H:%M:%S'), f"{dur:.1f}",
                                self.format_pre_outage_powers(self.outage_pre_powers))
                    )
                else:
                    self.tree.insert(
                        '', 0,
                        values=(self.outage_start_time.strftime('%m-%d %H:%M:%S'),
                                now.strftime('%m-%d %H:%M:%S'), f"{dur:.1f}",
                                self.format_pre_outage_powers(self.outage_pre_powers))
                    )
                self.outage_start_time = None
                self.outage_pre_powers = []
                self.current_outage_item = None
        self.last_plugged_state = isp

        # ---- 顶部信息栏 ----
        self.source_label.config(text=mode, fg=col)
        self.current_w_label.config(text=f"核心总功耗: {tw:.1f} W")

        # ---- 图表标题动态数值 ----
        self.ax1.set_title(
            f"实时 60 秒核心功耗 (W)   [ 合计: {tw:.1f}W | CPU: {cpw:.1f}W | GPU: {gpw:.1f}W ]",
            fontsize=10, fontweight='bold'
        )
        self.ax2.set_title(
            f"3 天 (72小时) 核心功耗历史   [ 当前: {tw:.1f}W ]",
            fontsize=10, fontweight='bold'
        )
        self.ax3.set_title(
            f"60 秒电池实时功率 (W)   [ 当前: {bw:.1f}W ]",
            fontsize=10, fontweight='bold'
        )
        self.ax4.set_title(
            f"12 小时电池功率趋势   [ 当前: {bw:.1f}W ]",
            fontsize=10, fontweight='bold'
        )

        # ---- 入内存队列 ----
        self.time_60s.append(now)
        self.total_60s.append(tw)
        self.cpu_60s.append(cpw)
        self.gpu_60s.append(gpw)
        self.batt_signed_60s.append(bw)

        # ---- 数据库持久化 (每 60 秒) ----
        if now.timestamp() - self.last_db_save_time >= 60:
            # 整机功耗 (保留3天)
            self.time_3d.append(now)
            self.total_3d.append(tw)
            self.cursor.execute(
                "INSERT INTO power_history VALUES (?, ?)",
                (now.strftime('%Y-%m-%d %H:%M:%S'), tw)
            )
            self.cursor.execute(
                "DELETE FROM power_history WHERE timestamp < ?",
                ((now - timedelta(hours=72)).strftime('%Y-%m-%d %H:%M:%S'),)
            )

            # 电池功耗 (保留12小时)
            self.time_12h_batt.append(now)
            self.batt_signed_12h.append(bw)
            self.cursor.execute(
                "INSERT INTO battery_history VALUES (?, ?)",
                (now.strftime('%Y-%m-%d %H:%M:%S'), bw)
            )
            self.cursor.execute(
                "DELETE FROM battery_history WHERE timestamp < ?",
                ((now - timedelta(hours=12)).strftime('%Y-%m-%d %H:%M:%S'),)
            )

            self.conn.commit()
            self.last_db_save_time = now.timestamp()

        # ---- 图表刷新 (节流：每 2 秒) ----
        self._chart_update_counter += 1
        if self._chart_update_counter % 2 == 0:
            self._update_charts()

        self.root.after(1000, self.update_data)

    # ==================== 图表绘制 ====================

    def _update_charts(self):
        """更新所有 Matplotlib 图表"""
        now = datetime.now()

        def set_xlim(ax, q, pad_sec=1):
            if len(q) > 1:
                ax.set_xlim(q[0], q[-1])
            else:
                ax.set_xlim(now - timedelta(seconds=pad_sec), now + timedelta(seconds=pad_sec))

        # ---- 图表1: 60秒实时 ----
        if self.time_60s:
            self.line_total_60s.set_data(list(self.time_60s), list(self.total_60s))
            self.line_cpu_60s.set_data(list(self.time_60s), list(self.cpu_60s))
            self.line_gpu_60s.set_data(list(self.time_60s), list(self.gpu_60s))
            set_xlim(self.ax1, self.time_60s)
            self.ax1.set_ylim(0, max(max(self.total_60s), 10) * 1.2)

            self.line_batt_60s.set_data(list(self.time_60s), list(self.batt_signed_60s))
            set_xlim(self.ax3, self.time_60s)
            self.ax3.set_ylim(
                min(min(self.batt_signed_60s), -5) * 1.2,
                max(max(self.batt_signed_60s), 5) * 1.2
            )

        # ---- 图表4: 12小时电池 ----
        if self.time_12h_batt:
            self.line_12h_batt.set_data(list(self.time_12h_batt), list(self.batt_signed_12h))
            if len(self.time_12h_batt) > 1:
                self.ax4.set_xlim(self.time_12h_batt[0], self.time_12h_batt[-1])
            self.ax4.set_ylim(
                min(min(self.batt_signed_12h), -5) * 1.2,
                max(max(self.batt_signed_12h), 5) * 1.2
            )

        # ---- 图表2: 3天整机功耗 ----
        if self.time_3d:
            self.line_3d.set_data(list(self.time_3d), list(self.total_3d))
            if len(self.time_3d) > 1:
                self.ax2.set_xlim(self.time_3d[0], self.time_3d[-1])
            else:
                self.ax2.set_xlim(now - timedelta(minutes=1), now + timedelta(minutes=1))
            self.ax2.set_ylim(0, max(max(self.total_3d), 10) * 1.2)

        self.canvas_plot.draw_idle()


if __name__ == "__main__":
    root = tk.Tk()
    app = PowerMonitorApp(root)
    root.mainloop()
