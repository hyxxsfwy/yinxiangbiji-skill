# 印象笔记中国版 Skill

通过印象笔记中国版 NoteStore API 搜索、读取和整理笔记，并把正文、图片和附件导出为 Obsidian 可用的 Markdown。仓库同时提供创建、更新、移入废纸篓等写操作；永久删除设有独立的强确认参数。

## 环境准备

项目使用 uv 管理 Python 3.10 及以上版本的依赖，Windows 实测环境为 Python 3.12。正式运行仅安装运行依赖，以下 PowerShell 示例会保留已有的 `.env`。

```powershell
uv sync --locked --no-dev --python 3.12
. .\.venv\Scripts\Activate.ps1
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

编辑仓库根目录的 `.env`：

```dotenv
EVERNOTE_TOKEN=your-developer-token
EVERNOTE_NOTESTORE_URL=https://app.yinxiang.com/shard/sXX/notestore
OBSIDIAN_VAULT_PATH=D:\OneDrive\文档\@_Obsidian
YINXIANG_SYNC_VAULT_PATH=D:\OneDrive\文档\@_Obsidian_全量同步暂存
```

`OBSIDIAN_VAULT_PATH` 是每台设备的正式 Vault 根目录；不同设备可以配置不同的本地绝对路径。`YINXIANG_SYNC_VAULT_PATH` 是独立的全量同步暂存目录，不能指向正式 Vault。系统环境变量优先于 `.env`，因此每台设备分别维护自己的 `.env`，不要把其他设备的路径写进任务文件。PowerShell 不会自动把 `.env` 注入 `$env:`；Python 脚本会通过 `scripts.runtime` 读取 `.env`，需要在 PowerShell 中拼接正式 Vault 路径时，也应调用同一运行时加载器。

`EVERNOTE_NOTESTORE_URL` 必须使用令牌页面显示的实际 shard。真实令牌会获得账户访问权限，`.env` 已被 Git 忽略。Token 和 `.env` 不随 Vault 同步；不要把令牌写入命令、文档、日志、Vault 或提交记录。

## 常用命令

所有脚本都可以在仓库根目录直接执行；使用 `--help` 查看完整参数。

### 只读查询

```powershell
# 笔记本与标签
python scripts/list_notebooks.py
python scripts/list_notebooks.py --verbose
python scripts/list_tags.py

# 搜索；支持原生语法及“标题:”“创建时间:”“any:”中文快捷写法
python scripts/search_notes.py "intitle:Agent" --max-results 10

# 查看废纸篓，不修改数据
python scripts/list_trash.py --max-count 20

# 下载一篇笔记的原始 ENML
python scripts/get_note_enml.py --guid "NOTE_GUID" --output ".\note.xml"
```

### 搜索并导出到 Obsidian

以下单领域命令适合少量结果。它分别搜索 AI、Agent、人工智能；搜索关键词只用于产生候选，脚本会逐篇拉取完整正文，确认正文主旨属于 AI 后才选择并导出前三篇：

```powershell
$vault = python -c "from scripts.runtime import load_vault_root; print(load_vault_root())"
python scripts/export_search_results.py `
  --since 2025-07-26 `
  --until 2025-08-26 `
  --keywords AI Agent 人工智能 `
  --domain AI `
  --limit 3 `
  --target "$vault\30_精选资料\AI"
```

`--since` 包含当日，`--until` 不包含当日，因此两者可表达稳定的左闭右开创建时间区间。使用 `--limit all` 可导出全部候选；此时应把 `--max-per-keyword` 设为足够大的值，并确认命令输出中每个关键词的“共 N 条”与“拉取 N 条候选”一致，避免候选上限造成遗漏。

导出顺序固定为：合并 GUID 并排序候选、通过 API 拉取完整正文和资源、判断正文主旨、对审核通过项按完全一致标题去重、应用 `--limit`，最后才写入 Markdown 和附件。标题或搜索关键词命中不能代替正文判断；目标领域证据不足、其他领域明显占优或无法确定主领域时，脚本会输出跳过原因和正文证据，不写入 Markdown 或附件，也不占用导出名额。若最新的同标题剪藏错域，脚本会继续检查较旧版本，直到找到正文匹配的版本或耗尽该标题候选。

通过门禁的同标题文章依次按 `updated`、`created`、GUID 保留最新版本。文章按 `created` 归入 `YYYY年MM月/`；图片和附件统一保存在知识库根目录 `_attachments/`，月度文章使用 `../_attachments/`。同名附件内容不同时会自动追加内容哈希，正文已经引用的图片不会在文末重复展示。

导出的文章只保留一个一级标题，frontmatter 不再重复写 `title` 属性；正文标题从二级开始，连续空行会压缩为一个空行。印象笔记代码块中的原始换行会保留，图片、链接、列表和表格仍使用标准 Markdown。

根目录自动重建 `目录索引.md`。每篇索引项包含可点击链接、可读的相对位置，以及由首段有效正文和最多四个二、三级目录标题综合形成的一到两句话简介。重复运行会迁移根目录旧文章、清理同标题旧版本并重建索引，不产生重复条目。

```text
30_精选资料/AI/
├── 目录索引.md
├── _attachments/
└── 2026年07月/
    ├── 一张图看懂 AI Agent 全流程.md
    └── 删掉80%的Skill，Agent反而更听话了.md
```

### 大规模多领域导出与历史解析目录

两个及以上领域、关键词重叠或全量导出时，使用任务文件驱动的编排命令：

```powershell
$vault = python -c "from scripts.runtime import load_vault_root; print(load_vault_root())"
New-Item -ItemType Directory -Force `
  "$vault\.state\yinxiang-notes\jobs" | Out-Null
Copy-Item templates\multi-domain-export-job.json `
  "$vault\.state\yinxiang-notes\jobs\2026-q2.json"
python scripts/export_multi_domain.py `
  --job "$vault\.state\yinxiang-notes\jobs\2026-q2.json" `
  --rate-limit-mode wait `
  --max-rate-limit-wait 3600
```

任务中的 `since` 包含当日，`until` 不包含当日。任务 JSON 不保存 `vault`，只保存日期、领域和关键词；旧任务中的 `vault` 等旧字段会被忽略，并以警告提示。Vault 始终取自当前设备的 `OBSIDIAN_VAULT_PATH`，因此同一任务文件可以跨设备使用。脚本为每个关键词自动分页到服务端总数，合并 GUID 后流式获取完整正文，并在所有已知领域之间选择唯一主领域。不得用多领域标签代替唯一主领域；领域并列或任务外领域占优的文章不落盘。通过门禁后再执行全部目标领域范围内的全局标题去重。

状态固定保存在 `<vault>/.state/yinxiang-notes/`，并随正式 Vault 同步：

```text
<vault>/.state/yinxiang-notes/export-catalog.sqlite3
<vault>/.state/yinxiang-notes/jobs/
<vault>/.state/yinxiang-notes/runs/
<vault>/.state/yinxiang-notes/reports/
<vault>/.state/yinxiang-notes/single-domain/
<vault>/.state/yinxiang-notes/migrations/
<vault>/.state/yinxiang-notes/active-run.lock
```

SQLite 历史解析目录默认位于 `<vault>/.state/yinxiang-notes/export-catalog.sqlite3`。`jobs/` 保存任务，`runs/` 保存多领域断点，`reports/` 保存验收报告，`single-domain/` 保存单领域续跑状态，`migrations/` 保存迁移清单，`active-run.lock` 标记当前写入者。首次运行会扫描现有 `30_精选资料` Markdown，用已有正文自动补建历史记录；此后每次完整正文分析都会写入标题、GUID、内容摘要、正文哈希、自动领域标签、各领域得分和证据、唯一主领域、规范文件路径及审计时间。缓存以 `GUID + updated + 规则指纹` 验证，与搜索关键词无关；因此更改检索关键词后，只要正文和规则未变化，就可以复用领域判断和摘要。缓存命中的拒绝项、被新版本淘汰的同标题文章，以及已有完整规范文件的文章都不重复请求正文；确实需要重新落盘但本地正文或附件缺失时才重新读取。

第一次使用新状态目录时，脚本从仓库旧 `.state/` 复制已知状态到 Vault，校验哈希并记录迁移清单。迁移只会复制旧状态，不删除旧状态；目标存在且内容不同时会停止，绝不覆盖任一份文件。迁移完成后只读取 Vault 中的新位置，不会退回仓库 `.state/`。

禁止两台设备同时写入同一个 Vault。`active-run.lock` 只能降低并发冲突概率，不能替代同步服务的分布式锁；切换设备前必须先让当前任务正常结束、关闭 SQLite，并等待上一台设备完成 Vault 同步，再在下一台设备启动导出。默认日志只显示汇总；JSON 报告中的 `catalog_hits`、`catalog_stale` 和 `body_requests_saved` 分别表示历史目录命中、失效和实际节省的正文请求数。

只有 `ok: true` 且索引、附件、检索范围对账和重复项全部通过时任务才算完成。完整性验收会检查关键词搜索是否拉全、图片和附件是否存在、索引位置是否有效、领域内及跨领域重复是否为零，并区分任务日期范围内数量和目录现存总数。目标领域中已经存在的其他月份属于历史知识库，只参与总量统计，不会被误判为本次任务越界。

### 关键词穷尽并集导出

需要把“标题或完整正文命中任一关键词”的全部笔记同步到精选资料时，在任务 JSON 中设置 `selection_mode: keyword_union`。编排器会逐项搜索规范关键词和别名，完整分页后合并 GUID，再以 ASCII 字母数字边界和 Unicode NFKC 规则核验标题及正文。`AI` 不会误命中 `training`，`SOL` 不会误命中 `solution`。规范关键词命中数量最多的搜索目录只作为初始目录，数量并列时按任务中的目录顺序决定；最终落盘前还会调用与全库重分类相同的十二领域分类策略，按标题和完整正文确定知识主领域，因此可以把中医、个人成长等笔记写入任务搜索目录之外的受管领域。分类证据不足时才保留初始目录，并交由后续审计处理。关键词选择指纹包含共享分类策略版本，分类规则变化后不会继续复用旧目录判断。

关键词并集先按 GUID 合并。仅在本轮已命中资料的标题相同，且规范正文、链接及资源指纹一致时按更新时间、创建时间、GUID 保留最新项。资源指纹保留重复次数。异文和无法确认的历史同名资料保留，文件名冲突追加 GUID 标识。首次遇到同名候选会回源核对，随后按 GUID 与更新时间复用摘要指纹。报告 `selection.duplicates` 将被跳过的 GUID 映射到保留项，验收检查每项有且只有一个内容一致的保留项。旧版按标题去重的报告不能证明已按新规则覆盖。

仓库提供的 `templates/keyword-union-export-job.json` 包含 63 个规范关键词和 65 个查询项，日期范围是 `[2026-01-01, 2026-04-01)`，即包含 2026-01-01、不包含 2026-04-01。规范词 `HugginFace` 同时扩展搜索 `HuggingFace` 与 `Hugging Face`，统计结果归并回规范词。七个主题目录使用 `两性情感`；不得继续创建 `婚姻情感` 目录。禁止把中文 JSON 通过 PowerShell 管道或 `python -` 传入 Python，应从 UTF-8 任务文件运行：

```powershell
$env:PYTHONUTF8 = "1"
$utf8 = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
$vault = python -c "from scripts.runtime import load_vault_root; print(load_vault_root())"
$jobDir = Join-Path $vault ".state\yinxiang-notes\jobs"
New-Item -ItemType Directory -Force -Path $jobDir | Out-Null
$job = Join-Path $jobDir "2026-01-01-to-2026-04-01-keyword-union.json"
Copy-Item -LiteralPath "templates\keyword-union-export-job.json" -Destination $job
python scripts/export_multi_domain.py `
  --job $job `
  --rate-limit-mode wait `
  --max-rate-limit-wait 3600
```

关键词模式在同一个 SQLite 文件中使用独立表 `keyword_analyses`，不会覆盖 `parsed_notes`。它只保存元数据、摘要、正文哈希、命中证据、结果、规范路径和审计时间，不保存完整正文、附件二进制或凭据。分析记录先于 Markdown 物化逐篇提交；中断后再次执行同一命令即可续跑。对源版本未变的已有资料，程序会核对正文、附件、旧命中证据与目录，满足条件时只更新筛选字段。新候选先取正文和资源元数据，入选去重后再获取缺失的附件。

#### 查看进度和验收

```powershell
python scripts/export_multi_domain.py --job "$job" --status
```

该命令只读本地状态。`verified_ranges` 是同一选择指纹的已验收区间列表，右端日期不含当天。不同区间之间可能有空档。`pending` 列出在途事务，`processed` 和 `candidates` 显示当前任务最近保存的进度。运行中的预计剩余时间按已处理速度估算，限流会影响结果。

同一任务中断后重新执行原命令。只有同步序号、笔记本范围、查询和页校验都一致时才复用分页。验收前再次读取同步序号，发现变化时最多自动补扫两次。具体恢复与失败处理见 [导出工作流](references/export-workflows.md)。

| 验收报告字段 | 用途 |
|---|---|
| `source_check` | 源端同步序号、是否验证和最后检查时间 |
| `cumulative` | 本事务各轮累计的新增、更新、未变、写入次数、正文请求、中断和限流等待 |
| `materialization`、`resources`、`pages` | 最后一轮的文件、附件与分页统计 |
| `totals_match`、`integrity_summary` | 候选对账、重复、越界、失效链接及缺失附件 |

首次业务写入前会在 `.state/yinxiang-notes/transactions/<job-id>/` 建立增量事务快照，只保存本次实际覆盖、删除或移动文件的原始前像，并用 SQLite 一致备份保护目录库；新增文件只记录路径，未变化附件不进入事务。无覆盖迁移要求保持不变：若同路径目标存在且内容不同，立即中止迁移；仅 SHA-256 完全一致时才可去除旧副本。关键词任务发现非规范旧副本时会移入可恢复隔离区，重新物化已有 Markdown 会保留其中的 `llmwiki:auto-links` 受控双向链接区块。最终报告只有在所有查询项 `pulled == total`、候选全部进入 `keyword_analyses`、候选总数恒等式成立、frontmatter 指纹一致、附件和索引完整、日期无越界且重复项为零时才会得到 `ok: true`。

正式 Vault 可运行 `python scripts/vault_git.py init` 建立 Markdown-only Git：只跟踪 Markdown、索引和稳定配置，忽略附件、`.state`、快照、设备工作区和凭据。导出前检查暂存区与事务外修改，允许保留未暂存的 `.obsidian/appearance.json` 显示设置，验收后只提交事务允许的文本路径，不自动推送。报告字段 `transaction_snapshot` 和 `git_history` 分别记录增量恢复点与本地提交；使用 `python scripts/export_transaction.py restore --job-id <job-id> --confirm ROLLBACK_KEYWORD_EXPORT` 可显式恢复。

首个真实增量任务和 Git 提交成功后，旧的 16 位任务 ID 全量 ZIP 才会安全删除；`legacy_snapshot_cleanup` 记录删除文件、释放字节和跳过项目。重分类、迁移等其他工作流快照以及孤立或无法安全识别的文件不会被删除；限流、验收失败、Git 失败或 Git 未启用时不清理。

退出码 75 表示本次限流等待预算耗尽，所有状态和增量事务快照都会保留；等待后使用同一命令续跑。退出码 1 表示 JSON 验收报告未通过，必须按报告修复并续跑，不得声称任务完成或手工改写 `ok`。

### 增量同步整个 vault

```powershell
python scripts/sync_to_obsidian.py `
  --max-sync 50 `
  --api-delay 1

# 仅同步一个笔记本
python scripts/sync_to_obsidian.py `
  --notebook "笔记本名"
```

未传 `--vault` 时只读取 `YINXIANG_SYNC_VAULT_PATH`，不会读取 `OBSIDIAN_VAULT_PATH`。默认状态文件为 `<sync-vault>/.yinxiang_sync_state.json`。同步按 NoteStore 元数据分页拉取，不按标题丢弃笔记；每个笔记本下分别创建 `_attachments/` 和 `_clips/`。超过 200 KB 的网页裁剪可保存为 HTML，其余正文转为 Markdown。

全量同步会按印象笔记本名称创建目录，因此只能写入独立暂存目录；检测到统一 LLM Wiki 根目录时脚本会在读取凭据前拒绝执行。进入正式 Wiki 的内容使用上面的精选导出命令，并显式指定 `--domain` 和领域目标目录。

生成的 frontmatter 示例：

```yaml
---
created: "2026-07-26 08:30:00"
updated: "2026-07-26 09:45:00"
source: "Evernote"
source_guid: "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
notebook: "AI 知识库"
type: "inline-images"
---
```

## 统一 LLM Wiki 结构

迁移只作用于本地 Obsidian vault，不访问印象笔记帐号。先预览迁移计划，再在用户明确授权后执行；执行会创建 ZIP 快照，验证失败不会删除旧目录。

### LLM Wiki 三大操作

- Ingest：一次处理一篇 `30_精选资料`，产出保持待审。
- Query：先读索引和知识地图，只有新增且可复用的洞察才建议沉淀。
- Lint：只读检查 Schema、Properties、来源、链接、孤儿页、索引、自动区和日志。

```powershell
python scripts/lint_llm_wiki.py --vault "D:\OneDrive\文档\@_Obsidian"
python scripts/lint_llm_wiki.py --vault "D:\OneDrive\文档\@_Obsidian" --format json
```

命令只读，不自动修复；正式 Vault 的 Ingest、Query 或 Schema 部署仍需明确写入授权。

唯一有效的生命周期目录是：

```text
@_Obsidian/
├── 01_收件箱/
├── 10_项目/
├── 20_知识笔记/
├── 30_精选资料/
├── 80_系统/
├── 90_归档/
└── 99_废纸篓/
```

重组脚本会把旧 `90_系统`自动迁入 `80_系统`，把旧 `99_归档`自动迁入 `90_归档`，并创建 `99_废纸篓`。预检发现同路径异内容或文件类型冲突时，会在创建快照和迁移写入前中止。

```powershell
$vault = python -c "from scripts.runtime import load_vault_root; print(load_vault_root())"
# 预览：只读本地 vault
python scripts/restructure_obsidian_vault.py --vault "$vault"

# 执行：创建 ZIP 快照并重组目录
python scripts/restructure_obsidian_vault.py --vault "$vault" --apply --confirm MIGRATE_OBSIDIAN_VAULT

# 验证：只检查最终结构、清单和链接
python scripts/restructure_obsidian_vault.py --vault "$vault" --verify
```

后续精选导出写入对应领域资料目录：

```powershell
$vault = python -c "from scripts.runtime import load_vault_root; print(load_vault_root())"
python scripts/export_search_results.py `
  --since 2025-07-27 `
  --until 2025-08-27 `
  --keywords AI Agent 人工智能 `
  --domain AI `
  --limit 3 `
  --target "$vault\30_精选资料\AI"
```

最终结构、索引职责、审核规则和旧标签映射见 `references/obsidian-knowledge-management.md`。其中 `20_知识笔记` 只保留目录索引和知识地图两份根索引，`30_精选资料` 的每个领域各自维护一份目录索引。

### 精选资料重分类与兼容审阅

对 `30_精选资料` 做全库重扫、重分类和独立验证时，使用 `reclassify_selected_materials.py` 主流程：先 `audit` 生成全库证据报告，人工据此准备显式 decisions，再 `apply`，最后用同一份 decisions 执行 `verify`。报告默认写入 `<vault>/.state/yinxiang-notes/reports/`；`audit` 和 `verify` 不改写业务资料，`apply` 需要固定确认词。

```powershell
$decisions = "D:\临时\selected-materials-decisions.json"

# 全库审计：生成报告，不移动或删除资料
python scripts/reclassify_selected_materials.py audit

# 仅执行人工确认的 decisions
python scripts/reclassify_selected_materials.py apply --decisions "$decisions" --confirm RECLASSIFY_SELECTED_MATERIALS

# 使用同一 decisions 独立核验落盘结果
python scripts/reclassify_selected_materials.py verify --decisions "$decisions"
```

决策时保持以下边界：

- `move`：错域但有明确目标领域且仍有保留价值的资料，移入目标领域。
- `trash`：不属于受管范围或确认无保留价值的资料，移入可恢复的废纸篓镜像路径。
- `pending`：目标领域、保留价值或链接关系不能形成唯一结论时，保留原位等待人工判断。

旧的 `curate_selected_materials.py` 仅兼容既有的逐篇审阅清单，不用于全库重扫或跨领域移动。审阅清单可作为本地临时材料保存；仓库 `reviews/` 已忽略，不是持久报告目录。

```powershell
$vault = python -c "from scripts.runtime import load_vault_root; print(load_vault_root())"
$legacyReview = "D:\临时\selected-materials-review.json"
# 预览
python scripts/curate_selected_materials.py --vault "$vault" --review "$legacyReview"

# 执行
python scripts/curate_selected_materials.py --vault "$vault" --review "$legacyReview" --apply --confirm CURATE_SELECTED_MATERIALS

# 验证
python scripts/curate_selected_materials.py --vault "$vault" --review "$legacyReview" --verify
```

## 写操作与安全边界

只有在明确需要修改账户数据时才运行这些命令：

```powershell
# 创建
python scripts/create_note.py `
  --title "标题" `
  --content "<en-note>内容</en-note>" `
  --notebook "笔记本名" `
  --tags "标签1,标签2"

# 更新；必须至少指定一项变化
python scripts/update_note.py `
  --guid "NOTE_GUID" `
  --title "新标题" `
  --add-tags "标签1"

# 省略 --confirm 时只预览；加上后移入废纸篓，仍可恢复
python scripts/delete_note.py --guid "NOTE_GUID"
python scripts/delete_note.py --guid "NOTE_GUID" --confirm
```

永久清空废纸篓必须完整输入固定确认词，执行后无法恢复：

```powershell
python scripts/empty_trash.py --confirm DELETE_ALL
```

## 脚本一览

| 脚本 | 功能 | 数据影响 |
|---|---|---|
| `list_notebooks.py` | 列出笔记本，可选逐本计数 | 只读 |
| `list_tags.py` | 列出标签 | 只读 |
| `search_notes.py` | 搜索笔记元数据 | 只读 |
| `get_note_enml.py` | 下载原始 ENML 到本地 | 只读账户；写本地文件 |
| `export_search_results.py` | 搜索并导出 Markdown、图片、附件 | 只读账户；写本地文件 |
| `export_multi_domain.py` | 多领域全量搜索、历史解析复用、唯一归属和验收 | 只读账户；写正式 Vault 和其中的 `.state/yinxiang-notes/` |
| `export_catalog.py` | 维护本地 SQLite 历史解析目录 | 只读本地 |
| `export_integrity.py` | 验证索引、附件、范围和跨领域重复 | 只读本地 |
| `reclassify_selected_materials.py` | 全库审计、按显式 decisions 重分类并验证精选资料 | `apply` 时写正式 Vault |
| `curate_selected_materials.py` | 兼容既有的逐篇审阅清单 | `--apply` 时写正式 Vault |
| `sync_to_obsidian.py` | 增量同步全部或指定笔记本 | 只读账户；写本地 vault |
| `create_note.py` | 创建笔记 | 修改账户 |
| `update_note.py` | 更新标题、内容、标签 | 修改账户 |
| `delete_note.py` | 预览或移入废纸篓 | `--confirm` 时修改账户 |
| `list_trash.py` | 查看废纸篓 | 只读 |
| `empty_trash.py` | 永久清空废纸篓 | 不可恢复 |

## 测试

```powershell
uv sync --locked --python 3.12
uv run --locked python -m scripts.check_project --quick
uv run --locked python -m scripts.check_project
git diff --check
```

检查入口将账号替换成假凭据，使用测试目录，输出各步骤耗时。快速检查覆盖 `scripts/` 和 `tests/` 下的 Ruff E9、F、B023 规则，新模块和相应测试额外执行 Ruff 默认规则。严格 mypy 只覆盖 `pyproject.toml` 列出的五个新增模块。快速回归执行附件缓存、增量导出和只读重试测试。完整检查改为发现全部 `tests/test_*.py`，提交前执行。第三方依赖、历史档案、仓库运行状态和正式 Vault 不属于源码检查范围。

真实账号验证只应运行只读命令。创建、更新、删除和清空废纸篓使用假客户端和命令行测试验证，避免破坏账户数据。

## 已知边界

- Developer Token 可能过期或被撤销；遇到鉴权错误时重新生成，并同步更新对应的 NoteStore URL。
- API 有调用频率限制。`--api-delay` 和 `--max-sync` 用于主动控制请求节奏，但脚本不会替服务端保证“不限流”。
- `update_note.py --content` 接收完整 ENML，不是 Markdown；无效 ENML 会由服务端拒绝。

## 许可证

MIT
