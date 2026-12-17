#!/usr/bin/env python3
"""
PoE2 Foundry 带扩展插件的启动入口（免疫 P2F 在线更新覆盖）：
1. 确保 Windows 下 stdout/stderr 有效
2. 运行时零侵入挂载 p2f_build_importer（支持 PoB 分享码 / pobb.in / poe.ninja 拆解）
3. 启动官方 web_ui.main()
"""
from __future__ import annotations

import os
import sys

if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
elif hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
elif hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import p2f_build_importer
import p2f_shopping_list
import web_ui

p2f_build_importer.install_into_p2f()
p2f_shopping_list.install_into_p2f()
import p2f_purchase_panel
p2f_purchase_panel.install()
import p2f_build_profiles
p2f_build_profiles.install()
import p2f_expert_pob
p2f_expert_pob.install()

if __name__ == "__main__":
    raise SystemExit(web_ui.main())
