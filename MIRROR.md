# ss-panel-v3-mod_Uim 完整镜像归档（Xihuan520/ss-panel-v3-mod_Uim）

- 上游仓库：https://github.com/bufanyun/ss-panel-v3-mod_Uim
- 镜像仓库：https://github.com/Xihuan520/ss-panel-v3-mod_Uim
- 归档生成时间（UTC）：2026-12-31 17:54:15
- 归档原则：**只增不删**；完整保留分支、标签、PR 引用、Issue/PR 讨论、Release 附件、Wiki 与离线源码包。

## 归档内容

- Git 全量引用：`heads`、`tags`、`refs/pull/*`（PR 头映射为 `pr/N`，合并引用映射为 `pr/N-merge`）。
- 协作记录：Issue 0 条、PR 6 条，评论/评审/文件/提交保存在 `mirror/issues`、`mirror/pulls`。
- Release：上游每个 Release 的说明与原始附件；PyPI 历史发行包补档；每个标签的离线源码归档。
- 离线包：`git bundle`、元数据 tar、`SHA256SUMS.txt` 上传至本仓库的 `mirror-nightly-*` 预发布 Release（手工 `mirror-archive-*` Release 不受影响）。
- Wiki：如上游存在 Wiki，已同步到本仓库 Wiki。
- 附件中的图片/视频：尽力下载到 `mirror/attachments/`，清单见 `mirror/attachments/manifest.jsonl`。

## 目录说明

```

mirror/INDEX.md            # Issue/PR 总索引（旧版备份 INDEX.prev.md）
mirror/issues/NNNN-*.json  # Issue 正文与评论
mirror/pulls/NNNN-*.json   # PR 正文、评论、评审、文件、提交
mirror/metadata/           # 仓库/Release/标签/贡献者等元数据
mirror/attachments/        # 评论与 Release 中的图片等附件（尽力抓取）
mirror/scripts/            # 可复跑的自动化脚本
```

## 复跑与校验

```bash

bash mirror/scripts/run.sh   # 幂等续跑；同名附件校验通过后跳过，绝不删除已有资产

sha256sum -c SHA256SUMS.txt  # 校验离线归档（在归档目录）

```

## 说明

- 本仓库为开源项目的只读镜像与离线归档，许可证与版权归原作者所有，详见上游 `LICENSE`。
- 镜像新增的提交仅包含 `mirror/` 归档数据、`MIRROR.md` 与自动化脚本，不修改上游源码历史。
- 若某历史附件因上游删除或网络不可达无法取得，会在对应 Release 说明、`failures.jsonl` 与校验清单中如实记录。

## 附件补救审计

- 首轮识别 1133 个候选，成功下载 1108 个；25 个失败项中，9 个 GitHub Contents API 链接已按提交从 Git 历史导出。
- 剩余 16 个为第三方旧站示例图/文档，源站 404/403/503、域名失效或无历史快照；完整 URL、来源文件、错误和补救过程见 `mirror/attachments/ATTACHMENT-REPORT.md` 与 `mirror/attachments/rescue/`。
- 上游无 Release、Tag 或 Release 附件；Git Bundle、完整元数据、源码快照和校验文件在 `mirror-nightly-*` Release。

<!-- MANUAL-APPEND-START -->
