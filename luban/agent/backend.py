"""Luban 虚拟文件系统（`CompositeBackend`）、正则 `grep` 增强与目录权限规则装配模块。"""

from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from deepagents import FilesystemPermission
from deepagents.backends.composite import CompositeBackend
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.local_shell import LocalShellBackend
from deepagents.backends.protocol import BackendProtocol, GrepMatch, GrepResult

from luban import skills as skills_pkg
from luban.config import LubanPaths

BUILTIN_SKILLS_DIR = Path(skills_pkg.__file__).resolve().parent / "defaults"
_DEFAULT_MAX_GREP_MATCHES = 200


def _normalize_search_root(cwd: Path, raw_path: str | None) -> tuple[Path | None, str | None]:
    """将模型传入的搜索路径归一化为工作区内的真实路径，并执行越界与存在性检查。

    支持三种输入形式：
    1. 空值、`.` 或 `/`：直接指向工作区根目录；
    2. 宿主绝对路径或虚拟绝对路径（如 `/luban/agent`）：若在工作区内则直接使用，
       否则按虚拟路径去掉前导 `/` 后拼接到工作区根目录下；
    3. 相对路径：相对工作区根目录解析。

    Args:
        cwd: 工作区根目录路径。
        raw_path: 模型调用 `grep` 时传入的可选 `path` 参数。

    Returns:
        tuple[Path | None, str | None]: `(归一化后的目标路径, 错误信息)`；
        校验通过时错误信息为 `None`，失败时目标路径为 `None`。
    """
    root = cwd.resolve()
    if not raw_path or raw_path in (".", "/"):
        return root, None

    cleaned = raw_path.strip()
    candidate_raw = Path(cleaned)
    if candidate_raw.is_absolute():
        resolved_abs = candidate_raw.resolve()
        if resolved_abs == root or resolved_abs.is_relative_to(root):
            target = resolved_abs
        else:
            target = (root / cleaned.lstrip("/")).resolve()
    else:
        target = (root / cleaned).resolve()

    if target != root and not target.is_relative_to(root):
        return None, f"Path {raw_path!r} escapes workspace root."
    if not target.exists():
        return None, f"Path {raw_path!r} does not exist."
    return target, None


def _grep_with_ripgrep(
    rg_bin: str,
    root: Path,
    target: Path,
    pattern: str,
    glob: str | None,
    cap: int,
) -> GrepResult | None:
    """调用系统 `rg`（ripgrep）执行正则搜索，语法非法时自动回退为字面量搜索。

    Args:
        rg_bin: 宿主机上 `rg` 可执行文件的绝对路径。
        root: 工作区根目录，用于把匹配文件路径转换回以 `/` 开头的虚拟相对路径。
        target: 经过 `_normalize_search_root` 校验后的搜索目标目录或文件。
        pattern: 搜索模式（支持正则表达式；若语法无效则降级为固定字符串匹配）。
        glob: 可选的文件通配符过滤表达式（传递给 `--glob`）。
        cap: 允许返回的最大匹配条数，超出后标记 `truncated=True`。

    Returns:
        GrepResult | None: 搜索成功返回匹配结果对象；若二次降级后仍因命令错误返回
        退出码 `2`，则返回 `None` 交由纯 Python 实现兜底。
    """
    cmd = [
        rg_bin,
        "--no-heading",
        "--with-filename",
        "--line-number",
        "--color=never",
        "--max-filesize=2M",
    ]
    if glob:
        cmd.extend(["--glob", glob])
    cmd.extend(["-e", pattern, str(target)])
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=30)

    if proc.returncode == 2:
        fixed_cmd = [
            rg_bin,
            "--fixed-strings",
            "--no-heading",
            "--with-filename",
            "--line-number",
            "--color=never",
            "--max-filesize=2M",
        ]
        if glob:
            fixed_cmd.extend(["--glob", glob])
        fixed_cmd.extend(["-e", pattern, str(target)])
        proc = subprocess.run(fixed_cmd, check=False, capture_output=True, text=True, timeout=30)
        if proc.returncode == 2:
            return None

    matches: list[GrepMatch] = []
    truncated = False
    for raw_line in proc.stdout.splitlines():
        parts = raw_line.split(":", 2)
        if len(parts) < 3:
            continue
        file_str, line_str, text = parts
        if not line_str.isdigit():
            continue
        try:
            rel = Path(file_str).resolve().relative_to(root).as_posix()
        except ValueError:
            rel = file_str
        matches.append(GrepMatch(path=f"/{rel}", line=int(line_str), text=text))
        if len(matches) >= cap:
            truncated = True
            break
    return GrepResult(matches=matches, truncated=truncated)


def _grep_with_python(
    root: Path,
    target: Path,
    pattern: str,
    glob: str | None,
    cap: int,
) -> GrepResult:
    """在未安装 `rg` 或 `rg` 执行失败时，使用纯 Python 实现工作区正则搜索兜底。

    Args:
        root: 工作区根目录，用于生成虚拟相对路径。
        target: 校验后的搜索目标文件或目录。
        pattern: 正则表达式或字面量搜索词（正则编译失败时自动转义为字面量）。
        glob: 可选的文件路径/文件名通配符过滤规则。
        cap: 最大返回匹配条数，达到上限立即截断返回。

    Returns:
        GrepResult: 包含匹配项列表与 `truncated` 截断标记的搜索结果。
    """
    try:
        regex = re.compile(pattern)
    except re.error:
        regex = re.compile(re.escape(pattern))

    files = [target] if target.is_file() else sorted(p for p in target.rglob("*") if p.is_file())
    matches: list[GrepMatch] = []
    truncated = False

    for file_path in files:
        if ".git" in file_path.parts:
            continue
        try:
            rel = file_path.relative_to(root).as_posix()
        except ValueError:
            continue
        if glob and not (fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(file_path.name, glob)):
            continue
        try:
            if file_path.stat().st_size > 2 * 1024 * 1024:
                continue
            content = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            if regex.search(line):
                matches.append(GrepMatch(path=f"/{rel}", line=lineno, text=line))
                if len(matches) >= cap:
                    return GrepResult(matches=matches, truncated=True)
    return GrepResult(matches=matches, truncated=truncated)


class _RegexGrepMixin:
    """将 DeepAgents 默认仅支持字面量的 `grep` 升级为原生正则搜索的混入类。

    通过多继承排在具体 Backend 类之前，覆盖其 `grep()` 方法：优先调用 `ripgrep`，
    系统无 `rg` 或执行异常时无缝降级至纯 Python 正则扫描。
    """

    cwd: Path

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        context_lines: int = 0,
    ) -> GrepResult:
        """在工作区内执行正则表达式（或字面量回退）全文检索。

        Args:
            pattern: 搜索正则表达式或普通文本。
            path: 可选搜索起点路径（支持相对路径、虚拟 `/` 路径及工作区内宿主绝对路径）。
            glob: 可选的文件过滤通配符（如 `"*.py"`）。
            max_count: 可选的最大匹配条数上限；未传或非正数时默认使用 200。
            context_lines: 为兼容协议签名保留的参数，当前实现不返回上下文行。

        Returns:
            GrepResult: 匹配条目列表（虚拟路径格式）及是否截断标记，或路径校验错误信息。
        """
        del context_lines
        root = self.cwd.resolve()
        target, err = _normalize_search_root(root, path)
        if err is not None or target is None:
            return GrepResult(error=err or "Invalid search path.")

        cap = max_count if (max_count is not None and max_count > 0) else _DEFAULT_MAX_GREP_MATCHES

        rg_bin = shutil.which("rg")
        if rg_bin:
            rg_res = _grep_with_ripgrep(rg_bin, root, target, pattern, glob, cap)
            if rg_res is not None:
                return rg_res
        return _grep_with_python(root, target, pattern, glob, cap)


class _RegexLocalShellBackend(_RegexGrepMixin, LocalShellBackend):
    """具备正则 `grep` 与路径归一化能力的可执行本地工作区后端（支持读写文件与 Shell）。"""


class _RegexFilesystemBackend(_RegexGrepMixin, FilesystemBackend):
    """具备正则 `grep` 与路径归一化能力的纯文件后端（不实现 Shell 执行协议，用于只读模式）。"""


def build_luban_backend(
    workspace_dir: Path,
    paths: LubanPaths,
    *,
    shell_timeout: int = 120,
    read_only: bool = False,
) -> tuple[CompositeBackend, list[FilesystemPermission]]:
    """构建 Luban 的多路由虚拟文件系统后端及配套写保护权限规则。

    依次完成：
    1. 根据 `read_only` 选择工作区默认后端（对应虚拟路径 `/`）；
    2. 挂载 `/memories/`、`/skills/`、`/builtin-skills/` 三个虚拟子路由；
    3. 生成写拒绝权限规则，禁止通用文件工具绕过领域工具直接改写受保护目录。

    Args:
        workspace_dir: 当前任务绑定的宿主机工作区根目录，在虚拟文件系统中映射为 `/`。
        paths: Luban 本地目录路径集合，提供用户记忆目录与用户技能目录位置。
        shell_timeout: 读写模式下 Shell 命令单次执行的默认超时秒数（仅 `read_only=False` 生效）。
        read_only: 是否构建只读工作区后端；为 `True` 时不提供 Shell 执行能力，并追加 `/**`
            写拒绝规则阻止任意文件写入。

    Returns:
        tuple[CompositeBackend, list[FilesystemPermission]]: 组合虚拟后端实例与写保护权限列表。
    """
    workspace = Path(workspace_dir).resolve()
    default_backend: BackendProtocol
    if read_only:
        default_backend = _RegexFilesystemBackend(root_dir=workspace, virtual_mode=True)
    else:
        default_backend = _RegexLocalShellBackend(
            root_dir=workspace,
            virtual_mode=True,
            timeout=shell_timeout,
            inherit_env=False,
        )

    routes: dict[str, BackendProtocol] = {
        "/memories/": FilesystemBackend(root_dir=paths.memories_dir, virtual_mode=True),
        "/skills/": FilesystemBackend(root_dir=paths.skills_dir, virtual_mode=True),
        "/builtin-skills/": FilesystemBackend(root_dir=BUILTIN_SKILLS_DIR, virtual_mode=True),
    }

    protected_paths = ["/memories/**", "/skills/**", "/builtin-skills/**"]
    if read_only:
        protected_paths.append("/**")

    permissions = [
        FilesystemPermission(
            operations=["write"],
            paths=protected_paths,
            mode="deny",
        )
    ]
    return CompositeBackend(default=default_backend, routes=routes), permissions


def mount_extra_skill_dirs(
    backend: CompositeBackend,
    permissions: list[FilesystemPermission],
    extra_dirs: Sequence[str],
) -> list[str]:
    """将配置中的额外技能目录挂载为只读虚拟路由，并按优先级返回完整技能源列表。

    依次完成：
    1. 初始化技能源列表，以最低优先级的内置技能 `/builtin-skills/` 开头；
    2. 逐个解析 `extra_dirs` 中真实存在的目录，挂载为 `/extra-skills-{idx}/` 并记录写保护路径；
    3. 若有新增路由，按前缀长度降序重排 `backend.sorted_routes` 并追加只读权限；
    4. 末尾追加最高优先级的用户技能目录 `/skills/`，使用户技能可覆盖内置与扩展技能。

    Args:
        backend: 已通过 `build_luban_backend()` 构造的 `CompositeBackend`（会被原地添加路由）。
        permissions: 现有文件权限规则列表（若有新增扩展目录会被原地追加写拒绝规则）。
        extra_dirs: 用户配置中额外指定的本地技能目录路径序列（支持 `~` 展开）。

    Returns:
        list[str]: 按「低优先级 → 高优先级」排列的技能目录虚拟路径列表，供
        `LubanSkillsMiddleware` 与 `create_deep_agent(skills=...)` 使用。
    """
    sources: list[str] = ["/builtin-skills/"]
    extra_denied_paths: list[str] = []

    for idx, raw_dir in enumerate(extra_dirs):
        resolved = Path(raw_dir).expanduser().resolve()
        if not resolved.is_dir():
            continue
        route = f"/extra-skills-{idx}/"
        backend.routes[route] = FilesystemBackend(root_dir=resolved, virtual_mode=True)
        sources.append(route)
        extra_denied_paths.append(f"/extra-skills-{idx}/**")

    if extra_denied_paths:
        backend.sorted_routes = sorted(
            backend.routes.items(), key=lambda item: len(item[0]), reverse=True
        )
        permissions.append(
            FilesystemPermission(
                operations=["write"],
                paths=extra_denied_paths,
                mode="deny",
            )
        )

    sources.append("/skills/")
    return sources
