"""技能目录管理器：负责技能 `SKILL.md` 及附属文件的增删改查、格式校验、路径限制与多目录发现。

背景与痛点：
    Luban 允许用户和 Agent 在运行期自主创建、修改技能并维护脚本或参考文档；如果不做统一约束，
    容易写入缺少或格式损坏 YAML frontmatter 的 `SKILL.md`、借 `..` 或符号链接读写技能根目录之外
    的文件，或者在 Agent 自动沉淀技能时引入高危指令。

核心设计：
    - `SKILL.md` 必须以合法的 YAML frontmatter 开头，且 `name` 符合 `SKILL_NAME_RE` 并与目录名
      完全一致，`description` 非空且不超过 `MAX_SKILL_DESCRIPTION_LEN`（1024 字符）；
    - 所有路径解析均禁止空字节、反斜杠、绝对路径、`..` 遍历与符号链接，附属文件只能落在
      `ALLOWED_SUBDIRS`（`references`、`templates`、`scripts`、`assets`）四个子目录内；
    - 当 `guard_agent_created=True` 时，所有新建与修改内容均会经过 `ThreatScanner` 严格模式扫描；
    - 写文件统一调用原子写入 `_write_atomic`，编辑或补丁写入失败时尽力回滚旧内容；
    - 多目录发现（`discover_all_skills`）与读取（`read_skill_across_dirs`）统一采用
      `user > extra > builtin` 优先级覆盖。
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import yaml

from luban.security import ThreatScanner

SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ALLOWED_SUBDIRS = frozenset({"references", "templates", "scripts", "assets"})
MAX_SKILL_NAME_LEN = 64
MAX_SKILL_DESCRIPTION_LEN = 1024


@dataclass(frozen=True, slots=True)
class SkillResult:
    """单次技能管理操作的不可变返回结果。

    Attributes:
        success: 操作是否成功。
        name: 操作目标的技能名称。
        path: 受影响的目录或文件绝对/相对路径字符串；前置校验失败时可为 `None`。
        message: 操作成功时的可读提示信息。
        error: 操作失败时的错误说明；成功时为 `None`。
    """

    success: bool
    name: str
    path: str | None = None
    message: str = ""
    error: str | None = None


def _parse_frontmatter(content: str) -> tuple[dict[str, object] | None, str | None]:
    """从 `SKILL.md` 文本开头解析 YAML frontmatter 字典。

    功能描述：
        先将 `\\r\\n` 统一归一化为 `\\n`，检查文本是否以 `---\\n` 开头且包含独立成行的闭合 `---`，
        再调用 `yaml.safe_load` 解析为字典映射。

    Args:
        content: `SKILL.md` 的完整文本内容。

    Returns:
        tuple[dict[str, object] | None, str | None]: 成功时返回 `(meta_dict, None)`；
            格式或 YAML 语法错误时返回 `(None, error_message)`。
    """
    normalized = content.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return None, "SKILL.md must start with YAML frontmatter ('---')."
    rest = normalized[4:]
    end_idx = rest.find("\n---")
    if end_idx == -1:
        return None, "SKILL.md YAML frontmatter is missing a closing '---' delimiter."
    raw_yaml = rest[:end_idx]
    after = rest[end_idx + 4 :]
    if after and not after.startswith("\n"):
        return None, "SKILL.md closing '---' delimiter must be on its own line."

    try:
        parsed = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        return None, f"Invalid YAML frontmatter: {exc}"

    if not isinstance(parsed, dict):
        return None, "SKILL.md YAML frontmatter must be a mapping."
    return parsed, None


def _validate_frontmatter(
    expected_name: str, content: str
) -> tuple[dict[str, object] | None, str | None]:
    """校验 `SKILL.md` 的 YAML frontmatter 结构及必填字段是否符合规范。

    功能描述：
        先调用 `_parse_frontmatter` 解析元数据，再校验 `name` 必须符合 `SKILL_NAME_RE` 且等于
        `expected_name`，`description` 必须为非空字符串且长度不超过 `MAX_SKILL_DESCRIPTION_LEN`。

    Args:
        expected_name: 预期的技能目录名。
        content: `SKILL.md` 的完整文本内容。

    Returns:
        tuple[dict[str, object] | None, str | None]: 校验通过时返回 `(meta_dict, None)`；
            失败时返回 `(None, error_message)`。
    """
    meta, parse_err = _parse_frontmatter(content)
    if parse_err is not None or meta is None:
        return None, parse_err

    fm_name = meta.get("name")
    if not isinstance(fm_name, str) or not SKILL_NAME_RE.match(fm_name):
        return None, (
            f"Frontmatter 'name' must be a string matching {SKILL_NAME_RE.pattern} "
            f"(max {MAX_SKILL_NAME_LEN} chars)."
        )
    if fm_name != expected_name:
        return None, f"Frontmatter 'name' ({fm_name!r}) must match skill name ({expected_name!r})."

    description = meta.get("description")
    if not isinstance(description, str) or not description.strip():
        return None, "Frontmatter 'description' must be a non-empty string."
    if len(description) > MAX_SKILL_DESCRIPTION_LEN:
        return None, (
            f"Frontmatter 'description' exceeds {MAX_SKILL_DESCRIPTION_LEN} characters "
            f"({len(description)})."
        )
    return meta, None


from luban.utils import atomic_write_text as _write_atomic


class SkillManager:
    """单个技能根目录（如 `$LUBAN_HOME/skills/`）的技能与附属文件管理器。

    功能描述：
        提供技能的创建（`create`）、全量编辑（`edit`）、单处文本替换（`patch`）、删除（`delete`）、
        附属文件写入/删除（`write_file` / `remove_file`）以及只读列表与读取（`list_skills` /
        `read_skill`），并在所有入口强制执行路径边界校验、符号链接防御、frontmatter 校验与可选安全扫描。

    Attributes:
        _skills_dir: 当前实例管理的技能根目录路径。
        _guard_agent_created: 是否对写入内容开启 `ThreatScanner` 严格安全扫描。
        _scanner: 负责内容威胁检测的 `ThreatScanner` 实例。
    """

    def __init__(
        self,
        skills_dir: Path,
        *,
        guard_agent_created: bool = False,
        scanner: ThreatScanner | None = None,
    ) -> None:
        """初始化技能目录管理器。

        Args:
            skills_dir: 技能根目录路径。
            guard_agent_created: 为 `True` 时在新建、编辑、打补丁与写附属文件前执行严格威胁扫描。
            scanner: 可选的自定义 `ThreatScanner` 实例；省略时自动创建默认实例。
        """
        self._skills_dir = Path(skills_dir)
        self._guard_agent_created = guard_agent_created
        self._scanner = scanner or ThreatScanner()

    def _fail(self, name: str, error: str, *, path: Path | None = None) -> SkillResult:
        """构造 `success=False` 的 `SkillResult` 错误返回对象。

        Args:
            name: 技能名称。
            error: 失败原因说明。
            path: 可选的关联路径对象。

        Returns:
            SkillResult: 封装好错误信息的失败结果对象。
        """
        return SkillResult(
            success=False,
            name=name,
            path=str(path) if path is not None else None,
            error=error,
        )

    def _resolve_skill_dir(self, name: str) -> tuple[Path | None, str | None]:
        """校验技能名称并解析受限于 `_skills_dir` 内的技能目录路径。

        功能描述：
            检查 `name` 是否匹配 `SKILL_NAME_RE`，拒绝符号链接目录，并验证解析后的真实路径严格位于
            `_skills_dir` 之下（防止路径穿越逃出技能根目录）。

        Args:
            name: 待校验的技能名称。

        Returns:
            tuple[Path | None, str | None]: 合法时返回 `(skill_dir, None)`，否则返回 `(None, error)`。
        """
        if not isinstance(name, str) or not SKILL_NAME_RE.match(name):
            return None, (f"Invalid skill name {name!r}: must match {SKILL_NAME_RE.pattern}.")
        skills_root = self._skills_dir.resolve()
        skill_dir = self._skills_dir / name
        if skill_dir.is_symlink():
            return None, f"Skill directory {name!r} cannot be a symlink."
        resolved = skill_dir.resolve()
        if resolved == skills_root or not resolved.is_relative_to(skills_root):
            return None, f"Skill path for {name!r} escapes skills directory."
        return skill_dir, None

    def _resolve_confined_file(
        self,
        skill_dir: Path,
        rel_path: str,
        *,
        allow_skill_md: bool = False,
    ) -> tuple[Path | None, str | None]:
        """校验相对路径并解析受限于单个技能目录内的目标文件路径。

        功能描述：
            拒绝空路径、空字节、反斜杠、绝对路径以及 `.` / `..` 路径段；仅当 `allow_skill_md=True`
            时允许指向 `SKILL.md`，其余文件必须位于 `ALLOWED_SUBDIRS` 之一的子目录内；逐级检查
            路径段中不存在符号链接，且最终解析路径严格位于 `skill_dir` 之内。

        Args:
            skill_dir: 已通过校验的技能目录路径。
            rel_path: 相对于 `skill_dir` 的 POSIX 风格文件路径。
            allow_skill_md: 是否允许 `rel_path` 指向 `SKILL.md`，默认 `False`。

        Returns:
            tuple[Path | None, str | None]: 合法时返回 `(target_path, None)`，否则返回 `(None, error)`。
        """
        if not rel_path or "\x00" in rel_path or "\\" in rel_path:
            return None, f"Invalid relative path: {rel_path!r}."
        if rel_path.startswith("/") or Path(rel_path).is_absolute():
            return None, f"Absolute paths are not allowed: {rel_path!r}."

        parts = Path(rel_path).parts
        if not parts or any(part in ("", ".", "..") for part in parts):
            return None, f"Path traversal segments are not allowed: {rel_path!r}."

        if rel_path == "SKILL.md":
            if not allow_skill_md:
                return None, "Use edit() or patch() to modify SKILL.md."
        elif len(parts) < 2 or parts[0] not in ALLOWED_SUBDIRS:
            allowed = ", ".join(sorted(ALLOWED_SUBDIRS))
            return None, (f"Supporting files must live under one of [{allowed}]: {rel_path!r}.")

        skill_root = skill_dir.resolve()
        cursor = skill_dir
        for part in parts:
            cursor = cursor / part
            if cursor.is_symlink():
                return None, f"Symlink traversal is not allowed: {rel_path!r}."

        target = skill_dir.joinpath(*parts)
        resolved = target.resolve()
        if resolved == skill_root or not resolved.is_relative_to(skill_root):
            return None, f"Resolved path escapes skill directory: {rel_path!r}."
        return target, None

    def _scan_if_guarded(self, content: str) -> str | None:
        """在启用安全防护时以严格模式扫描待写入内容。

        Args:
            content: 待写入磁盘的文本内容。

        Returns:
            str | None: 未开启防护或未检出威胁时返回 `None`；命中威胁时返回首条威胁描述。
        """
        if not self._guard_agent_created:
            return None
        return self._scanner.first_threat_message(content, scope="strict")

    def create(self, name: str, content: str) -> SkillResult:
        """新建技能目录并原子写入校验通过的 `SKILL.md`。

        功能描述：
            依次检查技能名与目录路径、确认同名目录尚不存在、校验 YAML frontmatter 以及执行可选安全
            扫描，全部通过后原子写入 `<name>/SKILL.md`；若写入阶段发生 `OSError`，会清理半成品目录。

        Args:
            name: 新建技能的名称（需匹配 `SKILL_NAME_RE`）。
            content: 包含合法 YAML frontmatter 的 `SKILL.md` 完整内容。

        Returns:
            SkillResult: 创建结果，成功时包含 `SKILL.md` 路径与使用提示。
        """
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")

        if skill_dir.exists():
            return self._fail(
                name,
                f"Skill {name!r} already exists; use edit() or patch() instead.",
                path=skill_dir,
            )

        _, fm_err = _validate_frontmatter(name, content)
        if fm_err is not None:
            return self._fail(name, fm_err)

        if (threat := self._scan_if_guarded(content)) is not None:
            return self._fail(
                name,
                f"Skill {name!r} blocked by security guard: {threat}",
            )

        skill_md = skill_dir / "SKILL.md"
        try:
            _write_atomic(skill_md, content)
        except OSError as exc:
            shutil.rmtree(skill_dir, ignore_errors=True)
            return self._fail(name, f"Failed to create skill {name!r}: {exc}")

        return SkillResult(
            success=True,
            name=name,
            path=str(skill_md),
            message=(
                f"Created skill {name!r} on disk. Invoke it this session via /{name} "
                "or start a /new session to include it in the system prompt index."
            ),
        )

    def edit(self, name: str, content: str) -> SkillResult:
        """用新内容全量替换已有技能的 `SKILL.md`。

        功能描述：
            确认目标技能目录及非符号链接的 `SKILL.md` 存在后，执行 frontmatter 校验与可选安全扫描，
            再原子覆写文件；若写入抛出 `OSError`，则尝试将先前读取的旧内容原子写回以回滚。

        Args:
            name: 目标技能名称。
            content: 替换后的 `SKILL.md` 完整文本内容。

        Returns:
            SkillResult: 编辑结果。
        """
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")

        skill_md = skill_dir / "SKILL.md"
        if not skill_dir.is_dir() or not skill_md.is_file() or skill_md.is_symlink():
            return self._fail(name, f"Skill {name!r} does not exist.")

        _, fm_err = _validate_frontmatter(name, content)
        if fm_err is not None:
            return self._fail(name, fm_err, path=skill_md)

        if (threat := self._scan_if_guarded(content)) is not None:
            return self._fail(
                name,
                f"Skill edit for {name!r} blocked by security guard: {threat}",
                path=skill_md,
            )

        previous = skill_md.read_text(encoding="utf-8")
        try:
            _write_atomic(skill_md, content)
        except OSError as exc:
            with suppress(OSError):
                _write_atomic(skill_md, previous)
            return self._fail(name, f"Failed to edit skill {name!r}: {exc}", path=skill_md)

        return SkillResult(
            success=True,
            name=name,
            path=str(skill_md),
            message=f"Updated skill {name!r} SKILL.md on disk.",
        )

    def patch(
        self,
        name: str,
        old_text: str,
        new_text: str,
        *,
        rel_path: str = "SKILL.md",
    ) -> SkillResult:
        """对已有技能的 `SKILL.md` 或附属文件执行精确单处文本替换。

        功能描述：
            校验技能目录与相对路径（允许 `SKILL.md` 或 `ALLOWED_SUBDIRS` 下的已有文件）后，要求
            `old_text` 非空且在文件中恰好出现 1 次；若目标为 `SKILL.md`，替换结果还需再次通过
            frontmatter 校验；通过可选安全扫描后原子写入，写入异常时尝试恢复原内容。

        Args:
            name: 目标技能名称。
            old_text: 待查找替换的原文片段（必须在目标文件中唯一匹配）。
            new_text: 用于替换的新文本片段。
            rel_path: 相对技能目录的文件路径，默认 `"SKILL.md"`。

        Returns:
            SkillResult: 补丁替换结果。
        """
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")
        if not skill_dir.is_dir():
            return self._fail(name, f"Skill {name!r} does not exist.")

        target, path_err = self._resolve_confined_file(skill_dir, rel_path, allow_skill_md=True)
        if path_err is not None or target is None:
            return self._fail(name, path_err or "Invalid relative path.")
        if not target.is_file():
            return self._fail(name, f"File {rel_path!r} not found in skill {name!r}.")
        if not old_text:
            return self._fail(name, "old_text must be non-empty.", path=target)

        current = target.read_text(encoding="utf-8")
        occurrences = current.count(old_text)
        if occurrences == 0:
            return self._fail(name, f"Text {old_text!r} not found in {rel_path!r}.", path=target)
        if occurrences > 1:
            return self._fail(
                name,
                f"Multiple ({occurrences}) matches for {old_text!r} in {rel_path!r}; provide more context.",
                path=target,
            )

        updated = current.replace(old_text, new_text, 1)
        if rel_path == "SKILL.md":
            _, fm_err = _validate_frontmatter(name, updated)
            if fm_err is not None:
                return self._fail(name, fm_err, path=target)

        if (threat := self._scan_if_guarded(updated)) is not None:
            return self._fail(
                name,
                f"Patch to {rel_path!r} blocked by security guard: {threat}",
                path=target,
            )

        try:
            _write_atomic(target, updated)
        except OSError as exc:
            with suppress(OSError):
                _write_atomic(target, current)
            return self._fail(name, f"Failed to patch {rel_path!r}: {exc}", path=target)

        return SkillResult(
            success=True,
            name=name,
            path=str(target),
            message=f"Patched {rel_path} in skill {name!r}.",
        )

    def delete(self, name: str) -> SkillResult:
        """删除整个技能目录及其下所有文件。

        Args:
            name: 待删除的技能名称。

        Returns:
            SkillResult: 删除结果；技能不存在或名称不合法时返回失败结果。
        """
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")
        if not skill_dir.is_dir():
            return self._fail(name, f"Skill {name!r} does not exist.")

        shutil.rmtree(skill_dir)
        return SkillResult(
            success=True,
            name=name,
            path=str(skill_dir),
            message=f"Deleted skill {name!r}.",
        )

    def write_file(self, name: str, rel_path: str, content: str) -> SkillResult:
        """在已有技能允许的子目录下原子写入或覆盖附属文件。

        功能描述：
            禁止直接通过本方法修改 `SKILL.md`，校验 `rel_path` 位于 `ALLOWED_SUBDIRS` 且无路径穿越
            或符号链接后，执行可选安全扫描并原子写入。

        Args:
            name: 已有技能名称。
            rel_path: 位于 `references/`、`templates/`、`scripts/` 或 `assets/` 下的相对文件路径。
            content: 待写入的文件文本内容。

        Returns:
            SkillResult: 写入结果。
        """
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")
        if not skill_dir.is_dir():
            return self._fail(name, f"Skill {name!r} does not exist.")

        target, path_err = self._resolve_confined_file(skill_dir, rel_path, allow_skill_md=False)
        if path_err is not None or target is None:
            return self._fail(name, path_err or "Invalid relative path.")

        if (threat := self._scan_if_guarded(content)) is not None:
            return self._fail(
                name,
                f"Supporting file {rel_path!r} blocked by security guard: {threat}",
                path=target,
            )

        try:
            _write_atomic(target, content)
        except OSError as exc:
            return self._fail(name, f"Failed to write {rel_path!r}: {exc}", path=target)

        return SkillResult(
            success=True,
            name=name,
            path=str(target),
            message=f"Wrote supporting file {rel_path} for skill {name!r}.",
        )

    def remove_file(self, name: str, rel_path: str) -> SkillResult:
        """删除已有技能允许子目录下的单个附属文件。

        Args:
            name: 已有技能名称。
            rel_path: 允许子目录下的附属文件相对路径（不可为 `SKILL.md`）。

        Returns:
            SkillResult: 删除结果。
        """
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")
        if not skill_dir.is_dir():
            return self._fail(name, f"Skill {name!r} does not exist.")

        target, path_err = self._resolve_confined_file(skill_dir, rel_path, allow_skill_md=False)
        if path_err is not None or target is None:
            return self._fail(name, path_err or "Invalid relative path.")
        if not target.is_file():
            return self._fail(name, f"Supporting file {rel_path!r} does not exist.")

        target.unlink()
        return SkillResult(
            success=True,
            name=name,
            path=str(target),
            message=f"Removed supporting file {rel_path} from skill {name!r}.",
        )

    def list_skills(self) -> list[dict[str, str]]:
        """扫描 `_skills_dir` 中所有合法技能，返回名称、简介和 `SKILL.md` 路径列表。

        功能描述：
            按目录名升序遍历 `_skills_dir` 的直接子项，自动跳过非目录、符号链接、命名不符合
            `SKILL_NAME_RE`、解析路径越界、无法按 UTF-8 读取或 frontmatter 校验不通过的条目。

        Returns:
            list[dict[str, str]]: 每项包含 `name`、`description`、`path` 三个键的字典列表。
        """
        if not self._skills_dir.is_dir():
            return []
        skills_root = self._skills_dir.resolve()
        results: list[dict[str, str]] = []
        for entry in sorted(self._skills_dir.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_dir():
                continue
            if not SKILL_NAME_RE.match(entry.name):
                continue
            skill_md = entry / "SKILL.md"
            if skill_md.is_symlink() or not skill_md.is_file():
                continue
            if not skill_md.resolve().is_relative_to(skills_root):
                continue
            try:
                content = skill_md.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            meta, err = _validate_frontmatter(entry.name, content)
            if err is not None or meta is None:
                continue
            results.append(
                {
                    "name": str(meta["name"]),
                    "description": str(meta["description"]).strip(),
                    "path": str(skill_md),
                }
            )
        return results

    def read_skill(self, name: str) -> str | None:
        """读取指定技能的 `SKILL.md` 全文；技能不存在、越界或不可读时返回 `None`。

        Args:
            name: 待读取的技能名称。

        Returns:
            str | None: `SKILL.md` UTF-8 文本内容；不可用时返回 `None`。
        """
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return None
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.is_file():
            return None
        if not skill_md.resolve().is_relative_to(self._skills_dir.resolve()):
            return None
        try:
            return skill_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None


DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent / "defaults"


def discover_all_skills(
    user_skills_dir: Path,
    *,
    builtin_dir: Path = DEFAULT_SKILLS_DIR,
    extra_dirs: Sequence[str | Path] = (),
    disabled: Sequence[str] = (),
) -> list[dict[str, str]]:
    """按 `user > extra > builtin` 优先级汇总多目录中所有已启用的技能。

    功能描述：
        按从低到高顺序（`builtin` → `extra_dirs` → `user`）依次扫描存在的技能目录，高优先级来源
        的同名技能会覆盖低优先级来源，同时过滤掉 `disabled` 中的禁用技能；最终按技能名升序返回并
        附加 `source` 来源标记（`"user"`、`"extra"` 或 `"builtin"`）。

    Args:
        user_skills_dir: 用户级技能目录路径（最高优先级）。
        builtin_dir: 内置默认技能目录路径（最低优先级），默认为 `DEFAULT_SKILLS_DIR`。
        extra_dirs: 额外技能目录路径序列，靠后的目录覆盖靠前的目录。
        disabled: 要屏蔽的技能名称序列。

    Returns:
        list[dict[str, str]]: 按技能名升序排列的技能元数据列表，每项包含 `name`、`description`、
            `path` 和 `source`。
    """
    disabled_set = set(disabled)
    by_name: dict[str, dict[str, str]] = {}
    sources: list[tuple[str, Path]] = [("builtin", builtin_dir)]
    for raw_dir in extra_dirs:
        sources.append(("extra", Path(raw_dir).expanduser()))
    sources.append(("user", user_skills_dir))

    for source_label, directory in sources:
        if not directory.is_dir():
            continue
        for item in SkillManager(directory).list_skills():
            if item["name"] not in disabled_set:
                by_name[item["name"]] = {**item, "source": source_label}

    return [by_name[name] for name in sorted(by_name)]


def read_skill_across_dirs(
    name: str,
    user_skills_dir: Path,
    *,
    builtin_dir: Path = DEFAULT_SKILLS_DIR,
    extra_dirs: Sequence[str | Path] = (),
) -> tuple[str, str] | None:
    """按 `user > extra > builtin` 优先级跨目录查找并读取指定技能的 `SKILL.md`。

    功能描述：
        按 `user` → 逆序 `extra_dirs` → `builtin` 从高到低顺序依次尝试读取 `name`，保证覆盖规则与
        `discover_all_skills` 完全一致；返回最先命中的来源标签和正文，全部未命中则返回 `None`。

    Args:
        name: 目标技能名称。
        user_skills_dir: 用户级技能目录路径。
        builtin_dir: 内置默认技能目录路径，默认为 `DEFAULT_SKILLS_DIR`。
        extra_dirs: 额外技能目录路径序列（靠后的目录优先级更高）。

    Returns:
        tuple[str, str] | None: 命中时返回 `(source_label, content)`，未找到时返回 `None`。
    """
    sources: list[tuple[str, Path]] = [("user", user_skills_dir)]
    for raw_dir in reversed(list(extra_dirs)):
        sources.append(("extra", Path(raw_dir).expanduser()))
    sources.append(("builtin", builtin_dir))

    for source_label, directory in sources:
        if not directory.is_dir():
            continue
        content = SkillManager(directory).read_skill(name)
        if content is not None:
            return source_label, content
    return None
