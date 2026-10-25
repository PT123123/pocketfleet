"""Windows desktop console. Standard-library tkinter, no browser or pip needed."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import queue
import socket
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from pc.client import Client, run_workflow, save_batch_results, save_result, submit_task
from pc.server import Store, make_server
from worker.tasks import CATALOG, supports_per_file, validate_task


def local_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
            connection.connect(('192.0.2.1', 9))
            return connection.getsockname()[0]
    except OSError:
        return '电脑局域网IP'


class Console:
    def __init__(self, root):
        self.root = root
        root.title('PocketFleet · Windows 管理端')
        root.geometry(f'1100x{min(900, root.winfo_screenheight() - 100)}')
        root.minsize(850, 680)
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.events = queue.Queue()
        self.server = self.client = None
        self.refreshing = False
        self.names = {}
        self.jobs_data = {}
        style = ttk.Style()
        style.theme_use('clam')
        style.configure('Treeview', rowheight=28)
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
        self.prompt.insert('1.0', '请阅读输入文档，输出中文摘要、分类建议和待办事项，保存为 Markdown。')
        self.prompt.pack(fill='x', pady=5)
        ttk.Button(task, text='提交任务', command=self.submit).pack(anchor='e')
        ttk.Label(body, text='最近 100 个任务（双击查看详情）').pack(anchor='w')
        self.jobs = self.tree(body, ('kind', 'state', 'device', 'id'), ('类型', '状态', '执行设备', '任务 ID'), 4)
        self.jobs.bind('<Double-1>', lambda _: self.details())
        result_actions = ttk.Frame(body)
        result_actions.pack(fill='x', pady=6)
        ttk.Button(result_actions, text='下载所选任务结果 ZIP', command=self.download).pack(side='right')
        ttk.Button(result_actions, text='收集最近按文件批次', command=self.download_batch).pack(side='right', padx=5)
        ttk.Button(result_actions, text='新建顺序工作流', command=self.workflow_dialog).pack(side='left')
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
        for key in ('width', 'lines_per_file', 'segment_seconds', 'sample_seconds'):
            if key in options:
                options[key] = int(options[key])
        if 'offset_seconds' in options:
            options['offset_seconds'] = float(options['offset_seconds'])
        if options.get('delimiter') == '自动':
            del options['delimiter']
        elif options.get('delimiter') == '制表符':
            options['delimiter'] = '\t'
        return options

    def tree(self, parent, columns, labels, height):
        tree = ttk.Treeview(parent, columns=columns, show='headings', height=height, selectmode='browse')
        for column, label in zip(columns, labels):
            tree.heading(column, text=label)
            tree.column(column, width=120, minwidth=50)
        tree.pack(fill='both', expand=True)
        return tree

    def start(self):
        try:
            port = int(self.port.get())
            if not 1 <= port <= 65535:
                raise ValueError('端口范围：1–65535')
            self.store = Store('data')
            self.server = make_server('0.0.0.0', port, self.store)
            self.client = Client(f'http://127.0.0.1:{port}', self.store.token)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
            self.start_button.configure(state='disabled')
            self.address.set(f'手机填写：http://{local_ip()}:{port}  ·  令牌请点“复制配对令牌”  ·  仅可信局域网使用')
            self.refresh()
        except Exception as exc:
            messagebox.showerror('启动失败', str(exc))

    def copy_token(self):
        if not self.client:
            self.status.set('请先启动服务。')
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
            self.jobs.insert('', 'end', iid=job['id'], values=(job['kind'], job['state'], job['device'] or '—', job['id']))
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
        window = tk.Toplevel(self.root)
        window.title('任务详情')
        text = tk.Text(window, width=100, height=25, wrap='word')
        text.insert('1.0', json.dumps(self.jobs_data[selection[0]], ensure_ascii=False, indent=2))
        text.configure(state='disabled')
        text.pack(fill='both', expand=True)

    def download(self):
        selection = self.jobs.selection()
        if not selection:
            self.status.set('请先选择任务。')
            return
        job_id = selection[0]
        if self.jobs_data[job_id]['state'] != 'done':
            self.status.set('该任务尚未成功完成。双击查看错误或当前状态。')
            return
        path = filedialog.asksaveasfilename(defaultextension='.zip', initialfile=job_id[:8] + '-result.zip',
                                          filetypes=[('ZIP', '*.zip')])
        if path:
            self.async_call(lambda: save_result(self.client.request('/api/jobs/' + job_id), path),
                            lambda result: self.status.set('已保存：' + result))

    def close(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def main():
    root = tk.Tk()
    Console(root)
    root.mainloop()


if __name__ == '__main__':
    main()
