#!/usr/bin/env bash
# ss-panel-v3-mod_Uim 完整镜像续跑脚本。
# 原则：不删除远端分支/标签/Release/附件；同名附件仅在内容不同且已留存旧文件时由归档器处理。
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
LOG_DIR="$DIR/logs"
mkdir -p "$LOG_DIR"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
SUMMARY="$LOG_DIR/run-summary-${TS}.tsv"
: > "$SUMMARY"

UP_OWNER="${UP_OWNER:-bufanyun}"
UP_REPO="${UP_REPO:-ss-panel-v3-mod_Uim}"
TGT_OWNER="${TGT_OWNER:-Xihuan520}"
TGT_REPO="${TGT_REPO:-ss-panel-v3-mod_Uim}"
BRANCH="${BRANCH:-master}"
UP="$UP_OWNER/$UP_REPO"
TGT="$TGT_OWNER/$TGT_REPO"
export UP_OWNER UP_REPO TGT_OWNER TGT_REPO DIR BRANCH

run_stage() {
  local name="$1"; shift
  local log="$LOG_DIR/${name}-${TS}.log"
  echo "===== [$(date -Is)] $name -> $log ====="
  if "$@" >"$log" 2>&1; then
    echo -e "${name}\tOK\t${log}" | tee -a "$SUMMARY"
    return 0
  fi
  local rc=$?
  echo -e "${name}\tFAIL(${rc})\t${log}" | tee -a "$SUMMARY"
  tail -80 "$log" || true
  return "$rc"
}

echo "Mirror run: $UP -> $TGT"
echo "Directory: $DIR"

# 首次已成功推送后不再 fetch/prune；需要更新引用时删除 logs/refs-completed.ok 后重跑。
if [ -f "$LOG_DIR/refs-completed.ok" ]; then
  echo "[skip] git refs already completed ($LOG_DIR/refs-completed.ok)"
else
  if run_stage git-refs bash "$SCRIPT_DIR/git_sync.sh" refs; then
    touch "$LOG_DIR/refs-completed.ok"
  else
    echo "FATAL: git refs failed; inspect log. Other read-only stages can still be resumed manually."
    exit 1
  fi
fi

run_stage metadata python3 "$SCRIPT_DIR/mirror.py" meta \
  --up "$UP" --tgt "$TGT" --repo "$UP_REPO" --dir "$DIR" || true

run_stage extra-metadata python3 "$SCRIPT_DIR/extra_metadata.py" \
  --up "$UP" --dir "$DIR" || true

run_stage extra-attachments python3 "$SCRIPT_DIR/fetch_attachments.py" \
  --dir "$DIR" || true

run_stage standard-images python3 "$SCRIPT_DIR/mirror.py" images \
  --up "$UP" --tgt "$TGT" --repo "$UP_REPO" --dir "$DIR" || true

run_stage docs python3 "$SCRIPT_DIR/mirror.py" docs \
  --up "$UP" --tgt "$TGT" --repo "$UP_REPO" --dir "$DIR" || true

run_stage release-manifest python3 "$SCRIPT_DIR/mirror.py" releases \
  --up "$UP" --tgt "$TGT" --repo "$UP_REPO" --dir "$DIR" || true

# 上游 Wiki 已确认不存在；不执行会 rm -rf 本地临时 Wiki 目录的重克隆逻辑。
if git --git-dir="$DIR/bare" ls-remote "https://github.com/$UP.wiki.git" HEAD >/dev/null 2>&1; then
  run_stage wiki bash "$SCRIPT_DIR/git_sync.sh" wiki || true
else
  echo "[skip] upstream wiki absent or empty" | tee "$LOG_DIR/wiki-${TS}.log"
fi

# 把本轮新增/修改的自动化脚本纳入仓库。
mkdir -p "$DIR/work/mirror/scripts"
cp -f "$SCRIPT_DIR"/*.py "$SCRIPT_DIR"/*.sh "$DIR/work/mirror/scripts/" 2>/dev/null || true
chmod +x "$DIR/work/mirror/scripts"/*.py "$DIR/work/mirror/scripts"/*.sh 2>/dev/null || true

run_stage commit-primary bash "$SCRIPT_DIR/git_sync.sh" commit || true

# 为默认分支生成可复核源码包（Git bundle 仍包含所有分支和历史）。
SHA="$(git -C "$DIR/work" rev-parse "$BRANCH" 2>/dev/null || true)"
if [ -z "$SHA" ]; then
  echo "FATAL: cannot resolve $BRANCH"
  exit 2
fi
mkdir -p "$DIR/source"
SRC_NAME="${UP_REPO}-${BRANCH}-${SHA}.tar.gz"
SRC_PATH="$DIR/source/$SRC_NAME"
if [ ! -s "$SRC_PATH" ]; then
  git -C "$DIR/work" archive --format=tar.gz \
    --prefix="${UP_REPO}-${BRANCH}-${SHA}/" -o "$SRC_PATH" "$BRANCH"
fi
(
  cd "$DIR/source"
  sha256sum "$SRC_NAME" > "SHA256SUMS-${SHA}.txt"
)
echo "[source] $SRC_PATH $(du -h "$SRC_PATH" | cut -f1)"

# 校验结果纳入第二次文档提交。
VALIDATION_RC=0
run_stage validation python3 "$SCRIPT_DIR/validate_mirror.py" \
  --dir "$DIR" --target "$TGT" || VALIDATION_RC=$?
run_stage commit-validation bash "$SCRIPT_DIR/git_sync.sh" commit || true

# 离线 bundle、元数据 tar 和固定校验文件。
run_stage archive python3 "$SCRIPT_DIR/mirror.py" archive \
  --up "$UP" --tgt "$TGT" --repo "$UP_REPO" --dir "$DIR" || true

ARCHIVE_TAG="mirror-nightly-$(date -u +%Y%m%d)"
FINAL_SUM="$DIR/archive/SHA256SUMS-final-${TS}.txt"
{
  cd "$DIR"
  find source -maxdepth 1 -type f -name '*.tar.gz' -print0 2>/dev/null | sort -z | xargs -0 sha256sum
  find archive -maxdepth 1 -type f \( -name '*.bundle' -o -name '*.tar.gz' -o -name 'SHA256SUMS.txt' \) -print0 2>/dev/null | sort -z | xargs -0 sha256sum
} > "$FINAL_SUM"

if [ -s "$SRC_PATH" ]; then
  gh release upload "$ARCHIVE_TAG" "$SRC_PATH" "$FINAL_SUM" \
    --repo "$TGT" --clobber 2>&1 | tee "$LOG_DIR/upload-final-${TS}.log" || true
fi

echo "[done] summary: $SUMMARY"
echo "[done] validation_rc=$VALIDATION_RC final_checksums=$FINAL_SUM"
exit "$VALIDATION_RC"
