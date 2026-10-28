"""Local C++ / Rust builds on the Windows coordinator (no remote worker execution)."""
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid


IGNORE_DIRS = {'.git', '.idea', '.gradle', '.vs', '__pycache__', 'node_modules', 'target', 'build', 'out'}
IGNORE_FILES = {'local.properties'}
MAX_SOURCE_BYTES = 512 * 1024 * 1024
MAX_OUTPUT_BYTES = 1024 * 1024 * 1024
MAX_WORK_BYTES = 2 * 1024 * 1024 * 1024
MAX_LOG_BYTES = 10 * 1024 * 1024
BUILD_TIMEOUT_SECONDS = 30 * 60
WINDOWS_ARTIFACTS = {'.exe', '.dll', '.lib', '.a'}


class BuildError(RuntimeError):
    pass


@dataclass
class BuildRun:
    cancel_event: threading.Event = field(default_factory=threading.Event)
    process: subprocess.Popen | None = None
    process_lock: threading.Lock = field(default_factory=threading.Lock)

    def cancel(self):
        self.cancel_event.set()
        with self.process_lock:
            process = self.process
        if process is not None and process.poll() is None:
            if os.name == 'nt':
                try:
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                except (OSError, subprocess.SubprocessError):
                    process.kill()
            else:
                process.terminate()


def detect_language(project, requested='auto'):
    project = Path(project)
    markers = {
        'cpp': (project / 'CMakeLists.txt').is_file(),
        'rust': (project / 'Cargo.toml').is_file(),
        'gradle': ((project / 'settings.gradle').is_file() or
                   (project / 'settings.gradle.kts').is_file() or
                   (project / 'build.gradle').is_file() or
                   (project / 'build.gradle.kts').is_file()) and
                  ((project / 'gradlew.bat').is_file() or (project / 'gradlew').is_file()),
        'msbuild': any(project.glob('*.sln')) or any(project.glob('*.slnx')) or
                   any(project.glob('*.vcxproj')) or any(project.glob('*.csproj')),
    }
    if requested == 'auto':
        detected = [kind for kind, found in markers.items() if found]
        if len(detected) == 1:
            return detected[0]
        if len(detected) > 1:
            raise BuildError('项目包含多种构建入口，请在“项目类型”中明确选择。')
        raise BuildError('未找到 CMakeLists.txt、Cargo.toml、Gradle wrapper 或 Visual Studio 工程文件。')
    if requested in markers and markers[requested]:
        return requested
    expected = {'cpp': 'CMakeLists.txt', 'rust': 'Cargo.toml',
                'gradle': 'settings.gradle(.kts) 与 gradlew',
                'msbuild': '*.sln、*.slnx、*.vcxproj 或 *.csproj'}.get(requested, '已支持的工程文件')
    raise BuildError(f'所选项目类型需要根目录文件 {expected}。')


def _find_vswhere():
    roots = [os.environ.get('ProgramFiles(x86)'), os.environ.get('ProgramFiles')]
    for root in filter(None, roots):
        path = Path(root) / 'Microsoft Visual Studio' / 'Installer' / 'vswhere.exe'
        if path.is_file():
            return path
    return None


def _visual_studio():
    vswhere = _find_vswhere()
    if not vswhere:
        return None
    try:
        result = subprocess.run([str(vswhere), '-latest', '-products', '*', '-requires',
                                 'Microsoft.VisualStudio.Component.VC.Tools.x86.x64', '-property',
                                 'installationPath'], capture_output=True, text=True, timeout=10)
        install = result.stdout.strip()
        if result.returncode or not install:
            return None
        root = Path(install)
        devcmd = root / 'Common7' / 'Tools' / 'VsDevCmd.bat'
        msbuild_candidates = [root / 'MSBuild' / 'Current' / 'Bin' / 'MSBuild.exe']
        msbuild_candidates.extend(root.glob('MSBuild/*/Bin/MSBuild.exe'))
        msbuild = next((path for path in msbuild_candidates if path.is_file()), None)
        year = '2022'
        match = re.search(r'\b(2026|2025|2022|2019|2017)\b', install)
        if match:
            year = match.group(1)
        major = {'2026': '18', '2025': '18', '2022': '17', '2019': '16', '2017': '15'}[year]
        return {'root': root, 'devcmd': devcmd, 'msbuild': msbuild, 'year': year, 'major': major}
    except (OSError, subprocess.SubprocessError):
        return None


def _android_sdk_root():
    candidates = [os.environ.get('ANDROID_SDK_ROOT'), os.environ.get('ANDROID_HOME')]
    local = os.environ.get('LOCALAPPDATA')
    if local:
        candidates.append(str(Path(local) / 'Android' / 'Sdk'))
    for candidate in candidates:
        if candidate and Path(candidate).is_dir():
            return Path(candidate)
    return None


def _android_sdk():
    sdk = _android_sdk_root()
    if sdk:
        ndk_root = sdk / 'ndk'
        versions = sorted((p for p in ndk_root.iterdir() if p.is_dir()),
                          key=lambda path: tuple(int(part) for part in re.findall(r'\d+', path.name)),
                          reverse=True) if ndk_root.is_dir() else []
        for ndk in versions:
            toolchain = ndk / 'build' / 'cmake' / 'android.toolchain.cmake'
            prebuilt = ndk / 'toolchains' / 'llvm' / 'prebuilt' / 'windows-x86_64' / 'bin'
            if toolchain.is_file() and prebuilt.is_dir():
                return {'sdk': sdk, 'ndk': ndk, 'toolchain': toolchain, 'prebuilt': prebuilt}
    return None


def check_toolchains(language, target):
    """Return a list of usable toolchain facts or raise a concise setup error."""
    missing = []
    cmake = shutil.which('cmake')
    cargo = shutil.which('cargo')
    rustc = shutil.which('rustc')
    vs = _visual_studio()
    android = _android_sdk()
    ninja = shutil.which('ninja')
    java = shutil.which('java')
    sdk_root = _android_sdk_root()
    if language == 'gradle' and target != 'android-apk':
        missing.append('Gradle Android 工程必须选择 Android APK 目标。')
    if language == 'msbuild' and target != 'windows-x64':
        missing.append('Visual Studio 工程的目标必须选 Windows x64。')
    if language == 'cpp' and not cmake:
        missing.append('CMake 未加入 PATH。')
    if language == 'gradle':
        if not java:
            missing.append('Android Gradle 构建需要 Java；请安装 JDK 17+ 并加入 PATH。')
        if not _android_sdk_root():
            missing.append('未找到 Android SDK；请设置 ANDROID_SDK_ROOT 或安装到默认 SDK 目录。')
    if language == 'msbuild' and (not vs or not vs.get('msbuild')):
        missing.append('未找到 Visual Studio MSBuild；请安装 Visual Studio Build Tools 与 MSVC。')
    if language == 'rust' and (not cargo or not rustc):
        missing.append('未找到 rustup/Cargo/rustc；请安装 Rust stable 并加入 PATH。')
    if target == 'windows-x64' and not vs:
        missing.append('未找到带 x64 C++ 工具的 Visual Studio Build Tools（MSVC）。')
    if target == 'windows-x64' and language == 'rust' and shutil.which('rustup'):
        try:
            installed = subprocess.run(['rustup', 'target', 'list', '--installed'],
                                       capture_output=True, text=True, timeout=15).stdout.split()
            if 'x86_64-pc-windows-msvc' not in installed:
                missing.append('缺少 Rust target x86_64-pc-windows-msvc；运行 rustup target add x86_64-pc-windows-msvc。')
        except (OSError, subprocess.SubprocessError):
            missing.append('无法读取 rustup target 列表。')
    if target == 'android-arm64' and language in ('cpp', 'rust'):
        if not android:
            missing.append('未找到 Android SDK/NDK；请设置 ANDROID_SDK_ROOT，并安装 NDK。')
        if language == 'cpp' and not ninja:
            missing.append('Android CMake 构建需要 Ninja 并将其加入 PATH。')
        if language == 'rust':
            if not shutil.which('rustup'):
                missing.append('Android Rust 需要 rustup 管理 target。')
            else:
                try:
                    installed = subprocess.run(['rustup', 'target', 'list', '--installed'],
                                               capture_output=True, text=True, timeout=15).stdout.split()
                    if 'aarch64-linux-android' not in installed:
                        missing.append('缺少 Rust target aarch64-linux-android；运行 rustup target add aarch64-linux-android。')
                except (OSError, subprocess.SubprocessError):
                    missing.append('无法读取 rustup target 列表。')
    if missing:
        raise BuildError('\n'.join(missing))
    facts = {'language': language, 'target': target, 'cmake': cmake, 'cargo': cargo, 'rustc': rustc,
             'visual_studio': str(vs['root']) if vs else None,
             'visual_studio_year': vs['year'] if vs else None,
             'visual_studio_major': vs['major'] if vs else None,
             'msbuild': str(vs['msbuild']) if vs and vs.get('msbuild') else None,
             'java': java,
             'android_sdk': str(sdk_root) if sdk_root else None,
             'android_ndk': str(android['ndk']) if android else None,
             'ninja': ninja}
    if target == 'android-arm64' and language == 'rust':
        linker = android['prebuilt'] / 'bin' / 'aarch64-linux-android26-clang.cmd'
        if not linker.is_file():
            raise BuildError(f'NDK 中缺少 Android Rust linker：{linker.name}')
        facts['android_rust_linker'] = str(linker)
    return facts


def _vs_environment(vs):
    if not vs['devcmd'].is_file():
        raise BuildError('Visual Studio 缺少 VsDevCmd.bat，无法准备 MSVC 编译环境。')
    command = f'call "{vs["devcmd"]}" -no_logo -arch=x64 -host_arch=x64 >nul && set'
    result = subprocess.run(['cmd.exe', '/d', '/s', '/c', command], capture_output=True,
                            text=True, errors='replace', timeout=60)
    if result.returncode:
        raise BuildError('Visual Studio 开发环境初始化失败：' + result.stderr[-2000:])
    environment = os.environ.copy()
    for line in result.stdout.splitlines():
        key, sep, value = line.partition('=')
        if sep and key:
            environment[key] = value
    if not environment.get('VCToolsInstallDir'):
        raise BuildError('Visual Studio 环境未提供 VCToolsInstallDir。')
    return environment


def _source_copy(source, destination):
    total = 0
    for root, dirs, files in os.walk(source, followlinks=False):
        dirs[:] = [name for name in dirs if name not in IGNORE_DIRS]
        for name in dirs + files:
            path = Path(root) / name
            if path.is_symlink():
                raise BuildError(f'项目包含符号链接，首期不支持：{path.relative_to(source)}')
        for name in files:
            total += (Path(root) / name).stat().st_size
            if total > MAX_SOURCE_BYTES:
                raise BuildError('项目源码超过 512 MiB；请排除生成文件或依赖缓存后再试。')

    def ignore(_directory, names):
        return {name for name in names if name in IGNORE_DIRS or name in IGNORE_FILES}

    shutil.copytree(source, destination, ignore=ignore, symlinks=False)
    return total


def _tree_bytes(root):
    total = 0
    for directory, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            try:
                total += (Path(directory) / name).stat().st_size
            except OSError:
                continue
    return total


def _stream_process(command, cwd, env, run, on_line, log, deadline, work_root):
    if run.cancel_event.is_set():
        raise BuildError('已取消构建。')
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0
    process = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                               bufsize=1, creationflags=creationflags)
    with run.process_lock:
        run.process = process
    lines = queue.Queue()

    def read_output():
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    finished_reading = False
    next_size_check = time.monotonic() + 2
    try:
        while process.poll() is None or not finished_reading:
            if run.cancel_event.is_set():
                run.cancel()
                raise BuildError('已取消构建。')
            if time.monotonic() > deadline:
                run.cancel()
                raise BuildError('构建超过 30 分钟，已终止。')
            if time.monotonic() >= next_size_check:
                if _tree_bytes(work_root) > MAX_WORK_BYTES:
                    run.cancel()
                    raise BuildError('临时源码与构建文件超过 2 GiB，已终止。')
                next_size_check = time.monotonic() + 2
            try:
                line = lines.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                finished_reading = True
                continue
            encoded = line.encode('utf-8', 'replace')
            if log.tell() + len(encoded) > MAX_LOG_BYTES:
                run.cancel()
                raise BuildError('构建日志超过 10 MiB，已终止。')
            log.write(line)
            log.flush()
            on_line(line.rstrip())
        code = process.wait()
    finally:
        with run.process_lock:
            run.process = None
        if process.poll() is None:
            run.cancel()
    if code:
        raise BuildError(f'命令失败（退出码 {code}）：{subprocess.list2cmdline(command)}')


def _copy_artifacts(stage, build_dirs, destination, target, language):
    suffixes = ({'.apk'} if language == 'gradle'
                else {'.so'} if target == 'android-arm64' else WINDOWS_ARTIFACTS)
    copied, total = [], 0
    for build_dir in build_dirs:
        if not build_dir.exists():
            continue
        for path in build_dir.rglob('*'):
            if not path.is_file() or path.suffix.lower() not in suffixes:
                continue
            relative = path.relative_to(build_dir)
            if 'CMakeFiles' in relative.parts or 'Testing' in relative.parts:
                continue
            if language == 'gradle' and not {'outputs', 'apk'}.issubset({part.lower() for part in relative.parts}):
                continue
            if build_dir == stage and suffixes == WINDOWS_ARTIFACTS:
                parts = {part.lower() for part in relative.parts}
                if not parts.intersection({'release', 'debug', 'relwithdebinfo', 'minsizerel', 'bin', 'x64'}):
                    continue
            target_path = destination / relative
            target_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target_path)
            total += target_path.stat().st_size
            if total > MAX_OUTPUT_BYTES:
                raise BuildError('收集到的编译产物超过 1 GiB。')
            copied.append(target_path)
    return copied


def _tool_versions(facts):
    versions = {}
    for name in ('cmake', 'cargo', 'rustc', 'ninja', 'msbuild', 'java'):
        executable = facts.get(name)
        if not executable:
            continue
        try:
            args = [executable, '-version', '-nologo'] if name == 'msbuild' else (
                [executable, '-version'] if name == 'java' else [executable, '--version'])
            result = subprocess.run(args, capture_output=True, text=True,
                                    errors='replace', timeout=10)
            versions[name] = (result.stdout or result.stderr).splitlines()[0][:200]
        except (OSError, subprocess.SubprocessError):
            versions[name] = 'version unavailable'
    if facts.get('visual_studio_year'):
        versions['visual_studio'] = facts['visual_studio_year']
    if facts.get('android_ndk'):
        versions['android_ndk'] = Path(facts['android_ndk']).name
    return versions


def run_build(project, target, output_root='data/builds', language='auto', offline=False,
              on_line=lambda _line: None, run=None):
    """Build a trusted local project and return the output directory."""
    run = run or BuildRun()
    source = Path(project).expanduser().resolve()
    if not source.is_dir():
        raise BuildError('项目目录不存在。')
    if target not in ('windows-x64', 'android-arm64', 'android-apk'):
        raise BuildError('不支持的目标平台。')
    language = detect_language(source, language)
    facts = check_toolchains(language, target)
    output_base = Path(output_root).expanduser().resolve()
    if output_base == source or source in output_base.parents:
        raise BuildError('编译结果目录不能放在项目源目录里面。')
    output_base.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime('%Y%m%d-%H%M%S')
    output = output_base / f'{timestamp}-{language}-{target}-{uuid.uuid4().hex[:8]}'
    output.mkdir()
    log_path = output / 'build.log'
    started = time.time()
    deadline = time.monotonic() + BUILD_TIMEOUT_SECONDS
    exit_state = 'failed'
    error = None
    with tempfile.TemporaryDirectory(prefix='pocketfleet-build-') as temporary:
        temp = Path(temporary)
        stage = temp / 'project'
        on_line('正在复制项目到独立临时目录……')
        source_bytes = _source_copy(source, stage)
        env = os.environ.copy()
        build_dirs = []
        commands = []
        if language == 'cpp':
            build_dir = temp / 'cmake-build'
            build_dirs.append(build_dir)
            if target == 'windows-x64':
                vs = _visual_studio()
                env.update(_vs_environment(vs))
                generator = f'Visual Studio {vs["major"]} {vs["year"]}'
                commands = [[facts['cmake'], '-S', str(stage), '-B', str(build_dir), '-G', generator,
                             '-A', 'x64', '-DCMAKE_BUILD_TYPE=Release'],
                            [facts['cmake'], '--build', str(build_dir), '--config', 'Release', '--parallel', '2']]
            else:
                android = _android_sdk()
                commands = [[facts['cmake'], '-S', str(stage), '-B', str(build_dir), '-G', 'Ninja',
                             '-DCMAKE_MAKE_PROGRAM=' + facts['ninja'],
                             '-DCMAKE_TOOLCHAIN_FILE=' + str(android['toolchain']),
                             '-DANDROID_ABI=arm64-v8a', '-DANDROID_PLATFORM=android-26',
                             '-DCMAKE_BUILD_TYPE=Release']]
                if offline:
                    commands[0].append('-DFETCHCONTENT_FULLY_DISCONNECTED=ON')
                commands.append([facts['cmake'], '--build', str(build_dir), '--parallel', '2'])
        elif language == 'rust':
            target_triple = 'x86_64-pc-windows-msvc' if target == 'windows-x64' else 'aarch64-linux-android'
            env['CARGO_NET_OFFLINE'] = 'true' if offline else 'false'
            cargo_output = temp / 'cargo-target'
            env['CARGO_TARGET_DIR'] = str(cargo_output)
            if target == 'windows-x64':
                env.update(_vs_environment(_visual_studio()))
            else:
                env['CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER'] = facts['android_rust_linker']
                ndk_bin = str(Path(facts['android_ndk']) / 'toolchains' / 'llvm' / 'prebuilt' / 'windows-x86_64' / 'bin')
                env['PATH'] = ndk_bin + os.pathsep + env.get('PATH', '')
                env['CC_aarch64_linux_android'] = facts['android_rust_linker']
                env['CXX_aarch64_linux_android'] = str(Path(ndk_bin) / 'aarch64-linux-android26-clang++.cmd')
                env['AR_aarch64_linux_android'] = str(Path(ndk_bin) / 'llvm-ar.exe')
            args = [facts['cargo'], 'build', '--manifest-path', str(stage / 'Cargo.toml'),
                    '--target', target_triple, '--release']
            if target == 'android-arm64':
                args.append('--lib')
            commands = [args]
            build_dirs.append(cargo_output)
        elif language == 'gradle':
            (stage / 'local.properties').write_text(
                'sdk.dir=' + str(Path(facts['android_sdk'])).replace('\\', '/') + '\n', encoding='utf-8')
            wrapper_jar = stage / 'gradle' / 'wrapper' / 'gradle-wrapper.jar'
            gradle_args = ['--no-daemon', '--console=plain', 'assembleDebug']
            if offline:
                gradle_args.append('--offline')
            if wrapper_jar.is_file():
                commands = [[facts['java'], '-classpath', str(wrapper_jar),
                             'org.gradle.wrapper.GradleWrapperMain'] + gradle_args]
            elif shutil.which('gradle'):
                commands = [[shutil.which('gradle')] + gradle_args]
            else:
                raise BuildError('项目没有 gradle-wrapper.jar，电脑也未安装全局 Gradle。')
            build_dirs.append(stage)
        else:
            vs = _visual_studio()
            env.update(_vs_environment(vs))
            solutions = sorted(stage.glob('*.sln')) or sorted(stage.glob('*.slnx'))
            if len(solutions) == 1:
                project_file = solutions[0]
            elif len(solutions) > 1:
                raise BuildError('项目根目录有多个 Visual Studio solution；请改选包含单个 solution 的子目录。')
            else:
                projects = sorted(list(stage.glob('*.vcxproj')) + list(stage.glob('*.csproj')))
                if len(projects) != 1:
                    raise BuildError('请选择根目录包含一个 .sln/.slnx，或唯一 .vcxproj/.csproj 的文件夹。')
                project_file = projects[0]
            build_platform = 'AnyCPU' if project_file.suffix.lower() == '.csproj' else 'x64'
            commands = [[facts['msbuild'], str(project_file), '/nologo', '/m:2',
                         '/p:Configuration=Release', '/p:Platform=' + build_platform, '/verbosity:minimal']]
            build_dirs.append(stage)
        configuration = 'Debug' if language == 'gradle' else 'Release'
        with log_path.open('w', encoding='utf-8', newline='\n') as log:
            try:
                log.write(f'Project: {source.name}\nLanguage: {language}\nTarget: {target}\nOffline: {offline}\n\n')
                for command in commands:
                    on_line('> ' + subprocess.list2cmdline(command))
                    log.write('> ' + subprocess.list2cmdline(command) + '\n')
                    _stream_process(command, stage, env, run, on_line, log, deadline, temp)
            except Exception as exc:
                error = f'{exc}\n构建日志：{log_path}'
                (output / 'build-info.json').write_text(json.dumps({
                    'language': language, 'target': target, 'configuration': configuration,
                    'source_name': source.name, 'source_bytes': source_bytes,
                    'toolchain_versions': _tool_versions(facts), 'offline': offline,
                    'exit_code': None, 'state': 'cancelled' if run.cancel_event.is_set() else 'failed',
                    'error': error[:4000], 'elapsed_seconds': round(time.time() - started, 2),
                    'artifacts': [],
                }, ensure_ascii=False, indent=2), encoding='utf-8')
                raise
            else:
                artifacts = _copy_artifacts(stage, build_dirs, output / 'artifacts', target, language)
                manifest = []
                for artifact in artifacts:
                    digest = hashlib.sha256()
                    with artifact.open('rb') as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                            digest.update(chunk)
                    manifest.append({'path': artifact.relative_to(output).as_posix(), 'bytes': artifact.stat().st_size,
                                     'sha256': digest.hexdigest()})
                (output / 'build-info.json').write_text(json.dumps({
                    'language': language, 'target': target, 'configuration': configuration,
                    'source_name': source.name, 'source_bytes': source_bytes,
                    'toolchain_versions': _tool_versions(facts), 'offline': offline, 'exit_code': 0,
                    'elapsed_seconds': round(time.time() - started, 2), 'artifacts': manifest,
                }, ensure_ascii=False, indent=2), encoding='utf-8')
                exit_state = 'done'
                on_line(f'构建成功。收集到 {len(artifacts)} 个产物。')
    if exit_state != 'done':
        raise BuildError(error or '构建失败。')
    return output
