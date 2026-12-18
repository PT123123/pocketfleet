"""Windows desktop console. Standard-library tkinter, no browser or pip needed."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import queue
import re
import socket
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

from pc.build import BuildError, BuildRun, check_toolchains, detect_language, run_build
from pc.client import (Client, project_output_base, retrieve_result, run_workflow,
                       save_batch_results, save_result, submit_task)
from pc.mdns import Advertiser
from pc.server import Store, make_server
from worker.tasks import CATALOG, supports_per_file, validate_task


class Console:
    def __init__(self, root):
        self.root = root
        root.title('PocketFleet · Windows 管理端')
        root.geometry(f'1100x{min(900, root.winfo_screenheight() - 100)}')
        root.minsize(850, 680)
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.events = queue.Queue()
        self.server = self.client = self.mdns = None
        self.refreshing = False
        self.build_running = False
        self.active_build_run = None
        self.names = {}
        self.jobs_data = {}
        style = ttk.Style()
        style.theme_use('clam')
        self.colors = {
            'bg': '#0b1220', 'surface': '#111c2e', 'field': '#0a1424',
            'text': '#e5edf7', 'muted': '#9aabc0', 'accent': '#60a5fa',
            'border': '#293a52', 'select': '#1d3b60', 'disabled': '#68788d',
        }
        root.configure(background=self.colors['bg'])
        style.configure('.', background=self.colors['bg'], foreground=self.colors['text'],
                        fieldbackground=self.colors['field'], bordercolor=self.colors['border'],
                        troughcolor=self.colors['field'], focuscolor=self.colors['accent'],
                        font=('Microsoft YaHei UI', 9))
        style.configure('TFrame', background=self.colors['bg'])
        style.configure('TLabel', background=self.colors['bg'], foreground=self.colors['text'])
        style.configure('TLabelframe', background=self.colors['bg'], foreground=self.colors['text'],
                        bordercolor=self.colors['border'])
        style.configure('TLabelframe.Label', background=self.colors['bg'], foreground=self.colors['accent'])
        style.configure('TButton', background=self.colors['surface'], foreground=self.colors['text'],
                        bordercolor=self.colors['border'], padding=(9, 5))
        style.map('TButton', background=[('active', self.colors['select']), ('disabled', self.colors['bg'])],
                  foreground=[('disabled', self.colors['disabled'])])
        style.configure('TEntry', insertcolor=self.colors['text'], padding=5)
        style.configure('TCombobox', arrowsize=14, padding=4)
        style.map('TCombobox', fieldbackground=[('readonly', self.colors['field'])],
                  foreground=[('readonly', self.colors['text'])],
                  selectbackground=[('readonly', self.colors['select'])],
                  selectforeground=[('readonly', self.colors['text'])])
        style.configure('TCheckbutton', background=self.colors['bg'], foreground=self.colors['text'])
        style.map('TCheckbutton', background=[('active', self.colors['bg'])],
                  foreground=[('disabled', self.colors['disabled'])])
        style.configure('Treeview', rowheight=28, background=self.colors['field'],
                        fieldbackground=self.colors['field'], foreground=self.colors['text'],
                        bordercolor=self.colors['border'])
        style.configure('Treeview.Heading', background=self.colors['surface'],
                        foreground=self.colors['text'], relief='flat')
        style.map('Treeview', background=[('selected', self.colors['select'])],
                  foreground=[('selected', '#ffffff')])
        body = ttk.Frame(root, padding=20)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='PocketFleet', font=('Microsoft YaHei UI', 24, 'bold')).pack(anchor='w')
        ttk.Label(body, text='连接多台手机 · 分发任务 · 收回结果').pack(anchor='w', pady=(0, 12))
        top = ttk.Frame(body)
        top.pack(fill='x')
        ttk.Label(top, text='端口').pack(side='left')
        self.port = tk.StringVar(value='8765')
        ttk.Entry(top, textvariable=self.port, width=7).pack(side='left', padx=6)
        self.start_button = ttk.Button(top, text='启动局域网服务', command=self.start)
        self.start_button.pack(side='left', padx=6)
        self.no_token = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text='允许无令牌连接（仅可信局域网）', variable=self.no_token).pack(side='left', padx=6)
        ttk.Button(top, text='复制配对令牌', command=self.copy_token).pack(side='left', padx=6)
        ttk.Button(top, text='刷新', command=self.refresh).pack(side='left')
        self.address = tk.StringVar(value='服务尚未启动。手机和电脑应连接同一局域网。')
        ttk.Label(body, textvariable=self.address, foreground='#2563eb').pack(anchor='w', pady=10)
        ttk.Label(body, text='设备（选择一台后定向分发；“任意设备”由空闲节点领取）').pack(anchor='w')
        self.devices = self.tree(body, ('name', 'online', 'python', 'ffmpeg', 'agent', 'tasks', 'free', 'id'),
                                 ('名称', '状态', 'Python', 'ffmpeg', 'Agent', '节点/任务', '空间 MB', '设备 ID'), 3)
        task = ttk.LabelFrame(body, text='新建任务', padding=10)
        task.pack(fill='x', pady=12)
        row = ttk.Frame(task)
        row.pack(fill='x')
        self.kind = tk.StringVar(value='organize')
        self.kind_labels = {f'{kind} · {spec["label"]}': kind for kind, spec in CATALOG.items()}
        self.kind_label = tk.StringVar(value=next(iter(self.kind_labels)))
        self.kind_box = ttk.Combobox(row, textvariable=self.kind_label, values=list(self.kind_labels), state='readonly', width=26)
        self.kind_box.pack(side='left')
        self.kind_box.bind('<<ComboboxSelected>>', self.change_kind)
        self.target = tk.StringVar(value='任意设备')
        self.target_box = ttk.Combobox(row, textvariable=self.target, values=['任意设备'], state='readonly', width=28)
        self.target_box.pack(side='left', padx=8)
        self.operation = tk.StringVar()
        self.operation_box = ttk.Combobox(row, textvariable=self.operation, state='readonly', width=17)
        self.operation_box.pack(side='left')
        self.operation_box.bind('<<ComboboxSelected>>', self.render_options)
        self.task_help = tk.StringVar()
        ttk.Label(task, textvariable=self.task_help, wraplength=990).pack(anchor='w', pady=5)
        files = ttk.Frame(task)
        files.pack(fill='x', pady=8)
        self.input = tk.StringVar()
        ttk.Entry(files, textvariable=self.input).pack(side='left', fill='x', expand=True)
        ttk.Button(files, text='选文件', command=self.pick_file).pack(side='left', padx=4)
        ttk.Button(files, text='选文件夹', command=self.pick_folder).pack(side='left')
        self.parameters = ttk.Frame(task)
        self.parameters.pack(fill='x', pady=4)
        self.option_vars = {}
        self.per_file = tk.BooleanVar(value=False)
        self.per_file_box = ttk.Checkbutton(task, text='每个文件单独分发（选择“任意设备”可由多台手机并行）', variable=self.per_file)
        self.per_file_box.pack(anchor='w', pady=3)
        ttk.Label(task, text='Agent 要求（仅 Agent 使用；正文会发送给手机上配置的模型服务）').pack(anchor='w')
        self.prompt = tk.Text(task, height=3, font=('Microsoft YaHei UI', 10))
        self.dark_text(self.prompt)
        self.prompt.insert('1.0', '请阅读输入文档，输出中文摘要、分类建议和待办事项，保存为 Markdown。')
        self.prompt.pack(fill='x', pady=5)
        ttk.Button(task, text='提交任务', command=self.submit).pack(anchor='e')
        ttk.Label(body, text='最近 100 个任务（双击查看详情）').pack(anchor='w')
        self.jobs = self.tree(body, ('kind', 'state', 'device', 'source', 'elapsed', 'output', 'id'),
                              ('类型', '状态', '执行设备', '输入来源', '耗时', '产物回传', '任务 ID'), 4)
        for column, width in {'kind': 85, 'state': 65, 'device': 105, 'source': 175,
                              'elapsed': 85, 'output': 165, 'id': 190}.items():
            self.jobs.column(column, width=width)
        self.jobs.bind('<Double-1>', lambda _: self.details())
        result_actions = ttk.Frame(body)
        result_actions.pack(fill='x', pady=6)
        ttk.Button(result_actions, text='取回所选产物 / ZIP', command=self.download).pack(side='right')
        ttk.Button(result_actions, text='打开产物位置', command=self.open_output_location).pack(side='right', padx=5)
        ttk.Button(result_actions, text='收集最近按文件批次', command=self.download_batch).pack(side='right', padx=5)
        ttk.Button(result_actions, text='新建顺序工作流', command=self.workflow_dialog).pack(side='left')
        ttk.Button(result_actions, text='本机编译', command=self.build_dialog).pack(side='left', padx=5)
        self.last_batch_manifest = None
        self.status = tk.StringVar(value='文件单次上限 24 MiB / 1000 个。每台手机同时执行一个任务。')
        ttk.Label(body, textvariable=self.status, wraplength=940).pack(anchor='w')
        root.after(100, self.drain)
        root.after(5000, self.auto_refresh)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.change_kind()

    def change_kind(self, _event=None):
        kind = self.kind_labels[self.kind_label.get()]
        self.kind.set(kind)
        spec = CATALOG[kind]
        self.operation_box['values'] = spec['operations']
        self.operation.set(next(iter(spec['operations']), ''))
        self.operation_box.configure(state='readonly' if spec['operations'] else 'disabled')
        self.task_help.set(spec['help'])
        self.prompt.configure(state='normal' if kind == 'agent' else 'disabled')
        self.render_options()

    def render_options(self, _event=None):
        for child in self.parameters.winfo_children():
            child.destroy()
        self.option_vars = {}
        kind, operation = self.kind.get(), self.operation.get()
        eligible = supports_per_file(kind, operation)
        self.per_file_box.configure(state='normal' if eligible else 'disabled')
        if not eligible:
            self.per_file.set(False)
        fields = []
        if kind in ('text', 'table', 'logs', 'subtitle'):
            fields.append(('encoding', '输入编码', 'utf-8-sig', ['utf-8-sig', 'utf-8', 'gb18030', 'utf-16', 'latin-1']))
        if kind == 'table' and operation in ('csv_to_json', 'merge_csv'):
            fields.append(('delimiter', '分隔符', '自动', ['自动', ',', ';', '|', '制表符']))
        if kind == 'image' and operation == 'resize':
            fields.append(('width', '最大宽度', '1280', None))
        if kind == 'ffmpeg' and operation == 'split':
            fields.append(('segment_seconds', '每段秒数', '60', None))
        if kind == 'ffmpeg' and operation == 'compress':
            fields.extend([('preset', '压缩预设', 'balanced', ['fast', 'balanced', 'small']),
                           ('hardware', '编码器', 'auto', ['auto', 'cpu', 'android'])])
        if kind == 'text' and operation == 'split':
            fields.append(('lines_per_file', '每份行数', '1000', None))
        if kind == 'text' and operation == 'search':
            fields.append(('query', '搜索关键词', '待办', None))
        if kind == 'subtitle' and operation == 'shift':
            fields.append(('offset_seconds', '偏移秒数（负数提前）', '0', None))
        if kind == 'subtitle' and operation == 'ocr_video':
            fields.extend([('sample_seconds', '抽帧间隔秒', '2', None),
                           ('language', 'OCR 语言', 'eng+chi_sim', None)])
        if kind == 'ocr':
            fields.append(('language', 'OCR 语言', 'eng+chi_sim', None))
        if kind == 'compile':
            fields.append(('timeout_seconds', '编译超时秒数（60–1800）', '1800', None))
            fields.append(('profile', '项目构建模式', 'debug', ['debug', 'release']))
        for key, label, default, choices in fields:
            ttk.Label(self.parameters, text=label).pack(side='left', padx=(0, 4))
            variable = tk.StringVar(value=default)
            self.option_vars[key] = variable
            if choices:
                widget = ttk.Combobox(self.parameters, textvariable=variable, values=choices, state='readonly', width=13)
            else:
                widget = ttk.Entry(self.parameters, textvariable=variable, width=20)
            widget.pack(side='left', padx=(0, 12))

    def task_options(self):
        options = {key: variable.get() for key, variable in self.option_vars.items()}
        for key in ('width', 'lines_per_file', 'segment_seconds', 'sample_seconds', 'timeout_seconds'):
            if key in options:
                options[key] = int(options[key])
        if 'offset_seconds' in options:
            options['offset_seconds'] = float(options['offset_seconds'])
        if options.get('delimiter') == '自动':
            del options['delimiter']
        elif options.get('delimiter') == '制表符':
            options['delimiter'] = '\t'
        return options

    def build_dialog(self):
        window = tk.Toplevel(self.root)
        window.configure(background=self.colors['bg'])
        window.title('本机编译 · C++ / Rust / Flutter / Tauri / Android / Windows')
        window.geometry('900x650')
        window.minsize(700, 500)
        body = ttk.Frame(window, padding=14)
        body.pack(fill='both', expand=True)
        project = tk.StringVar()
        language = tk.StringVar(value='自动识别')
        target = tk.StringVar(value='Windows x64')
        output = tk.StringVar(value=str((Path('data') / 'builds').resolve()))
        offline = tk.BooleanVar(value=False)
        active_run = {'value': None}
        events = queue.Queue()

        ttk.Label(body, text='项目目录（根目录需有 CMakeLists.txt、Cargo.toml、pubspec.yaml、Tauri、Gradle wrapper 或 Visual Studio 工程）').pack(anchor='w')
        row = ttk.Frame(body)
        row.pack(fill='x', pady=(3, 9))
        ttk.Entry(row, textvariable=project).pack(side='left', fill='x', expand=True)
        ttk.Button(row, text='选择目录', command=lambda: project.set(filedialog.askdirectory() or project.get())).pack(side='left', padx=(5, 0))

        settings = ttk.Frame(body)
        settings.pack(fill='x', pady=2)
        ttk.Label(settings, text='项目类型').pack(side='left')
        language_box = ttk.Combobox(settings, textvariable=language,
                     values=['自动识别', 'C++ / CMake', 'Rust / Cargo', 'Flutter / Dart', 'Tauri / Rust + Web', 'Android / Gradle', 'Windows / MSBuild'],
                     state='readonly', width=20)
        language_box.pack(side='left', padx=(5, 16))
        ttk.Label(settings, text='目标').pack(side='left')
        target_box = ttk.Combobox(settings, textvariable=target, values=['Windows x64', 'Android arm64-v8a'],
                     state='readonly', width=20)
        target_box.pack(side='left', padx=5)
        offline_box = ttk.Checkbutton(settings, text='离线依赖模式', variable=offline)
        offline_box.pack(side='left', padx=12)

        ttk.Label(body, text='结果目录').pack(anchor='w', pady=(8, 0))
        outrow = ttk.Frame(body)
        outrow.pack(fill='x', pady=(3, 8))
        ttk.Entry(outrow, textvariable=output).pack(side='left', fill='x', expand=True)
        ttk.Button(outrow, text='选择目录', command=lambda: output.set(filedialog.askdirectory() or output.get())).pack(side='left', padx=(5, 0))

        status = tk.StringVar(value='构建在此电脑执行，不会提交给手机。Android APK 当前生成 Debug 包。')
        ttk.Label(body, textvariable=status, wraplength=850).pack(anchor='w', pady=4)
        log_frame = ttk.Frame(body)
        log_frame.pack(fill='both', expand=True, pady=5)
        log = tk.Text(log_frame, wrap='none', height=20, state='disabled', font=('Consolas', 9))
        self.dark_text(log)
        scrollbar = ttk.Scrollbar(log_frame, orient='vertical', command=log.yview)
        log.configure(yscrollcommand=scrollbar.set)
        log.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')
        buttons = ttk.Frame(body)
        buttons.pack(fill='x', pady=(5, 0))
        check_button = ttk.Button(buttons, text='检查工具链')
        check_button.pack(side='left')
        start_button = ttk.Button(buttons, text='开始构建')
        start_button.pack(side='right')
        cancel_button = ttk.Button(buttons, text='取消构建', state='disabled')
        cancel_button.pack(side='right', padx=6)

        def append_log(line):
            log.configure(state='normal')
            log.insert('end', line + '\n')
            log.see('end')
            log.configure(state='disabled')

        def chosen_language():
            return {'自动识别': 'auto', 'C++ / CMake': 'cpp', 'Rust / Cargo': 'rust',
                    'Flutter / Dart': 'flutter',
                    'Tauri / Rust + Web': 'tauri',
                    'Android / Gradle': 'gradle', 'Windows / MSBuild': 'msbuild'}[language.get()]

        def chosen_target():
            return {'Windows x64': 'windows-x64', 'Android arm64-v8a': 'android-arm64',
                    'Android Debug APK': 'android-apk', 'Android Flutter Debug APK': 'android-flutter-apk',
                    'Android Tauri APK': 'android-tauri-apk'}[target.get()]

        def update_target_choices(*_args):
            selected = chosen_language()
            if selected == 'auto' and project.get().strip() and Path(project.get().strip()).is_dir():
                try:
                    selected = detect_language(project.get().strip(), 'auto')
                except BuildError:
                    pass
            if selected == 'flutter':
                root = Path(project.get().strip()) if project.get().strip() else None
                allowed = []
                if root and (root / 'android').is_dir():
                    allowed.append('Android Flutter Debug APK')
                if root and (root / 'windows').is_dir():
                    allowed.append('Windows x64')
                if not allowed:
                    allowed = ['Android Flutter Debug APK', 'Windows x64']
            elif selected == 'tauri':
                root = Path(project.get().strip()) if project.get().strip() else None
                allowed = ['Windows x64']
                if root and (root / 'src-tauri' / 'gen' / 'android').is_dir():
                    allowed.append('Android Tauri APK')
            else:
                allowed = ['Android Debug APK'] if selected == 'gradle' else (
                    ['Windows x64'] if selected == 'msbuild' else ['Windows x64', 'Android arm64-v8a'])
            target_box['values'] = allowed
            if target.get() not in allowed:
                target.set(allowed[0])
            offline_box.configure(state='disabled' if selected == 'msbuild' else 'normal')
            if selected == 'gradle':
                status.set('Android Gradle 工程将构建 assembleDebug APK；需 Java 17+ 与 Android SDK。')
            elif selected == 'flutter':
                status.set('Flutter 支持 Android arm64 Debug APK 或 Windows x64 Release；目标依项目平台目录决定。')
            elif selected == 'tauri':
                status.set('Tauri 安装前端依赖后构建 Windows 安装包或已初始化的 Android APK。')
            elif selected == 'msbuild':
                offline.set(False)
                status.set('Visual Studio solution/project 将用 MSBuild 构建 Windows x64 Release。')
            else:
                status.set('CMake/Cargo 可构建 Windows x64 或 Android arm64-v8a 原生产物。')

        def check():
            source = project.get().strip()
            if not source:
                messagebox.showerror('缺少项目目录', '请选择一个项目目录。', parent=window)
                return
            check_button.configure(state='disabled')
            status.set('正在检查项目和工具链……')
            requested = chosen_language()
            build_target = chosen_target()
            def inspect():
                try:
                    resolved = detect_language(source, requested)
                    facts = check_toolchains(resolved, build_target, source)
                    events.put(('check', f'可构建：{resolved} → {build_target}\n工具链：' + json.dumps(facts, ensure_ascii=False, indent=2), None))
                except Exception as exc:
                    events.put(('check', None, str(exc)))
            threading.Thread(target=inspect, daemon=True).start()

        def start():
            if self.build_running:
                messagebox.showinfo('已有构建运行', '当前已有一个本机编译任务，请等待完成或取消后再开始。', parent=window)
                return
            source = project.get().strip()
            if not source or not Path(source).is_dir():
                messagebox.showerror('项目目录无效', '请选择存在的项目目录。', parent=window)
                return
            if not output.get().strip():
                messagebox.showerror('结果目录无效', '请选择结果保存目录。', parent=window)
                return
            if not messagebox.askyesno('确认执行本地构建',
                    'CMakeLists.txt、Cargo build.rs、Gradle 插件、Flutter/Tauri packages、Tauri beforeBuildCommand、MSBuild targets 和依赖可能执行项目代码。只对你信任的项目继续。\n\n现在开始构建？',
                    parent=window):
                return
            run = BuildRun()
            active_run['value'] = run
            self.active_build_run = run
            self.build_running = True
            start_button.configure(state='disabled')
            check_button.configure(state='disabled')
            cancel_button.configure(state='normal')
            status.set('正在准备构建……')
            lang = chosen_language()
            build_target = chosen_target()
            result_root = output.get().strip()
            offline_mode = offline.get()
            def execute_build():
                try:
                    result = run_build(source, build_target, result_root, lang, offline_mode,
                                       on_line=lambda line: events.put(('line', line, None)), run=run)
                    events.put(('done', str(result), None))
                except Exception as exc:
                    events.put(('done', None, str(exc)))
                finally:
                    self.build_running = False
            threading.Thread(target=execute_build, daemon=True).start()

        def cancel():
            if active_run['value']:
                status.set('正在终止构建进程……')
                active_run['value'].cancel()

        def close():
            if active_run['value']:
                active_run['value'].cancel()
                self.active_build_run = None
            window.destroy()

        def pump():
            if not window.winfo_exists():
                return
            try:
                while True:
                    kind, result, error = events.get_nowait()
                    if kind == 'line':
                        append_log(result)
                    elif kind == 'check':
                        check_button.configure(state='normal')
                        status.set('工具链检查完成。' if not error else '检查未通过。')
                        append_log(result if not error else error)
                    else:
                        active_run['value'] = None
                        self.active_build_run = None
                        cancel_button.configure(state='disabled')
                        check_button.configure(state='normal')
                        start_button.configure(state='normal')
                        if error:
                            cancelled = '已取消构建' in error
                            status.set(('构建已取消：' if cancelled else '构建失败：') + error)
                            append_log(('构建已取消：' if cancelled else '构建失败：') + error)
                        else:
                            status.set('构建完成：' + result)
                            append_log('结果目录：' + result)
                            try:
                                os.startfile(result)
                            except (AttributeError, OSError):
                                pass
            except queue.Empty:
                pass
            window.after(150, pump)

        check_button.configure(command=check)
        start_button.configure(command=start)
        cancel_button.configure(command=cancel)
        language_box.bind('<<ComboboxSelected>>', update_target_choices)
        project.trace_add('write', update_target_choices)
        update_target_choices()
        window.protocol('WM_DELETE_WINDOW', close)
        window.after(150, pump)

    def tree(self, parent, columns, labels, height):
        tree = ttk.Treeview(parent, columns=columns, show='headings', height=height, selectmode='browse')
        for column, label in zip(columns, labels):
            tree.heading(column, text=label)
            tree.column(column, width=120, minwidth=50)
        tree.pack(fill='both', expand=True)
        return tree

    def dark_text(self, widget):
        widget.configure(background=self.colors['field'], foreground=self.colors['text'],
                         insertbackground=self.colors['text'], selectbackground=self.colors['select'],
                         selectforeground='#ffffff', highlightbackground=self.colors['border'],
                         highlightcolor=self.colors['accent'], relief='flat', borderwidth=1)

    def dark_listbox(self, widget):
        widget.configure(background=self.colors['field'], foreground=self.colors['text'],
                         selectbackground=self.colors['select'], selectforeground='#ffffff',
                         highlightbackground=self.colors['border'], highlightcolor=self.colors['accent'],
                         relief='flat', borderwidth=1)

    def start(self):
        try:
            port = int(self.port.get())
            if not 1 <= port <= 65535:
                raise ValueError('端口范围：1–65535')
            self.store = Store('data')
            self.server = make_server('0.0.0.0', port, self.store, require_token=not self.no_token.get())
            try:
                self.mdns = Advertiser(port)
            except OSError:
                self.mdns = None
            self.client = Client(f'http://127.0.0.1:{port}', self.store.token)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
            self.start_button.configure(state='disabled')
            mdns_name = re.sub(r'[^a-z0-9-]+', '-', socket.gethostname().lower()).strip('-') or 'computer'
            auth_hint = '无需令牌' if self.no_token.get() else '令牌请点“复制配对令牌”'
            discovery_hint = 'mDNS 已发布' if self.mdns else 'mDNS 发布不可用，可尝试电脑名.local'
            self.address.set(f'手机点“自动发现电脑”或填写：http://{mdns_name}.local:{port}  ·  {auth_hint}  ·  {discovery_hint}  ·  仅可信局域网使用')
            self.refresh()
        except Exception as exc:
            messagebox.showerror('启动失败', str(exc))

    def copy_token(self):
        if not self.client:
            self.status.set('请先启动服务。')
            return
        if self.no_token.get():
            self.status.set('此服务已允许无令牌连接，手机配对令牌栏留空即可。')
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.store.token)
        self.status.set('配对令牌已复制，请在手机 APK 中粘贴。不要向不可信的人分享。')

    def async_call(self, operation, success):
        def run():
            try:
                result = operation()
                self.events.put((success, result, None))
            except Exception as exc:
                self.events.put((success, None, str(exc)))
        self.pool.submit(run)

    def drain(self):
        try:
            while True:
                callback, result, error = self.events.get_nowait()
                if error:
                    self.refreshing = False
                    self.status.set('操作失败：' + error)
                else:
                    callback(result)
        except queue.Empty:
            pass
        self.root.after(100, self.drain)

    def auto_refresh(self):
        self.refresh()
        self.root.after(5000, self.auto_refresh)

    def refresh(self):
        if not self.client or self.refreshing:
            return
        self.refreshing = True
        self.async_call(lambda: (self.client.request('/api/devices'), self.client.request('/api/jobs')), self.render)

    def render(self, data):
        self.refreshing = False
        device_rows, jobs = data
        selected_device = self.devices.selection()
        selected_job = self.jobs.selection()
        self.devices.delete(*self.devices.get_children())
        self.jobs.delete(*self.jobs.get_children())
        self.names = {}
        for device in device_rows:
            info = device['info']
            label = device['name'] + ' · ' + device['id'][:8]
            self.names[label] = device['id']
            self.devices.insert('', 'end', iid=device['id'], values=(device['name'],
                ('忙碌' if info.get('busy') else '空闲') if device['online'] else '离线', info.get('python'),
                '可用' if info.get('ffmpeg') else '缺失', '已配置' if info.get('agent') else '未配置',
                f'{info.get("worker_version", "0.1.0")} / {len(info.get("tasks", [1, 2, 3]))} 类', info.get('free_mb'), device['id']))
        self.target_box['values'] = ['任意设备'] + list(self.names)
        if self.target.get() not in self.target_box['values']:
            self.target.set('任意设备')
        self.jobs_data = {job['id']: job for job in jobs}
        for job in jobs:
            source_path = job.get('source_path')
            source = Path(source_path).name if source_path else (
                '无输入' if job.get('source_recorded') else '历史（未记录）')
            elapsed = self.format_elapsed(job)
            output_path = job.get('output_path')
            output = (f'{Path(output_path).parent.name}/{Path(output_path).name}' if output_path else (
                '已回传，未下载' if job.get('artifact_available') else '—')
            )
            self.jobs.insert('', 'end', iid=job['id'], values=(job['kind'], job['state'],
                job['device'] or '—', source, elapsed, output, job['id']))
        for tree, selection in ((self.devices, selected_device), (self.jobs, selected_job)):
            if selection and tree.exists(selection[0]):
                tree.selection_set(selection[0])

    def pick_file(self):
        path = filedialog.askopenfilename()
        if path:
            self.input.set(path)

    def pick_folder(self):
        path = filedialog.askdirectory()
        if path:
            self.input.set(path)

    def submit(self):
        if not self.client:
            self.status.set('请先启动服务。')
            return
        source, kind = self.input.get().strip(), self.kind.get()
        if not CATALOG[kind].get('optional_input') and not source:
            self.status.set('请先选择输入文件或文件夹。')
            return
        try:
            payload = {'prompt': self.prompt.get('1.0', 'end').strip(), 'operation': self.operation.get(),
                       'options': self.task_options()}
            validate_task(kind, payload)
        except (ValueError, TypeError) as exc:
            self.status.set('参数错误：' + str(exc))
            return
        target = self.names.get(self.target.get(), '')
        per_file = self.per_file.get()
        self.status.set('正在打包和提交任务…')
        def dispatch():
            return submit_task(self.client, kind, source, target, payload['operation'], payload['options'], payload['prompt'], per_file)
        def done(data):
            if data.get('manifest'):
                self.last_batch_manifest = data['manifest']
            self.status.set('已提交：' + data['id'] if 'id' in data else
                            f'已分发 {len(data["jobs"])} 个任务；输入与任务对应清单：{data["manifest"]}')
            self.refresh()
        self.async_call(dispatch, done)

    def download_batch(self):
        manifest = self.last_batch_manifest
        if not manifest or not Path(manifest).is_file():
            self.status.set('本窗口尚无按文件批次清单；请先提交一个按文件分发的任务。')
            return
        path = filedialog.asksaveasfilename(defaultextension='.zip', initialfile='batch-results.zip',
                                            filetypes=[('ZIP', '*.zip')])
        if path:
            self.async_call(lambda: save_batch_results(self.client, manifest, path),
                            lambda result: self.status.set('批次结果已汇总：' + result))

    def workflow_dialog(self):
        if not self.client:
            self.status.set('请先启动服务。')
            return
        window = tk.Toplevel(self.root)
        window.configure(background=self.colors['bg'])
        window.title('顺序工作流')
        window.geometry('780x520')
        body = ttk.Frame(window, padding=12)
        body.pack(fill='both', expand=True)
        source = tk.StringVar(value=self.input.get().strip())
        ttk.Label(body, text='工作流输入文件或文件夹').pack(anchor='w')
        source_row = ttk.Frame(body)
        source_row.pack(fill='x', pady=4)
        ttk.Entry(source_row, textvariable=source).pack(side='left', fill='x', expand=True)
        ttk.Button(source_row, text='选文件', command=lambda: source.set(filedialog.askopenfilename() or source.get())).pack(side='left', padx=4)
        ttk.Button(source_row, text='选文件夹', command=lambda: source.set(filedialog.askdirectory() or source.get())).pack(side='left')
        form = ttk.Frame(body)
        form.pack(fill='x', pady=8)
        kind = tk.StringVar(value='organize')
        operation = tk.StringVar()
        options = tk.StringVar(value='{}')
        prompt = tk.StringVar(value='请阅读输入文档，生成中文摘要和待办事项。')
        kinds = [f'{name} · {spec["label"]}' for name, spec in CATALOG.items()]
        kind_box = ttk.Combobox(form, textvariable=kind, values=kinds, state='readonly', width=27)
        kind_box.pack(side='left', padx=(0, 5))
        operation_box = ttk.Combobox(form, textvariable=operation, state='readonly', width=18)
        operation_box.pack(side='left', padx=5)
        ttk.Entry(form, textvariable=options, width=24).pack(side='left', padx=5)
        ttk.Entry(form, textvariable=prompt, width=30).pack(side='left', padx=5)
        steps = []
        listing = tk.Listbox(body, height=12)
        self.dark_listbox(listing)
        listing.pack(fill='both', expand=True, pady=5)
        def selected_kind():
            label = kind.get()
            return label.split(' · ', 1)[0] if ' · ' in label else label
        def update_ops(_event=None):
            spec = CATALOG[selected_kind()]
            operation_box['values'] = spec['operations']
            operation.set(next(iter(spec['operations']), ''))
        def add_step():
            task_kind = selected_kind()
            try:
                params = json.loads(options.get())
                if not isinstance(params, dict):
                    raise ValueError('参数必须是 JSON 对象')
                validate_task(task_kind, {'operation': operation.get(), 'options': params})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                messagebox.showerror('步骤参数错误', str(exc), parent=window)
                return
            step = {'kind': task_kind, 'operation': operation.get() or None, 'options': params}
            if task_kind == 'agent':
                step['prompt'] = prompt.get().strip()
            steps.append(step)
            listing.insert('end', f'{len(steps)}. {task_kind} · {step["operation"] or "默认"} · {params}')
        def remove_step():
            selected = listing.curselection()
            if selected:
                index = selected[0]
                listing.delete(index)
                steps.pop(index)
                for row, step in enumerate(steps, 1):
                    listing.delete(row - 1)
                    listing.insert(row - 1, f'{row}. {step["kind"]} · {step["operation"] or "默认"} · {step["options"]}')
        def start_workflow():
            if not steps:
                self.status.set('请先添加工作流步骤。')
                return
            try:
                for step in steps:
                    validate_task(step['kind'], step)
                if source.get() and not Path(source.get()).exists():
                    raise ValueError('工作流输入不存在')
            except (ValueError, TypeError) as exc:
                messagebox.showerror('工作流无法启动', str(exc), parent=window)
                return
            selected_target = self.names.get(self.target.get(), '')
            self.status.set('工作流已启动；各步骤会依次排入任务队列…')
            snapshot = list(steps)
            window.destroy()
            self.async_call(lambda: run_workflow(self.client, source.get() or None, snapshot,
                                                 selected_target, on_progress=lambda i, n, state:
                                                 self.events.put((lambda *_: self.status.set(
                                                     f'工作流步骤 {i}/{n}：{state}'), None, None)),
                                                 dependency_mode=True),
                            lambda result: self.status.set(f'工作流{("完成" if result["state"] == "done" else "失败")}：{result["manifest"]}'))
        kind_box.bind('<<ComboboxSelected>>', update_ops)
        update_ops()
        buttons = ttk.Frame(body)
        buttons.pack(fill='x', pady=6)
        ttk.Button(buttons, text='添加步骤', command=add_step).pack(side='left')
        ttk.Button(buttons, text='移除所选', command=remove_step).pack(side='left', padx=5)
        ttk.Button(buttons, text='运行工作流', command=start_workflow).pack(side='right')
        ttk.Label(body, text='参数填写 JSON 对象，例如 {"segment_seconds": 30}；输入超限或失败会保留本地步骤结果。').pack(anchor='w')

    def details(self):
        selection = self.jobs.selection()
        if not selection:
            return
        job = dict(self.jobs_data[selection[0]])
        job['source_display'] = job.get('source_path') or (
            '无输入文件/目录' if job.get('source_recorded') else '历史任务：创建时没有保存来源路径')
        job['elapsed_display'] = self.format_elapsed(job, exact=True)
        if job.get('output_path'):
            job['output_display'] = job['output_path']
        elif job.get('artifact_available'):
            job['output_display'] = '已由平板回传，ZIP 暂存在 PocketFleet 队列；还没有另存到本机路径。点击“下载所选任务结果 ZIP”选择保存位置。'
        else:
            job['output_display'] = '没有可下载产物（任务可能仍在运行，或编译失败）。'
        job['created_display'] = self.format_timestamp(job.get('created'))
        job['started_display'] = self.format_timestamp(job.get('started_at'))
        job['finished_display'] = self.format_timestamp(job.get('finished_at'))
        window = tk.Toplevel(self.root)
        window.configure(background=self.colors['bg'])
        window.title('编译任务详情' if job.get('kind') == 'compile' else '任务详情')
        text = tk.Text(window, width=100, height=25, wrap='word')
        self.dark_text(text)
        text.insert('1.0', json.dumps(job, ensure_ascii=False, indent=2))
        text.configure(state='disabled')
        text.pack(fill='both', expand=True)

    @staticmethod
    def format_timestamp(value):
        return datetime.fromtimestamp(value).astimezone().strftime('%Y-%m-%d %H:%M:%S') if value else '未记录'

    @staticmethod
    def format_elapsed(job, exact=False):
        seconds = job.get('elapsed_seconds')
        if seconds is None:
            wall_seconds = job.get('wall_seconds')
            if wall_seconds is not None and job.get('elapsed_basis') == 'queue_and_run':
                return '全程 ' + Console.format_duration(wall_seconds) + ('（含排队）' if exact else '')
            return '未记录' if exact or job.get('state') in ('done', 'failed') else '排队中'
        return Console.format_duration(seconds)

    @staticmethod
    def format_duration(seconds):
        seconds = max(0, int(seconds))
        if seconds >= 3600:
            return f'{seconds // 3600}小时 {(seconds % 3600) // 60}分'
        if seconds >= 60:
            return f'{seconds // 60}分 {seconds % 60}秒'
        return f'{seconds}秒'

    def download(self):
        selection = self.jobs.selection()
        if not selection:
            self.status.set('请先选择任务。')
            return
        job_id = selection[0]
        job = self.jobs_data[job_id]
        if job['state'] != 'done':
            self.status.set('该任务尚未成功完成。双击查看错误或当前状态。')
            return
        if job.get('output_path') and Path(job['output_path']).exists():
            self.status.set('产物已在项目目录：' + job['output_path'])
            return
        if job.get('kind') == 'compile' and job.get('source_path') and job.get('operation'):
            destination = project_output_base(job['source_path'], job['operation']) / job_id
            self.status.set('正在把编译产物取回到项目目录：' + str(destination))
            self.async_call(lambda: retrieve_result(self.client, job_id, destination),
                            lambda result: self._artifact_saved(job_id, result))
            return
        path = filedialog.asksaveasfilename(defaultextension='.zip', initialfile=job_id[:8] + '-result.zip',
                                          filetypes=[('ZIP', '*.zip')])
        if path:
            def download_and_record():
                output_path = save_result(self.client.request('/api/jobs/' + job_id), path)
                self.client.request('/api/jobs/' + job_id + '/output', {'output_path': output_path})
                return output_path
            self.async_call(download_and_record,
                            lambda result: self._result_zip_saved(job_id, result))

    def _artifact_saved(self, job_id, result):
        if job_id in self.jobs_data:
            self.jobs_data[job_id]['output_path'] = result['output_path']
        self.status.set('编译产物已写入项目目录：' + result['output_path'])
        self.refresh()

    def _result_zip_saved(self, job_id, output_path):
        if job_id in self.jobs_data:
            self.jobs_data[job_id]['output_path'] = output_path
        self.status.set('结果 ZIP 已保存：' + output_path)
        self.refresh()

    def open_output_location(self):
        selection = self.jobs.selection()
        if not selection:
            self.status.set('请先选择一个任务。')
            return
        path = self.jobs_data[selection[0]].get('output_path')
        if not path or not Path(path).exists():
            self.status.set('此任务还没有本机产物位置；先点击“取回所选产物 / ZIP”。')
            return
        try:
            os.startfile(path)
        except OSError as exc:
            self.status.set('无法打开产物位置：' + str(exc))

    def close(self):
        if self.active_build_run:
            self.active_build_run.cancel()
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.mdns:
            self.mdns.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def main():
    root = tk.Tk()
    Console(root)
    root.mainloop()


if __name__ == '__main__':
    main()
