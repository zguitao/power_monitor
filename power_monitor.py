import tkinter as tk
from tkinter import ttk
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
        self.root.geometry("1300x850") 
        
        # 数据库路径
        self.db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'power_monitor.db')
        self.init_database()
        
        # 队列初始化
        self.time_60s = deque(maxlen=60)
        self.total_60s = deque(maxlen=60)
        self.cpu_60s = deque(maxlen=60)
        self.gpu_60s = deque(maxlen=60)
        self.batt_signed_60s = deque(maxlen=60) 
        
        # 12小时电池历史 (持久化，12小时 = 43200秒)
        self.time_12h_batt = deque(maxlen=43200)
        self.batt_signed_12h = deque(maxlen=43200)
        
        # 24小时历史 (数据库持久化)
        self.time_24h = deque(maxlen=1440) 
        self.total_24h = deque(maxlen=1440)
        
        self.last_plugged_state = None
        self.outage_start_time = None
        self.last_db_save_time = 0
        self.current_outage_item = None
        
        self.setup_ui()
        self.load_historical_data()
        self.update_data()
        
    def init_database(self):
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.cursor = self.conn.cursor()
        # 整机功耗表
        self.cursor.execute('''CREATE TABLE IF NOT EXISTS power_history (timestamp DATETIME, total_w REAL)''')
        # 断电日志表
        self.cursor.execute('''CREATE TABLE IF NOT EXISTS outage_log (start_time DATETIME, end_time DATETIME, duration_sec REAL)''')
        # 电池功率表 (用于 12 小时曲线持久化)
        self.cursor.execute('''CREATE TABLE IF NOT EXISTS battery_history (timestamp DATETIME, batt_w REAL)''')
        self.conn.commit()

    def setup_ui(self):
        # 右侧表格日志区
        right_frame = tk.Frame(self.root, width=380, bg="#F3F3F3")
        right_frame.pack(side=tk.RIGHT, fill=tk.Y, padx=10, pady=10)
        right_frame.pack_propagate(False) 
        
        log_label = tk.Label(right_frame, text="⚡ 电源断电记录", font=("微软雅黑", 12, "bold"), bg="#F3F3F3")
        log_label.pack(side=tk.TOP, pady=(10, 10), anchor='w')

        style = ttk.Style()
        style.configure("Treeview.Heading", font=("微软雅黑", 10, "bold"))
        style.configure("Treeview", font=("Consolas", 10), rowheight=25)

        columns = ("start", "end", "duration")
        self.tree = ttk.Treeview(right_frame, columns=columns, show="headings", height=25)
        self.tree.heading("start", text="断电时间")
        self.tree.heading("end", text="恢复时间")
        self.tree.heading("duration", text="时长(秒)")
        self.tree.column("start", width=125, anchor="center")
        self.tree.column("end", width=125, anchor="center")
        self.tree.column("duration", width=80, anchor="center")

        tree_scroll = ttk.Scrollbar(right_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(5, 0), pady=(0, 10))
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 5), pady=(0, 10))
        
        # 左侧容器
        left_frame = tk.Frame(self.root)
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        info_frame = tk.Frame(left_frame)
        info_frame.pack(side=tk.TOP, fill=tk.X, pady=(10, 0))
        self.source_label = tk.Label(info_frame, text="检测中...", font=("微软雅黑", 14))
        self.source_label.pack(side=tk.LEFT, padx=20)
        self.current_w_label = tk.Label(info_frame, text="-- W", font=("微软雅黑", 18, "bold"), fg="#0078D7")
        self.current_w_label.pack(side=tk.RIGHT, padx=30)
        
        tk.Frame(left_frame, height=2, bd=1, relief="sunken").pack(side=tk.TOP, fill=tk.X, pady=10, padx=10)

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
        self.root.bind_all("<MouseWheel>", lambda e: self.main_canvas.yview_scroll(int(-1*(e.delta/120)), "units"))

        self.fig, (self.ax1, self.ax2, self.ax3, self.ax4) = plt.subplots(4, 1, figsize=(9, 12))
        self.fig.tight_layout(pad=4.5)
        
        self.line_total_60s, = self.ax1.plot([], [], color='#0078D7', linewidth=2, label="整机总和")
        self.line_cpu_60s, = self.ax1.plot([], [], color='#D83B01', linewidth=1.5, label="CPU")
        self.line_gpu_60s, = self.ax1.plot([], [], color='#107C10', linewidth=1.5, label="GPU")
        self.ax1.set_title("实时 60 秒功耗 (W)", fontsize=10, fontweight='bold')
        self.ax1.legend(loc="upper left", fontsize=8)

        self.line_24h, = self.ax2.plot([], [], color='#0078D7', linewidth=1.2)
        self.ax2.set_title("24 小时历史统计", fontsize=10, fontweight='bold')
        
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

    def load_historical_data(self):
        # 1. 加载 24 小时整机功耗
        cutoff_24h = datetime.now() - timedelta(hours=24)
        try:
            self.cursor.execute("SELECT timestamp, total_w FROM power_history WHERE timestamp >= ? ORDER BY timestamp ASC", (cutoff_24h.strftime('%Y-%m-%d %H:%M:%S'),))
            for row in self.cursor.fetchall():
                self.time_24h.append(datetime.strptime(row[0], '%Y-%m-%d %H:%M:%S'))
                self.total_24h.append(row[1])
        except: pass

        # 2. 加载 12 小时电池功耗
        cutoff_12h = datetime.now() - timedelta(hours=12)
        try:
            self.cursor.execute("SELECT timestamp, batt_w FROM battery_history WHERE timestamp >= ? ORDER BY timestamp ASC", (cutoff_12h.strftime('%Y-%m-%d %H:%M:%S'),))
            for row in self.cursor.fetchall():
                self.time_12h_batt.append(datetime.strptime(row[0], '%Y-%m-%d %H:%M:%S'))
                self.batt_signed_12h.append(row[1])
        except: pass
        
        # 3. 加载表格记录
        self.cursor.execute("SELECT start_time, end_time, duration_sec FROM outage_log ORDER BY start_time ASC")
        for out in self.cursor.fetchall():
            st_str = out[0][5:] if len(out[0]) > 10 else out[0]
            et_str = out[1][5:] if out[1] and len(out[1]) > 10 else out[1]
            self.tree.insert('', 0, values=(st_str, et_str, f"{out[2]:.1f}"))

    def fetch_lhm_data(self, node, results):
        text = node.get("Text", "")
        value_str = node.get("Value", "")
        if isinstance(value_str, str) and " W" in value_str:
            try:
                val = float(value_str.replace(" W", "").replace(",", "."))
                if text == "Package": results["cpu"] = val
                elif text == "GPU Package": results["gpu"] = val
                if "Discharge Rate" in text: results["battery_signed"] = abs(val)
                elif "Charge Rate" in text and "Discharge" not in text: results["battery_signed"] = -abs(val)
                elif "Charge/Discharge Rate" in text: results["battery_signed"] = val 
            except: pass
        for child in node.get("Children", []): self.fetch_lhm_data(child, results)

    def get_real_power(self):
        batt = psutil.sensors_battery()
        is_plugged = batt.power_plugged if batt else True
        res = {"cpu": 0.0, "gpu": 0.0, "battery_signed": 0.0}
        try:
            with urllib.request.urlopen("http://localhost:8085/data.json", timeout=1) as f:
                self.fetch_lhm_data(json.loads(f.read().decode()), res)
        except: pass
        b_w = res["battery_signed"]
        if not is_plugged:
            mode, col, total = "🔴 纯电池供电", "#E81123", (b_w if b_w > 0 else 0)
        else:
            total = res["cpu"] + res["gpu"]
            if b_w > 0.5: mode, col = "⚠️ 混合供电 (电池辅助)", "#FF8C00"
            elif b_w < -0.5: mode, col = "🔌 正在充电", "#107C10"
            else: mode, col = "🔌 已充满/AC模式", "#107C10"
        return is_plugged, mode, col, res["cpu"], res["gpu"], b_w, total

    def update_data(self):
        now = datetime.now()
        isp, mode, col, cpw, gpw, bw, tw = self.get_real_power()
        
        # 表格断电逻辑
        if self.last_plugged_state is True and isp is False:
            self.outage_start_time = now
            self.current_outage_item = self.tree.insert('', 0, values=(now.strftime('%m-%d %H:%M:%S'), "停电中...", "计算中"))
        elif self.last_plugged_state is False and isp is True:
            if self.outage_start_time:
                dur = (now - self.outage_start_time).total_seconds()
                self.cursor.execute("INSERT INTO outage_log VALUES (?, ?, ?)", (self.outage_start_time.strftime('%Y-%m-%d %H:%M:%S'), now.strftime('%Y-%m-%d %H:%M:%S'), dur))
                self.conn.commit()
                if self.current_outage_item:
                    self.tree.item(self.current_outage_item, values=(self.outage_start_time.strftime('%m-%d %H:%M:%S'), now.strftime('%m-%d %H:%M:%S'), f"{dur:.1f}"))
                self.outage_start_time = None
        self.last_plugged_state = isp

        self.source_label.config(text=mode, fg=col)
        self.current_w_label.config(text=f"核心总功耗: {tw:.1f} W")
        
        # 更新标题数值
        self.ax1.set_title(f"实时 60 秒功耗 (W)   [ 总计: {tw:.1f}W | CPU: {cpw:.1f}W | GPU: {gpw:.1f}W ]", fontsize=10, fontweight='bold')
        self.ax2.set_title(f"24 小时历史统计 (持久化)   [ 当前: {tw:.1f}W ]", fontsize=10, fontweight='bold')
        self.ax3.set_title(f"60 秒电池实时功率 (W)   [ 当前: {bw:.1f}W ]", fontsize=10, fontweight='bold')
        self.ax4.set_title(f"12 小时电池功率趋势 (持久化)   [ 当前: {bw:.1f}W ]", fontsize=10, fontweight='bold')

        # 队列更新
        self.time_60s.append(now); self.total_60s.append(tw); self.cpu_60s.append(cpw); self.gpu_60s.append(gpw); self.batt_signed_60s.append(bw)
        
        # 数据库持久化记录 (每 60 秒存一次)
        if now.timestamp() - self.last_db_save_time >= 60:
            # 1. 记录整机功耗
            self.time_24h.append(now); self.total_24h.append(tw)
            self.cursor.execute("INSERT INTO power_history VALUES (?, ?)", (now.strftime('%Y-%m-%d %H:%M:%S'), tw))
            self.cursor.execute("DELETE FROM power_history WHERE timestamp < ?", ((now - timedelta(hours=24)).strftime('%Y-%m-%d %H:%M:%S'),))
            
            # 2. 记录电池功耗 (12小时)
            self.time_12h_batt.append(now); self.batt_signed_12h.append(bw)
            self.cursor.execute("INSERT INTO battery_history VALUES (?, ?)", (now.strftime('%Y-%m-%d %H:%M:%S'), bw))
            self.cursor.execute("DELETE FROM battery_history WHERE timestamp < ?", ((now - timedelta(hours=12)).strftime('%Y-%m-%d %H:%M:%S'),))
            
            self.conn.commit()
            self.last_db_save_time = now.timestamp()

        # 图表绘制
        def set_xlim(ax, q, pad_sec=1):
            if len(q) > 1: ax.set_xlim(q[0], q[-1])
            else: ax.set_xlim(now - timedelta(seconds=pad_sec), now + timedelta(seconds=pad_sec))

        if self.time_60s:
            self.line_total_60s.set_data(list(self.time_60s), list(self.total_60s))
            self.line_cpu_60s.set_data(list(self.time_60s), list(self.cpu_60s))
            self.line_gpu_60s.set_data(list(self.time_60s), list(self.gpu_60s))
            set_xlim(self.ax1, self.time_60s); self.ax1.set_ylim(0, max(max(self.total_60s), 10)*1.2)
            self.line_batt_60s.set_data(list(self.time_60s), list(self.batt_signed_60s))
            set_xlim(self.ax3, self.time_60s); self.ax3.set_ylim(min(min(self.batt_signed_60s), -5)*1.2, max(max(self.batt_signed_60s), 5)*1.2)
            
        if self.time_12h_batt:
            self.line_12h_batt.set_data(list(self.time_12h_batt), list(self.batt_signed_12h))
            if len(self.time_12h_batt) > 1: self.ax4.set_xlim(self.time_12h_batt[0], self.time_12h_batt[-1])
            self.ax4.set_ylim(min(min(self.batt_signed_12h), -5)*1.2, max(max(self.batt_signed_12h), 5)*1.2)

        if self.time_24h:
            self.line_24h.set_data(list(self.time_24h), list(self.total_24h))
            if len(self.time_24h) > 1: self.ax2.set_xlim(self.time_24h[0], self.time_24h[-1])
            else: self.ax2.set_xlim(now - timedelta(minutes=1), now + timedelta(minutes=1))
            self.ax2.set_ylim(0, max(max(self.total_24h), 10)*1.2)
            
        self.canvas_plot.draw_idle()
        self.root.after(1000, self.update_data)

if __name__ == "__main__":
    root = tk.Tk()
    app = PowerMonitorApp(root)
    root.mainloop()