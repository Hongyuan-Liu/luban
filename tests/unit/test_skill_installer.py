"""Unit tests for universal `luban skills install` / `remove` skill-pack installer."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from luban.cli.app import cli
from luban.skills import (
    SkillManager,
    install_skills_from_source,
    list_installed_packs,
    remove_skill_or_pack,
    resolve_skill_source,
)


def test_resolve_skill_source_formats(tmp_path: Path) -> None:
    local_dir = tmp_path / "pack"
    local_dir.mkdir()
    resolved, is_git = resolve_skill_source(str(local_dir))
    assert resolved == str(local_dir.resolve())
    assert is_git is False

    gh_url, is_git_gh = resolve_skill_source("obra/superpowers")
    assert gh_url == "https://github.com/obra/superpowers.git"
    assert is_git_gh is True

    https_url, is_git_https = resolve_skill_source("https://example.com/team/skills.git")
    assert https_url == "https://example.com/team/skills.git"
    assert is_git_https is True

    with pytest.raises(ValueError, match="无法识别"):
        resolve_skill_source("not-a-valid-source-without-slash")


def test_install_skills_from_local_pack_with_supporting_files_and_cli(tmp_path: Path) -> None:
    pack_root = tmp_path / "repo"
    s1 = pack_root / "skills" / "alpha-skill"
    (s1 / "references").mkdir(parents=True)
    (s1 / "SKILL.md").write_text(
        "---\nname: alpha-skill\ndescription: Alpha test skill\n---\n\n# Alpha\n",
        encoding="utf-8",
    )
    (s1 / "references" / "guide.md").write_text("Reference notes.\n", encoding="utf-8")

    s2 = pack_root / "skills" / "beta-skill"
    s2.mkdir(parents=True)
    (s2 / "SKILL.md").write_text(
        "---\nname: beta-skill\ndescription: Beta test skill\n---\n\n# Beta\n",
        encoding="utf-8",
    )

    target_dir = tmp_path / "home" / "skills"
    report = install_skills_from_source(str(pack_root), target_dir)
    assert report.installed == ["alpha-skill", "beta-skill"]
    assert report.skipped == []
    assert report.failed == []
    assert (target_dir / "alpha-skill" / "references" / "guide.md").is_file()

    # Second install without --force skips existing; with --force updates
    rep_skip = install_skills_from_source(str(pack_root), target_dir, force=False)
    assert rep_skip.skipped == ["alpha-skill", "beta-skill"]
    rep_force = install_skills_from_source(str(pack_root), target_dir, force=True)
    assert rep_force.updated == ["alpha-skill", "beta-skill"]

    # CLI `luban skills install` + `packs` + pack-level `remove`
    runner = CliRunner()
    env = {"DEEPAGENTS_HERMES_HOME": str(tmp_path / "cli_home")}
    res_inst = runner.invoke(
        cli, ["skills", "install", str(pack_root), "--name", "demo-pack"], env=env
    )
    assert res_inst.exit_code == 0
    assert "demo-pack" in res_inst.output
    assert "alpha-skill" in res_inst.output
    assert "beta-skill" in res_inst.output

    res_packs = runner.invoke(cli, ["skills", "packs"], env=env)
    assert res_packs.exit_code == 0
    assert "demo-pack" in res_packs.output and "2 个技能" in res_packs.output

    # Removing the pack deletes BOTH skills in one command
    res_rm = runner.invoke(cli, ["skills", "remove", "demo-pack"], env=env)
    assert res_rm.exit_code == 0
    assert "整包卸载" in res_rm.output
    assert SkillManager(tmp_path / "cli_home" / "skills").read_skill("alpha-skill") is None
    assert SkillManager(tmp_path / "cli_home" / "skills").read_skill("beta-skill") is None
    assert "暂无" in runner.invoke(cli, ["skills", "packs"], env=env).output


def _write_skill(root: Path, name: str, body: str) -> None:
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {body}\n---\n\n# {body}\n", encoding="utf-8"
    )


def test_pack_removal_keeps_preexisting_user_skill(tmp_path: Path) -> None:
    pack_root = tmp_path / "repo"
    _write_skill(pack_root, "shared", "from pack")
    _write_skill(pack_root, "extra", "from pack")
    target_dir = tmp_path / "skills"
    _write_skill(target_dir, "shared", "mine")

    report = install_skills_from_source(str(pack_root), target_dir, pack_name="pk")
    assert report.skipped == ["shared"]
    assert report.installed == ["extra"]

    # 重复安装时 extra 也会被跳过，但它仍归该技能包所有
    install_skills_from_source(str(pack_root), target_dir, pack_name="pk")

    assert remove_skill_or_pack(target_dir, "pk") == ("pack", ["extra"])
    kept = SkillManager(target_dir).read_skill("shared")
    assert kept is not None and "mine" in kept


def test_install_with_everything_skipped_records_no_pack(tmp_path: Path) -> None:
    _write_skill(tmp_path / "repo", "solo", "from pack")
    env = {"LUBAN_HOME": str(tmp_path / "home")}
    _write_skill(tmp_path / "home" / "skills", "solo", "mine")

    # 技能包名与用户技能同名：不能提示用 `remove` 卸载，否则会删掉用户自己的技能
    res = CliRunner().invoke(
        cli, ["skills", "install", str(tmp_path / "repo"), "--name", "solo"], env=env
    )
    assert res.exit_code == 0
    assert "已跳过" in res.output
    assert "skills remove" not in res.output
    assert list_installed_packs(tmp_path / "home" / "skills") == []
