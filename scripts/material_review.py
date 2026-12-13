"""只读评估精选资料的提炼优先级，向审核队列输出逐篇证据，不执行分类或删改。"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from scripts.curate_selected_materials import AUTO_LINKS_SECTION
from scripts.material_priority import Review, review
from scripts.reclassify_selected_materials import (
    _iter_managed_notes,
    _validated_vault_roots,
)
from scripts.runtime import configure_utf8_output, load_vault_root


def scan(vault: Path) -> list[Review]:
    vault, root, _ = _validated_vault_roots(vault)
    reviews = []
    for path in _iter_managed_notes(vault, root):
        relative = path.relative_to(root).as_posix()
        with path.open(encoding="utf-8-sig") as stream:
            if stream.readline().strip() != "---":
                raise ValueError(f"缺少属性区：{relative}")
            policies = []
            for line in stream:
                if line.strip() == "---":
                    break
                if line.startswith("llm_policy:"):
                    policies.append(line.partition(":")[2].strip().strip("'\""))
            else:
                raise ValueError(f"属性区未闭合：{relative}")
            if len(policies) != 1 or policies[0] not in {"strict", "standard"}:
                reviews.append(Review(relative, "跳过", 0, ("权限未开放",), None))
                continue
            reviews.append(review(relative, AUTO_LINKS_SECTION.sub("", stream.read())))
    return reviews


def main() -> None:
    configure_utf8_output()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault")
    args = parser.parse_args()
    reviews = scan(load_vault_root(explicit=args.vault))
    groups: dict[str, list[str]] = defaultdict(list)
    for item in reviews:
        if item.text_hash:
            groups[item.text_hash].append(item.path)
    print(json.dumps({
        "counts": Counter(row.action for row in reviews),
        "same_text": [paths for paths in groups.values() if len(paths) > 1],
        "documents": [asdict(row) for row in reviews],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
