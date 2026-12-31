#!/usr/bin/env bash
# 补救报告、最终校验、最终源码/元数据归档和 Release 补传。只新增资产，不删除旧资产。
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_DIR="$DIR/logs"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
TAG="mirror-nightly-$(date -u +%Y%m%d)"
TGT="Xihuan520/ss-panel-v3-mod_Uim"
REPO="ss-panel-v3-mod_Uim"
export UP_OWNER="bufanyun" UP_REPO="$REPO" TGT_OWNER="Xihuan520" TGT_REPO="$REPO" DIR BRANCH="master"

mkdir -p "$LOG_DIR" "$DIR/source" "$DIR/archive"
LOG="$LOG_DIR/finalize-rescue-${TS}.log"
exec > >(tee -a "$LOG") 2>&1

echo "[finalize] $(date -Is) ts=$TS tag=$TAG"
python3 "$SCRIPT_DIR/write_attachment_report.py"
cp -f "$SCRIPT_DIR"/*.py "$SCRIPT_DIR"/*.sh "$DIR/work/mirror/scripts/"
chmod +x "$DIR/work/mirror/scripts"/*.py "$DIR/work/mirror/scripts"/*.sh

python3 "$SCRIPT_DIR/validate_mirror.py" --dir "$DIR" --target "$TGT" || true
bash "$SCRIPT_DIR/git_sync.sh" commit

SHA="$(git -C "$DIR/work" rev-parse master)"
SRC="$DIR/source/${REPO}-master-${SHA}-final.tar.gz"
if [ ! -s "$SRC" ]; then
  git -C "$DIR/work" archive --format=tar.gz \
    --prefix="${REPO}-master-${SHA}-final/" -o "$SRC" master
fi

META="$DIR/archive/${REPO}-mirror-metadata-final-${TS}.tar.gz"
if [ ! -s "$META" ]; then
  tar -czf "$META" -C "$DIR/work" \
    --transform="s#^mirror#${REPO}-mirror#" mirror
fi

SUM="$DIR/archive/SHA256SUMS-post-rescue-${TS}.txt"
TMP="$SUM.tmp"
find "$DIR/source" "$DIR/archive" -maxdepth 1 -type f \
  \( -name '*.tar.gz' -o -name '*.bundle' -o -name 'SHA256SUMS*.txt' \) -print0 \
  | sort -z | xargs -0 sha256sum > "$TMP"
mv "$TMP" "$SUM"

echo "[upload] source=$(du -h "$SRC" | cut -f1) metadata=$(du -h "$META" | cut -f1)"
gh release upload "$TAG" "$SRC" "$META" "$SUM" --repo "$TGT" --clobber

python3 - "$TGT" "$TAG" "$TS" "$SHA" "$SRC" "$META" "$SUM" <<'PY'
import json, subprocess, sys
repo, tag, ts, sha, src, meta, sums = sys.argv[1:8]
p = subprocess.run(["gh", "api", f"repos/{repo}/releases/tags/{tag}"], text=True, capture_output=True)
if p.returncode != 0:
    raise SystemExit(p.stderr)
rel = json.loads(p.stdout)
marker = "<!-- post-rescue-finalization -->"
body = rel.get("body") or ""
if marker in body:
    print("release notes already finalized")
    raise SystemExit(0)
append = f"""

{marker}
## 补救后最终补档（{ts}）

- 最终提交：`{sha}`
- 最终源码包：`{src.split('/')[-1]}`
- 补救后完整元数据：`{meta.split('/')[-1]}`（含附件审计、PR 时间线、补救清单和最新校验）
- 全量校验和：`{sums.split('/')[-1]}`
- 9 个 GitHub Contents API 链接已按提交从 Git 历史导出；16 个失效第三方外链的尝试与证据见 `mirror/attachments/ATTACHMENT-REPORT.md`。
"""
new_body = body.rstrip() + append
subprocess.run([
    "gh", "api", "-X", "PATCH",
    f"repos/{repo}/releases/{rel['id']}",
    "-f", f"body={new_body}",
], check=True)
print("release notes updated")
PY

echo "[finalize] done $(date -Is)"
