"""同步状态文案：每个 state 都要有一句人话，不能漏成「暂无法确定」。"""

import sys

sys.path.insert(0, ".")
from timodesk.autosync import status_text

failures = []


def check(name, cond):
    if cond:
        print(f"  PASS {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name}")


FALLBACK = "暂无法确定同步状态"

check("pushed", status_text({"state": "pushed"}) == "已同步到云端。")
check("pulled", "已备份" in status_text({"state": "pulled"}))
check("same", status_text({"state": "same"}) == "本地和云端已同步。")
check("unpaired", "配对" in status_text({"state": "unpaired"}))
check("diverged 提示会合并", "合并" in status_text({"state": "diverged"}))
merged = status_text({"state": "merged", "merged": "云端新增 1 条", "conflicts": 2})
check("merged 带详情", "云端新增 1 条" in merged)
check("merged 带冲突数", "2 条" in merged)
check("merged 无冲突时不提副本", "副本" not in status_text({"state": "merged", "merged": "x"}))
check("去重条数优先", "3 条重复" in status_text({"state": "pushed", "deduplicated": 3}))
check("unknown 有兜底文案", status_text({"state": "unknown"}).startswith(FALLBACK))
check("空输入不崩", status_text(None).startswith(FALLBACK))

print(f"\n{len(failures)} 项失败" if failures else "\n全部通过")
sys.exit(1 if failures else 0)
