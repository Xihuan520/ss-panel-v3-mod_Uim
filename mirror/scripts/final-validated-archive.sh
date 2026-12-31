#!/usr/bin/env bash
# 提交引用映射校验修正，并上传最终 bundle/源码/元数据/校验和。
# 仅新增文件和追加 Release 说明，不删除任何历史资产。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
TAG="mirror-nightly-$(date -u +%Y%m%d)"
REPO="ss-panel-v3-mod_Uim"
TGT="Xihuan520/$REPO"
export UP_OWNER="bufanyun" UP_REPO="$REPO" TGT_OWNER="Xihuan520" TGT_REPO="$REPO" DIR BRANCH="master"

LOG="$DIR/logs/final-validated-${TS}.log"
exec > >(tee -a "$LOG") 2>&1
echo "[final-validated] $(date -Is)"

cp -f "$SCRIPT_DIR"/*.py "$SCRIPT_DIR"/*.sh "$DIR/work/mirror/scripts/"

# 归档文档先形成可审计提交；校验的是推送后的目标引用和本地全量裸库。
git -C "$DIR/work" add MIRROR.md mirror
if ! git -C "$DIR/work" diff --cached --quiet; then
  git -C "$DIR/work" \
    -c user.name="Xihuan520" -c user.email="624015796@qq.com" \
    commit -m "chore(mirror): add final reference validation and attachment audit"
fi
git -C "$DIR/work" push target master
git --git-dir="$DIR/bare" fetch target \
  refs/heads/master:refs/heads/master refs/tags/*:refs/tags/*

python3 "$SCRIPT_DIR/validate_mirror.py" --dir "$DIR" --target "$TGT"
SHA="$(git -C "$DIR/work" rev-parse master)"
SHORT="${SHA:0:12}"

BUNDLE="$DIR/archive/${REPO}-all-refs-final-${TS}.bundle"
SRC="$DIR/source/${REPO}-master-${SHORT}-validated.tar.gz"
META="$DIR/archive/${REPO}-mirror-metadata-validated-${TS}.tar.gz"
SUM="$DIR/archive/SHA256SUMS-validated-${TS}.txt"

git --git-dir="$DIR/bare" bundle create "$BUNDLE" --all
git -C "$DIR/work" archive --format=tar.gz \
  --prefix="${REPO}-master-${SHORT}-validated/" -o "$SRC" master
tar -czf "$META" -C "$DIR/work" \
  --transform="s#^mirror#${REPO}-mirror#" mirror

TMP="${SUM}.tmp"
find "$DIR/source" "$DIR/archive" -maxdepth 1 -type f \
  \( -name '*.tar.gz' -o -name '*.bundle' -o -name 'SHA256SUMS*.txt' \) -print0 \
  | sort -z | xargs -0 sha256sum > "$TMP"
mv "$TMP" "$SUM"

echo "[upload] sha=$SHA"
gh release upload "$TAG" "$BUNDLE" "$SRC" "$META" "$SUM" \
  --repo "$TGT" --clobber

python3 - "$TGT" "$TAG" "$TS" "$SHA" "$BUNDLE" "$SRC" "$META" "$SUM" <<'PY'
import json, subprocess, sys
repo, tag, ts, sha, bundle, src, meta, sums = sys.argv[1:9]
rel = json.loads(subprocess.check_output([
    "gh", "api", f"repos/{repo}/releases/tags/{tag}"
], text=True))
marker = "<!-- validated-finalization -->"
body = rel.get("body") or ""
if marker not in body:
    body = body.rstrip() + f"""

{marker}
## 引用校验修正后的最终归档（{ts}）

- 最终提交：`{sha}`
- 全量 Git Bundle：`{bundle.split('/')[-1]}`
- 最终源码包：`{src.split('/')[-1]}`
- 最终元数据包：`{meta.split('/')[-1]}`
- 全量校验和：`{sums.split('/')[-1]}`
- 引用校验已修正 PR 映射与归档标签的比较逻辑；剩余警告仅为上游第三方失效链接、需额外权限的 Webhook/流量/部署密钥接口，均已在元数据和附件审计中记录。
"""
    subprocess.run([
        "gh", "api", "-X", "PATCH",
        f"repos/{repo}/releases/{rel['id']}",
        "-f", f"body={body}",
    ], check=True)
print("release notes finalized")
PY

echo "[final-validated] done $SHA"
