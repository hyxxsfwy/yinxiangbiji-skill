# 项目协作约定

本仓库维护印象笔记中国版与 Obsidian 的同步工具。开发说明见 [README.md](README.md)，操作笔记前先读 [SKILL.md](SKILL.md)。部署到 Vault 的规则另见 [专用模板](templates/obsidian-agents.md)。

## 开发与验证

- 使用简体中文撰写文档、注释和提交消息。默认在仓库根目录用 PowerShell、Python 3.12 和 uv。
- 业务代码放在 `scripts/`，回归测试放在 `tests/`。领域定义以 [domain_taxonomy.py](scripts/domain_taxonomy.py) 为准。
- 测试使用假凭据和临时 Vault。修改行为时同步更新测试和相关操作说明。

```powershell
uv sync --locked --python 3.12
uv run --locked python -m scripts.check_project --quick
uv run --locked python -m scripts.check_project
git diff --check
```

开发时用快速检查，提交前运行完整检查并核对暂存差异。按可独立验证的小任务分批提交，按用户授权推送。

## 数据与权限

- 真实账号操作前先用 `uv run --locked python scripts/list_notebooks.py` 只读验证。写入账号或正式 Vault 须有用户明确授权。
- 通过 `scripts.runtime` 读取配置。正式库与全量暂存目录必须分开。不得泄露凭据和 NoteStore URL，勿将 `.env`、运行状态或笔记数据提交到代码仓库。
- [关键词导出](references/export-workflows.md)按创建日期筛选，包含 `since`，不含 `until`。中断后用原任务续跑，不绕过写锁和事务校验，按验收报告确认结果。
