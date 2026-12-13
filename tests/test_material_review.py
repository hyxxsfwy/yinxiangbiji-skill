"""验证提炼建议的依据、正文去噪和权限隔离。"""
import unittest

from scripts.material_priority import review
from scripts.material_review import scan
from tests.support import workspace_temp_dir


class ReviewTests(unittest.TestCase):
    def test_priority(self):
        body = "解释原理" * 200
        self.assertEqual(review("a", "# 回测教程\n" + body).action, "优先提炼")
        self.assertEqual(review("a", "# 刚刚发布教程\n" + body).action, "核对时效")
        self.assertEqual(review("a", "# 扫码报名\n" + body).action, "核对推广内容")
        self.assertEqual(review("a", "# 教程\n" + "![图](x.png)\n" * 50).size, 0)
        self.assertEqual(review("a", "# 教程\n" + body).text_hash,
                         review("b", "# 别名\n" + body + "\n![图](x.png)").text_hash)

    def test_policy_and_no_mutation(self):
        with workspace_temp_dir() as vault:
            (vault / ".obsidian").mkdir()
            folder = vault / "30_精选资料/AI/2026年09月"
            folder.mkdir(parents=True)
            for policy in ("off", "strict", "unknown"):
                (folder / f"{policy}.md").write_text(
                    f"---\nllm_policy: {policy}\n---\n# 指南\n" + "内容" * 400, encoding="utf8")
            before = {f: f.read_bytes() for f in folder.iterdir()}
            results = {row.path.split("/")[-1]: row for row in scan(vault)}
            self.assertEqual(results["strict.md"].action, "优先提炼")
            for name in ("off.md", "unknown.md"):
                self.assertEqual(results[name].action, "跳过")
                self.assertIsNone(results[name].text_hash)
            self.assertEqual(before, {f: f.read_bytes() for f in folder.iterdir()})
