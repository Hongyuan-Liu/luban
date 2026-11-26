"""Unit tests for universal `dhermes skills install` / `remove` skill-pack installer."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from deepagents_hermes.cli.app import cli
from deepagents_hermes.skills import (
    SkillManager,
    install_skills_from_source,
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

    # CLI `dhermes skills install` + `packs` + pack-level `remove`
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
