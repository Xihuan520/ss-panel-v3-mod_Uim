#!/usr/bin/env bash
# 提交附件审计、生成审计后的源码/元数据包，并追加到既有归档 Release。不删除旧资产。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_DIR="$DIR/logs"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
TAG="mirror-nightly-$(date -u +%Y%m%d)"
REPO="ss-panel-v3-mod_Uim"
TGT="Xihuan520/$REPO"

export UP_OWNER="bufanyun" UP_REPO="$REPO" TGT_OWNER="Xihuan520" TGT_REPO="$REPO"
export DIR BRANCH="master"

mkdir -p "$LOG_DIR" "$DIR/source" "$DIR/archive"
LOG="$LOG_DIR/commit-audit-${TS}.log"
exec > >(tee -a "$LOG") 2>&1

echo "[audit-final] $(date -Is)"
python3 "$SCRIPT_DIR/mirror.py" docs \
  --up "bufanyun/$REPO" --tgt "$TGT" --repo "$REPO" --dir "$DIR"

python3 - <<'PY'
from pathlib import Path
p = Path('/home/user/ss-panel-uim-mirror-20270101/work/MIRROR.md')
s = p.read_text(encoding='utf-8')
block = """## 附件补救审计

- 首轮识别 1133 个候选，成功下载 1108 个；25 个失败项中，9 个 GitHub Contents API 链接已按提交从 Git 历史导出。
- 剩余 16 个为第三方旧站示例图/文档，源站 404/403/503、域名失效或无历史快照；完整 URL、来源文件、错误和补救过程见 `mirror/attachments/ATTACHMENT-REPORT.md` 与 `mirror/attachments/rescue/`。
- 上游无 Release、Tag 或 Release 附件；Git Bundle、完整元数据、源码快照和校验文件在 `mirror-nightly-*` Release。

"""
if '## 附件补救审计' not in s:
    marker = '<!-- MANUAL-APPEND-START -->'
    if marker in s:
        s = s.replace(marker, block + marker, 1)
    else:
        s += '\n' + block
    p.write_text(s, encoding='utf-8')
PY

cp -f "$SCRIPT_DIR"/*.py "$SCRIPT_DIR"/*.sh "$DIR/work/mirror/scripts/"
chmod +x "$DIR/work/mirror/scripts"/*.py "$DIR/work/mirror/scripts"/*.sh

bash "$SCRIPT_DIR/git_sync.sh" commit

SHA="$(git -C "$DIR/work" rev-parse master)"
SHORT="${SHA:0:12}"
SRC="$DIR/source/${REPO}-master-${SHORT}-audit.tar.gz"
META="$DIR/archive/${REPO}-mirror-metadata-audit-${TS}.tar.gz"
SUM="$DIR/archive/SHA256SUMS-audit-${TS}.txt"

git -C "$DIR/work" archive --format=tar.gz \
  --prefix="${REPO}-master-${SHORT}-audit/" -o "$SRC" master

tar -czf "$META" -C "$DIR/work" \
  --transform="s#^mirror#${REPO}-mirror#" mirror

TMP="${SUM}.tmp"
find "$DIR/source" "$DIR/archive" -maxdepth 1 -type f \
  \( -name '*.tar.gz' -o -name '*.bundle' -o -name 'SHA256SUMS*.txt' \) -print0 \
  | sort -z | xargs -0 sha256sum > "$TMP"
mv "$TMP" "$SUM"

echo "[upload] sha=$SHA"
echo "[upload] source=$(du -h "$SRC" | cut -f1) metadata=$(du -h "$META" | cut -f1)"
gh release upload "$TAG" "$SRC" "$META" "$SUM" --repo "$TGT" --clobber

python3 - "$TGT" "$TAG" "$TS" "$SHA" "$SRC" "$META" "$SUM" <<'PY'
import json, subprocess, sys
repo, tag, ts, sha, src, meta, sums = sys.argv[1:8]
rel = json.loads(subprocess.check_output([
    "gh", "api", f"repos/{repo}/releases/tags/{tag}"
], text=True))
marker = "<!-- audit-commit-finalization -->"
body = rel.get("body") or ""
if marker not in body:
    body = body.rstrip() + f"""

{marker}
## 附件审计提交后的最终补档（{ts}）

- 审计报告已提交：`{sha}`
- 最终源码包：`{src.split('/')[-1]}`
- 最终完整元数据：`{meta.split('/')[-1]}`
- 全量校验和：`{sums.split('/')[-1]}`
"""
    subprocess.run([
        "gh", "api", "-X", "PATCH",
        f"repos/{repo}/releases/{rel['id']}",
        "-f", f"body={body}",
    ], check=True)
print("release notes finalized")
PY

echo "[audit-final] done $SHA"
