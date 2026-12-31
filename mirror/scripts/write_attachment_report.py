#!/usr/bin/env python3
"""根据首轮抓取和补救结果生成附件审计 Markdown。"""
from __future__ import annotations

import json
from pathlib import Path

RUN = Path("/home/user/ss-panel-uim-mirror-20270101")
ATT = RUN / "work" / "mirror" / "attachments"


def load(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    first = load(ATT / "extra-summary.json", {})
    rescue = load(ATT / "rescue" / "rescue-summary.json", {})
    standard_path = ATT / "manifest.jsonl"
    standard_total = 0
    standard_failed = 0
    if standard_path.exists():
        for line in standard_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            standard_total += 1
            if not rec.get("ok"):
                standard_failed += 1

    lines = [
        "# 附件抓取与补救审计",
        "",
        "## 总览",
        "",
        f"- 首轮识别候选 URL：{first.get('candidates', 0)}",
        f"- 首轮新下载：{first.get('newly_fetched', 0)}；成功：{first.get('ok', 0)}；失败：{first.get('failed', 0)}",
        f"- 标准 Markdown/Release 图片清单记录：{standard_total}；失败：{standard_failed}",
        f"- 第二轮补救：{rescue.get('original_failed', 0)} 项，成功 {rescue.get('rescued', 0)} 项，"
        f"仍不可得 {rescue.get('still_unavailable', 0)} 项。",
        "",
        "## 已补救",
        "",
        "9 个 `api.github.com/repos/.../contents/...?ref=<commit>` 链接属于 PR/Commit JSON 中的源码 API 地址，"
        "不是独立二进制附件。已按对应提交从本地完整 Git 历史导出到：",
        "",
        "```text",
        "mirror/attachments/rescue/git-contents/<commit>/<path>",
        "```",
        "",
        "完整 Git Bundle 也保留了这些提交、分支、PR 引用和文件内容。",
        "",
        "## 仍无法从源站取得的外链",
        "",
        "以下地址主要来自旧版第三方前端组件中的示例图片、文档链接或外部服务资源；"
        "源站返回 404/403/503、域名无法解析，且 Internet Archive 未找到可用快照。"
        "它们不是上游 Release 资产，也不是 PR 评论中的用户上传附件。",
        "",
    ]

    unavailable = rescue.get("unavailable", [])
    if not unavailable:
        lines.append("无。")
    else:
        lines.append("| URL | 来源文件 | 最后错误 |")
        lines.append("|---|---|---|")
        for item in unavailable:
            url = item["url"].replace("|", "%7C")
            sources = "<br>".join(x.replace("|", "%7C") for x in item.get("sources", [])[:4])
            errors = item.get("attempts", [])
            last = errors[-1].get("error") if errors else "unknown"
            last = str(last).replace("|", "%7C").replace("\n", " ")[:220]
            lines.append(f"| `{url}` | {sources} | {last} |")

    lines += [
        "",
        "## 清单与原始证据",
        "",
        "- 首轮下载清单：`extra-manifest.jsonl`",
        "- 首轮汇总：`extra-summary.json`",
        "- 标准图片清单：`manifest.jsonl`",
        "- 补救明细：`rescue/rescue-manifest.jsonl`",
        "- 补救汇总：`rescue/rescue-summary.json`",
        "- 失败响应/网络错误：`errors/` 与 `rescue/` 下对应文件。",
        "",
        "上游仓库没有 Release、Tag 或 Release 附件；本次生成的源码快照、Git Bundle、"
        "元数据归档和校验文件均上传到本仓库的 `mirror-nightly-*` 预发布 Release。",
        "",
    ]

    out = ATT / "ATTACHMENT-REPORT.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
