# PocketFleet

把多台安卓手机作为 Python 工作节点，由 Windows 分发任务、查看状态、下载结果。

把手机放进口袋，把任务交给集群。当前版本 **0.4.1**，支持 **15 类任务**，适用任务可按文件拆分，由多台手机并行领取，也可串联为顺序工作流。新增任务与参数示例见 [任务目录](docs/任务目录.md)。

**安卓端是可安装的 APK，有自己的深色界面。** APK 负责配置、通过 mDNS 自动发现电脑、启动/停止与显示状态；Termux 提供 Python、ffmpeg 运行环境。无需 Root。Windows 只做管理，任务在手机上执行。配对令牌默认开启，可在可信局域网由管理端显式关闭。

## 交付内容

- `pocketfleet-debug.apk`：在仓库 Releases 页面下载，或本地构建到 `dist/`。安装包不放进 Git 源码历史。
- `启动管理端.cmd`：Windows 图形管理窗口，含设备列表、任务提交和结果下载。
- Windows 管理端另含本机编译窗口，支持 CMake/Cargo（Windows x64、Android `arm64-v8a`）、Gradle Android Debug APK、Flutter（Android arm64 Debug APK / Windows Release）、Tauri（Android APK / Windows installer）与 Visual Studio MSBuild（Windows x64）；安卓节点还可在 Termux 编译 C/C++ 和单文件 Rust 原生程序；需自行安装对应工具链。
- `android/`：安卓原生 Java 应用源码及 Gradle Wrapper。
- `worker/worker.py`：APK 内附的 Python 执行节点，无 pip 依赖。
- `worker/tasks.py`：新增任务实现、共享任务目录、参数校验与能力识别；支持 XLSX 转换、扫描件 OCR、视频字幕 OCR。
- `pc/`：Python 管理服务、桌面窗口及命令行工具，无 pip 依赖。
- `docs/使用指南.md`：从安装、配对到任务执行的完整步骤，含 USB 连接方案。
- `docs/功能与后续方向.md`：安卓能跑什么、当前支持范围及后续扩展方向。
- `docs/编译任务需求.md`：本机 CMake/Cargo/Flutter/Tauri/Gradle/MSBuild 构建范围、工具链和限制。
- `docs/开发说明.md`：通信协议、构建方法、数据位置与测试说明。

## 第一次跑起来

1. 电脑安装 **Python 3.10+**，Windows 安装器保留 Tcl/Tk。也可通过 `-Python` 或 `POCKETFLEET_PYTHON` 指定解释器。
2. 双击 `启动管理端.cmd`，点击 **启动局域网服务**。如防火墙弹窗，仅允许可信的专用网络。窗口显示电脑地址，点击复制配对令牌。
3. 每台手机安装 **官方 Termux** 和 Releases 下载的 `pocketfleet-debug.apk`（或本地构建包）。Termux 建议从 [F-Droid](https://f-droid.org/packages/com.termux/) 或 [官方 GitHub Releases](https://github.com/termux/termux-app/releases) 获取；不同签名来源的 Termux 插件不要混装。
4. 打开 Termux 完成初始化。在“PocketFleet”里复制准备命令，去 Termux 粘贴执行，等待 Python、ffmpeg 安装完成。
5. 回到 APK，填写电脑地址、令牌、设备名，授权 Termux 执行权限，点击 **启动节点**。两端约 5–10 秒出现在线状态。
6. Windows 端选 `organize`，选择 `examples/notes`，指定手机或任意设备，点击提交。任务 `done` 后选择它，下载结果 ZIP。

电脑和手机要能互相访问：同一 Wi-Fi 或手机热点均可，访客网络/AP 隔离可能阻止连接。多网卡电脑请用 `ipconfig` 核对窗口显示的地址。手机不能填写电脑端的 `127.0.0.1`，USB 隧道方案除外。

## 当前任务

Windows 选择框同时显示英文任务 ID 和中文名称。操作和参数会随任务变化，不需要在界面里手写 JSON。

- **organize**：按类型复制归档，保留相对目录，生成 CSV 清单和正文汇总。支持提取 UTF-8 文本、Markdown、CSV、JSON、字幕、简单 DOCX 和（安装 Poppler 后）PDF 正文；XLSX 使用 table 操作转换。
- **ffmpeg**：提取 MP3 音频、生成缩略图、H.264 压缩、按时长切片、音频响度标准化；支持可用时使用 Android 硬件编码。
- **agent**：支持工具调用的 Chat Completions 模型，最多 10 轮，能列文件、读文本/DOCX、写 Markdown/JSON/CSV。可用于会议摘要、待办提取、文档整理。模型 URL、名称、API Key 在手机界面配置，可能产生模型服务费用。
- **checksum / dedupe**：SHA-256/SHA-512 校验、重复文件报告、用已有清单核验文件变化、保留唯一内容副本。
- **table**：CSV/TSV 转 JSON、JSON 转 CSV、JSONL 转 JSON、同列 CSV 合并、XLSX 转 CSV/JSON。
- **text / logs**：文本编码与换行统一、合并、拆分、字数统计、关键词检索；日志级别、日期与常见错误统计。
- **archive**：生成 ZIP/tar.gz、安全解压 ZIP/tar/tar.gz。
- **image / media_info**：批量缩放和转换 JPG/PNG/WebP，读取音视频时长、编码、分辨率与音轨。需要 ffmpeg/ffprobe。
- **subtitle**：SRT/VTT 互转、提取正文、平移时间轴、从视频画面 OCR 字幕。
- **ocr**：通过 Tesseract 和 Poppler 识别图片及扫描 PDF；需额外安装 OCR 工具和语言数据。
- **system_info**：无需输入文件，收集节点架构、Python、CPU 数、磁盘和工具信息。

适用任务可勾选“每个文件单独分发”，目标选“任意设备”，由多台手机各领一个任务。一次最多 100 个文件、总输入 24 MiB；每个结果分别下载，输入与任务 ID 对应清单自动保存在电脑 `data/submissions/`。去重、合并等需要全量数据的操作不允许拆分。

**升级旧节点：** 先在旧 APK 停止节点，覆盖安装新 APK，再启动。更新 APK 后必须重启节点，才能把新版两个 Python 文件同步到 Termux；仅更新 Windows 代码不会更新手机。旧节点仍可领原有三类任务，不会领取新增任务。

单个任务最多 **1000 个文件、输入/输出各 24 MiB**；每台设备同时运行一个任务。普通整理与 ffmpeg 在本地处理；Agent 读取的文档内容会发送给所配置的模型服务。第一版不提供任意 Shell、任意 Python 远程执行。

## 本地重新构建

Windows 可以用 Java 17 和 Android SDK 35 编译 APK，不需要把编译工作放到手机上。

```powershell
.\scripts\build-android.ps1
```

需要 Java 17、SDK platform 35、build tools 35；首次构建可能下载 Gradle 8.9、Android Gradle Plugin 8.7.3 及 Maven 依赖。SDK 不在默认位置时用 `-Sdk '你的SDK目录'`。输出为 `dist/pocketfleet-debug.apk`，目前是 debug 签名，适合个人试用。

## 验证范围

自动测试覆盖 Windows 上的任务通信、XLSX/OCR 转换、顺序工作流与队列依赖、批次汇总、两节点按文件并行分发、真实 ffmpeg 音视频与图片处理、模拟模型 Agent、队列持久化、能力调度、掉线恢复、令牌校验及目录越界检查。模型测试不会调用真实付费 API。

APK 构建结果和测试结果见 `docs/验证记录.md`。**尚未完成真机验收**，安装、授权、手机后台存活和特定模型兼容性请按使用指南验证。

## 配置与隐私

配对令牌和任务数据库运行时保存在 `data/`，手机配置位于应用与 Termux 私有目录，均不应提交 Git。`.gitignore` 已排除运行数据、本地配置、密钥、日志、构建缓存和签名文件。发布前可运行 `python scripts/check-privacy.py` 检查 Git 暂存区及已跟踪文件。

自定义 Python 路径也可写入 `.local/python-path.txt`（一行完整路径）；`.local/` 仅用于本地设置，不随仓库上传。隐私边界与维护方式见 [隐私说明](docs/隐私说明.md)。编译入口与工具链要求见 [编译任务需求](docs/编译任务需求.md)。

## 0.4.2 变更（2026-11-12）

- **APK 界面去 Termux 化**：首页状态卡直接提供「启动节点 / 停止」，启动后全程无需打开
  任何终端；原「打开 Termux」按钮已移除，Termux 相关内容收敛为「首次配置（一次性）」
  ——复制一条配置命令 + 授权执行即可，只有排查问题时才需要看 Termux 日志。
- **Home Assistant 状态上报**：「节点控制」页新增 HA webhook 配置。节点状态
  （在线 / 执行任务中 / 离线 / 未上线）变化时即时推送，无变化约 5 分钟心跳一次；
  HA 侧装 `ha_config/custom_components/pocketfleet` 集成后，每台手机自动生成
  「在线」binary_sensor、「当前任务」「最近心跳」传感器，60 秒无心跳自动判离线
  （可在集成选项里调）。仪表盘「PocketFleet」视图已预置这些卡片。
- `versionCode 7 / versionName 0.4.2`，已发布到 lanpub（Obtainium 直接更新）。
