import os
import json
import threading
import queue
import time
import base64
import tempfile
import io
import subprocess
import sys
try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    TK_AVAILABLE = True
except Exception as _tk_err:
    TK_AVAILABLE = False
    _TK_ERROR = _tk_err
try:
    from dedup import Deduplicator, RecommendStrategy
    DEDUP_AVAILABLE = True
except Exception as _dd_err:
    # 尝试按文件路径后备加载，避免路径或环境导致的导入失败
    try:
        import importlib.util
        dedup_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dedup.py")
        spec = importlib.util.spec_from_file_location("dedup", dedup_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        Deduplicator = mod.Deduplicator
        RecommendStrategy = mod.RecommendStrategy
        DEDUP_AVAILABLE = True
    except Exception as _dd_err2:
        DEDUP_AVAILABLE = False
        _DD_ERROR = _dd_err2

try:
    from PIL import Image, ImageTk
    PIL_AVAILABLE = True
except Exception:
    PIL_AVAILABLE = False
try:
    from PIL import ImageFilter, ImageEnhance
    PIL_EXTRA_AVAILABLE = True
except Exception:
    PIL_EXTRA_AVAILABLE = False
try:
    import cv2
    CV2_AVAILABLE = True
except Exception:
    CV2_AVAILABLE = False
try:
    import imageio
    IMAGEIO_AVAILABLE = True
except Exception:
    IMAGEIO_AVAILABLE = False

def _safe_log(msg):
    try:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "startup_error.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write(str(msg) + "\n")
        return
    except Exception:
        pass
    try:
        import tempfile
        p = os.path.join(tempfile.gettempdir(), "filededup_startup_error.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write(str(msg) + "\n")
    except Exception:
        pass
def _diagnose_core_module():
    try:
        import sys
        sys_path = os.path.dirname(os.path.abspath(__file__))
        if sys_path not in sys.path:
            sys.path.append(sys_path)
    except Exception:
        pass
    dedup_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dedup.py")
    try:
        with open(dedup_path, "r", encoding="utf-8") as f:
            src = f.read()
        compile(src, dedup_path, "exec")
        _safe_log("dedup.py 语法检查通过")
    except Exception as e:
        _safe_log(f"dedup.py 语法检查失败: {e}")
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("dedup_diag", dedup_path)
        mod = module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _safe_log("dedup.py 模块加载诊断通过")
    except Exception as e:
        _safe_log(f"dedup.py 模块加载诊断失败: {e}")

class DedupApp:
    def __init__(self, root):
        self.root = root
        self.root.title("文件去重小工具")
        self.root.geometry("1420x980")
        self.root.minsize(1200, 800)
        self.a_add_var = tk.StringVar()
        self.b_add_var = tk.StringVar()
        self.mode_var = tk.StringVar(value="A_ONLY")
        self.strategy_var = tk.StringVar(value=RecommendStrategy.NEWEST.value)
        self.status_var = tk.StringVar(value="准备就绪")
        self.progress_var = tk.IntVar(value=0)
        self.a_count_var = tk.StringVar(value="第一文件夹: 0/0")
        self.b_count_var = tk.StringVar(value="第二文件夹: 0/0")
        self.dup_count_var = tk.StringVar(value="重复集合：0")
        self.eta_var = tk.StringVar(value="剩余时间预估：--")
        self._start_ts = None
        self.cache_enabled_var = tk.BooleanVar(value=True)
        self.scan_stage_var = tk.IntVar(value=0)
        self.md5_stage_var = tk.IntVar(value=0)
        self.sha_stage_var = tk.IntVar(value=0)
        self.scan_info_var = tk.StringVar(value="")
        self.md5_info_var = tk.StringVar(value="")
        self.sha_info_var = tk.StringVar(value="")
        self.total_files = 0
        self.scan_thread = None
        self.cancel_event = threading.Event()
        self.progress_queue = queue.Queue()
        self.duplicates = []
        self.keep_map = {}
        self.preferred_folder_var = tk.StringVar(value="B")
        self.checked_paths = set()
        self._preview_img = None
        self._preview_pil = None
        self._preview_arr = None
        self._preview_src_path = None
        self._preview_resize_after = None
        self.dup_keys = set()
        is_frozen = hasattr(sys, "_MEIPASS") or getattr(sys, "frozen", False)
        appdata = os.getenv("APPDATA") or os.path.expanduser("~")
        if is_frozen and appdata:
            base_dir = os.path.join(appdata, "FileDedup")
        else:
            base_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".filededup")
        try:
            os.makedirs(base_dir, exist_ok=True)
        except Exception:
            try:
                base_dir = os.path.join(appdata, "FileDedup")
                os.makedirs(base_dir, exist_ok=True)
            except Exception:
                base_dir = os.path.join(os.getcwd(), ".filededup")
                try:
                    os.makedirs(base_dir, exist_ok=True)
                except Exception:
                    pass
        self.history_file = os.path.join(base_dir, "history.json")
        self.migrate_appdata_file = os.path.join(appdata, "FileDedup", "history.json") if appdata else None
        self.legacy_history_file = os.path.join(os.getcwd(), ".dedup_history.json")
        self.whitelist_file = os.path.join(base_dir, "whitelist.json")
        self.whitelist = set()
        self._build_ui()
        self._apply_logo()
        self._show_splash()
        self._load_history()
        self._load_whitelist()
        self._poll_queue()
        self.last_a_collected = 0
        self.last_b_collected = 0
        self.last_a_total = 0
        self.last_b_total = 0
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        try:
            self.root.bind("<Configure>", self._on_root_resize)
        except Exception:
            pass
    def _convert_svg_to_assets(self, svg_path, png_path, ico_path):
        try:
            if not os.path.exists(svg_path):
                return
            regen = False
            try:
                st_svg = os.stat(svg_path).st_mtime
                st_png = os.stat(png_path).st_mtime if os.path.exists(png_path) else 0
                st_ico = os.stat(ico_path).st_mtime if os.path.exists(ico_path) else 0
                if st_svg > max(st_png, st_ico):
                    regen = True
            except Exception:
                regen = True
            if not regen:
                return
            ok_png = False
            try:
                import cairosvg
                cairosvg.svg2png(url=svg_path, write_to=png_path, output_width=256, output_height=256)
                ok_png = True
            except Exception:
                try:
                    subprocess.run(["inkscape", svg_path, "-w", "256", "-h", "256", "-o", png_path], check=True)
                    ok_png = True
                except Exception:
                    ok_png = False
            if not ok_png:
                return
            if PIL_AVAILABLE:
                try:
                    im = Image.open(png_path)
                    sizes = [(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)]
                    ims = []
                    for sz in sizes:
                        ims.append(im.resize(sz, Image.LANCZOS))
                    try:
                        ims[0].save(ico_path, format="ICO", sizes=sizes)
                    except Exception:
                        ims[0].save(ico_path, format="ICO")
                except Exception:
                    pass
        except Exception:
            pass
        try:
            self._eta_percent_prev = 0
        except Exception:
            self._eta_percent_prev = 0
        try:
            self._has_real_activity = False
        except Exception:
            self._has_real_activity = False

    def _build_ui(self):
        self.action_frame = ttk.Frame(self.root)
        self.action_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=4)
        ttk.Button(self.action_frame, text="预览选中文件", command=self._preview_selected).pack(side=tk.LEFT)
        ttk.Button(self.action_frame, text="打开所在文件夹", command=self._open_selected_folder).pack(side=tk.LEFT, padx=6)
        ttk.Button(self.action_frame, text="设为保留", command=self._set_selected_as_keep).pack(side=tk.LEFT, padx=6)
        ttk.Button(self.action_frame, text="删除选中文件", command=self._delete_selected_files).pack(side=tk.LEFT, padx=6)
        ttk.Button(self.action_frame, text="加入信任", command=self._add_to_whitelist).pack(side=tk.LEFT, padx=6)
        ttk.Button(self.action_frame, text="查看白名单", command=self._open_whitelist_window).pack(side=tk.LEFT, padx=6)
        ttk.Label(self.action_frame, text="推荐策略").pack(side=tk.LEFT, padx=10)
        ttk.Combobox(self.action_frame, textvariable=self.strategy_var, values=[s.value for s in RecommendStrategy], width=18, state="readonly").pack(side=tk.LEFT)
        ttk.Label(self.action_frame, text="优先文件夹").pack(side=tk.LEFT, padx=10)
        ttk.Combobox(self.action_frame, textvariable=self.preferred_folder_var, values=["A", "B"], width=5, state="readonly").pack(side=tk.LEFT)
        ttk.Button(self.action_frame, text="智能推荐保留", command=self._apply_recommend).pack(side=tk.LEFT, padx=6)
        ttk.Button(self.action_frame, text="删除第一文件夹重复", command=lambda: self._delete_duplicates(target="A")).pack(side=tk.LEFT, padx=6)
        ttk.Button(self.action_frame, text="删除第二文件夹重复", command=lambda: self._delete_duplicates(target="B")).pack(side=tk.LEFT, padx=6)

        self.content_root = ttk.Frame(self.root)
        self.content_root.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        top = ttk.Frame(self.content_root)
        top.pack(fill=tk.X, padx=10, pady=10)
        try:
            hdr = ttk.Frame(top)
            hdr.pack(fill=tk.X)
            # 右上角logo
            if hasattr(self, "_logo_img") and getattr(self._logo_img, "width", lambda: 0)() > 0:
                tk.Label(hdr, image=self._logo_img).pack(side=tk.RIGHT)
        except Exception:
            pass
        sources_frame = ttk.Frame(top)
        sources_frame.pack(fill=tk.X)
        left = ttk.Frame(sources_frame)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5)
        right = ttk.Frame(sources_frame)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=5)
        ttk.Label(left, text="第一文件夹（可添加多个文件或文件夹）").pack(anchor=tk.W)
        self.list_a = tk.Listbox(left, height=8)
        self.list_a.pack(fill=tk.BOTH, expand=True)
        a_ctrl = ttk.Frame(left)
        a_ctrl.pack(fill=tk.X, pady=4)
        ttk.Button(a_ctrl, text="添加文件夹", command=lambda: self._add_folder("A")).pack(side=tk.LEFT)
        ttk.Button(a_ctrl, text="添加文件", command=lambda: self._add_files("A")).pack(side=tk.LEFT, padx=6)
        ttk.Button(a_ctrl, text="修改选中", command=lambda: self._edit_selected("A")).pack(side=tk.LEFT, padx=6)
        ttk.Button(a_ctrl, text="移除选中", command=lambda: self._remove_selected("A")).pack(side=tk.LEFT, padx=6)
        ttk.Button(a_ctrl, text="清空", command=lambda: self._clear_list("A")).pack(side=tk.LEFT, padx=6)
        a_input = ttk.Frame(left)
        a_input.pack(fill=tk.X, pady=4)
        ttk.Entry(a_input, textvariable=self.a_add_var, width=60).pack(side=tk.LEFT)
        ttk.Button(a_input, text="添加到A", command=lambda: self._add_path_from_entry("A")).pack(side=tk.LEFT, padx=6)
        ttk.Label(right, text="第二文件夹（可添加多个文件或文件夹）").pack(anchor=tk.W)
        self.list_b = tk.Listbox(right, height=8)
        self.list_b.pack(fill=tk.BOTH, expand=True)
        b_ctrl = ttk.Frame(right)
        b_ctrl.pack(fill=tk.X, pady=4)
        ttk.Button(b_ctrl, text="添加文件夹", command=lambda: self._add_folder("B")).pack(side=tk.LEFT)
        ttk.Button(b_ctrl, text="添加文件", command=lambda: self._add_files("B")).pack(side=tk.LEFT, padx=6)
        ttk.Button(b_ctrl, text="修改选中", command=lambda: self._edit_selected("B")).pack(side=tk.LEFT, padx=6)
        ttk.Button(b_ctrl, text="移除选中", command=lambda: self._remove_selected("B")).pack(side=tk.LEFT, padx=6)
        ttk.Button(b_ctrl, text="清空", command=lambda: self._clear_list("B")).pack(side=tk.LEFT, padx=6)
        b_input = ttk.Frame(right)
        b_input.pack(fill=tk.X, pady=4)
        ttk.Entry(b_input, textvariable=self.b_add_var, width=60).pack(side=tk.LEFT)
        ttk.Button(b_input, text="添加到B", command=lambda: self._add_path_from_entry("B")).pack(side=tk.LEFT, padx=6)
        mode_row = ttk.Frame(top)
        mode_row.pack(fill=tk.X, pady=8)
        ttk.Label(mode_row, text="去重模式").pack(side=tk.LEFT)
        ttk.Radiobutton(mode_row, text="仅第一文件夹内部", value="A_ONLY", variable=self.mode_var, command=self._on_mode_change).pack(side=tk.LEFT, padx=8)
        ttk.Radiobutton(mode_row, text="第一与第二文件夹之间", value="A_B", variable=self.mode_var, command=self._on_mode_change).pack(side=tk.LEFT, padx=8)
        count_row = ttk.Frame(top)
        count_row.pack(fill=tk.X, pady=4)
        lbl_a = tk.Label(count_row, textvariable=self.a_count_var, width=30, anchor="w")
        lbl_b = tk.Label(count_row, textvariable=self.b_count_var, width=30, anchor="w")
        lbl_a.grid(row=0, column=0, padx=(0,12), sticky="w")
        lbl_b.grid(row=0, column=1, padx=(0,12), sticky="w")
        ctrl_row = ttk.Frame(top)
        ctrl_row.pack(fill=tk.X, pady=8)
        # 使用 grid 固定位置，避免状态文本长度导致标签闪跳
        btn_start = ttk.Button(ctrl_row, text="开始分析", command=self._start_scan)
        btn_cancel = ttk.Button(ctrl_row, text="取消分析", command=self._cancel_scan)
        self.pause_btn = ttk.Button(ctrl_row, text="暂停分析", command=self._toggle_pause)
        lbl_status = ttk.Label(ctrl_row, textvariable=self.status_var, width=80)
        btn_start.grid(row=0, column=0, padx=(0,6), sticky="w")
        btn_cancel.grid(row=0, column=1, padx=(0,12), sticky="w")
        self.pause_btn.grid(row=0, column=2, padx=(0,12), sticky="w")
        lbl_status.grid(row=0, column=3, padx=(0,12), sticky="w")
        prog_row = ttk.Frame(top)
        prog_row.pack(fill=tk.X, pady=4)
        self.progress_bar = ttk.Progressbar(prog_row, orient=tk.HORIZONTAL, mode="determinate", maximum=100, variable=self.progress_var)
        self.progress_bar.pack(fill=tk.X)
        eta_row = ttk.Frame(top)
        eta_row.pack(fill=tk.X, pady=2)
        self.eta_label = ttk.Label(eta_row, textvariable=self.eta_var, anchor="w", wraplength=1000)
        self.eta_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        stage_row = ttk.Frame(top)
        stage_row.pack(fill=tk.X, pady=4)
        ttk.Label(stage_row, text="统计").pack(side=tk.LEFT)
        ttk.Progressbar(stage_row, orient=tk.HORIZONTAL, mode="determinate", maximum=100, variable=self.scan_stage_var, length=180).pack(side=tk.LEFT, padx=4)
        ttk.Label(stage_row, textvariable=self.scan_info_var).pack(side=tk.LEFT, padx=4)
        ttk.Label(stage_row, text="MD5").pack(side=tk.LEFT, padx=12)
        ttk.Progressbar(stage_row, orient=tk.HORIZONTAL, mode="determinate", maximum=100, variable=self.md5_stage_var, length=180).pack(side=tk.LEFT, padx=4)
        ttk.Label(stage_row, textvariable=self.md5_info_var).pack(side=tk.LEFT, padx=4)
        ttk.Label(stage_row, text="SHA-256").pack(side=tk.LEFT, padx=12)
        ttk.Progressbar(stage_row, orient=tk.HORIZONTAL, mode="determinate", maximum=100, variable=self.sha_stage_var, length=180).pack(side=tk.LEFT, padx=4)
        ttk.Label(stage_row, textvariable=self.sha_info_var).pack(side=tk.LEFT, padx=4)
        dup_row = ttk.Frame(top)
        dup_row.pack(fill=tk.X, pady=2)
        ttk.Label(dup_row, textvariable=self.dup_count_var).pack(side=tk.LEFT)
        cache_row = ttk.Frame(top)
        cache_row.pack(fill=tk.X, pady=2)
        ttk.Checkbutton(cache_row, text="启用哈希缓存（加速未变更文件）", variable=self.cache_enabled_var).pack(side=tk.LEFT)
        ttk.Button(cache_row, text="清理哈希缓存", command=self._clear_cache).pack(side=tk.LEFT, padx=8)
        result_frame = ttk.Frame(self.content_root)
        result_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        left_result = ttk.Frame(result_frame)
        left_result.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        columns = ("path", "size", "mtime", "folder")
        self.tree = ttk.Treeview(left_result, columns=columns, show="tree headings", selectmode="extended")
        self.tree.heading("path", text="路径")
        self.tree.heading("size", text="大小")
        self.tree.heading("mtime", text="修改时间")
        self.tree.heading("folder", text="所属")
        self.tree.column("#0", width=100, stretch=False)
        self.tree.column("path", width=520)
        self.tree.column("size", width=100, anchor=tk.E)
        self.tree.column("mtime", width=160, anchor=tk.CENTER)
        self.tree.column("folder", width=60, anchor=tk.CENTER)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb = ttk.Scrollbar(left_result, orient=tk.VERTICAL, command=self.tree.yview)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.configure(yscrollcommand=sb.set)
        preview_panel = ttk.Frame(result_frame)
        preview_panel.pack(side=tk.RIGHT, fill=tk.BOTH, expand=False)
        self.preview_panel = preview_panel
        try:
            self.preview_panel.pack_propagate(False)
            self.preview_panel.configure(width=360, height=300)
        except Exception:
            pass
        ttk.Label(preview_panel, text="预览").pack(anchor=tk.W, padx=6, pady=4)
        self.preview_info = ttk.Label(preview_panel, text="选择文件以预览")
        self.preview_info.pack(fill=tk.X, padx=6)
        self.preview_image = tk.Canvas(preview_panel, width=340, height=200, highlightthickness=0)
        try:
            self.preview_image.configure(background="#f5f5f5")
        except Exception:
            pass
        self.preview_image.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self.preview_image.bind("<Configure>", self._on_preview_resize)
        self.preview_text = tk.Text(preview_panel, height=12)
        self.preview_text.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        ttk.Button(preview_panel, text="外部预览", command=self._preview_selected).pack(padx=6, pady=6)
        self.preview_text.pack_forget()
        self.preview_image.pack_forget()
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_preview())
        self.tree_menu = tk.Menu(self.root, tearoff=0)
        self.tree_menu.add_command(label="打开所在文件夹", command=self._open_selected_folder)
        self.tree_menu.add_command(label="在资源管理器中选择", command=self._reveal_selected_in_explorer)
        self.tree.bind("<Button-3>", self._on_tree_right_click)
        self._ensure_checkbox_icons()
        self._preview_tmp_png = os.path.join(tempfile.gettempdir(), "dedup_preview.png")

    def _add_folder(self, bucket):
        path = filedialog.askdirectory()
        if not path:
            return
        path = self._fix_path(path)
        if bucket == "A":
            self.list_a.insert(tk.END, path)
        else:
            self.list_b.insert(tk.END, path)
        self._save_history()
        self._check_cross_dup_folders()

    def _add_files(self, bucket):
        files = filedialog.askopenfilenames()
        if not files:
            return
        if bucket == "A":
            for f in files:
                self.list_a.insert(tk.END, f)
        else:
            for f in files:
                self.list_b.insert(tk.END, f)
        self._save_history()

    def _add_path_from_entry(self, bucket):
        p = self.a_add_var.get().strip() if bucket == "A" else self.b_add_var.get().strip()
        if not p:
            return
        p = self._fix_path(p)
        if bucket == "A":
            self.list_a.insert(tk.END, p)
            self.a_add_var.set("")
        else:
            self.list_b.insert(tk.END, p)
            self.b_add_var.set("")
        self._save_history()
        self._check_cross_dup_folders()

    def _remove_selected(self, bucket):
        if bucket == "A":
            sel = list(self.list_a.curselection())
            sel.reverse()
            for i in sel:
                self.list_a.delete(i)
        else:
            sel = list(self.list_b.curselection())
            sel.reverse()
            for i in sel:
                self.list_b.delete(i)
        self._save_history()

    def _clear_list(self, bucket):
        if bucket == "A":
            self.list_a.delete(0, tk.END)
        else:
            self.list_b.delete(0, tk.END)
        self._save_history()

    def _existing_dir(self, p):
        try:
            if not p:
                return os.getcwd()
            d = p
            if os.path.isfile(p):
                d = os.path.dirname(p)
            while d and not os.path.exists(d):
                nd = os.path.dirname(d)
                if nd == d:
                    break
                d = nd
            return d if os.path.exists(d) else os.getcwd()
        except Exception:
            return os.getcwd()

    def _edit_selected(self, bucket):
        lb = self.list_a if bucket == "A" else self.list_b
        sels = list(lb.curselection())
        if not sels:
            return
        idx = sels[0]
        old = lb.get(idx)
        is_dir = os.path.isdir(old)
        init_dir = self._existing_dir(old)
        new_path = None
        try:
            if is_dir:
                new_path = filedialog.askdirectory(initialdir=init_dir)
            else:
                new_path = filedialog.askopenfilename(initialdir=init_dir)
        except Exception:
            new_path = None
        if new_path:
            lb.delete(idx)
            lb.insert(idx, new_path)
            self._save_history()

    def _start_scan(self):
        if self.scan_thread and self.scan_thread.is_alive():
            return
        mode = self.mode_var.get()
        a_items = [self._fix_path(p) for p in list(self.list_a.get(0, tk.END))]
        b_items = [self._fix_path(p) for p in list(self.list_b.get(0, tk.END))]
        if not a_items:
            messagebox.showwarning("提示", "请添加第一文件夹的文件或文件夹")
            return
        if mode == "A_B" and not b_items:
            messagebox.showwarning("提示", "请添加第二文件夹的文件或文件夹")
            return
        self._check_cross_dup_folders()
        self.cancel_event.clear()
        self.status_var.set("正在统计第一/第二文件夹文件数量...")
        self.progress_var.set(0)
        self.tree.delete(*self.tree.get_children())
        self.keep_map.clear()
        self._start_ts = time.time()
        try:
            self._running = True
            self._last_event_ts = 0
            self._event_hist = []
            self._eta_points = []
            self._eta_percent_prev = 0
            self._has_real_activity = False
        except Exception:
            pass
        try:
            self.eta_var.set("已用时间：0秒 | 剩余时间：预估中…")
        except Exception:
            pass
        def run():
            try:
                self._dedup = Deduplicator(progress_cb=lambda x: self.progress_queue.put(x), cancel_event=self.cancel_event, use_cache=self.cache_enabled_var.get(), cache_path=self._cache_db_path())
                a_sources = [{"path": p, "folder": "A", "is_file": os.path.isfile(p)} for p in a_items]
                b_sources = [{"path": p, "folder": "B", "is_file": os.path.isfile(p)} for p in b_items]
                # 初始事件，先显示为运行中
                self.progress_queue.put({
                    "type": "progress",
                    "percent": 1,
                    "status": "统计中...",
                    "stage": "scan",
                    "stage_percent": 0,
                    "a_collected": 0,
                    "b_collected": 0,
                    "a_total": 0,
                    "b_total": 0
                })
                self._dedup.set_total_estimate(0)
                self._dedup.set_bucket_estimates(0, 0)
                sources_scan = []
                if mode == "A_B":
                    res = self._dedup.scan_mixed_large_concurrent(a_sources, b_sources)
                else:
                    sources_scan = a_sources
                    res = self._dedup.scan_mixed_large(sources_scan)
                self.progress_queue.put({"type": "done", "result": res})
            except Exception as e:
                try:
                    import traceback
                    _safe_log(traceback.format_exc())
                except Exception:
                    pass
                self.progress_queue.put({"type": "error", "error": str(e)})
            finally:
                try:
                    self._dedup = None
                except Exception:
                    pass
                try:
                    self._running = False
                except Exception:
                    pass
        self.scan_thread = threading.Thread(target=run, daemon=True)
        self.scan_thread.start()
        try:
            # 主线程立即注入一个启动心跳，避免早期误报
            self.progress_queue.put({
                "type": "progress",
                "percent": 1,
                "status": "启动中...",
                "stage": "scan",
                "stage_percent": 0,
                "a_collected": 0,
                "b_collected": 0,
                "a_total": 0,
                "b_total": 0
            })
            self._startup_heartbeat_tick()
        except Exception:
            pass
        try:
            self.progress_var.set(1)
            self.scan_stage_var.set(0)
            self.md5_stage_var.set(0)
            self.sha_stage_var.set(0)
            try:
                if hasattr(self, "action_frame"):
                    self.action_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=4)
                    self.action_frame.lift()
            except Exception:
                pass
            self.root.update_idletasks()
        except Exception:
            pass

    def _cache_db_path(self):
        try:
            return os.path.join(os.path.dirname(os.path.abspath(__file__)), ".filededup", "hash_cache.db")
        except Exception:
            return os.path.join(os.getcwd(), "hash_cache.db")

    def _clear_cache(self):
        try:
            import sqlite3
            p = self._cache_db_path()
            conn = sqlite3.connect(p)
            conn.execute("DELETE FROM cache")
            conn.commit()
            conn.close()
            messagebox.showinfo("提示", "已清理哈希缓存")
        except Exception as e:
            messagebox.showerror("错误", str(e))

    def _norm_path(self, p):
        try:
            return os.path.normcase(os.path.normpath(p))
        except Exception:
            return p

    def _fix_path(self, p: str) -> str:
        try:
            s = p.strip().strip('"')
            if s.startswith("//"):
                s = "\\\\" + s[2:]
            s = s.replace("/", "\\")
            if s.startswith("\\") and not s.startswith("\\\\"):
                if len(s) > 1 and s[1] != ":":
                    s = "\\\\" + s.lstrip("\\")
            return os.path.normpath(s)
        except Exception:
            return p

    def _check_cross_dup_folders(self):
        try:
            a_dirs = set()
            for p in self.list_a.get(0, tk.END):
                if os.path.isdir(p):
                    a_dirs.add(self._norm_path(p))
            b_dirs = set()
            for p in self.list_b.get(0, tk.END):
                if os.path.isdir(p):
                    b_dirs.add(self._norm_path(p))
            dup = sorted(list(a_dirs.intersection(b_dirs)))
            if dup:
                messagebox.showwarning("提示", f"第一与第二文件夹存在重复路径，共 {len(dup)} 项。\n例如：\n{dup[0]}")
        except Exception:
            pass

    def _cancel_scan(self):
        self.cancel_event.set()
        try:
            self.status_var.set("已请求取消...")
        except Exception:
            pass

    def _toggle_pause(self):
        try:
            if not hasattr(self, "_dedup") or self._dedup is None:
                return
            if not hasattr(self, "_paused"):
                self._paused = False
            self._paused = not self._paused
            if self._paused:
                try:
                    self._dedup.pause()
                except Exception:
                    self._dedup.pause_event.set()
                self.pause_btn.configure(text="继续分析")
                self.status_var.set("已暂停")
            else:
                try:
                    self._dedup.resume()
                except Exception:
                    self._dedup.pause_event.clear()
                self.pause_btn.configure(text="暂停分析")
                self.status_var.set("继续分析中...")
        except Exception:
            pass

    def _poll_queue(self):
        try:
            while True:
                item = self.progress_queue.get_nowait()
                try:
                    is_hb = False
                    try:
                        s0 = item.get("status", "")
                        if isinstance(s0, str) and ("心跳" in s0):
                            is_hb = True
                    except Exception:
                        is_hb = False
                    if not is_hb:
                        self._last_event_ts = time.time()
                        if not hasattr(self, "_event_hist"):
                            self._event_hist = []
                        self._event_hist.append(self._last_event_ts)
                        if len(self._event_hist) > 30:
                            self._event_hist = self._event_hist[-30:]
                except Exception:
                    pass
                if item.get("type") == "progress":
                    p = item.get("percent", 0)
                    
                    # 1. 优先更新统计数据和阶段进度，确保后续计算gp时使用最新值
                    if "a_collected" in item:
                        self.last_a_collected = item.get("a_collected", self.last_a_collected)
                    if "b_collected" in item:
                        self.last_b_collected = item.get("b_collected", self.last_b_collected)
                    if "a_total" in item:
                        self.last_a_total = item.get("a_total", self.last_a_total)
                    if "b_total" in item:
                        self.last_b_total = item.get("b_total", self.last_b_total)
                    
                    a_tot = self.last_a_total if self.last_a_total >= self.last_a_collected else self.last_a_collected
                    b_tot = self.last_b_total if self.last_b_total >= self.last_b_collected else self.last_b_collected
                    self.a_count_var.set(f"第一文件夹: {self.last_a_collected}/{a_tot}")
                    self.b_count_var.set(f"第二文件夹: {self.last_b_collected}/{b_tot}")

                    stg = item.get("stage")
                    if stg == "scan":
                        self.scan_stage_var.set(min(100, int(item.get("stage_percent", 0))))
                        self.scan_info_var.set(f"{self.last_a_collected + self.last_b_collected}/{a_tot + b_tot}")
                    elif stg == "md5":
                        self.md5_stage_var.set(min(100, int(item.get("stage_percent", 0))))
                        if "stage_done" in item and "stage_total" in item:
                            done = int(item.get("stage_done", 0))
                            total = int(item.get("stage_total", 0))
                            mbps = float(item.get("speed_mbps", 0.0))
                            self.md5_info_var.set(f"{done}/{total} | {mbps:.2f} MB/s")
                    elif stg == "sha":
                        self.sha_stage_var.set(min(100, int(item.get("stage_percent", 0))))
                        if "stage_done" in item and "stage_total" in item:
                            done = int(item.get("stage_done", 0))
                            total = int(item.get("stage_total", 0))
                            mbps = float(item.get("speed_mbps", 0.0))
                            self.sha_info_var.set(f"{done}/{total} | {mbps:.2f} MB/s")

                    # 2. 计算全局进度 gp
                    try:
                        gp = int(0.5 * self.scan_stage_var.get() + 0.25 * self.md5_stage_var.get() + 0.25 * self.sha_stage_var.get())
                        self.progress_var.set(gp)
                    except Exception:
                        self.progress_var.set(int(p))

                    # 3. 更新状态文本
                    try:
                        s = item.get("status", "")
                        if "心跳" in s:
                            pass
                        else:
                            self.status_var.set(s)
                            self._last_status = s
                    except Exception:
                        self.status_var.set(item.get("status", ""))

                    # 4. 更新 ETA
                    try:
                        eta_p = 0
                        try:
                            eta_p = max(int(gp), int(p))
                        except Exception:
                            try:
                                eta_p = int(p)
                            except Exception:
                                eta_p = int(gp)
                        
                        if not hasattr(self, "_eta_percent_prev"):
                            self._eta_percent_prev = 0
                        
                        # 如果是心跳包，且进度没有变化，也强制调用 _update_eta 以便刷新时间显示（虽然进度没变，但时间在流逝）
                        # 但 _update_eta 内部依赖进度变化来计算速度。如果进度不变，速度计算会依赖历史点。
                        
                        eta_p = max(self._eta_percent_prev, eta_p)
                        self._eta_percent_prev = eta_p
                        self._update_eta(eta_p)
                    except Exception:
                        pass

                    # 5. 更新活动状态
                    try:
                        real = False
                        if stg == "scan":
                            ac = int(item.get("a_collected", 0))
                            bc = int(item.get("b_collected", 0))
                            sp = int(item.get("stage_percent", 0))
                            if (ac + bc) > 0 or sp > 0 or ("准备MD5" in item.get("status", "")):
                                real = True
                        elif stg in ("md5", "sha"):
                            sp = int(item.get("stage_percent", 0))
                            sd = int(item.get("stage_done", 0))
                            if sp > 0 or sd > 0:
                                real = True
                        if item.get("type") == "dup_group" or item.get("type") == "done":
                            real = True
                        if real:
                            self._has_real_activity = True
                    except Exception:
                        pass
                elif item.get("type") == "count_update":
                    if "a_total" in item:
                        self.last_a_total = item.get("a_total", self.last_a_total)
                    if "b_total" in item:
                        self.last_b_total = item.get("b_total", self.last_b_total)
                    a_tot = self.last_a_total if self.last_a_total >= self.last_a_collected else self.last_a_collected
                    b_tot = self.last_b_total if self.last_b_total >= self.last_b_collected else self.last_b_collected
                    self.a_count_var.set(f"第一文件夹: {self.last_a_collected}/{a_tot}")
                    self.b_count_var.set(f"第二文件夹: {self.last_b_collected}/{b_tot}")
                elif item.get("type") == "dup_group":
                    grp = item.get("group")
                    if grp and isinstance(grp, dict) and grp.get("files"):
                        try:
                            key = (grp.get("md5"), grp.get("sha256"))
                            if key not in self.dup_keys:
                                self.dup_keys.add(key)
                                self.duplicates.append(grp)
                                self._append_group(grp)
                                try:
                                    self.dup_count_var.set(f"重复集合：{self._visible_groups_count()}")
                                except Exception:
                                    self.dup_count_var.set(f"重复集合：{len(self.dup_keys)}")
                        except Exception:
                            pass
                elif item.get("type") == "done":
                    self.status_var.set("分析完成")
                    res = item.get("result", [])
                    if res:
                        for g in res:
                            key = (g.get("md5"), g.get("sha256"))
                            if key not in self.dup_keys:
                                self.dup_keys.add(key)
                                self.duplicates.append(g)
                        try:
                            self.dup_count_var.set(f"重复集合：{self._visible_groups_count()}")
                        except Exception:
                            self.dup_count_var.set(f"重复集合：{len(self.dup_keys)}")
                        if len(self.tree.get_children("")) == 0:
                            self._render_result()
                    if not self.duplicates:
                        messagebox.showinfo("提示", "未找到重复文件")
                elif item.get("type") == "error":
                    messagebox.showerror("错误", item.get("error", "未知错误"))
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)
        try:
            thr = 15
            try:
                hist = getattr(self, "_event_hist", [])
                if len(hist) >= 5:
                    diffs = []
                    for i in range(1, len(hist)):
                        d = hist[i] - hist[i - 1]
                        if d > 0:
                            diffs.append(d)
                    if diffs:
                        diffs.sort()
                        med = diffs[len(diffs) // 2]
                        thr = max(15, min(60, int(3 * med)))
            except Exception:
                thr = 15
            if getattr(self, "_running", False) and getattr(self, "_last_event_ts", 0) > 0 and (time.time() - self._last_event_ts) > thr:
                self.status_var.set("可能卡住：正在等待文件系统或网络响应...")
                # 不覆盖 ETA 文本，保留最近一次 _update_eta 的结果，避免用户看不到剩余时间
        except Exception:
            pass
    def _startup_heartbeat_tick(self):
        try:
            if not getattr(self, "_running", False):
                return
            if getattr(self, "_has_real_activity", False):
                return
            if (time.time() - (self._start_ts or time.time())) >= 1.0:
                try:
                    self.progress_queue.put({
                        "type": "progress",
                        "percent": 1,
                        "status": "启动心跳...",
                        "stage": "scan",
                        "stage_percent": 0,
                        "a_collected": 0,
                        "b_collected": 0,
                        "a_total": 0,
                        "b_total": 0
                    })
                except Exception:
                    pass
            self.root.after(1000, self._startup_heartbeat_tick)
        except Exception:
            pass

    def _update_eta(self, percent):
        try:
            now = time.time()
            if not hasattr(self, "_eta_points"):
                self._eta_points = []
                self._eta_stage_percent_last = percent
                if not self._start_ts:
                    self._start_ts = now
            # 进度倒退时重置
            if self._eta_points and percent < self._eta_points[-1][1]:
                self._eta_points.clear()
                if not self._start_ts:
                    self._start_ts = now
            self._eta_points.append((now, percent))
            # 保留最近 30 秒或最多 50 个点
            self._eta_points = [pt for pt in self._eta_points if now - pt[0] <= 30]
            if len(self._eta_points) < 2:
                elapsed = int(now - (self._start_ts or now))
                self.eta_var.set(f"已用时间：{self._fmt_secs(elapsed)} | 剩余时间：预估中…")
                return
            t0, p0 = self._eta_points[0]
            tn, pn = self._eta_points[-1]
            dp = max(0.1, pn - p0)
            dt = max(0.1, tn - t0)
            speed = dp / dt  # 百分点/秒
            remaining = max(0.0, 100 - pn)
            secs = remaining / speed
            elapsed = int(now - (self._start_ts or now))
            self.eta_var.set(f"已用时间：{self._fmt_secs(elapsed)} | 剩余时间：约 {self._fmt_secs(int(secs))}")
            if percent >= 100:
                total = int(now - (self._start_ts or now))
                self.eta_var.set(f"总耗时：{self._fmt_secs(total)}")
        except Exception:
            try:
                elapsed = int(time.time() - (self._start_ts or time.time()))
                self.eta_var.set(f"已用时间：{self._fmt_secs(elapsed)} | 剩余时间：预估中…")
            except Exception:
                self.eta_var.set("剩余时间预估：预估中…")
    
    def _fmt_secs(self, secs):
        try:
            secs = int(max(0, secs))
            if secs >= 3600:
                h = secs // 3600
                m = (secs % 3600) // 60
                s = secs % 60
                return f"{h}小时{m}分{s}秒"
            if secs >= 60:
                m = secs // 60
                s = secs % 60
                return f"{m}分{s}秒"
            return f"{secs}秒"
        except Exception:
            return f"{secs}秒"

    def _render_result(self):
        self.tree.delete(*self.tree.get_children())
        vis = []
        try:
            for g in self.duplicates:
                files = [fi for fi in g.get("files", []) if not self._is_whitelisted(fi.get("path"))]
                if len(files) >= 2:
                    vis.append({"files": files, "md5": g.get("md5"), "sha256": g.get("sha256")})
        except Exception:
            vis = []
        self.dup_count_var.set(f"重复集合：{len(vis)}")
        if not vis:
            self.tree.insert("", tk.END, text="未找到重复文件")
            return
        for idx, group in enumerate(vis, start=1):
            parent = self.tree.insert("", tk.END, text=f"重复组 {idx}")
            self.tree.item(parent, open=True)
            for fi in group["files"]:
                self.tree.insert(parent, tk.END, text="", image=self.icon_unchecked, values=(fi["path"], fi["size"], time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(fi["mtime"])), fi["folder"]))
        try:
            if hasattr(self, "action_frame") and not self.action_frame.winfo_ismapped():
                self.action_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=4)
                self.root.update_idletasks()
            if hasattr(self, "action_frame"):
                try:
                    self.action_frame.lift()
                except Exception:
                    pass
        except Exception:
            pass

    def _append_group(self, group):
        try:
            files = [fi for fi in group.get("files", []) if not self._is_whitelisted(fi.get("path"))]
            if len(files) < 2:
                self.dup_count_var.set(f"重复集合：{self._visible_groups_count()}")
                return
            idx = len(self.tree.get_children("")) + 1
            parent = self.tree.insert("", tk.END, text=f"重复组 {idx}")
            self.tree.item(parent, open=True)
            for fi in files:
                self.tree.insert(parent, tk.END, text="", image=self.icon_unchecked, values=(fi.get("path"), fi.get("size"), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(fi.get("mtime", 0))), fi.get("folder")))
            try:
                if hasattr(self, "action_frame") and not self.action_frame.winfo_ismapped():
                    self.action_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=4)
                    self.root.update_idletasks()
            except Exception:
                pass
            try:
                self.dup_count_var.set(f"重复集合：{self._visible_groups_count()}")
            except Exception:
                pass
        except Exception:
            pass

    def _get_selected_file(self):
        sel = self.tree.selection()
        if not sel:
            return None
        item = sel[0]
        vals = self.tree.item(item, "values")
        if not vals:
            return None
        return vals[0] if len(vals) >= 1 else None

    def _get_selected_files(self):
        sels = self.tree.selection()
        paths = []
        for it in sels:
            vals = self.tree.item(it, "values")
            if vals:
                paths.append(vals[0])
        return paths

    def _get_checked_files(self):
        try:
            return list(self.checked_paths)
        except Exception:
            return []
    
    def _collect_group_paths_from_selection(self):
        try:
            sels = self.tree.selection()
            if not sels:
                p = self._get_selected_file()
                if not p:
                    return []
            paths = set()
            for it in sels:
                vals = self.tree.item(it, "values")
                if vals:
                    pid = self.tree.parent(it)
                    if pid:
                        for child in self.tree.get_children(pid):
                            cvals = self.tree.item(child, "values")
                            if cvals:
                                paths.add(cvals[0])
                else:
                    # 选中的是父组节点
                    for child in self.tree.get_children(it):
                        cvals = self.tree.item(child, "values")
                        if cvals:
                            paths.add(cvals[0])
            return list(paths)
        except Exception:
            return []

    def _preview_selected(self):
        p = self._get_selected_file()
        if not p:
            return
        try:
            os.startfile(p)
        except Exception as e:
            messagebox.showerror("错误", str(e))
        try:
            self._ensure_action_bar_visible()
        except Exception:
            pass

    def _ensure_action_bar_visible(self):
        try:
            if hasattr(self, "action_frame"):
                if not self.action_frame.winfo_ismapped():
                    self.action_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=4)
                try:
                    self.action_frame.lift()
                except Exception:
                    pass
                self.root.update_idletasks()
        except Exception:
            pass
    def _on_root_resize(self, event):
        try:
            pass
        except Exception:
            pass

    def _open_selected_folder(self):
        p = self._get_selected_file()
        if not p:
            return
        try:
            d = p if os.path.isdir(p) else os.path.dirname(p)
            if not d or not os.path.exists(d):
                d = self._existing_dir(p)
            if d and os.path.exists(d):
                os.startfile(d)
            else:
                messagebox.showerror("错误", "无法打开所在文件夹")
        except Exception as e:
            messagebox.showerror("错误", str(e))

    def _reveal_selected_in_explorer(self):
        p = self._get_selected_file()
        if not p:
            return
        try:
            if os.path.exists(p):
                subprocess.Popen(["explorer", "/select,", p])
            else:
                d = self._existing_dir(p)
                os.startfile(d)
        except Exception as e:
            messagebox.showerror("错误", str(e))

    def _update_preview(self):
        p = self._get_selected_file()
        if not p:
            return
        self._render_preview_for(p)
        try:
            self._ensure_action_bar_visible()
        except Exception:
            pass

    def _render_preview_for(self, path):
        try:
            ext = os.path.splitext(path)[1].lower()
            img_types = {".png", ".gif", ".jpg", ".jpeg", ".bmp", ".webp"}
            text_types = {".txt", ".csv", ".log", ".md", ".json", ".ini", ".xml", ".py", ".bat"}
            video_types = {".mp4", ".avi", ".mkv", ".mov", ".wmv"}
            self.preview_image.pack_forget()
            self.preview_text.pack_forget()
            if ext in img_types:
                if PIL_AVAILABLE:
                    try:
                        im = Image.open(path)
                        self._preview_pil = im
                        self._preview_src_path = path
                        self._preview_arr = None
                        self._render_scaled_preview()
                        self.preview_info.configure(text=os.path.basename(path))
                        self.preview_image.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
                        return
                    except Exception:
                        pass
                # 无依赖时尝试借助 Windows GDI+ 将图片转为 PNG 预览
                try:
                    if self._save_image_to_png_windows(path, self._preview_tmp_png):
                        self._preview_src_path = path
                        self._preview_pil = None
                        self._preview_arr = None
                        self._render_scaled_preview()
                        self.preview_info.configure(text=os.path.basename(path))
                        self.preview_image.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
                        return
                except Exception:
                    pass
                if IMAGEIO_AVAILABLE:
                    try:
                        try:
                            arr = imageio.v3.imread(path)
                        except Exception:
                            arr = imageio.imread(path)
                        self._preview_arr = arr
                        self._preview_pil = None
                        self._preview_src_path = None
                        self._render_scaled_preview()
                        self.preview_info.configure(text=os.path.basename(path))
                        self.preview_image.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
                        return
                    except Exception:
                        pass
                self.preview_info.configure(text="图片预览失败或不支持该格式")
            elif ext in text_types:
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read(64 * 1024)
                    self.preview_text.delete("1.0", tk.END)
                    self.preview_text.insert(tk.END, content)
                    self.preview_info.configure(text=os.path.basename(path))
                    self.preview_text.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
                    return
                except Exception:
                    self.preview_info.configure(text="文本预览失败")
            elif ext in video_types:
                if PIL_AVAILABLE and CV2_AVAILABLE:
                    try:
                        cap = cv2.VideoCapture(path)
                        ok, frame = cap.read()
                        cap.release()
                        if ok and frame is not None:
                            rgb = frame[:, :, ::-1]
                            im = Image.fromarray(rgb)
                            self._preview_pil = im
                            self._preview_arr = None
                            self._preview_src_path = None
                            self._render_scaled_preview()
                            self.preview_info.configure(text=os.path.basename(path))
                            self.preview_image.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
                            return
                    except Exception:
                        pass
                if IMAGEIO_AVAILABLE:
                    try:
                        rdr = imageio.get_reader(path)
                        frame = rdr.get_data(0)
                        rdr.close()
                        self._preview_arr = frame
                        self._preview_pil = None
                        self._preview_src_path = None
                        self._render_scaled_preview()
                        self.preview_info.configure(text=os.path.basename(path))
                        self.preview_image.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
                        return
                    except Exception:
                        pass
                self.preview_info.configure(text="视频首帧预览不可用")
            else:
                self.preview_info.configure(text="不支持该文件类型的内嵌预览")
        except Exception:
            self.preview_info.configure(text="预览异常")

    def _on_preview_resize(self, event):
        try:
            if self._preview_resize_after:
                self.root.after_cancel(self._preview_resize_after)
            w = max(1, event.width)
            h = max(1, event.height)
            self._preview_resize_after = self.root.after(80, lambda: self._render_scaled_preview(w, h))
            try:
                self._ensure_action_bar_visible()
            except Exception:
                pass
        except Exception:
            pass

    def _render_scaled_preview(self, w=None, h=None):
        try:
            if not w or not h:
                w = max(1, self.preview_image.winfo_width())
                h = max(1, self.preview_image.winfo_height())
            if self._preview_pil is not None and PIL_AVAILABLE:
                ow, oh = self._preview_pil.size
                if ow <= 0 or oh <= 0:
                    return
                scale = min(w / ow, h / oh)
                nw = max(1, int(ow * scale))
                nh = max(1, int(oh * scale))
                imr = self._preview_pil.resize((nw, nh), Image.LANCZOS)
                img = ImageTk.PhotoImage(imr)
                self._preview_img = img
                try:
                    self.preview_image.delete("all")
                    self.preview_image.create_image(w // 2, h // 2, image=img, anchor="center")
                except Exception:
                    pass
                return
            if self._preview_arr is not None and IMAGEIO_AVAILABLE:
                arr = self._preview_arr
                oh, ow = arr.shape[:2]
                scale = min(w / ow, h / oh)
                nw = max(1, int(ow * scale))
                nh = max(1, int(oh * scale))
                if CV2_AVAILABLE:
                    arr2 = cv2.resize(arr, (nw, nh))
                else:
                    step_w = max(1, int(ow / nw)) if ow > nw else 1
                    step_h = max(1, int(oh / nh)) if oh > nh else 1
                    arr2 = arr[::step_h, ::step_w]
                imageio.imwrite(self._preview_tmp_png, arr2, format="png")
                img = tk.PhotoImage(file=self._preview_tmp_png)
                self._preview_img = img
                try:
                    self.preview_image.delete("all")
                    self.preview_image.create_image(w // 2, h // 2, image=img, anchor="center")
                except Exception:
                    pass
                return
            if self._preview_src_path and hasattr(self, "_save_image_thumbnail_windows"):
                try:
                    if self._save_image_thumbnail_windows(self._preview_src_path, self._preview_tmp_png, w, h):
                        img = tk.PhotoImage(file=self._preview_tmp_png)
                        self._preview_img = img
                        try:
                            self.preview_image.delete("all")
                            self.preview_image.create_image(w // 2, h // 2, image=img, anchor="center")
                        except Exception:
                            pass
                        return
                except Exception:
                    pass
            try:
                self._ensure_action_bar_visible()
            except Exception:
                pass
        except Exception:
            pass

    def _on_tree_click(self, event):
        try:
            col = self.tree.identify_column(event.x)
            row = self.tree.identify_row(event.y)
            if col != "#0" or not row:
                return
            vals = list(self.tree.item(row, "values"))
            if not vals or len(vals) < 1:
                return
            path = vals[0]
            if path not in self.checked_paths:
                self.checked_paths.add(path)
                try:
                    self.tree.item(row, image=self.icon_checked)
                except Exception:
                    pass
            else:
                try:
                    self.checked_paths.remove(path)
                except KeyError:
                    pass
                try:
                    self.tree.item(row, image=self.icon_unchecked)
                except Exception:
                    pass
            self.tree.item(row, values=tuple(vals))
        except Exception:
            pass
    def _on_tree_right_click(self, event):
        try:
            row = self.tree.identify_row(event.y)
            if not row:
                return
            self.tree.selection_set(row)
            try:
                self.tree_menu.tk_popup(event.x_root, event.y_root)
            finally:
                self.tree_menu.grab_release()
        except Exception:
            pass
    def _ensure_checkbox_icons(self):
        try:
            if PIL_AVAILABLE:
                from PIL import Image, ImageDraw
                size = (20, 20)
                # unchecked
                im0 = Image.new("RGBA", size, (255, 255, 255, 0))
                d0 = ImageDraw.Draw(im0)
                d0.rectangle([1, 1, 19, 19], outline=(120, 120, 120, 255), width=2)
                self.icon_unchecked = ImageTk.PhotoImage(im0)
                # checked
                im1 = Image.new("RGBA", size, (255, 255, 255, 0))
                d1 = ImageDraw.Draw(im1)
                d1.rectangle([1, 1, 19, 19], outline=(120, 120, 120, 255), width=2)
                d1.line([4, 10, 9, 15, 16, 6], fill=(10, 122, 45, 255), width=3)
                self.icon_checked = ImageTk.PhotoImage(im1)
            else:
                # fallback: simple solid squares using tk.PhotoImage
                ico0 = tk.PhotoImage(width=20, height=20)
                ico0.put("white", to=(0, 0, 19, 19))
                for i in range(0, 20):
                    ico0.put("#777777", to=(i, 0))
                    ico0.put("#777777", to=(i, 19))
                    ico0.put("#777777", to=(0, i))
                    ico0.put("#777777", to=(19, i))
                ico1 = tk.PhotoImage(width=20, height=20)
                ico1.put("white", to=(0, 0, 19, 19))
                for i in range(0, 20):
                    ico1.put("#777777", to=(i, 0))
                    ico1.put("#777777", to=(i, 19))
                    ico1.put("#777777", to=(0, i))
                    ico1.put("#777777", to=(19, i))
                # draw a green check approximation
                for i in range(0, 4):
                    ico1.put("#0a7a2d", to=(4+i, 10+i))
                    ico1.put("#0a7a2d", to=(9+i, 15-i))
                    ico1.put("#0a7a2d", to=(16-i, 6+i))
                self.icon_unchecked = ico0
                self.icon_checked = ico1
        except Exception:
            self.icon_unchecked = None
            self.icon_checked = None

    def _save_image_to_png_windows(self, src, dst):
        try:
            import ctypes
            gdiplus = ctypes.windll.gdiplus
            class GdiplusStartupInput(ctypes.Structure):
                _fields_ = [
                    ("GdiplusVersion", ctypes.c_uint32),
                    ("DebugEventCallback", ctypes.c_void_p),
                    ("SuppressBackgroundThread", ctypes.c_bool),
                    ("SuppressExternalCodecs", ctypes.c_bool),
                ]
            class CLSID(ctypes.Structure):
                _fields_ = [
                    ("Data1", ctypes.c_ulong),
                    ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort),
                    ("Data4", ctypes.c_ubyte * 8),
                ]
            png_clsid = CLSID(0x557CF406, 0x1A04, 0x11D3, (0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E))
            token = ctypes.c_void_p()
            si = GdiplusStartupInput(1, None, False, False)
            gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(si), None)
            image = ctypes.c_void_p()
            gdiplus.GdipCreateBitmapFromFile(ctypes.c_wchar_p(src), ctypes.byref(image))
            gdiplus.GdipSaveImageToFile(image, ctypes.c_wchar_p(dst), ctypes.byref(png_clsid), None)
            gdiplus.GdipDisposeImage(image)
            gdiplus.GdiplusShutdown(token)
            return True
        except Exception:
            return False

    def _save_image_thumbnail_windows(self, src, dst, w, h):
        try:
            import ctypes
            gdiplus = ctypes.windll.gdiplus
            class GdiplusStartupInput(ctypes.Structure):
                _fields_ = [
                    ("GdiplusVersion", ctypes.c_uint32),
                    ("DebugEventCallback", ctypes.c_void_p),
                    ("SuppressBackgroundThread", ctypes.c_bool),
                    ("SuppressExternalCodecs", ctypes.c_bool),
                ]
            class CLSID(ctypes.Structure):
                _fields_ = [
                    ("Data1", ctypes.c_ulong),
                    ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort),
                    ("Data4", ctypes.c_ubyte * 8),
                ]
            png_clsid = CLSID(0x557CF406, 0x1A04, 0x11D3, (0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E))
            token = ctypes.c_void_p()
            si = GdiplusStartupInput(1, None, False, False)
            gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(si), None)
            image = ctypes.c_void_p()
            gdiplus.GdipCreateBitmapFromFile(ctypes.c_wchar_p(src), ctypes.byref(image))
            ow = ctypes.c_uint()
            oh = ctypes.c_uint()
            gdiplus.GdipGetImageWidth(image, ctypes.byref(ow))
            gdiplus.GdipGetImageHeight(image, ctypes.byref(oh))
            owv = max(1, int(ow.value))
            ohv = max(1, int(oh.value))
            tw = max(1, int(w))
            th = max(1, int(h))
            scale = min(tw / owv, th / ohv)
            nw = max(1, int(owv * scale))
            nh = max(1, int(ohv * scale))
            thumb = ctypes.c_void_p()
            gdiplus.GdipGetImageThumbnail(image, ctypes.c_uint(nw), ctypes.c_uint(nh), ctypes.byref(thumb), None, None)
            gdiplus.GdipSaveImageToFile(thumb, ctypes.c_wchar_p(dst), ctypes.byref(png_clsid), None)
            gdiplus.GdipDisposeImage(thumb)
            gdiplus.GdipDisposeImage(image)
            gdiplus.GdiplusShutdown(token)
            return True
        except Exception:
            return False

    def _set_selected_as_keep(self):
        p = self._get_selected_file()
        if not p:
            return
        for g in self.duplicates:
            paths = [f["path"] for f in g["files"]]
            if p in paths:
                self.keep_map[id(g)] = p
                break
        messagebox.showinfo("提示", "已设置保留文件")

    def _apply_recommend(self):
        if not self.duplicates:
            return
        dedup = Deduplicator(progress_cb=lambda x: None, cancel_event=self.cancel_event)
        self.keep_map.clear()
        parents = self.tree.get_children("")
        vis = []
        try:
            for g in self.duplicates:
                files = [fi for fi in g.get("files", []) if not self._is_whitelisted(fi.get("path"))]
                if len(files) >= 2:
                    vis.append({"files": files, "md5": g.get("md5"), "sha256": g.get("sha256")})
        except Exception:
            vis = []
        for idx, g in enumerate(vis):
            try:
                keep = dedup.recommend_keep(g, RecommendStrategy(self.strategy_var.get()), self.preferred_folder_var.get())
            except Exception:
                keep = g["files"][0]["path"]
            self.keep_map[id(g)] = keep
            if idx < len(parents):
                pid = parents[idx]
                for child in self.tree.get_children(pid):
                    vals = self.tree.item(child, "values")
                    if not vals:
                        continue
                    p = vals[0]
                    if p == keep:
                        try:
                            self.checked_paths.discard(p)
                            self.tree.item(child, image=self.icon_unchecked)
                        except Exception:
                            pass
                    else:
                        try:
                            if not self._is_whitelisted(p):
                                self.checked_paths.add(p)
                                self.tree.item(child, image=self.icon_checked)
                        except Exception:
                            pass
        messagebox.showinfo("提示", "已应用推荐策略并勾选待删除项（每组保留一个）")

    def _delete_duplicates(self, target="A"):
        if not self.duplicates:
            return
        removed = 0
        errors = []
        vis = []
        try:
            for g in self.duplicates:
                files = [fi for fi in g.get("files", []) if not self._is_whitelisted(fi.get("path"))]
                if len(files) >= 2:
                    vis.append({"files": files, "md5": g.get("md5"), "sha256": g.get("sha256")})
        except Exception:
            vis = []
        for g in vis:
            keep = self.keep_map.get(id(g))
            files = g["files"]
            if not keep:
                keep = Deduplicator(progress_cb=lambda x: None, cancel_event=self.cancel_event).recommend_keep(g, RecommendStrategy(self.strategy_var.get()), self.preferred_folder_var.get())
            for fi in files:
                p = fi["path"]
                if p == keep:
                    continue
                if target and fi["folder"] != target:
                    continue
                if self._is_whitelisted(p):
                    continue
                try:
                    os.remove(p)
                    removed += 1
                except Exception as e:
                    errors.append((p, str(e)))
        self._start_scan()
        if errors:
            messagebox.showwarning("完成但存在错误", f"删除 {removed} 个，错误 {len(errors)} 个")
        else:
            messagebox.showinfo("完成", f"已删除 {removed} 个重复文件")
    
    def _is_whitelisted(self, path):
        try:
            if path is None:
                return False
            p = self._fix_path(path)
            p = self._norm_path(p)
            return p in getattr(self, "whitelist", set())
        except Exception:
            return False
    
    def _load_whitelist(self):
        try:
            if os.path.exists(self.whitelist_file):
                with open(self.whitelist_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                ws = set()
                for p in data:
                    try:
                        ws.add(self._norm_path(self._fix_path(p)))
                    except Exception:
                        pass
                self.whitelist = ws
        except Exception:
            self.whitelist = set()
    
    def _save_whitelist(self):
        try:
            base = os.path.dirname(self.whitelist_file)
            os.makedirs(base, exist_ok=True)
        except Exception:
            pass
        try:
            data = sorted(list(getattr(self, "whitelist", set())))
            with open(self.whitelist_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
    
    def _add_to_whitelist(self):
        try:
            sel_paths = self._collect_group_paths_from_selection()
            chk_paths = self._get_checked_files()
            base_set = set(sel_paths or [])
            for p in chk_paths:
                base_set.add(p)
            if not base_set:
                return
            expand = set()
            try:
                for g in self.duplicates:
                    gp = []
                    for fi in g.get("files", []):
                        pp = fi.get("path")
                        if pp:
                            gp.append(self._norm_path(self._fix_path(pp)))
                    hit = False
                    for bp in list(base_set):
                        bp2 = self._norm_path(self._fix_path(bp))
                        if bp2 in gp:
                            hit = True
                            break
                    if hit:
                        for fi in g.get("files", []):
                            pp = fi.get("path")
                            if pp:
                                expand.add(pp)
            except Exception:
                pass
            paths = list(expand) if expand else list(base_set)
            added = 0
            for p in paths:
                try:
                    np = self._norm_path(self._fix_path(p))
                    if np not in self.whitelist:
                        self.whitelist.add(np)
                        added += 1
                except Exception:
                    pass
            self._save_whitelist()
            if added > 0:
                self._render_result()
                messagebox.showinfo("提示", f"已加入信任 {added} 个文件，并从结果中隐藏")
        except Exception:
            pass
    
    def _open_whitelist_window(self):
        try:
            win = tk.Toplevel(self.root)
            win.title("白名单")
            win.geometry("720x420")
            frm = ttk.Frame(win)
            frm.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
            lb = tk.Listbox(frm)
            lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            sb = ttk.Scrollbar(frm, orient=tk.VERTICAL, command=lb.yview)
            sb.pack(side=tk.RIGHT, fill=tk.Y)
            lb.configure(yscrollcommand=sb.set)
            def refresh():
                try:
                    lb.delete(0, tk.END)
                    for p in sorted(list(self.whitelist)):
                        lb.insert(tk.END, p)
                except Exception:
                    pass
            refresh()
            ctrl = ttk.Frame(win)
            ctrl.pack(fill=tk.X, padx=10, pady=6)
            def remove_selected():
                try:
                    sel = list(lb.curselection())
                    if not sel:
                        return
                    sel.reverse()
                    for i in sel:
                        try:
                            p = lb.get(i)
                            if p in self.whitelist:
                                self.whitelist.remove(p)
                        except Exception:
                            pass
                    self._save_whitelist()
                    refresh()
                    self._render_result()
                except Exception:
                    pass
            def edit_selected():
                try:
                    sel = list(lb.curselection())
                    if not sel:
                        return
                    idx = sel[0]
                    old = lb.get(idx)
                    dlg = tk.Toplevel(win)
                    dlg.title("编辑白名单项")
                    ttk.Label(dlg, text="路径").pack(padx=8, pady=6)
                    var = tk.StringVar(value=old)
                    e = ttk.Entry(dlg, textvariable=var, width=80)
                    e.pack(padx=8, pady=6)
                    def on_ok():
                        try:
                            newp = self._norm_path(self._fix_path(var.get().strip()))
                            try:
                                self.whitelist.remove(old)
                            except Exception:
                                pass
                            self.whitelist.add(newp)
                            self._save_whitelist()
                            refresh()
                            self._render_result()
                            dlg.destroy()
                        except Exception:
                            dlg.destroy()
                    ttk.Button(dlg, text="确定", command=on_ok).pack(padx=8, pady=8)
                    ttk.Button(dlg, text="取消", command=dlg.destroy).pack(padx=8, pady=8)
                except Exception:
                    pass
            ttk.Button(ctrl, text="移除选中", command=remove_selected).pack(side=tk.LEFT, padx=6)
            ttk.Button(ctrl, text="编辑选中", command=edit_selected).pack(side=tk.LEFT, padx=6)
            ttk.Button(ctrl, text="关闭", command=win.destroy).pack(side=tk.RIGHT, padx=6)
        except Exception:
            pass
    
    def _visible_groups_count(self):
        try:
            c = 0
            for g in self.duplicates:
                files = [fi for fi in g.get("files", []) if not self._is_whitelisted(fi.get("path"))]
                if len(files) >= 2:
                    c += 1
            return c
        except Exception:
            return 0

    def _load_history(self):
        try:
            data = None
            if os.path.exists(self.history_file):
                with open(self.history_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
            elif os.path.exists(self.legacy_history_file):
                with open(self.legacy_history_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self._save_history()
                try:
                    os.remove(self.legacy_history_file)
                except Exception:
                    pass
            elif self.migrate_appdata_file and os.path.exists(self.migrate_appdata_file):
                with open(self.migrate_appdata_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self._save_history()
                try:
                    os.remove(self.migrate_appdata_file)
                except Exception:
                    pass
            if not data:
                return
            a_items = data.get("A", [])
            b_items = data.get("B", [])
            mode = data.get("mode")
            for p in a_items:
                self.list_a.insert(tk.END, p)
            for p in b_items:
                self.list_b.insert(tk.END, p)
            if mode in ("A_ONLY", "A_B"):
                self.mode_var.set(mode)
        except Exception:
            pass

    def _save_history(self):
        try:
            a_items = list(self.list_a.get(0, tk.END))
            b_items = list(self.list_b.get(0, tk.END))
            data = {"A": a_items, "B": b_items, "mode": self.mode_var.get()}
            with open(self.history_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _on_mode_change(self):
        self._save_history()

    def _on_close(self):
        self._save_history()
        try:
            self.root.destroy()
        except Exception:
            os._exit(0)

    def _apply_logo(self):
        try:
            # 确保 assets 目录与默认图标存在（支持 PyInstaller _MEIPASS）
            self._ensure_logo_assets()
            base = os.path.dirname(os.path.abspath(__file__))
            try:
                import sys
                if hasattr(sys, "_MEIPASS") and sys._MEIPASS:
                    base = sys._MEIPASS
            except Exception:
                pass
            ico_path = os.path.join(base, "assets", "logo.ico")
            png_path = os.path.join(base, "assets", "logo.png")
            svg_path = os.path.join(base, "assets", "logo.svg")
            try:
                self._convert_svg_to_assets(svg_path, png_path, ico_path)
            except Exception:
                pass
            if os.path.exists(ico_path):
                try:
                    self.root.iconbitmap(ico_path)
                except Exception:
                    pass
            if os.path.exists(png_path):
                try:
                    img = tk.PhotoImage(file=png_path)
                    self.root.iconphoto(True, img)
                    self._logo_img = img
                    self._logo_png_path = png_path
                except Exception:
                    pass
            if not hasattr(self, "_logo_img"):
                try:
                    img = tk.PhotoImage(width=32, height=32)
                    img.put("#22a2ee", to=(0, 0, 31, 31))
                    self.root.iconphoto(True, img)
                    self._logo_img = img
                    self._logo_png_path = None
                except Exception:
                    pass
        except Exception:
            pass

    def _ensure_logo_assets(self):
        try:
            base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
            try:
                import sys
                if hasattr(sys, "_MEIPASS") and sys._MEIPASS:
                    base = os.path.join(sys._MEIPASS, "assets")
            except Exception:
                pass
            os.makedirs(base, exist_ok=True)
            ico_path = os.path.join(base, "logo.ico")
            png_path = os.path.join(base, "logo.png")
            svg_path = os.path.join(base, "logo.svg")
            # 简易 32x32 ICO 与 PNG（base64）占位图，若不存在则生成
            ICO_B64 = (
                "AAABAAEAEBAAAAEAIABoBAAAFgAAACgAAAAQAAAAIAAAAAEAGAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAP///wD///8A////AP///wD/"
                "//8A////AP///wD///8A////AP///wD///8A////AP///wD///8A////AP///wD///8A////AP///wD///8A////AP///wD///8AAAAAAAAAAAAA"
                "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
            )
            PNG_B64 = (
                "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAACXBIWXMAAAsSAAALEgHS3X78AAABFUlEQVRYhe2XwU3DMBRFz1iQJ8AiEJH6QYQH"
                "FQbCkCZoE1YQkHcA8Qn0bJmXwX8z9oWm2z3bIYf1z0t1H2Qh+Qe0lQy2yqGq3BkwjJvCkO8C4Qk6Qb0kQZkYHkYw6QWkYHkYQ6QWkYHkYQyYHkYHk"
                "YQ6QWkYHkYQ6QWkYHkYQyYHkYHkYQ6QWkYHkYQ6QWkYHkYQyYHkYHkYQ6QWkYHkYQ6QWkYHkYQyYHkYHkYQ6QWkYHkYQ6QWkYHkYQyYHkYHkYQ6QWk"
                "YHkYQ6QWkYHkYQyYHkYHkYQ6QWkYHkYQ+gF0V5wQyZx9f4AAAAASUVORK5CYII="
            )
            if not os.path.exists(ico_path):
                try:
                    with open(ico_path, "wb") as f:
                        f.write(base64.b64decode(ICO_B64))
                except Exception:
                    pass
            if not os.path.exists(png_path):
                try:
                    with open(png_path, "wb") as f:
                        f.write(base64.b64decode(PNG_B64))
                except Exception:
                    pass
            try:
                if os.path.exists(svg_path):
                    self._convert_svg_to_assets(svg_path, png_path, ico_path)
            except Exception:
                pass
        except Exception:
            pass

    def _show_splash(self):
        try:
            splash = tk.Toplevel(self.root)
            splash.overrideredirect(True)
            splash.configure(bg="#0b1020")
            w, h = 420, 260
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            x = (sw - w) // 2
            y = (sh - h) // 2
            splash.geometry(f"{w}x{h}+{x}+{y}")
            cv = tk.Canvas(splash, width=w, height=h, highlightthickness=0, bg="#0b1020")
            cv.pack(fill=tk.BOTH, expand=True)
            png = getattr(self, "_logo_png_path", None)
            frames = []
            if PIL_AVAILABLE and png and os.path.exists(png):
                try:
                    base_im = Image.open(png).convert("RGBA")
                    def ease_out(t):
                        return 1 - (1 - t) * (1 - t) * (1 - t)
                    scales = []
                    for i in range(24):
                        scales.append(0.35 + ease_out(i / 23) * 0.85)
                    scales += [1.0, 1.02, 0.98, 1.01, 0.99, 1.0]
                    for s in scales:
                        bw, bh = base_im.size
                        nw = max(1, int(bw * s))
                        nh = max(1, int(bh * s))
                        im2 = base_im.resize((nw, nh), Image.LANCZOS)
                        if PIL_EXTRA_AVAILABLE:
                            halo_size = max(8, int(max(nw, nh) * 0.15))
                            halo = Image.new("RGBA", (nw + halo_size * 2, nh + halo_size * 2), (0, 0, 0, 0))
                            from PIL import ImageDraw
                            d = ImageDraw.Draw(halo)
                            cx = (nw + halo_size * 2) // 2
                            cy = (nh + halo_size * 2) // 2
                            rad = int(max(nw, nh) * 0.6)
                            d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(34, 162, 238, 80))
                            halo = halo.filter(ImageFilter.GaussianBlur(radius=halo_size // 2))
                            bg = Image.new("RGBA", halo.size, (0, 0, 0, 0))
                            ox = (halo.size[0] - nw) // 2
                            oy = (halo.size[1] - nh) // 2
                            bg.alpha_composite(halo, (0, 0))
                            bg.alpha_composite(im2, (ox, oy))
                            im2 = bg
                        if PIL_EXTRA_AVAILABLE:
                            if s > 0.95:
                                b = 1.0 + (0.03 if int(s * 100) % 2 == 0 else -0.02)
                                im2 = ImageEnhance.Brightness(im2).enhance(b)
                        frames.append(ImageTk.PhotoImage(im2))
                except Exception:
                    frames = []
            if not frames and getattr(self, "_logo_img", None):
                try:
                    for i in range(16):
                        frames.append(self._logo_img)
                except Exception:
                    pass
            idx = {"i": 0}
            def step():
                try:
                    if not frames:
                        splash.destroy()
                        return
                    img = frames[idx["i"] % len(frames)]
                    cv.delete("all")
                    cv.create_image(w // 2, h // 2, image=img)
                    idx["i"] += 1
                    if idx["i"] < len(frames):
                        splash.after(40, step)
                    else:
                        splash.after(600, splash.destroy)
                except Exception:
                    try:
                        splash.destroy()
                    except Exception:
                        pass
            step()
        except Exception:
            pass

    def _delete_selected_files(self):
        paths = self._get_checked_files()
        try:
            paths = [p for p in paths if not self._is_whitelisted(p)]
        except Exception:
            pass
        if not paths:
            return
        if not messagebox.askyesno("确认删除", f"确认删除选中的 {len(paths)} 个文件？该操作不可恢复。"):
            return
        removed = 0
        errors = []
        deleted_paths = set()
        for p in paths:
            try:
                os.remove(p)
                removed += 1
                deleted_paths.add(p)
            except Exception as e:
                errors.append((p, str(e)))
        
        # 从列表移除已操作的组，避免重复操作
        if deleted_paths:
            try:
                new_duplicates = []
                for g in self.duplicates:
                    group_files = g.get("files", [])
                    hit = False
                    for f in group_files:
                        if f.get("path") in deleted_paths:
                            hit = True
                            break
                    if not hit:
                        new_duplicates.append(g)
                self.duplicates = new_duplicates
                self._render_result()
                self.checked_paths.clear()
            except Exception:
                self._start_scan()
        else:
            try:
                for it in self.tree.get_children(""):
                    for child in self.tree.get_children(it):
                        self.tree.item(child, image=self.icon_unchecked)
                self.checked_paths.clear()
            except Exception:
                pass

        if errors:
            messagebox.showwarning("完成但存在错误", f"删除 {removed} 个，错误 {len(errors)} 个")
        else:
            messagebox.showinfo("完成", f"已删除 {removed} 个文件")

def main():
    if not TK_AVAILABLE:
        _safe_log(_TK_ERROR)
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, "无法加载图形界面组件，请安装包含 Tcl/Tk 的 Python。", "启动错误", 0)
        except Exception:
            pass
        return
    if not DEDUP_AVAILABLE:
        try:
            _safe_log(_DD_ERROR)
        except Exception:
            pass
        try:
            _diagnose_core_module()
        except Exception:
            pass
        try:
            import ctypes
            msg = "核心模块加载失败，请检查 dedup.py。\n详细错误已写入 startup_error.log 或临时日志。"
            try:
                if '_DD_ERROR' in globals():
                    msg = msg + f"\n异常: {str(_DD_ERROR)}"
            except Exception:
                pass
            ctypes.windll.user32.MessageBoxW(0, msg, "启动错误", 0)
        except Exception:
            pass
        return
    try:
        root = tk.Tk()
        app = DedupApp(root)
        root.mainloop()
    except Exception as e:
        try:
            import traceback
            _safe_log(traceback.format_exc())
        except Exception:
            pass
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("错误", f"程序启动失败: {e}")
            r.destroy()
        except Exception:
            pass

if __name__ == "__main__":
    main()
def _diagnose_core_module():
    try:
        import sys
        sys_path = os.path.dirname(os.path.abspath(__file__))
        if sys_path not in sys.path:
            sys.path.append(sys_path)
    except Exception:
        pass
    dedup_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dedup.py")
    try:
        with open(dedup_path, "r", encoding="utf-8") as f:
            src = f.read()
        compile(src, dedup_path, "exec")
        _safe_log("dedup.py 语法检查通过")
    except Exception as e:
        _safe_log(f"dedup.py 语法检查失败: {e}")
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("dedup_diag", dedup_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _safe_log("dedup.py 模块加载诊断通过")
    except Exception as e:
        _safe_log(f"dedup.py 模块加载诊断失败: {e}")
