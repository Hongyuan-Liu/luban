"""通用技能包安装器：支持从本地目录、GitHub `owner/repo` 和 Git URL 批量安装与卸载技能。

背景与痛点：
    用户常需要复用外部仓库或本地目录中整理好的一批技能；手工逐个拷贝 `SKILL.md` 及附属目录不仅
    繁琐，还容易跳过格式与安全检查，安装后也很难按来源整包卸载或追踪哪些技能来自同一个仓库。

核心设计：
    - `resolve_skill_source` 统一识别本地路径、`owner/repo` 简写与完整 Git URL，远程源先浅克隆
      （`--depth 1`）到临时目录再统一按本地目录处理；
    - `discover_skill_dirs` 递归查找合法的 `<name>/SKILL.md` 目录，跳过隐藏目录及 `.git`、
      `node_modules` 等无关目录，匹配到技能目录后不再深入其子目录；
    - 所有写入操作全部交给 `SkillManager`，直接复用 frontmatter 校验、路径限制和可选安全扫描；
    - 在目标技能目录维护 `.packs.json` 清单（临时文件 + `fsync` + `os.replace` 原子更新），
      记录每个技能包的来源、成员技能列表和安装时间，便于查询与按包名/来源/单技能卸载。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from luban.skills.manager import ALLOWED_SUBDIRS, SKILL_NAME_RE, SkillManager

_GITHUB_SHORTHAND_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SKIP_DIR_NAMES = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})
_PACKS_MANIFEST = ".packs.json"


@dataclass(slots=True)
class SkillInstallReport:
    """单次技能安装操作的汇总报告。

    Attributes:
        source: 调用方传入的原始技能源字符串（本地路径、`owner/repo` 或 Git URL）。
        pack_name: 本次安装归属的技能包名称。
        installed: 本次新建安装的技能名称列表。
        updated: 在 `force=True` 下覆盖更新的已有技能名称列表。
        skipped: 因本地已存在且未开启 `force` 而跳过的技能名称列表。
        failed: 安装失败的 `(技能名, 错误原因)` 元组列表。
    """

    source: str
    pack_name: str = ""
    installed: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)


def derive_pack_name(source: str) -> str:
    """从 GitHub 简写、Git URL 或本地目录路径推导出规范的技能包名称。

    功能描述：
        去掉末尾斜杠与 `.git` 后缀后提取最后一段名称，将非小写字母/数字/连字符替换为 `-`，
        截断至 64 字符；若清洗结果为空则回退为 `"custom-pack"`。

    Args:
        source: 技能源字符串（本地目录、`owner/repo` 或完整 Git URL）。

    Returns:
        str: 可直接作为 `.packs.json` 键名的规范化包名。
    """
    cleaned = source.strip().rstrip("/")
    cleaned = cleaned.removesuffix(".git")
    tail = cleaned.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    slug = re.sub(r"[^a-z0-9-]+", "-", tail.lower()).strip("-")
    return slug[:64] or "custom-pack"


def _read_packs_manifest(target_skills_dir: Path) -> dict[str, dict[str, Any]]:
    """读取目标技能目录下 `.packs.json` 中的已安装技能包清单。

    功能描述：
        当清单文件不存在、读取报错、JSON 解析失败或顶层 `packs` 字段不是字典时，均返回空字典。

    Args:
        target_skills_dir: 目标技能根目录路径。

    Returns:
        dict[str, dict[str, Any]]: 以包名为键、包元数据字典为值的映射副本。
    """
    manifest = target_skills_dir / _PACKS_MANIFEST
    if not manifest.is_file():
        return {}
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    packs = data.get("packs") if isinstance(data, dict) else None
    return dict(packs) if isinstance(packs, dict) else {}


def _write_packs_manifest(target_skills_dir: Path, packs: dict[str, dict[str, Any]]) -> None:
    """以原子替换方式将技能包清单写入目标目录下的 `.packs.json`。

    功能描述：
        先在 `target_skills_dir` 内创建临时文件写入 UTF-8 JSON 并调用 `os.fsync` 刷新磁盘，
        再通过 `os.replace` 原子覆盖 `.packs.json`；若中途发生异常则清理残留临时文件并重新抛出。

    Args:
        target_skills_dir: 目标技能根目录路径（不存在时自动创建）。
        packs: 待写入的技能包元数据映射。
    """
    target_skills_dir.mkdir(parents=True, exist_ok=True)
    manifest = target_skills_dir / _PACKS_MANIFEST
    payload = json.dumps({"packs": packs}, indent=2, ensure_ascii=False)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=target_skills_dir,
            prefix=".packs.",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, manifest)
    except BaseException:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def list_installed_packs(target_skills_dir: Path) -> list[dict[str, Any]]:
    """返回目标技能目录中已记录的全部技能包列表（按包名升序排列）。

    Args:
        target_skills_dir: 目标技能根目录路径。

    Returns:
        list[dict[str, Any]]: 每项包含 `name` 以及 `.packs.json` 中记录的来源、成员技能与安装时间。
    """
    packs = _read_packs_manifest(target_skills_dir)
    return [{"name": name, **meta} for name, meta in sorted(packs.items())]


def remove_skill_or_pack(
    target_skills_dir: Path,
    name_or_pack: str,
) -> tuple[str, list[str]]:
    """按技能包名、原始来源地址或单个技能名卸载技能，并同步更新 `.packs.json`。

    功能描述：
        优先在 `.packs.json` 中按包名或 `source` 字段查找匹配的技能包：若命中则依次删除该包下
        仍存在于磁盘的技能并移除包记录；若未命中任何包则按单个技能名删除，并从所有引用该技能的
        包清单中剔除对应条目（若某包成员因此清空则一并移除该包记录）。

    Args:
        target_skills_dir: 目标技能根目录路径。
        name_or_pack: 待卸载的技能包名、技能包原始 `source` 字符串或单个技能名称。

    Returns:
        tuple[str, list[str]]: `(kind, removed_skill_names)`，其中 `kind` 为 `"pack"` 或 `"skill"`，
            第二项为实际删除的技能名列表。

    Raises:
        ValueError: 当目标既未匹配任何已记录技能包，且按单个技能删除也失败时抛出。
    """
    cleaned = name_or_pack.strip()
    packs = _read_packs_manifest(target_skills_dir)

    matched_pack: str | None = None
    if cleaned in packs:
        matched_pack = cleaned
    else:
        for pname, meta in packs.items():
            if meta.get("source") == cleaned:
                matched_pack = pname
                break

    manager = SkillManager(target_skills_dir)
    if matched_pack is not None:
        skill_names = list(packs[matched_pack].get("skills") or [])
        removed: list[str] = []
        for sname in skill_names:
            if manager.read_skill(sname) is not None and manager.delete(sname).success:
                removed.append(sname)
        packs.pop(matched_pack, None)
        _write_packs_manifest(target_skills_dir, packs)
        return "pack", removed

    res = manager.delete(cleaned)
    if not res.success:
        raise ValueError(res.error or f"Skill or pack {cleaned!r} not found.")
    changed = False
    for pname in list(packs):
        skills = [s for s in packs[pname].get("skills", []) if s != cleaned]
        if len(skills) != len(packs[pname].get("skills", [])):
            changed = True
            if skills:
                packs[pname]["skills"] = skills
            else:
                packs.pop(pname, None)
    if changed:
        _write_packs_manifest(target_skills_dir, packs)
    return "skill", [cleaned]


def resolve_skill_source(source: str) -> tuple[str, bool]:
    """解析技能源地址类型，返回规范化目标路径或 URL 及是否为 Git 远程源。

    功能描述：
        按以下顺序判断 `source`：
        1. 展开 `~` 后若本地路径存在，返回其绝对路径与 `False`；
        2. 符合 GitHub `owner/repo` 简写时，转为 `https://github.com/<owner>/<repo>.git` 并返回 `True`；
        3. 以常见 Git 协议（`https://`、`http://`、`git@`、`ssh://`、`file://`）开头或以 `.git`
           结尾时，原样返回地址与 `True`。

    Args:
        source: 原始技能源字符串。

    Returns:
        tuple[str, bool]: `(resolved_target, is_git_remote)`。

    Raises:
        ValueError: 当 `source` 为空或不属于上述任何可识别格式时抛出。
    """
    cleaned = source.strip()
    if not cleaned:
        raise ValueError("技能源地址不能为空。")
    local_candidate = Path(cleaned).expanduser()
    if local_candidate.exists():
        return str(local_candidate.resolve()), False
    if _GITHUB_SHORTHAND_RE.match(cleaned):
        return f"https://github.com/{cleaned}.git", True
    if cleaned.startswith(("https://", "http://", "git@", "ssh://", "file://")) or cleaned.endswith(
        ".git"
    ):
        return cleaned, True
    raise ValueError(
        f"无法识别的技能源：{source!r}。请传入本地路径、GitHub `owner/repo` 或完整 Git URL。"
    )


def discover_skill_dirs(root: Path) -> list[Path]:
    """在指定根目录下查找所有命名合法的 `<skill-name>/SKILL.md` 技能目录。

    功能描述：
        若 `root` 本身即包含 `SKILL.md` 且目录名符合 `SKILL_NAME_RE`，直接返回 `[root]`；
        否则递归遍历目录树，跳过隐藏目录与 `_SKIP_DIR_NAMES` 中的构建/依赖目录，遇到合法且未重复的
        技能目录后记入结果并停止进入该技能目录的下级子目录，最终按目录名升序返回。

    Args:
        root: 待扫描的本地根目录路径。

    Returns:
        list[Path]: 按技能名升序排列的技能目录路径列表。
    """
    root = Path(root).resolve()
    found: list[Path] = []
    seen_names: set[str] = set()

    if (root / "SKILL.md").is_file() and SKILL_NAME_RE.match(root.name):
        return [root]

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _SKIP_DIR_NAMES and not d.startswith(".")
        )
        if "SKILL.md" not in filenames:
            continue
        candidate = Path(dirpath)
        name = candidate.name
        if not SKILL_NAME_RE.match(name) or name in seen_names:
            continue
        seen_names.add(name)
        found.append(candidate)
        dirnames[:] = []

    found.sort(key=lambda p: p.name)
    return found


def _copy_supporting_files(manager: SkillManager, skill_name: str, skill_dir: Path) -> None:
    """将源技能目录下允许子目录中的 UTF-8 附属文件复制到目标技能目录。

    功能描述：
        仅遍历 `ALLOWED_SUBDIRS` 中非符号链接的子目录及其下的非符号链接普通文件；无法按 UTF-8
        解码的文件会被跳过，其余文件统一通过 `manager.write_file` 写入以复用路径限制与安全扫描。

    Args:
        manager: 目标技能目录的 `SkillManager` 实例。
        skill_name: 已创建或已更新的目标技能名称。
        skill_dir: 源技能目录路径。
    """
    for subdir_name in sorted(ALLOWED_SUBDIRS):
        subdir = skill_dir / subdir_name
        if not subdir.is_dir() or subdir.is_symlink():
            continue
        for file_path in sorted(subdir.rglob("*")):
            if not file_path.is_file() or file_path.is_symlink():
                continue
            rel = file_path.relative_to(skill_dir).as_posix()
            try:
                text = file_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            manager.write_file(skill_name, rel, text)


def _install_from_directory(
    root: Path,
    target_skills_dir: Path,
    *,
    source_label: str,
    pack_name: str | None,
    force: bool,
    guard: bool,
) -> SkillInstallReport:
    """扫描本地目录中的合法技能并批量安装或覆盖到目标技能目录。

    功能描述：
        调用 `discover_skill_dirs` 找出全部技能目录后逐个读取 `SKILL.md`：若目标已存在且
        `force=False` 则记入 `skipped`；否则委托 `SkillManager.edit` 或 `create` 完成校验与写入，
        并同步允许子目录下的附属文件。若有任一技能被安装、更新或保留，则将该包成员合并写入
        `.packs.json` 清单。

    Args:
        root: 本地待安装根目录（本地路径或临时克隆目录）。
        target_skills_dir: 目标技能根目录路径。
        source_label: 展示并记录到 `.packs.json` 的原始技能源标签。
        pack_name: 可选的自定义包名；为 `None` 或空时由 `derive_pack_name` 自动推导。
        force: 为 `True` 时覆盖已存在的同名技能，否则跳过。
        guard: 是否对写入的技能内容启用 `ThreatScanner` 严格安全扫描。

    Returns:
        SkillInstallReport: 包含安装、更新、跳过与失败明细的汇总报告。

    Raises:
        ValueError: 当 `root` 下未发现任何合法的 `<name>/SKILL.md` 技能目录时抛出。
    """
    resolved_pack = (pack_name or derive_pack_name(source_label)).strip()
    report = SkillInstallReport(source=source_label, pack_name=resolved_pack)
    skill_dirs = discover_skill_dirs(root)
    if not skill_dirs:
        raise ValueError(f"在 {source_label!r} 中未发现任何合法的 `<name>/SKILL.md` 技能目录。")

    manager = SkillManager(target_skills_dir, guard_agent_created=guard)
    for sdir in skill_dirs:
        name = sdir.name
        skill_md = sdir / "SKILL.md"
        try:
            content = skill_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            report.failed.append((name, str(exc)))
            continue

        exists = manager.read_skill(name) is not None
        if exists and not force:
            report.skipped.append(name)
            continue

        res = manager.edit(name, content) if exists else manager.create(name, content)
        if not res.success:
            report.failed.append((name, res.error or "Unknown skill validation error"))
            continue

        _copy_supporting_files(manager, name, sdir)
        if exists:
            report.updated.append(name)
        else:
            report.installed.append(name)

    # 跳过的技能可能是用户自己写的，不能记到包名下，否则整包卸载会误删
    pack_members = sorted(set(report.installed + report.updated))
    if pack_members:
        packs = _read_packs_manifest(target_skills_dir)
        existing_members = set(packs.get(resolved_pack, {}).get("skills", []))
        packs[resolved_pack] = {
            "source": source_label,
            "skills": sorted(existing_members | set(pack_members)),
            "installed_at": datetime.now(UTC).isoformat(),
        }
        _write_packs_manifest(target_skills_dir, packs)

    return report


def install_skills_from_source(
    source: str,
    target_skills_dir: Path,
    *,
    pack_name: str | None = None,
    ref: str | None = None,
    force: bool = False,
    guard: bool = True,
) -> SkillInstallReport:
    """从本地目录、GitHub `owner/repo` 简写或 Git URL 安装一个或多个技能。

    功能描述：
        先通过 `resolve_skill_source` 区分本地路径与 Git 远程源：本地路径直接调用
        `_install_from_directory` 安装；远程源在临时目录中执行 `git clone --depth 1`（指定
        `ref` 时附加 `--branch` 参数，超时 180 秒），克隆完成后安装并在退出时清理临时目录。

    Args:
        source: 本地目录路径、GitHub `owner/repo` 简写或完整 Git URL。
        target_skills_dir: 目标技能根目录路径。
        pack_name: 可选的技能包名称；省略时根据 `source` 自动推导。
        ref: 仅对 Git 源生效的分支名或标签名。
        force: 是否覆盖目标目录中已存在的同名技能，默认 `False`。
        guard: 是否开启严格模式安全扫描拦截风险内容，默认 `True`。

    Returns:
        SkillInstallReport: 本次安装的分类统计结果。

    Raises:
        ValueError: 当 `source` 格式无法识别或目录中未找到合法技能时抛出。
        RuntimeError: 当 `git clone` 返回非零退出码时抛出。
    """
    resolved, is_git = resolve_skill_source(source)
    if not is_git:
        return _install_from_directory(
            Path(resolved),
            target_skills_dir,
            source_label=source,
            pack_name=pack_name,
            force=force,
            guard=guard,
        )

    with tempfile.TemporaryDirectory(prefix="luban_skill_install_") as tmp:
        clone_dir = Path(tmp) / "repo"
        cmd = ["git", "clone", "--depth", "1"]
        if ref:
            cmd.extend(["--branch", ref.strip()])
        cmd.extend([resolved, str(clone_dir)])
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"拉取技能仓库失败：{err}")
        return _install_from_directory(
            clone_dir,
            target_skills_dir,
            source_label=source,
            pack_name=pack_name,
            force=force,
            guard=guard,
        )


__all__ = [
    "SkillInstallReport",
    "derive_pack_name",
    "discover_skill_dirs",
    "install_skills_from_source",
    "list_installed_packs",
    "remove_skill_or_pack",
    "resolve_skill_source",
]
