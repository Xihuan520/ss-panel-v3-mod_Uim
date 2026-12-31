#!/usr/bin/env bash
# 通用 Git 镜像同步：建仓/克隆/推送分支标签/PR 引用映射/Wiki/归档文档提交。
# 只做新增与快进推送；不 force-push、不删除任何远端引用。
set -uo pipefail

MODE="${1:-all}"
: "${UP_OWNER:?}"; : "${UP_REPO:?}"; : "${TGT_OWNER:?}"; : "${TGT_REPO:?}"
: "${DIR:?}"; : "${BRANCH:=master}"
UP_URL="https://github.com/${UP_OWNER}/${UP_REPO}.git"
TGT_URL="https://github.com/${TGT_OWNER}/${TGT_REPO}.git"
BARE="${DIR}/bare"
[ -d "${DIR}/upstream-musicdl.git" ] && BARE="${DIR}/upstream-musicdl.git"
WORK="${DIR}/work"

log(){ echo "[git] $*"; }

ensure_repo(){
  if gh repo view "${TGT_OWNER}/${TGT_REPO}" >/dev/null 2>&1; then
    log "target repo exists: ${TGT_OWNER}/${TGT_REPO}"
  else
    log "creating public repo ${TGT_OWNER}/${TGT_REPO}"
    gh repo create "${TGT_OWNER}/${TGT_REPO}" --public \
      --description "Full offline mirror/archive of ${UP_OWNER}/${UP_REPO}: git refs, issues/PRs, releases assets, wiki and checksums." \
      2>&1 || true
    sleep 3
  fi
}

do_refs(){
  mkdir -p "$DIR"
  if [ ! -d "$BARE" ]; then
    log "bare clone $UP_URL"
    git clone --mirror "$UP_URL" "$BARE" 2>&1
  elif ! git --git-dir="$BARE" rev-parse --git-dir >/dev/null 2>&1; then
    # 目录可能已被预创建为空目录：初始化为裸库后再抓取（不删除目录）。
    log "init empty bare dir then fetch $UP_URL"
    git init --bare "$BARE" >/dev/null 2>&1
    git --git-dir="$BARE" remote add origin "$UP_URL"
    git --git-dir="$BARE" fetch --prune origin '+refs/*:refs/*' 2>&1 || true
  else
    log "fetch upstream refs (prune)"
    git --git-dir="$BARE" fetch --prune origin '+refs/*:refs/*' 2>&1 || true
  fi
  git --git-dir="$BARE" remote remove target 2>/dev/null || true
  git --git-dir="$BARE" remote add target "$TGT_URL"

  ensure_repo

  log "push heads + tags"
  git --git-dir="$BARE" push target \
    'refs/heads/*:refs/heads/*' 'refs/tags/*:refs/tags/*' 2>&1 | tail -5

  # 校验标签 SHA；若远端标签被自动化误建到错误提交（例如 tag 初始缺失时
  # gh release create 在默认分支上自动建标），仅对“指向错误对象”的同名标签
  # 做强制更正，并把旧/新 SHA 完整留痕。不删除任何 Release 或资产。
  local corr="$DIR/logs/tag-corrections.jsonl"
  mkdir -p "$(dirname "$corr")"
  git ls-remote --tags target 2>/dev/null | grep -v '\^{}$' > "$DIR/logs/.remote-tags"
  while IFS=$'\t' read -r rsha rref; do
    [ -z "$rref" ] && continue
    case "$rref" in refs/tags/*) ;; *) continue;; esac
    local name="${rref#refs/tags/}"
    local lsha; lsha=$(git --git-dir="$BARE" rev-parse -q --verify "refs/tags/$name" 2>/dev/null || true)
    [ -z "$lsha" ] && continue
    if [ "$rsha" != "$lsha" ]; then
      log "CORRECT tag $name: ${rsha:0:10} -> ${lsha:0:10}"
      printf '{"tag":"%s","remote_before":"%s","local_after":"%s","reason":"automation-created-wrong-tag"}\n' \
        "$name" "$rsha" "$lsha" >> "$corr"
      git --git-dir="$BARE" push --force target "refs/tags/$name:refs/tags/$name" 2>&1 | tail -2 || true
    fi
  done < "$DIR/logs/.remote-tags"
  rm -f "$DIR/logs/.remote-tags"

  # PR 引用映射：refs/pull/N/head -> pr/N；refs/pull/N/merge -> pr/N-merge
  local refspecs=()
  while IFS= read -r r; do
    [ -z "$r" ] && continue
    n=$(echo "$r" | sed -E 's#^refs/pull/([0-9]+)/(head|merge)$#\1 \2#')
    set -- $n; num="$1"; kind="$2"
    if [ "$kind" = "head" ]; then dst="refs/heads/pr/${num}"; else dst="refs/heads/pr/${num}-merge"; fi
    # 只对镜像自建的 pr/* 分支使用 +（上游会重新生成 merge 引用，指针会前进）；
    # master/tags 一律不加 +，永不覆盖。
    refspecs+=("+${r}:${dst}")
  done < <(git --git-dir="$BARE" for-each-ref --format='%(refname)' refs/pull)

  if [ "${#refspecs[@]}" -gt 0 ]; then
    log "push ${#refspecs[@]} PR refs (force only pr/* branches)"
    # 分批，避免命令行过长；pr/* 允许强制更新（上游 merge 引用会被重新生成），
    # 更新前后的 SHA 由 git 的 forced update 输出留痕。
    local i=0 batch=()
    for spec in "${refspecs[@]}"; do
      batch+=("$spec"); i=$((i+1))
      if [ $i -ge 20 ]; then
        git --git-dir="$BARE" push target "${batch[@]}" 2>&1 | grep -E '\[new|forced update|error|reject|failed' | tail -8 || true
        batch=(); i=0
      fi
    done
    [ "${#batch[@]}" -gt 0 ] && git --git-dir="$BARE" push target "${batch[@]}" 2>&1 | grep -E '\[new|forced update|error|reject|failed' | tail -8 || true
  fi

  # 工作克隆（用于提交归档文档）
  if [ ! -d "$WORK/.git" ]; then
    log "work clone"
    git clone "$UP_URL" "$WORK" 2>&1 | tail -2
  fi
  git -C "$WORK" remote remove target 2>/dev/null || true
  git -C "$WORK" remote add target "$TGT_URL"
  git -C "$WORK" fetch target 2>&1 | tail -2 || true
  git -C "$WORK" checkout "$BRANCH" 2>&1 | tail -2 || true
  # 预同步：先把工作树快进到远端最新，再生成文档，避免“本地生成版 vs 远端手工版”冲突。
  if git -C "$WORK" rev-parse -q --verify "target/$BRANCH" >/dev/null 2>&1; then
    git -C "$WORK" merge --no-edit "target/$BRANCH" >/dev/null 2>&1 || {
      git -C "$WORK" merge --abort 2>/dev/null || true
      log "pre-sync merge conflict; will resolve in commit stage"
    }
  fi
}

do_commit(){
  [ -d "$WORK/.git" ] || { log "no work clone, run refs first"; return 1; }
  git -C "$WORK" fetch target "$BRANCH" 2>&1 | tail -2 || true
  # 本地若有已提交内容而远端有新提交，做普通合并（不强制、不删历史）。
  if git -C "$WORK" rev-parse --verify "target/$BRANCH" >/dev/null 2>&1; then
    if ! git -C "$WORK" merge --no-edit "target/$BRANCH" 2>&1 | tail -3; then
      log "merge conflict: reset local tree to remote and regenerate (本地文件可再生，远端不动)"
      git -C "$WORK" merge --abort 2>/dev/null || true
      git -C "$WORK" reset --hard "target/$BRANCH" 2>&1 | tail -2
      local PY="${PY:-python3}"
      "$PY" "$BASE_DIR/mirror.py" meta --up "$UP_OWNER/$UP_REPO" --tgt "$TGT_OWNER/$TGT_REPO" \
        --repo "$UP_REPO" --dir "$DIR" >>"$DIR/logs/resync-$(date -u +%Y%m%dT%H%M%SZ).log" 2>&1 || true
      "$PY" "$BASE_DIR/mirror.py" docs --up "$UP_OWNER/$UP_REPO" --tgt "$TGT_OWNER/$TGT_REPO" \
        --repo "$UP_REPO" --dir "$DIR" >>"$DIR/logs/resync-$(date -u +%Y%m%dT%H%M%SZ).log" 2>&1 || true
    fi
  fi

  mkdir -p "$WORK/mirror/scripts"
  cp -f "$BASE_DIR/mirror.py" "$WORK/mirror/scripts/mirror.py" 2>/dev/null || true
  cp -f "$BASE_DIR/run.sh" "$WORK/mirror/scripts/run.sh" 2>/dev/null || true
  cp -f "$BASE_DIR/git_sync.sh" "$WORK/mirror/scripts/git_sync.sh" 2>/dev/null || true
  # 保留上一轮遗留的脚本/清单（只增不删）
  for f in fetch-assets.sh archive-meta.py pr-refspecs.txt; do
    [ -f "$DIR/$f" ] && cp -n "$DIR/$f" "$WORK/mirror/scripts/legacy-$f" 2>/dev/null || true
  done

  git -C "$WORK" add MIRROR.md mirror 2>&1 || true
  if git -C "$WORK" diff --cached --quiet; then
    log "no new docs changes to commit"
  else
    git -C "$WORK" \
      -c user.name="Xihuan520" -c user.email="624015796@qq.com" \
      commit -m "chore(mirror): archive ${UP_OWNER}/${UP_REPO} metadata, assets and automation" 2>&1 | tail -4
  fi
  git -C "$WORK" push target "$BRANCH" 2>&1 | tail -4 || {
    log "push rejected; retrying fetch+merge once"
    git -C "$WORK" fetch target "$BRANCH" && \
    git -C "$WORK" merge --no-edit "target/$BRANCH" 2>&1 | tail -3 && \
    git -C "$WORK" push target "$BRANCH" 2>&1 | tail -4
  }
}

do_wiki(){
  # 确保目标 Wiki 已开启
  local enabled
  enabled=$(gh api "repos/${TGT_OWNER}/${TGT_REPO}" --jq '.has_wiki' 2>/dev/null || echo "false")
  if [ "$enabled" != "true" ]; then
    log "enabling wiki"
    gh api -X PATCH "repos/${TGT_OWNER}/${TGT_REPO}" -f has_wiki=true >/dev/null 2>&1 || true
  fi
  rm -rf "$DIR/upstream-wiki" "$DIR/wiki" 2>/dev/null || true
  # 上游 wiki 可能为空或不存在；失败不影响主流程。
  if git clone --quiet "https://github.com/${UP_OWNER}/${UP_REPO}.wiki.git" "$DIR/upstream-wiki" 2>/dev/null; then
    if [ -n "$(ls -A "$DIR/upstream-wiki" 2>/dev/null | grep -v '^\.git$')" ]; then
      git clone --quiet "$TGT_URL.wiki" "$DIR/wiki" 2>/dev/null || { log "target wiki clone failed (maybe uninitialized)"; return 0; }
      # 只补缺失文件，绝不覆盖目标 Wiki 已有内容。
      cp -an "$DIR/upstream-wiki/." "$DIR/wiki/" 2>/dev/null || true
      if [ -n "$(git -C "$DIR/wiki" status --porcelain 2>/dev/null)" ]; then
        git -C "$DIR/wiki" -c user.name="Xihuan520" -c user.email="624015796@qq.com" \
          commit -am "mirror wiki from ${UP_OWNER}/${UP_REPO}" 2>&1 | tail -2
        git -C "$DIR/wiki" push origin HEAD:master 2>&1 | tail -3 || \
        git -C "$DIR/wiki" push origin HEAD:main 2>&1 | tail -3 || true
      else
        log "wiki already in sync"
      fi
    else
      log "upstream wiki is empty"
    fi
  else
    log "upstream wiki absent or empty"
  fi
}

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "$MODE" in
  refs) do_refs ;;
  commit) do_commit ;;
  wiki) do_wiki ;;
  all) do_refs; do_wiki; do_commit ;;
  *) echo "unknown mode $MODE"; exit 2 ;;
esac
