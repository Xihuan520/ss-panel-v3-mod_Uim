#!/usr/bin/env bash
# 提交校验器生成的最终报告，并生成与最终工作树一致的收尾归档。
# 不重新运行校验器，避免生成新的时间戳文件造成“提交后又有未提交变更”。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
TAG="mirror-nightly-$(date -u +%Y%m%d)"
REPO="ss-panel-v3-mod_Uim"
TGT="Xihuan520/$REPO"

LOG="$DIR/logs/final-closure-${TS}.log"
exec > >(tee -a "$LOG") 2>&1
echo "[closure] $(date -Is)"

cp -f "$SCRIPT_DIR/final-closure.sh" "$DIR/work/mirror/scripts/final-closure.sh"

git -C "$DIR/work" add mirror/validation mirror/scripts/final-closure.sh
if ! git -C "$DIR/work" diff --cached --quiet; then
  git -C "$DIR/work" \
    -c user.name="Xihuan520" -c user.email="624015796@qq.com" \
    commit -m "chore(mirror): record final reference validation results"
fi
git -C "$DIR/work" push target master
git --git-dir="$DIR/bare" fetch target \
  refs/heads/master:refs/heads/master refs/tags/*:refs/tags/*

SHA="$(git -C "$DIR/work" rev-parse master)"
SHORT="${SHA:0:12}"
BUNDLE="$DIR/archive/${REPO}-all-refs-closure-${TS}.bundle"
SRC="$DIR/source/${REPO}-master-${SHORT}-closure.tar.gz"
META="$DIR/archive/${REPO}-mirror-metadata-closure-${TS}.tar.gz"
SUM="$DIR/archive/SHA256SUMS-closure-${TS}.txt"

git --git-dir="$DIR/bare" bundle create "$BUNDLE" --all
git -C "$DIR/work" archive --format=tar.gz \
  --prefix="${REPO}-master-${SHORT}-closure/" -o "$SRC" master
tar -czf "$META" -C "$DIR/work" \
  --transform="s#^mirror#${REPO}-mirror#" mirror

TMP="${SUM}.tmp"
find "$DIR/source" "$DIR/archive" -maxdepth 1 -type f \
  \( -name '*.tar.gz' -o -name '*.bundle' -o -name 'SHA256SUMS*.txt' \) -print0 \
  | sort -z | xargs -0 sha256sum > "$TMP"
mv "$TMP" "$SUM"

gh release upload "$TAG" "$BUNDLE" "$SRC" "$META" "$SUM" \
  --repo "$TGT" --clobber

python3 - "$TGT" "$TAG" "$TS" "$SHA" "$BUNDLE" "$SRC" "$META" "$SUM" <<'PY'
import json, subprocess, sys
repo, tag, ts, sha, bundle, src, meta, sums = sys.argv[1:9]
rel = json.loads(subprocess.check_output([
    "gh", "api", f"repos/{repo}/releases/tags/{tag}"
], text=True))
marker = "<!-- closure-finalization -->"
body = rel.get("body") or ""
if marker not in body:
    body = body.rstrip() + f"""

{marker}
## 最终校验报告入库后的收尾归档（{ts}）

- 最终 Git 提交：`{sha}`
- 引用校验结果：`completed_with_warnings`，0 个错误、3 类已记录警告。
- 收尾 Git Bundle：`{bundle.split('/')[-1]}`
- 收尾源码包：`{src.split('/')[-1]}`
- 收尾元数据包：`{meta.split('/')[-1]}`
- 全量 SHA256：`{sums.split('/')[-1]}`
- 警告仅包括：13 项需更高 GitHub 权限的接口、25 个首轮不可用附件（其中 9 个已从 Git 历史导出，余 16 个为失效第三方外链）。
"""
    subprocess.run([
        "gh", "api", "-X", "PATCH",
        f"repos/{repo}/releases/{rel['id']}",
        "-f", f"body={body}",
    ], check=True)
print("closure notes finalized")
PY

echo "[closure] done $SHA"
