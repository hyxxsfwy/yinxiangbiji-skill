import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests.support import workspace_temp_dir


REPO_ROOT = Path(__file__).resolve().parent.parent


def parse_frontmatter(markdown: str) -> dict[str, str]:
    """Parse the scalar fields in a Markdown document's YAML frontmatter."""
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", markdown, re.DOTALL)
    if match is None:
        raise ValueError("Markdown document must start with YAML frontmatter")

    fields = {}
    for line in match.group(1).splitlines():
        field = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_-]*):(?:\s?(.*))?", line)
        if field is None:
            raise ValueError(f"Unsupported frontmatter line: {line!r}")
        fields[field.group(1)] = (field.group(2) or "").strip()
    return fields


def markdown_section(markdown: str, heading: str) -> str:
    """Return one exact level-two Markdown section, excluding its heading."""
    match = re.search(
        rf"(?m)^## {re.escape(heading)}\r?\n(.*?)(?=^## |\Z)",
        markdown,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError(f"缺少二级章节: {heading}")
    return match.group(1)


class SkillDocumentationTests(unittest.TestCase):
    def setUp(self):
        self.skill = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.export_reference = (
            REPO_ROOT / "references" / "export-workflows.md"
        ).read_text(encoding="utf-8")
        self.governance_reference = (
            REPO_ROOT / "references" / "selected-materials-governance.md"
        ).read_text(encoding="utf-8")
        self.knowledge_reference = (
            REPO_ROOT / "references" / "obsidian-knowledge-management.md"
        ).read_text(encoding="utf-8")
        self.llm_wiki_operations = (
            REPO_ROOT / "references" / "llm-wiki-operations.md"
        ).read_text(encoding="utf-8")
        self.llm_wiki_schema = (
            REPO_ROOT / "templates" / "obsidian-agents.md"
        ).read_text(encoding="utf-8")
        self.llm_wiki_verification = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "skill-tests"
            / "2026-08-14-llm-wiki-verification.md"
        ).read_text(encoding="utf-8")
        self.design = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "specs"
            / "2026-07-29-yinxiang-skill-consolidation-design.md"
        ).read_text(encoding="utf-8")
        self.plan = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "plans"
            / "2026-07-29-yinxiang-skill-consolidation.md"
        ).read_text(encoding="utf-8")
        self.domain_design = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "specs"
            / "2026-08-14-managed-domain-expansion-design.md"
        ).read_text(encoding="utf-8")
        self.domain_plan = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "plans"
            / "2026-08-14-managed-domain-expansion.md"
        ).read_text(encoding="utf-8")
        self.baseline_evidence = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "skill-tests"
            / "2026-07-29-yinxiang-notes-baseline.md"
        ).read_text(encoding="utf-8")
        self.verification_evidence = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "skill-tests"
            / "2026-07-29-yinxiang-notes-verification.md"
        ).read_text(encoding="utf-8")
        self.documentation = "\n".join(
            (
                self.skill,
                self.readme,
                self.export_reference,
                self.governance_reference,
                self.knowledge_reference,
            )
        )

    def test_skill_entry_is_compact_router(self):
        self.assertLessEqual(len(self.skill.splitlines()), 150)
        self.assertNotIn("2026-01-01-to-2026-04-01", self.skill)
        self.assertNotIn("HugginFace", self.skill)

    def test_skill_description_discovers_local_obsidian_governance(self):
        frontmatter = parse_frontmatter(self.skill)
        for phrase in (
            "Obsidian",
            "reclassify",
            "indexes",
            "maintain links",
            "ingest sources",
            "query durable knowledge",
            "lint an LLM Wiki",
        ):
            self.assertIn(phrase, frontmatter["description"])

    def test_skill_routes_detailed_workflows_to_references(self):
        self.assertIn("references/export-workflows.md", self.skill)
        self.assertIn("references/selected-materials-governance.md", self.skill)

    def test_skill_routes_llm_wiki_operations_and_read_only_lint(self):
        route_section = self.skill.split("## 快速任务路由", 1)[1].split(
            "\n## ",
            1,
        )[0]
        routes = {}
        for line in route_section.splitlines():
            if not line.startswith("|") or line.startswith("|---"):
                continue
            task, entry, impact = (
                cell.strip() for cell in line.strip("|").split("|")
            )
            if task != "任务":
                routes[task] = (entry, impact)

        expected = {
            "逐篇摄取精选资料": (
                "`references/llm-wiki-operations.md` → Ingest",
                "默认只读资料；知识产物保持待审",
            ),
            "基于 Wiki 查询并选择性沉淀": (
                "`references/llm-wiki-operations.md` → Query",
                "默认只读；沉淀需满足门槛并获写入授权",
            ),
            "检查 LLM Wiki": (
                '`python scripts/lint_llm_wiki.py --vault '
                '"$env:OBSIDIAN_VAULT_PATH"`',
                "Lint 只读本地",
            ),
        }
        self.assertEqual(
            {task: routes.get(task) for task in expected},
            expected,
        )
        lint_entry = routes["检查 LLM Wiki"][0]
        for forbidden_flag in ("--apply", "--fix", "--write-report"):
            with self.subTest(forbidden_flag=forbidden_flag):
                self.assertNotIn(forbidden_flag, lint_entry)

    def test_knowledge_reference_preserves_production_deployment_gate(self):
        schema_section = self.knowledge_reference.split(
            "## Schema 与操作层",
            1,
        )[1].split("\n## ", 1)[0]
        for phrase in (
            "Vault 根目录 `AGENTS.md`",
            "templates/obsidian-agents.md",
            "部署到正式 Vault 前必须获得明确授权",
            "原始资料正文只读",
            "知识草稿保持待审",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, schema_section)

    def test_skill_routes_each_knowledge_product_to_its_template(self):
        reference_section = self.skill.split(
            "详细规则按任务加载，不在入口重复：",
            1,
        )[1].split("\n精选资料固定受管十二领域", 1)[0]
        for route in (
            "普通知识沉淀：`templates/obsidian-knowledge-note.md`",
            "跨来源对比：`templates/obsidian-comparison-note.md`",
        ):
            with self.subTest(route=route):
                self.assertIn(route, reference_section)

    def test_skill_routes_reclassification_and_legacy_curation_separately(self):
        self.assertIn("reclassify_selected_materials.py", self.skill)
        self.assertIn("RECLASSIFY_SELECTED_MATERIALS", self.skill)
        self.assertIn("curate_selected_materials.py", self.skill)

    def test_reclassification_reference_uses_three_stage_cli_and_object_decisions(self):
        commands = [
            line.strip()
            for block in re.findall(
                r"```powershell\n(.*?)\n```",
                self.governance_reference,
                re.DOTALL,
            )
            for line in block.splitlines()
            if line.strip().startswith(
                "python scripts/reclassify_selected_materials.py"
            )
        ]
        self.assertEqual(len(commands), 3)
        audit = next(command for command in commands if " audit" in command)
        apply = next(command for command in commands if " apply" in command)
        verify = next(command for command in commands if " verify" in command)
        self.assertNotIn("--decisions", audit)
        self.assertIn("--decisions", apply)
        self.assertIn("--confirm RECLASSIFY_SELECTED_MATERIALS", apply)
        self.assertIn("--decisions", verify)

        decision_block = re.search(
            r"```json\n(.*?)\n```",
            self.governance_reference,
            re.DOTALL,
        )
        self.assertIsNotNone(decision_block)
        decisions = json.loads(decision_block.group(1))
        self.assertIsInstance(decisions, dict)
        self.assertEqual(set(decisions), {"moves", "trash", "links"})
        self.assertIsInstance(decisions["moves"], dict)
        self.assertIsInstance(decisions["trash"], list)
        self.assertIsInstance(decisions["links"], dict)

    def test_reclassification_decisions_preserve_reclassifiable_documents(self):
        table_lines = self.governance_reference.splitlines()
        move = next(line for line in table_lines if line.startswith("| `move`"))
        trash = next(line for line in table_lines if line.startswith("| `trash`"))
        pending = next(
            line for line in table_lines if line.startswith("| `pending`")
        )

        self.assertIn("明确目标领域", move)
        self.assertIn("值得保留", move)
        self.assertIn("无保留价值", trash)
        self.assertNotIn("错域", trash)
        self.assertIn("不确定", pending)
        self.assertNotIn(
            "错域资料移动到 `99_废纸篓",
            self.governance_reference,
        )

    def test_documents_distinguish_wrong_domain_from_discard(self):
        """防止面向使用者的重分类流程回退到旧逐篇审阅语义。"""
        review_sections = self.readme.split("### 精选资料重分类与兼容审阅", 1)
        self.assertEqual(len(review_sections), 2)
        review_section = review_sections[1]
        review_section = review_section.split("\n## ", 1)[0]

        main_commands = {
            line.split(".py ", 1)[1].split(maxsplit=1)[0]
            for line in review_section.splitlines()
            if line.startswith("python scripts/reclassify_selected_materials.py ")
        }
        self.assertEqual(main_commands, {"audit", "apply", "verify"})
        self.assertIn("curate_selected_materials.py", review_section)
        self.assertIn("<vault>/.state/yinxiang-notes/reports/", review_section)
        self.assertNotRegex(review_section, r'--review\s+["\']?reviews[\\/]')

        decisions = dict(
            re.findall(r"(?m)^- `(move|trash|pending)`：(.+)$", review_section)
        )
        self.assertIn("明确目标领域", decisions["move"])
        self.assertIn("保留价值", decisions["move"])
        self.assertIn("不属于受管范围", decisions["trash"])
        self.assertIn("无保留价值", decisions["trash"])
        self.assertNotIn("错域", decisions["trash"])
        self.assertIn("唯一结论", decisions["pending"])

        self.assertIn("错域但目标领域明确", self.knowledge_reference)
        self.assertIn("`move`", self.knowledge_reference)
        self.assertIn("`trash`", self.knowledge_reference)
        self.assertIn("`pending`", self.knowledge_reference)

    def test_reclassify_help_exposes_three_stage_cli(self):
        result = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "reclassify_selected_materials.py"),
                "--help",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        for command in ("audit", "apply", "verify"):
            self.assertIn(command, result.stdout)

    def test_verify_route_discloses_report_write_without_business_mutation(self):
        verify_route = next(
            line
            for line in self.skill.splitlines()
            if "| 验证重分类结果 |" in line
        )
        self.assertIn("业务资料只读", verify_route)
        self.assertIn("写验证报告", verify_route)
        self.assertIn("业务资料只读", self.governance_reference)
        self.assertIn("写验证报告", self.governance_reference)

    def test_reclassification_contract_uses_fixed_twelve_domains_everywhere(self):
        domains = (
            "AI",
            "Quant",
            "信息技术",
            "投资理财",
            "知识管理",
            "健康医学",
            "中医",
            "两性情感",
            "个人成长",
            "科技产业",
            "自然科学",
            "文史社政",
        )
        for document in (
            self.skill,
            self.domain_design,
            self.domain_plan,
            self.governance_reference,
            self.knowledge_reference,
        ):
            with self.subTest(document=document[:40]):
                self.assertIn("固定受管十二领域", document)
                for domain in domains:
                    self.assertIn(domain, document)
        for current_document in (
            self.skill,
            self.governance_reference,
            self.knowledge_reference,
        ):
            self.assertNotIn("domain: 软件工程", current_document)
            self.assertNotIn("30_精选资料/软件工程", current_document)
        self.assertIn("type: 资料", self.governance_reference)
        self.assertIn("YYYY年MM月", self.governance_reference)

    def test_domain_taxonomy_migration_commands_and_boundaries_are_documented(self):
        for document in (self.skill, self.knowledge_reference):
            self.assertIn("migrate_domain_taxonomy.py preview", document)
            self.assertIn("migrate_domain_taxonomy.py apply", document)
            self.assertIn("migrate_domain_taxonomy.py verify", document)
            self.assertIn("EXPAND_MANAGED_DOMAINS", document)
        self.assertIn("其余既有资料", self.governance_reference)
        self.assertIn("不自动移动", self.governance_reference)

    def test_snapshot_and_index_docs_match_the_full_apply_write_scope(self):
        contract = self.governance_reference
        self.assertIn("不包含附件副本", contract)
        self.assertIn("来源附件仍保留", contract)
        self.assertIn("全部十二个领域", contract)
        self.assertIn("全量重建", contract)
        self.assertIn("全部既存索引", contract)
        self.assertNotIn("重建受影响领域的 `目录索引.md`", contract)
        self.assertIn("不包含附件副本", self.design)
        self.assertIn("全部十二个领域", self.domain_design)

    def test_pressure_evidence_labels_summaries_and_preserves_raw_metadata(self):
        self.assertIn(
            "人工摘要，不是可独立复现的原始压力证据",
            self.verification_evidence,
        )
        for field in ("模型", "运行时间", "运行标识", "Skill SHA-256"):
            self.assertRegex(
                self.verification_evidence,
                rf"(?m)^- {re.escape(field)}：.+$",
            )
        self.assertIn(
            "运行标识：未记录",
            self.verification_evidence,
        )
        skill_hash = re.search(
            r"(?m)^- Skill SHA-256：`([0-9a-f]{64})`$",
            self.verification_evidence,
        )
        self.assertIsNotNone(skill_hash)
        self.assertEqual(
            len(
                re.findall(
                    r"### 完整去敏 prompt\n\n```text\n.+?\n```",
                    self.baseline_evidence,
                    re.DOTALL,
                )
            ),
            3,
        )
        self.assertEqual(
            len(
                re.findall(
                    r"### 完整原始 response\n\n```text\n.+?\n```",
                    self.baseline_evidence,
                    re.DOTALL,
                )
            ),
            3,
        )
        for field in ("模型：未记录", "运行时间：未记录", "运行标识：未记录"):
            self.assertIn(field, self.baseline_evidence)

    def test_incremental_job_instructions_are_current(self):
        for doc in (self.skill, self.readme, self.export_reference):
            self.assertNotRegex(doc, "九领域|九个受管领域")
            for term in ("十二领域", "--status", "cumulative", "source_check"):
                self.assertIn(term, doc)
        self.assertIn("uv run --locked python -m scripts.check_project", self.readme)

    def test_keyword_union_workflow_is_documented(self):
        for phrase in (
            "keyword_union",
            "keyword_analyses",
            "ASCII 字母数字短词",
            "Unicode NFKC",
            "规范关键词、别名、领域顺序和时间范围",
            "完整正文",
            "同一任务命令续跑",
            "退出码 `75`",
            "退出码 `1`",
            "UTF-8 文件",
            "同路径异内容",
            "重建索引",
            "删除空目录",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.export_reference)

        template = json.loads(
            (
                REPO_ROOT / "templates" / "keyword-union-export-job.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(template["selection_mode"], "keyword_union")
        self.assertIn("HugginFace", self.readme)
        self.assertIn("2026-01-01", self.readme)
        self.assertIn("2026-04-01", self.readme)
        self.assertNotIn("HugginFace", self.export_reference)
        self.assertNotRegex(self.export_reference, r"20\d{2}-\d{2}-\d{2}")

    def test_incremental_snapshot_and_markdown_git_contract(self):
        for phrase in (
            "transaction_snapshot",
            "git_history",
            "Markdown-only Git",
            "ROLLBACK_KEYWORD_EXPORT",
            "验收失败",
            "不清理",
            "重分类快照",
            "孤立文件",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.export_reference)

        self.assertIn("增量事务快照", self.skill)
        self.assertIn("legacy_snapshot_cleanup", self.readme)

    def test_keyword_union_template_contains_every_requested_keyword(self):
        payload = json.loads(
            (
                REPO_ROOT
                / "templates"
                / "keyword-union-export-job.json"
            ).read_text(encoding="utf-8")
        )
        expected = {
            "软件工程", "项目管理", "数据库", "存储", "容器", "边缘计算",
            "AI", "人工智能", "机器学习",
            "深度学习", "强化学习", "大模型", "本体", "ontology",
            "LLM", "GPT", "RAG", "Agent", "MCP", "Skills", "Harness",
            "Anthropic", "OpenAI", "Claude", "Codex", "WorkBuddy",
            "DeepSeek", "Qwen", "千问", "GLM", "Kimi", "MiniMax",
            "Grok", "Gemini", "Gemma", "Meta", "HugginFace", "Transformer",
            "Attention", "RWKV", "RLHF", "Engineering", "SeedDance",
            "图文生成", "扩散模型", "量化", "量化交易",
            "Quant", "金融", "理财", "定投", "基金", "贷款", "ETF",
            "区块链", "币圈", "比特币", "BTC", "ETH", "SOL", "TRX",
            "USDT", "财务自由", "芯片", "光伏", "GPU", "NPU", "NVIDIA",
            "新能源", "电车", "比亚迪", "电池", "小米", "红米", "苹果",
            "华为", "数学", "物理", "化学", "生物", "地理", "天文",
            "GTD", "PKM", "程序员", "网络安全", "Freebuf", "历史", "政治",
            "中医", "健康", "医学", "医生", "疾控", "婚姻", "幸福", "两性",
            "情感", "心理", "恋爱", "女权", "中产", "成真", "江卓尔",
            "孙宇晨", "吴说Real", "颜克权",
        }
        actual = {
            keyword
            for settings in payload["domains"].values()
            for keyword in settings["keywords"]
        }

        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), len(expected))
        self.assertEqual(
            list(payload["domains"]),
            [
                "信息技术", "AI", "Quant", "投资理财", "知识管理",
                "健康医学", "中医", "两性情感", "个人成长",
                "科技产业", "自然科学", "文史社政",
            ],
        )
        self.assertEqual(payload["since"], "2026-01-01")
        self.assertEqual(payload["until"], "2026-04-01")

    def test_skill_frontmatter_is_discoverable(self):
        frontmatter = self.skill.split("---", 2)[1]
        self.assertRegex(frontmatter, r"(?m)^name: yinxiang-notes$")
        self.assertRegex(frontmatter, r"(?m)^description: Use when ")

    def test_referenced_scripts_exist(self):
        references = set(
            re.findall(r"scripts/([a-z_]+\.py)", self.skill + self.readme)
        )
        self.assertGreaterEqual(len(references), 10)
        for script_name in references:
            with self.subTest(script=script_name):
                self.assertTrue((REPO_ROOT / "scripts" / script_name).is_file())

    def test_documents_current_paths_and_safety_flags(self):
        combined = self.skill + self.readme
        self.assertNotIn(r"C:\Users\adun", combined)
        self.assertNotIn("skills/yinxiang-notes", combined)
        self.assertIn("--vault", combined)
        self.assertIn("--max-results", combined)
        self.assertIn("--confirm DELETE_ALL", combined)
        self.assertIn("export_search_results.py", combined)

    def test_documents_full_body_domain_gate_before_any_file_write(self):
        for phrase in (
            "搜索关键词只用于产生候选",
            "完整正文",
            "正文主旨",
            "不写入 Markdown 或附件",
            "无法确定",
        ):
            self.assertIn(phrase, self.documentation)

        gate = self.export_reference.split("## 单领域正文主旨门禁", 1)[1].split(
            "## 多领域唯一归属与全局去重",
            1,
        )[0]
        fetch_position = gate.index("拉取完整正文")
        assess_position = gate.index("根据正文主旨判断")
        write_position = gate.index("写入 Markdown、附件和索引")
        self.assertLess(fetch_position, assess_position)
        self.assertLess(assess_position, write_position)
        self.assertIn("通过正文门禁后", gate)
        self.assertIn("按完全一致标题全局去重", gate)
        self.assertIn("最后应用数量限制", gate)

    def test_large_multi_domain_exports_use_orchestrated_verified_workflow(self):
        for phrase in (
            "两个及以上领域",
            "export_multi_domain.py",
            "export-catalog.sqlite3",
            "GUID + updated + 规则指纹",
            "唯一主领域",
            "全局标题去重",
            "body_requests_saved",
            "跨领域重复标题/GUID",
            "完整性门禁",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.export_reference)

        self.assertIn(
            "不得代替唯一主领域",
            self.export_reference,
        )
        self.assertIn(
            "索引条目都能打开",
            self.export_reference,
        )

        template = json.loads(
            (
                REPO_ROOT
                / "templates"
                / "multi-domain-export-job.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(template["since"], "2026-04-01")
        self.assertEqual(template["until"], "2026-07-01")
        self.assertGreaterEqual(len(template["domains"]), 2)

    def test_device_local_vault_and_synced_state_contract(self):
        design = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "specs"
            / "2026-07-28-vault-scoped-runtime-state-design.md"
        ).read_text(encoding="utf-8")
        environment = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        template = json.loads(
            (
                REPO_ROOT
                / "templates"
                / "multi-domain-export-job.json"
            ).read_text(encoding="utf-8")
        )
        combined = self.documentation + design

        self.assertRegex(
            environment,
            r"(?m)^OBSIDIAN_VAULT_PATH=D:\\OneDrive\\文档\\@_Obsidian$",
        )
        self.assertRegex(
            environment,
            r"(?m)^YINXIANG_SYNC_VAULT_PATH="
            r"D:\\OneDrive\\文档\\@_Obsidian_全量同步暂存$",
        )
        self.assertNotEqual(
            re.search(
                r"(?m)^OBSIDIAN_VAULT_PATH=(.+)$",
                environment,
            ).group(1),
            re.search(
                r"(?m)^YINXIANG_SYNC_VAULT_PATH=(.+)$",
                environment,
            ).group(1),
        )
        self.assertNotIn("vault", template)

        for phrase in (
            "`OBSIDIAN_VAULT_PATH` 是每台设备的正式 Vault 根目录",
            "`YINXIANG_SYNC_VAULT_PATH` 是独立的全量同步暂存目录",
            "<vault>/.state/yinxiang-notes/export-catalog.sqlite3",
            "<vault>/.state/yinxiang-notes/jobs/",
            "<vault>/.state/yinxiang-notes/runs/",
            "<vault>/.state/yinxiang-notes/reports/",
            "<vault>/.state/yinxiang-notes/single-domain/",
            "<vault>/.state/yinxiang-notes/migrations/",
            "<vault>/.state/yinxiang-notes/active-run.lock",
            "任务 JSON 不保存 `vault`",
            "旧字段会被忽略",
            "复制旧状态，不删除旧状态",
            "禁止两台设备同时写入同一个 Vault",
            "等待上一台设备完成 Vault 同步",
            "Token 和 `.env` 不随 Vault 同步",
            '$vault = python -c "from scripts.runtime import load_vault_root; '
            'print(load_vault_root())"',
            '"$vault\\.state\\yinxiang-notes\\jobs\\2026-q2.json"',
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, combined)

        for stale_phrase in (
            "--catalog \".state\\export-catalog.sqlite3\"",
            "New-Item -ItemType Directory -Force .state\\jobs",
            "SQLite 历史解析目录默认位于 `.state/export-catalog.sqlite3`",
            "限流等待、断点和报告保存在 `.state/`",
        ):
            with self.subTest(stale_phrase=stale_phrase):
                self.assertNotIn(stale_phrase, self.skill + self.readme)

        lint_section = self.readme.split("### LLM Wiki 三大操作", 1)[1].split(
            "\n唯一有效的生命周期目录是：",
            1,
        )[0]
        lint_blocks = re.findall(
            r"```powershell\n(.*?)\n```",
            lint_section,
            re.DOTALL,
        )
        self.assertEqual(len(lint_blocks), 1)
        lint_commands = [
            line.strip()
            for line in lint_blocks[0].splitlines()
            if line.strip()
        ]
        approved_lint_commands = [
            'python scripts/lint_llm_wiki.py --vault '
            '"D:\\OneDrive\\文档\\@_Obsidian"',
            'python scripts/lint_llm_wiki.py --vault '
            '"D:\\OneDrive\\文档\\@_Obsidian" --format json',
        ]
        self.assertEqual(lint_commands, approved_lint_commands)

        remaining_lint_examples = "\n".join(
            line
            for line in lint_commands
            if line not in approved_lint_commands
        )
        absolute_path = re.compile(
            r"(?i)(?:[a-z]:[\\/]|\\\\(?:[?.]\\)?[^\\\s]+\\)"
        )
        for forbidden_variant in (
            r"d:\onedrive\文档\@_Obsidian",
            r"\\server\share\@_Obsidian",
            r"\\?\D:\OneDrive\文档\@_Obsidian",
            r"\\.\D:\OneDrive\文档\@_Obsidian",
        ):
            with self.subTest(forbidden_variant=forbidden_variant):
                self.assertRegex(forbidden_variant, absolute_path)
        self.assertNotRegex(remaining_lint_examples, absolute_path)

    def test_powershell_examples_load_dotenv_through_runtime_contract(self):
        reference = (
            REPO_ROOT / "references" / "obsidian-knowledge-management.md"
        ).read_text(encoding="utf-8")
        legacy_design = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "specs"
            / "2026-07-28-large-scale-multi-domain-export-design.md"
        ).read_text(encoding="utf-8")
        legacy_plan = (
            REPO_ROOT
            / "docs"
            / "superpowers"
            / "plans"
            / "2026-07-28-large-scale-multi-domain-export.md"
        ).read_text(encoding="utf-8")
        active_documents = self.documentation
        runtime_loader = (
            '$vault = python -c "from scripts.runtime import load_vault_root; '
            'print(load_vault_root())"'
        )

        self.assertIn(runtime_loader, self.readme)
        self.assertIn("scripts.runtime", self.skill)
        obsidian_env_lines = [
            line
            for line in active_documents.splitlines()
            if "$env:OBSIDIAN_VAULT_PATH" in line
        ]
        self.assertEqual(
            obsidian_env_lines,
            [
                '| 检查 LLM Wiki | `python scripts/lint_llm_wiki.py '
                '--vault "$env:OBSIDIAN_VAULT_PATH"` | Lint 只读本地 |'
            ],
        )
        self.assertNotIn("$env:YINXIANG_SYNC_VAULT_PATH", active_documents)
        self.assertIn(
            "PowerShell 不会自动把 `.env` 注入 `$env:`",
            self.skill,
        )

        with workspace_temp_dir() as root:
            (root / "scripts").mkdir()
            shutil.copy2(REPO_ROOT / "scripts" / "runtime.py", root / "scripts")
            vault = root / "formal-vault"
            (vault / ".obsidian").mkdir(parents=True)
            (root / ".env").write_text(
                f"OBSIDIAN_VAULT_PATH={vault}\n",
                encoding="utf-8",
            )
            environment = os.environ.copy()
            environment.pop("OBSIDIAN_VAULT_PATH", None)
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from scripts.runtime import load_vault_root; "
                    "print(load_vault_root())",
                ],
                cwd=root,
                env=environment,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(Path(result.stdout.strip()), vault.resolve())

        sync_blocks = [
            block
            for document in (self.readme, self.skill)
            for block in re.findall(r"```powershell\n(.*?)\n```", document, re.DOTALL)
            if "scripts/sync_to_obsidian.py" in block
        ]
        self.assertGreaterEqual(len(sync_blocks), 1)
        for block in sync_blocks:
            with self.subTest(block=block):
                self.assertNotIn("--vault", block)
                self.assertNotIn("$syncVault", block)

        self.assertIn(
            "`OBSIDIAN_VAULT_PATH` 是正式 Vault 根目录",
            reference,
        )
        self.assertIn(
            "`YINXIANG_SYNC_VAULT_PATH` 是独立的全量同步暂存目录",
            reference,
        )
        self.assertNotIn(
            "`OBSIDIAN_VAULT_PATH` 应指向独立的全量同步暂存目录",
            active_documents,
        )
        self.assertIn("已废弃", legacy_design[:500])
        self.assertIn("已废弃", legacy_plan[:500])
        self.assertIn(
            "2026-07-28-vault-scoped-runtime-state-design.md",
            legacy_design[:500],
        )
        self.assertIn(
            "2026-07-28-vault-scoped-runtime-state-design.md",
            legacy_plan[:500],
        )

    def test_examples_do_not_contain_a_real_developer_token(self):
        combined = (
            self.skill
            + self.readme
            + (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
            + (REPO_ROOT / "references" / "obsidian-knowledge-management.md").read_text(
                encoding="utf-8"
            )
            + self.export_reference
            + self.governance_reference
            + (REPO_ROOT / "templates" / "obsidian-source-note.md").read_text(
                encoding="utf-8"
            )
            + (REPO_ROOT / "templates" / "obsidian-knowledge-note.md").read_text(
                encoding="utf-8"
            )
            + (REPO_ROOT / "templates" / "obsidian-knowledge-map.md").read_text(
                encoding="utf-8"
            )
            + (
                REPO_ROOT
                / "templates"
                / "multi-domain-export-job.json"
            ).read_text(encoding="utf-8")
        )
        token_pattern = r"S=s[0-9]+:U=[0-9a-f]+:E=[0-9a-f]+:"
        self.assertIsNone(re.search(token_pattern, combined))

    def test_obsidian_knowledge_management_assets_exist(self):
        asset_paths = [
            "references/obsidian-knowledge-management.md",
            "references/export-workflows.md",
            "references/selected-materials-governance.md",
            "references/llm-wiki-operations.md",
            "templates/obsidian-source-note.md",
            "templates/obsidian-knowledge-note.md",
            "templates/obsidian-knowledge-map.md",
            "templates/obsidian-agents.md",
            "templates/obsidian-comparison-note.md",
        ]
        for relative_path in asset_paths:
            with self.subTest(path=relative_path):
                self.assertTrue((REPO_ROOT / relative_path).is_file())

    def test_llm_wiki_schema_maps_existing_layers_and_operations(self):
        schema = self.llm_wiki_schema
        for phrase in (
            "30_精选资料",
            "20_知识笔记",
            "80_系统/知识库治理",
            "Ingest",
            "Query",
            "Lint",
            "一次只处理一篇",
            "原始资料正文只读",
            "status: 待提炼",
            "review_status: pending",
            "llm_policy: strict",
            "llm_policy: off",
            "人工审批",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, schema)
        self.assertNotIn("迁移到 `raw/`", schema)
        self.assertNotIn("迁移到 `wiki/`", schema)
        self.assertNotRegex(schema, r"[A-Z]:\\")

    def test_llm_wiki_schema_defines_lifecycle_policy_and_write_gate_by_section(self):
        directories = markdown_section(self.llm_wiki_schema, "目录职责")
        for path, responsibility in {
            "`01_收件箱`": "临时接收",
            "`10_项目`": "进行中的项目材料",
            "`20_知识笔记`": "受控知识层",
            "`30_精选资料`": "事实来源层",
            "`80_系统/知识库治理`": "规则、审核队列、审核日志和审计报告",
            "`90_归档`": "已结束且仍需保留",
            "`99_废纸篓`": "可恢复删除",
        }.items():
            with self.subTest(path=path):
                self.assertIn(path, directories)
                self.assertIn(responsibility, directories)
        self.assertIn("生命周期目录不构成自动写入目标", directories)

        properties = markdown_section(
            self.llm_wiki_schema,
            "Properties 与建页门槛",
        )
        self.assertIn("每篇知识笔记只能有一个唯一主领域", properties)

        policy = markdown_section(self.llm_wiki_schema, "权限矩阵")
        rows = {
            cells[0]: cells[1:]
            for line in policy.splitlines()
            if line.startswith("|") and not line.startswith("|---")
            for cells in [[cell.strip() for cell in line.strip("|").split("|")]]
            if cells[0] != "策略"
        }
        self.assertEqual(
            set(rows),
            {
                "`llm_policy: standard`",
                "`llm_policy: strict`",
                "`llm_policy: off`",
            },
        )
        self.assertIn(
            "本次明确授权",
            " ".join(rows["`llm_policy: standard`"]),
        )
        self.assertIn(
            "只提出建议",
            " ".join(rows["`llm_policy: strict`"]),
        )
        self.assertIn(
            "禁止 AI 读取、分析和写入",
            " ".join(rows["`llm_policy: off`"]),
        )

        knowledge_map = markdown_section(self.llm_wiki_schema, "知识地图边界")
        self.assertIn("<!-- llmwiki:auto:start -->", knowledge_map)
        self.assertIn("<!-- llmwiki:auto:end -->", knowledge_map)
        self.assertIn("标记之外均为人工保护区", knowledge_map)

        write_gate = markdown_section(self.llm_wiki_schema, "生产写入门禁")
        for phrase in (
            "默认不自动写入",
            "目标必须位于配置的 Vault 根目录内",
            "本次任务中用户明确授权",
            "审核或记录请求本身均不构成写入授权",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, write_gate)

    def test_llm_wiki_contract_rejects_legacy_layout_synonyms_and_path_variants(self):
        schema = self.llm_wiki_schema
        legacy_layout = re.compile(
            r"(?:迁移|移动|搬迁|搬运|改造|重组|创建|新建|生成)"
            r"[^。\n]{0,20}`?(?:raw|wiki)[\\/]`?",
            re.IGNORECASE,
        )
        for example in (
            "迁移到 `raw/`",
            "搬运现有资料到 wiki/",
            "新建 raw\\ 作为来源层",
            "生成 `wiki/` 目录",
        ):
            with self.subTest(example=example):
                self.assertRegex(example, legacy_layout)
        self.assertNotRegex(schema, legacy_layout)

        absolute_path = re.compile(
            r"(?i)(?:[a-z]:[\\/]|\\\\(?:[?.]\\)?[^\\\s]+\\)"
        )
        for example in (
            r"d:\vault\AGENTS.md",
            r"\\server\share\vault",
            r"\\?\D:\vault",
            r"\\.\D:\vault",
        ):
            with self.subTest(example=example):
                self.assertRegex(example, absolute_path)
        self.assertNotRegex(schema, absolute_path)

    def test_llm_wiki_operations_define_inputs_writes_and_completion(self):
        for operation in ("Ingest", "Query", "Lint"):
            with self.subTest(operation=operation):
                block = re.search(
                    rf"## {operation}\b(.*?)(?=\n## |\Z)",
                    self.llm_wiki_operations,
                    re.DOTALL,
                )
                self.assertIsNotNone(block)
                for heading in ("输入", "读取顺序", "允许产物", "禁止项", "完成条件"):
                    self.assertIn(heading, block.group(1))
        self.assertIn("manual_review", self.llm_wiki_operations)
        self.assertIn("默认只读", self.llm_wiki_operations)
        self.assertIn("不提供自动修复参数", self.llm_wiki_operations)

    def test_llm_wiki_operations_preserve_observed_operation_boundaries(self):
        blocks = {
            operation: re.search(
                rf"## {operation}\b(.*?)(?=\n## |\Z)",
                self.llm_wiki_operations,
                re.DOTALL,
            ).group(1)
            for operation in ("Ingest", "Query", "Lint")
        }

        for phrase in (
            "完整原文",
            "对应索引",
            "相关知识",
            "待审知识笔记",
            "status: 待提炼",
            "review_status: pending",
            "不得改写原始资料正文",
        ):
            with self.subTest(operation="Ingest", phrase=phrase):
                self.assertIn(phrase, blocks["Ingest"])

        for phrase in (
            "先读索引和知识地图",
            "回到原始资料",
            "区分事实、已有作者观点、比较推断和未知项",
            "新增、可复用且有充分证据",
            "两个独立来源",
            "不得把未验证推断直接作为常青结论",
            "新知识仍为待审",
        ):
            with self.subTest(operation="Query", phrase=phrase):
                self.assertIn(phrase, blocks["Query"])

        for phrase in (
            "默认只读",
            "确定性问题",
            "manual_review",
            "不提供自动修复参数",
            "不得自动修改文件",
            "没有自动修复写入",
        ):
            with self.subTest(operation="Lint", phrase=phrase):
                self.assertIn(phrase, blocks["Lint"])

    def test_llm_wiki_lint_outputs_default_to_response_not_vault_writes(self):
        lint = markdown_section(self.llm_wiki_operations, "Lint")
        for phrase in (
            "默认仅通过标准输出或当前回答返回",
            "审核队列和审计记录",
            "写入 Vault",
            "仍属于生产写入",
            "本次任务中另获用户明确授权",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, lint)

        operation_log = markdown_section(self.llm_wiki_operations, "操作日志")
        self.assertIn("默认通过标准输出或当前回答返回", operation_log)
        self.assertIn("写入 Vault 日志", operation_log)
        self.assertIn("本次任务的用户明确授权", operation_log)

    def test_forward_verification_keeps_valid_samples_contiguous_before_appendix(self):
        marker = "## 修复轮次 1 有效样本"
        appendix_marker = "## 附录：首轮作废样本与历史留痕"
        self.assertEqual(self.llm_wiki_verification.count(marker), 1)
        self.assertEqual(self.llm_wiki_verification.count(appendix_marker), 1)
        valid = self.llm_wiki_verification.split(marker, 1)[1].split(
            appendix_marker,
            1,
        )[0]
        appendix = self.llm_wiki_verification.split(appendix_marker, 1)[1]
        for operation in ("Ingest", "Query", "Lint"):
            self.assertIn(f"## {operation}（修复轮次 1）", valid)
            self.assertNotIn(f"## {operation}（首轮作废）", valid)
            self.assertIn(f"## {operation}（首轮作废）", appendix)
        self.assertEqual(valid.count("### 原始回答 "), 15)
        self.assertEqual(valid.count("### 评分"), 3)
        self.assertNotIn("（修复轮次 1）", appendix)

    def test_knowledge_and_comparison_templates_require_sources(self):
        knowledge_text = (
            REPO_ROOT / "templates/obsidian-knowledge-note.md"
        ).read_text(encoding="utf-8")
        comparison_text = (
            REPO_ROOT / "templates/obsidian-comparison-note.md"
        ).read_text(encoding="utf-8")
        knowledge = parse_frontmatter(knowledge_text)
        comparison = parse_frontmatter(comparison_text)
        self.assertEqual(knowledge["sources"], "[]")
        self.assertEqual(comparison["type"], "知识")
        self.assertEqual(comparison["knowledge_kind"], "对比")
        self.assertEqual(comparison["status"], "待提炼")
        self.assertEqual(comparison["review_status"], "pending")
        self.assertEqual(comparison["sources"], "[]")
        for heading in ("共同点", "差异与冲突", "适用条件", "待验证项"):
            self.assertIn(f"## {heading}", comparison_text)

    def test_obsidian_templates_enforce_lifecycle_and_automation_contract(self):
        templates = {
            path: (REPO_ROOT / path).read_text(encoding="utf-8")
            for path in (
                "templates/obsidian-source-note.md",
                "templates/obsidian-knowledge-note.md",
                "templates/obsidian-knowledge-map.md",
            )
        }
        source = parse_frontmatter(templates["templates/obsidian-source-note.md"])
        knowledge = parse_frontmatter(
            templates["templates/obsidian-knowledge-note.md"]
        )
        knowledge_map = parse_frontmatter(
            templates["templates/obsidian-knowledge-map.md"]
        )

        self.assertEqual(
            {
                key: source[key]
                for key in ("type", "status", "review_status", "llm_policy")
            },
            {
                "type": "资料",
                "status": "待提炼",
                "review_status": "pending",
                "llm_policy": "strict",
            },
        )
        self.assertEqual(
            {
                key: knowledge[key]
                for key in ("type", "status", "review_status", "llm_policy")
            },
            {
                "type": "知识",
                "status": "待提炼",
                "review_status": "pending",
                "llm_policy": "standard",
            },
        )
        self.assertFalse(
            knowledge["review_status"] == "pending"
            and knowledge["status"] == "常青",
            "待审知识草稿不得进入常青视图",
        )
        self.assertEqual(
            {
                key: knowledge_map[key]
                for key in ("type", "status", "llm_policy")
            },
            {"type": "索引", "status": "常青", "llm_policy": "standard"},
        )

        map_content = templates["templates/obsidian-knowledge-map.md"]
        auto_start = "<!-- llmwiki:auto:start -->"
        auto_end = "<!-- llmwiki:auto:end -->"
        self.assertEqual(map_content.count(auto_start), 1)
        self.assertEqual(map_content.count(auto_end), 1)
        self.assertLess(map_content.index(auto_start), map_content.index(auto_end))

    def test_knowledge_management_reference_documents_approval_contract(self):
        reference = (
            REPO_ROOT / "references/obsidian-knowledge-management.md"
        ).read_text(encoding="utf-8")

        self.assertIn(
            "待审知识草稿默认 `status: 待提炼`，只有人工确认后才可提升为 `status: 常青`",
            reference,
        )
        for condition in (
            "操作在人工规则白名单中",
            "存在可定位的证据",
            "只使用已有主题词表",
            "目标链接唯一且无同名歧义",
            "生成器与独立审核模型结论一致",
            "格式、路径、链接和 Properties 校验通过",
            "变更可回滚且写入日志",
            "目标笔记不是 `strict` 或 `off`",
        ):
            with self.subTest(condition=condition):
                self.assertIn(condition, reference)

        for human_review_operation in (
            "创建永久标签",
            "修改人工结论",
            "合并、移动、重命名、删除、提升常青状态",
            "修改人工精选区必须人工审批",
        ):
            with self.subTest(operation=human_review_operation):
                self.assertIn(human_review_operation, reference)

        self.assertIn("80_系统/知识库治理/", reference)
        for asset in (
            "管理规则.md",
            "主题词表.md",
            "别名词典.md",
            "审核队列/",
            "审核日志/",
            "变更快照/",
        ):
            with self.subTest(asset=asset):
                self.assertIn(asset, reference)

    def test_skill_documents_curated_obsidian_and_llm_wiki_rules(self):
        required_phrases = [
            "历史剪藏和大规模自动采集内容继续留在印象笔记",
            "Obsidian 只保存持续有用",
            "不做全量搬运",
            "`type`、`domain`、`status`、`tags`",
            "最多 3 个受控主题标签",
            "主题词表",
            "LLM Wiki",
            "`llm_policy: off`",
            "自动审批",
            "同名或多候选链接存在歧义时不得自动审批，进入人工队列",
            "人工审批",
            "references/obsidian-knowledge-management.md",
        ]
        for phrase in required_phrases:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.documentation)

        for reference_path in (
            "references/obsidian-knowledge-management.md",
            "references/selected-materials-governance.md",
        ):
            self.assertIn(reference_path, self.skill)

    def test_documents_final_vault_structure_and_migration_command(self):
        reference = (
            REPO_ROOT / "references" / "obsidian-knowledge-management.md"
        ).read_text(encoding="utf-8")
        tree = re.search(
            r"## 最终目录\n\n```text\n(.*?)\n```", reference, re.DOTALL
        ).group(1)
        top_level = re.findall(r"(?m)^[├└]── ([^\n]+)$", tree)
        self.assertEqual(
            top_level,
            [
                "00_首页.md",
                "01_收件箱/",
                "10_项目/",
                "20_知识笔记/",
                "30_精选资料/",
                "80_系统/",
                "90_归档/",
                "99_废纸篓/",
            ],
        )

        project_tree = tree.split("├── 10_项目/", 1)[1].split(
            "├── 20_知识笔记/", 1
        )[0]
        self.assertEqual(
            re.findall(r"(?m)^│   └── ([^\n]+)$", project_tree), ["目录索引.md"]
        )
        self.assertIn("暂不预建领域目录", reference)

        knowledge_tree = tree.split("├── 20_知识笔记/", 1)[1].split(
            "├── 30_精选资料/", 1
        )[0]
        knowledge_root_files = re.findall(
            r"(?m)^│   [├└]── ([^/\n]+\.md)$", knowledge_tree
        )
        self.assertEqual(knowledge_root_files, ["目录索引.md", "知识地图.md"])

        self.assertIn("整个 vault 是 LLM Wiki", reference)
        self.assertIn(
            "旧 `90_系统`和`99_归档`由重组脚本自动迁移",
            reference,
        )
        self.assertNotIn("10_知识库", reference)
        self.assertNotIn("20_项目", reference)
        self.assertNotIn("90_系统/LLM Wiki/", reference)

        vault_routes = [
            line
            for line in self.skill.splitlines()
            if "scripts/restructure_obsidian_vault.py" in line
        ]
        self.assertEqual(len(vault_routes), 3)
        self.assertIn(
            "python scripts/restructure_obsidian_vault.py`",
            "\n".join(vault_routes),
        )
        self.assertIn(
            "--apply --confirm MIGRATE_OBSIDIAN_VAULT",
            "\n".join(vault_routes),
        )
        self.assertIn("--verify", "\n".join(vault_routes))

        migration_commands = [
            line.strip()
            for block in re.findall(
                r"```powershell\n(.*?)\n```",
                self.readme,
                re.DOTALL,
            )
            for line in block.splitlines()
            if "restructure_obsidian_vault.py" in line
        ]
        self.assertEqual(
            migration_commands,
            [
                'python scripts/restructure_obsidian_vault.py --vault "$vault"',
                'python scripts/restructure_obsidian_vault.py --vault "$vault" --apply --confirm MIGRATE_OBSIDIAN_VAULT',
                'python scripts/restructure_obsidian_vault.py --vault "$vault" --verify',
            ],
        )
        preview, apply, verify = migration_commands
        self.assertNotIn("--apply", preview)
        self.assertNotIn("--confirm", preview)
        self.assertIn("--verify", verify)
        self.assertNotIn("--apply", verify)
        self.assertIn("--apply --confirm MIGRATE_OBSIDIAN_VAULT", apply)
        self.assertIn("预览和验证均只读本地 vault", reference)
        self.assertIn(
            "预览只输出路径映射，不生成清单或链接报告",
            reference,
        )

        export_block = next(
            block
            for block in re.findall(r"```powershell\n(.*?)\n```", self.readme, re.DOTALL)
            if "scripts/export_search_results.py" in block and "--domain AI" in block
        )
        self.assertIn(
            '$vault = python -c "from scripts.runtime import load_vault_root; '
            'print(load_vault_root())"',
            export_block,
        )
        self.assertIn('--target "$vault\\30_精选资料\\AI"', export_block)

    def test_documents_distinct_catalog_map_and_source_index_rules(self):
        reference = (
            REPO_ROOT / "references" / "obsidian-knowledge-management.md"
        ).read_text(encoding="utf-8")
        for phrase in (
            "按 `domain` 分组",
            "可由脚本或 AI 完整重建",
            "不保存人工评语",
            "人工维护核心概念",
            "仅关键词相同不足以建立关系",
            "每个领域保留一份独立的 `目录索引.md`",
        ):
            self.assertIn(phrase, reference)

    def test_every_curated_export_example_targets_the_ai_domain_directory(self):
        export_blocks = [
            block
            for document in (self.readme, self.export_reference)
            for block in re.findall(r"```powershell\n(.*?)\n```", document, re.DOTALL)
            if "scripts/export_search_results.py" in block
        ]

        self.assertGreaterEqual(len(export_blocks), 1)
        for block in export_blocks:
            with self.subTest(block=block):
                self.assertIn("--domain AI", block)
                self.assertIn(
                    '$vault = python -c "from scripts.runtime import load_vault_root; '
                    'print(load_vault_root())"',
                    block,
                )
                self.assertIn(
                    r'--target "$vault\30_精选资料\AI"',
                    block,
                )
                self.assertNotIn(r"\AI相关知识库", block)

    def test_documents_vault_environment_and_image_safety_contract(self):
        reference = (
            REPO_ROOT / "references" / "obsidian-knowledge-management.md"
        ).read_text(encoding="utf-8")
        environment = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")

        vault_path = re.search(
            r"(?m)^OBSIDIAN_VAULT_PATH=(.+)$", environment
        ).group(1)
        self.assertEqual(vault_path, r"D:\OneDrive\文档\@_Obsidian")
        self.assertNotRegex(vault_path, r"30_精选资料|20_知识笔记|_attachments")
        sync_path = re.search(
            r"(?m)^YINXIANG_SYNC_VAULT_PATH=(.+)$", environment
        ).group(1)
        self.assertEqual(
            sync_path,
            r"D:\OneDrive\文档\@_Obsidian_全量同步暂存",
        )
        self.assertNotEqual(sync_path, vault_path)
        self.assertIn("全量同步不得写入统一 LLM Wiki 根目录", reference)

        migration_section = reference.split("## 迁移与验证", 1)[1].split(
            "## 双层内容与 Properties", 1
        )[0]
        self.assertIn("30_精选资料/AI/_attachments", migration_section)
        self.assertIn("文章对图片的相对引用布局", migration_section)
        self.assertIn("验证阶段会检查这些图片引用可解析", migration_section)

        type_contract = re.search(
            r"`type` 可为 ([^。]+)。",
            reference,
        ).group(1)
        self.assertEqual(
            type_contract,
            "`资料`、`知识`、`索引` 或 `模板`",
        )

    def test_every_user_command_has_non_mutating_help(self):
        command_scripts = [
            "create_note.py",
            "delete_note.py",
            "empty_trash.py",
            "export_multi_domain.py",
            "export_search_results.py",
            "export_transaction.py",
            "get_note_enml.py",
            "list_notebooks.py",
            "list_tags.py",
            "list_trash.py",
            "search_notes.py",
            "sync_to_obsidian.py",
            "update_note.py",
            "vault_git.py",
            "curate_selected_materials.py",
            "restructure_obsidian_vault.py",
            "reclassify_selected_materials.py",
        ]
        for script_name in command_scripts:
            with self.subTest(script=script_name):
                result = subprocess.run(
                    [
                        sys.executable,
                        str(REPO_ROOT / "scripts" / script_name),
                        "--help",
                    ],
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                self.assertEqual(result.returncode, 0)
                self.assertIn("usage:", result.stdout)


if __name__ == "__main__":
    unittest.main()
