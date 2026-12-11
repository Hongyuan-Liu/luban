"""Luban 命令行模块入口。

本模块支持通过 `python -m luban` 直接启动 Luban CLI，将执行入口委托给
`luban.cli.app.main`，使模块运行方式与安装后的 `luban` 命令行脚本保持一致。
"""

from __future__ import annotations

from luban.cli.app import main

if __name__ == "__main__":
    main()
