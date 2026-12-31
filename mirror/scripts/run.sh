#!/usr/bin/env bash
# 一键完整镜像：0xHJK/music-dl 与续跑 CharlesPikachu/musicdl。
# 幂等、可重跑；同名且校验一致的附件/引用跳过，不删除任何历史内容。
set -uo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="python3"

# UP_OWNER UP_REPO TGT_OWNER TGT_REPO DIR PYPI BRANCH
JOBS=(
"0xHJK music-dl Xihuan520 music-dl /home/user/music-dl-mirror-20261231 pymusic-dl master"
"CharlesPikachu musicdl Xihuan520 musicdl /home/user/musicdl-mirror-20261231 musicdl master"
)

run_job(){
  local line="$1"
  read -r UP_OWNER UP_REPO TGT_OWNER TGT_REPO DIR PYPI BRANCH <<<"$line"
  local LOGDIR="$DIR/logs"; mkdir -p "$LOGDIR"
  local TS; TS=$(date -u +%Y%m%dT%H%M%SZ)
  local LOG="$LOGDIR/run-${TS}.log"
  echo "================ JOB $UP_OWNER/$UP_REPO -> $TGT_OWNER/$TGT_REPO ================" | tee "$LOG"

  export UP_OWNER UP_REPO TGT_OWNER TGT_REPO DIR BRANCH BASE_DIR="$BASE"
  local rc=0
  stage(){ echo "----- STAGE: $1 -----" | tee -a "$LOG"; }
  wrap(){ # name cmd...
    local name="$1"; shift
    stage "$name"
    if "$@" >>"$LOG" 2>&1; then echo "[OK] $name"; else echo "[FAIL] $name (see $LOG)"; rc=1; fi
  }

  wrap git-refs  bash "$BASE/git_sync.sh" refs
  wrap meta     $PY "$BASE/mirror.py" meta     --up "$UP_OWNER/$UP_REPO" --tgt "$TGT_OWNER/$TGT_REPO" --repo "$UP_REPO" --dir "$DIR"
  wrap images   $PY "$BASE/mirror.py" images   --up "$UP_OWNER/$UP_REPO" --tgt "$TGT_OWNER/$TGT_REPO" --repo "$UP_REPO" --dir "$DIR"
  wrap docs     $PY "$BASE/mirror.py" docs     --up "$UP_OWNER/$UP_REPO" --tgt "$TGT_OWNER/$TGT_REPO" --repo "$UP_REPO" --dir "$DIR"
  wrap commit   bash "$BASE/git_sync.sh" commit
  wrap wiki     bash "$BASE/git_sync.sh" wiki
  wrap releases $PY "$BASE/mirror.py" releases --up "$UP_OWNER/$UP_REPO" --tgt "$TGT_OWNER/$TGT_REPO" --repo "$UP_REPO" --dir "$DIR" --pypi "$PYPI"
  wrap archive  $PY "$BASE/mirror.py" archive  --up "$UP_OWNER/$UP_REPO" --tgt "$TGT_OWNER/$TGT_REPO" --repo "$UP_REPO" --dir "$DIR"

  echo "================ JOB DONE rc=$rc log=$LOG ================" | tee -a "$LOG"
  return $rc
}

FAIL=0
IDX=0
for j in "${JOBS[@]}"; do
  IDX=$((IDX+1))
  if [ -n "${ONLY_IDX:-}" ] && [ "$IDX" != "$ONLY_IDX" ]; then continue; fi
  run_job "$j" || FAIL=1
done
echo "ALL JOBS FINISHED (overall fail=$FAIL)"
exit $FAIL
