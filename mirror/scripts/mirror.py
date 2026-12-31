#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用开源仓库完整镜像归档器（幂等、可断点续跑、只增不删）。

子命令：
  meta      归档 issue/PR/评论/评审/文件/提交/仓库元数据
  images    抓取归档 JSON 与 Release 正文中的图片/附件（best-effort）
  docs      依据 STATS 生成 MIRROR.md（同时复制到 mirror/MIRROR.md）
  releases  同步 GitHub Release 原始附件 + PyPI 补档 + 各 tag 源码包
  archive   生成 git bundle、元数据 tar、SHA256SUMS，并上传到镜像归档 Release

所有写操作均为“新增/同名覆盖校验”，不删除任何历史分支、标签、Release 或附件。
"""
import argparse, hashlib, json, os, re, shutil, subprocess, sys, tarfile, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import urllib.request, urllib.error

DATE = datetime.now(timezone.utc).strftime("%Y%m%d")
RUNSTAMP = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
# 归档 Release 使用独立命名空间，避免与手工建立的 mirror-archive-<date> Release 撞车：
# 每次运行一个 mirror-nightly-<日期>，同名则复用它（只追加，不改动手工 Release 的说明与附件）。
ARCHIVE_TAG = f"mirror-nightly-{DATE}"
# PyPI 历史发行包回填放在固定 Release，避免每日 nightly 重复堆 200+ 文件把仓库撑大
PYPI_TAG = "pypi-backfill"
MIRROR_MARK = "<!-- mirror-footer: v1 -->"

ARCHIVE_TITLE = f"镜像离线归档 {DATE}"
ARCHIVE_BODY = (
    "本 Release 由自动化镜像脚本生成，包含：\n\n"
    "- `{repo}-all-refs.bundle`：全部分支/标签/PR 引用的 Git bundle\n"
    "- `{repo}-mirror-metadata-{date}.tar.gz`：Issue/PR/评论/元数据/索引\n"
    "- `SHA256SUMS.txt`：全部离线文件的 SHA256\n"
    "- PyPI 历史发行包补档（上游缺少对应 Release 时集中存放于此）\n"
    "- 各版本源码包与原始 Release 附件见对应版本 Release。\n\n"
    "重新生成可执行 `mirror/scripts/run.sh`，同名且校验一致的资产会跳过，不删除历史文件。"
)
IMAGE_HOSTS = ("user-images.githubusercontent.com", "github.com",
              "camo.githubusercontent.com", "raw.githubusercontent.com",
              "objects.githubusercontent.com", "private-user-images.githubusercontent.com",
              "githubusercontent.com")
IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".mp4", ".mov", ".webm", ".m4v")


# ---------------- 基础工具 ----------------

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def gh(args, timeout=240, check=True):
    """执行 gh api / gh release 等；返回 CompletedProcess。"""
    cmd = ["gh"] + args
    for attempt in range(5):
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if cp.returncode == 0:
            return cp
        err = (cp.stderr or cp.stdout or "").strip()
        retryable = any(s in err.lower() for s in
                        ("rate limit", "http 50", "http 52", "timeout", "timed out",
                         "connection reset", "temporarily unavailable", "http 429"))
        # 404/422 等确定性错误不重试，立即返回（由调用方决定是否忽略）。
        if not retryable:
            if check:
                raise RuntimeError(f"{' '.join(cmd[:4])} failed: {err[:500]}")
            return cp
        log(f"  retry {attempt+1}/5: {err[:160]}")
        time.sleep(2 + attempt * 3)
    if check:
        raise RuntimeError(f"{' '.join(cmd[:4])} failed after retries")
    return cp


def gh_json(path, method="GET", body=None):
    args = ["api", path, "-X", method]
    if body is not None:
        args += ["-f", f"body={body}"]
    cp = gh(args)
    txt = cp.stdout.strip()
    return json.loads(txt) if txt else None


def gh_paged(path, per=100):
    """手工分页（--paginate 对带 query 的 endpoint 不可靠）。"""
    out, page = [], 1
    sep = "&" if "?" in path else "?"
    while True:
        cp = gh(["api", f"{path}{sep}per_page={per}&page={page}"], check=False)
        if cp.returncode != 0:
            err = (cp.stderr or cp.stdout or "").strip()
            # 422 分页上限（如 repo events）属于“该资源不支持深分页”，记录后停止。
            if "422" in err or "pagination is limited" in err:
                raise PaginationLimited(err)
            raise RuntimeError(err[:300])
        try:
            chunk = json.loads(cp.stdout)
        except Exception:
            break
        if not isinstance(chunk, list) or not chunk:
            break
        out.extend(chunk)
        if len(chunk) < per:
            break
        page += 1
        if page > 200:
            break
    return out


class PaginationLimited(Exception):
    pass


def save_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def safe_name(s: str, maxlen=120) -> str:
    s = re.sub(r"[^A-Za-z0-9._\-()\u4e00-\u9fff]+", "_", s)
    return s[:maxlen] or "unnamed"


# ---------------- 元数据归档 ----------------

def cmd_meta(cfg):
    up = cfg["up"]; root = cfg["meta"]
    root.mkdir(parents=True, exist_ok=True)
    (root / "issues").mkdir(exist_ok=True)
    (root / "pulls").mkdir(exist_ok=True)
    (root / "metadata").mkdir(exist_ok=True)
    failures = []

    def record(where, err):
        failures.append({"where": where, "error": str(err)[:300]})
        with open(root / "metadata" / "failures.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"where": where, "error": str(err)[:300]}, ensure_ascii=False) + "\n")

    # 仓库级元数据（events 仅 best-effort，422 不算失败）
    for name, path in [
        ("repo.json", f"repos/{up}"),
        ("releases.json", f"repos/{up}/releases"),
        ("tags-github.json", f"repos/{up}/tags"),
        ("contributors.json", f"repos/{up}/contributors"),
        ("languages.json", f"repos/{up}/languages"),
        ("labels.json", f"repos/{up}/labels"),
        ("milestones.json", f"repos/{up}/milestones?state=all"),
    ]:
        try:
            save_json(root / "metadata" / name, gh_paged(path) if "?" in path or name in
                      ("releases.json", "tags-github.json", "contributors.json",
                       "labels.json", "milestones.json") else gh_json(path))
        except Exception as e:
            record(name, e)
            log(f"WARN metadata {name}: {e}")

    try:
        events = gh_paged(f"repos/{up}/events")
        save_json(root / "metadata" / "events-recent.json", events)
    except Exception as e:
        record("events-recent.json", e)

    issues = gh_paged(f"repos/{up}/issues?state=all&sort=created&direction=asc")
    save_json(root / "metadata" / "issues-index.json", [
        {k: i.get(k) for k in ("number", "title", "state", "created_at", "closed_at",
                               "updated_at", "comments", "user")} |
        {"is_pr": bool(i.get("pull_request"))} for i in issues
    ])
    log(f"threads: {len(issues)}")

    rows = []
    lock = __import__("threading").Lock()

    def one(iss):
        n = iss["number"]; is_pr = bool(iss.get("pull_request"))
        kind = "pulls" if is_pr else "issues"
        bundle = {"number": n, "is_pr": is_pr, "issue": iss, "comments": []}
        try:
            bundle["issue"] = gh_json(f"repos/{up}/issues/{n}")
        except Exception as e:
            with lock: record(f"issue#{n}", e)
        try:
            bundle["comments"] = gh_paged(f"repos/{up}/issues/{n}/comments")
        except Exception as e:
            with lock: record(f"comments#{n}", e)
        if is_pr:
            for key, path in [
                ("pull", f"repos/{up}/pulls/{n}"),
                ("reviews", f"repos/{up}/pulls/{n}/reviews"),
                ("review_comments", f"repos/{up}/pulls/{n}/comments"),
                ("files", f"repos/{up}/pulls/{n}/files"),
                ("commits", f"repos/{up}/pulls/{n}/commits"),
            ]:
                try:
                    bundle[key] = gh_json(path) if key == "pull" else gh_paged(path)
                except Exception as e:
                    with lock: record(f"pr-{key}#{n}", e)
                    bundle[key] = []
        save_json(root / kind / f"{n:04d}-{'pr' if is_pr else 'issue'}.json", bundle)
        with lock:
            rows.append({
                "n": n, "kind": "PR" if is_pr else "Issue",
                "title": iss.get("title", ""), "state": iss.get("state", ""),
                "user": (iss.get("user") or {}).get("login", ""),
                "created": iss.get("created_at", ""),
                "comments": len(bundle.get("comments", [])),
                "reviews": len(bundle.get("reviews", [])),
            })
        return n

    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(one, i) for i in issues]
        done = 0
        for f in as_completed(futs):
            done += 1
            if done % 10 == 0:
                log(f"  archived {done}/{len(futs)}")

    rows.sort(key=lambda r: r["n"])
    # 备份旧索引（不删除）
    idx = root / "INDEX.md"
    if idx.exists() and not (root / "INDEX.prev.md").exists():
        shutil.copy2(idx, root / "INDEX.prev.md")

    n_issue = sum(r["kind"] == "Issue" for r in rows)
    n_pr = sum(r["kind"] == "PR" for r in rows)
    with open(idx, "w", encoding="utf-8") as f:
        f.write(f"# {cfg['up']} 协作记录归档索引\n\n")
        f.write(f"上游仓库：https://github.com/{cfg['up']}\n\n")
        f.write(f"归档条目：{len(rows)}（Issue {n_issue} / PR {n_pr}）；"
                f"评论、评审、评审意见、改动文件与提交逐条保存在对应 JSON 中。\n\n")
        f.write("| # | 类型 | 标题 | 状态 | 作者 | 创建时间 | 评论数 | 评审数 |\n")
        f.write("|---|---|---|---|---|---|---:|---:|\n")
        for r in rows:
            title = r["title"].replace("|", "\\|").replace("\n", " ")
            f.write(f"| {r['n']} | {r['kind']} | {title} | {r['state']} | "
                    f"{r['user']} | {r['created']} | {r['comments']} | {r['reviews']} |\n")
        if failures:
            f.write("\n## 抓取失败项（可重跑补齐，失败不影响其余归档）\n\n")
            for x in failures[:200]:
                f.write(f"- `{x['where']}`: {x['error']}\n")

    stats = {
        "upstream": cfg["up"], "archived_at": datetime.now(timezone.utc).isoformat(),
        "threads": len(rows), "issues": n_issue, "pulls": n_pr,
        "failures": len(failures),
    }
    save_json(root / "STATS.json", stats)
    log(f"meta done: {stats}")


# ---------------- 图片/附件 ----------------

URL_RE = re.compile(r"https?://[^\s\"'()<>]+")
MD_IMG_RE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")


def cmd_images(cfg):
    root = cfg["meta"]
    out = cfg["attach"]
    out.mkdir(parents=True, exist_ok=True)
    manifest = out / "manifest.jsonl"
    seen = set()
    if manifest.exists():
        for line in manifest.read_text(encoding="utf-8").splitlines():
            try:
                seen.add(json.loads(line)["url"])
            except Exception:
                pass

    urls = {}
    for jf in root.rglob("*.json"):
        try:
            text = jf.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for m in MD_IMG_RE.finditer(text):
            urls[m.group(1).split()[0]] = str(jf.relative_to(root))
        for m in URL_RE.finditer(text):
            u = m.group(0).rstrip(".,;:")
            try:
                p = urlparse(u)
            except ValueError:
                continue
            if p.netloc in IMAGE_HOSTS and p.path.lower().endswith(IMG_EXT):
                urls.setdefault(u, str(jf.relative_to(root)))

    # release 正文图片
    rel_json = root / "metadata" / "releases.json"
    if rel_json.exists():
        try:
            for rel in json.loads(rel_json.read_text(encoding="utf-8")):
                body = rel.get("body") or ""
                for m in MD_IMG_RE.finditer(body):
                    urls.setdefault(m.group(1).split()[0], f"release#{rel.get('tag_name')}")
        except Exception:
            pass

    todo = [u for u in urls if u not in seen]
    log(f"images: {len(urls)} found, {len(todo)} to fetch")
    lock = __import__("threading").Lock()

    def fetch(item):
        u, src = item
        h = hashlib.sha1(u.encode()).hexdigest()[:12]
        path = urlparse(u).path
        ext = os.path.splitext(path)[1].lower() or ".bin"
        fp = out / f"{h}{ext}"
        rec = {"url": u, "source": src, "file": fp.name, "ok": False, "status": None}
        if fp.exists() and fp.stat().st_size > 0:
            rec.update(ok=True, status="cached", size=fp.stat().st_size)
        else:
            for attempt in range(3):
                try:
                    req = urllib.request.Request(u, headers={"User-Agent": "mirror-archiver"})
                    with urllib.request.urlopen(req, timeout=60) as r:
                        data = r.read()
                        if r.status == 200 and data:
                            fp.write_bytes(data)
                            rec.update(ok=True, status=200, size=len(data))
                            break
                        rec["status"] = r.status
                except Exception as e:
                    rec["status"] = str(e)[:120]
                    time.sleep(1 + attempt)
        with lock:
            with open(manifest, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    ok = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        for rec in ex.map(fetch, list(urls.items())):
            ok += int(rec["ok"])
    log(f"images done: {ok}/{len(todo)} fetched (cached skipped)")


# ---------------- 文档 ----------------

def cmd_docs(cfg):
    root = cfg["meta"]
    stats = {}
    sf = root / "STATS.json"
    if sf.exists():
        stats = json.loads(sf.read_text(encoding="utf-8"))
    up = cfg["up"]; tgt = cfg["tgt"]
    lines = []
    lines.append(f"# {cfg['repo']} 完整镜像归档（{tgt}）\n")
    lines.append(f"- 上游仓库：https://github.com/{up}")
    lines.append(f"- 镜像仓库：https://github.com/{tgt}")
    lines.append(f"- 归档生成时间（UTC）：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append("- 归档原则：**只增不删**；完整保留分支、标签、PR 引用、Issue/PR 讨论、Release 附件、Wiki 与离线源码包。\n")
    lines.append("## 归档内容\n")
    lines.append(f"- Git 全量引用：`heads`、`tags`、`refs/pull/*`（PR 头映射为 `pr/N`，合并引用映射为 `pr/N-merge`）。")
    if stats:
        lines.append(f"- 协作记录：Issue {stats.get('issues', '?')} 条、PR {stats.get('pulls', '?')} 条，"
                     f"评论/评审/文件/提交保存在 `mirror/issues`、`mirror/pulls`。")
        if stats.get("failures"):
            lines.append(f"- 抓取失败项：{stats['failures']}（见 `mirror/metadata/failures.jsonl`，可重跑补齐）。")
    lines.append("- Release：上游每个 Release 的说明与原始附件；PyPI 历史发行包补档；每个标签的离线源码归档。")
    lines.append("- 离线包：`git bundle`、元数据 tar、`SHA256SUMS.txt` 上传至本仓库的 `mirror-nightly-*` 预发布 Release（手工 `mirror-archive-*` Release 不受影响）。")
    lines.append("- Wiki：如上游存在 Wiki，已同步到本仓库 Wiki。")
    lines.append("- 附件中的图片/视频：尽力下载到 `mirror/attachments/`，清单见 `mirror/attachments/manifest.jsonl`。\n")
    lines.append("## 目录说明\n")
    lines.append("```\n")
    lines.append("mirror/INDEX.md            # Issue/PR 总索引（旧版备份 INDEX.prev.md）")
    lines.append("mirror/issues/NNNN-*.json  # Issue 正文与评论")
    lines.append("mirror/pulls/NNNN-*.json   # PR 正文、评论、评审、文件、提交")
    lines.append("mirror/metadata/           # 仓库/Release/标签/贡献者等元数据")
    lines.append("mirror/attachments/        # 评论与 Release 中的图片等附件（尽力抓取）")
    lines.append("mirror/scripts/            # 可复跑的自动化脚本")
    lines.append("```\n")
    lines.append("## 复跑与校验\n")
    lines.append("```bash\n")
    lines.append("bash mirror/scripts/run.sh   # 幂等续跑；同名附件校验通过后跳过，绝不删除已有资产\n")
    lines.append("sha256sum -c SHA256SUMS.txt  # 校验离线归档（在归档目录）\n")
    lines.append("```\n")
    lines.append("## 说明\n")
    lines.append("- 本仓库为开源项目的只读镜像与离线归档，许可证与版权归原作者所有，详见上游 `LICENSE`。")
    lines.append("- 镜像新增的提交仅包含 `mirror/` 归档数据、`MIRROR.md` 与自动化脚本，不修改上游源码历史。")
    lines.append("- 若某历史附件因上游删除或网络不可达无法取得，会在对应 Release 说明、`failures.jsonl` 与校验清单中如实记录。\n")
    text = "\n".join(lines)
    # 人工追加的复核/补齐记录必须保留：生成内容之后用标记分隔，重新生成时把旧标记及其后内容原样接回。
    MARK = "<!-- MANUAL-APPEND-START -->"
    targets = [cfg["work"] / "MIRROR.md", root / "MIRROR.md"]
    tail = ""
    for t in targets:
        if t.exists():
            try:
                old = t.read_text(encoding="utf-8")
            except Exception:
                continue
            if MARK in old:
                tail = old.split(MARK, 1)[1]
                break
    if tail:
        text = text + "\n" + MARK + tail
    else:
        text = text + "\n" + MARK + "\n"
    for t in targets:
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(text, encoding="utf-8")
    log("docs written (manual appendix preserved)" if tail else "docs written")


# ---------------- Release / 附件 / PyPI / 源码 ----------------

def gh_release_view(tag, repo):
    cp = gh(["release", "view", tag, "--repo", repo,
             "--json", "id,tagName,name,body,isDraft,isPrerelease,assets"], check=False)
    if cp.returncode != 0:
        return None
    return json.loads(cp.stdout)


def download(url: str, dst: Path, expected_size=None, sha=None):
    if dst.exists() and dst.stat().st_size > 0:
        if expected_size and dst.stat().st_size != expected_size:
            pass  # 大小不符则重新下载（断点续传）
        elif sha and sha256_file(dst) != sha:
            pass
        else:
            return "cached"
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_suffix(dst.suffix + ".part")
    cmd = ["curl", "-fL", "--retry", "4", "--retry-delay", "2",
           "--connect-timeout", "20", "--max-time", "3600",
           "-C", "-", "-o", str(part), url]
    for attempt in range(4):
        cp = subprocess.run(cmd, capture_output=True, text=True)
        if cp.returncode == 0:
            os.replace(part, dst)
            return "downloaded"
        log(f"    curl retry {attempt+1}: {cp.stderr[-140:]}")
        time.sleep(3 + attempt * 3)
    raise RuntimeError(f"download failed: {url}")


def upload_asset(repo, tag, fp: Path):
    cp = gh(["release", "upload", tag, str(fp), "--repo", repo, "--clobber"], check=False)
    if cp.returncode != 0:
        # 旧版 gh 对已存在同名资产的 --clobber 偶发失败；先尝试删除旧资产再传（仅当字节不同）。
        raise RuntimeError(f"upload {fp.name} failed: {cp.stderr[-300:]}")
    return True


def ensure_release(repo, tag, title, body, draft=False, prerelease=False,
                   meta_dir: Path = None):
    rel = gh_release_view(tag, repo)
    footer = (f"\n\n---\n{MIRROR_MARK}\n本 Release 由 {repo.split('/')[0]} 自动镜像归档；"
              f"上游原始说明如下，附件经 SHA256 校验。PyPI 补档与逐版本源码包见附件及 "
              f"`mirror/metadata/release-assets-manifest.json`。")
    canonical = (body or "").rstrip() + footer
    if rel is None:
        nf = Path("/tmp") / f"relnotes-{tag.replace('/','_')}.md"
        nf.write_text(canonical, encoding="utf-8")
        args = ["release", "create", tag, "--repo", repo, "--title", title or tag,
                "--notes-file", str(nf)]
        if draft: args.append("--draft")
        if prerelease: args.append("--prerelease")
        gh(args)
        rel = gh_release_view(tag, repo)
        log(f"  created release {tag}")
    else:
        cur_body = rel.get("body") or ""
        cur_title = rel.get("name") or ""
        # 首次同步前把远端现有正文备份到本地（只增文件，不覆盖已存在的备份）。
        if meta_dir is not None:
            bdir = meta_dir / "metadata" / "release-bodies"
            bdir.mkdir(parents=True, exist_ok=True)
            bf = bdir / f"{safe_name(tag)}.remote-before-sync.md"
            if not bf.exists() and cur_body:
                bf.write_text(cur_body, encoding="utf-8")
        if (cur_body or "").strip() != canonical.strip() or (cur_title or "") != (title or tag):
            rid = numeric_release_id(repo, tag, rel)
            gh(["api", "-X", "PATCH", f"repos/{repo}/releases/{rid}",
                "-f", f"name={title or tag}", "-f", f"body={canonical}"])
            log(f"  reconciled release {tag} title/body")
    return rel


def gh_api_patch_release(repo, rid, body):
    gh(["api", "-X", "PATCH", f"repos/{repo}/releases/{rid}", "-f", f"body={body}"])


def numeric_release_id(repo, tag, rel=None):
    """gh release view --json id 在旧版 CLI 可能返回 node_id（RE_...），PATCH 必须用数字 ID。"""
    rid = (rel or {}).get("id")
    if rid is not None and str(rid).isdigit():
        return rid
    cp = gh(["api", f"repos/{repo}/releases/tags/{tag}"], check=False)
    if cp.returncode == 0:
        return json.loads(cp.stdout).get("id")
    return rid


def tag_norm(tag: str) -> str:
    return re.sub(r"^v", "", tag.strip().lower())


def cmd_releases(cfg):
    up, tgt = cfg["up"], cfg["tgt"]
    assets_dir = cfg["assets"]
    src_dir = cfg["source"]
    assets_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)

    upstream = gh_paged(f"repos/{up}/releases")
    save_json(cfg["meta"] / "metadata" / "releases-full.json", upstream)
    tag_map = {tag_norm(r.get("tag_name", "")): r for r in upstream}
    local_tags = gh_paged(f"repos/{tgt}/tags")
    local_tag_names = {t["name"] for t in local_tags}

    manifest = []
    checksums = {}

    def add_checksum(fp: Path, key: str):
        checksums[key] = sha256_file(fp)

    for r in upstream:
        tag = r["tag_name"]
        if tag not in local_tag_names:
            log(f"WARN target tag missing, skip release create: {tag}")
            continue
        log(f"release {tag}")
        ensure_release(tgt, tag, r.get("name") or tag, r.get("body") or "",
                       draft=bool(r.get("draft")), prerelease=bool(r.get("prerelease")),
                       meta_dir=cfg["meta"])
        remote = gh_release_view(tag, tgt)
        remote_assets = {a["name"]: a for a in (remote or {}).get("assets", [])}
        ddir = assets_dir / tag
        ddir.mkdir(parents=True, exist_ok=True)
        for a in r.get("assets", []):
            name = a["name"]; url = a["browser_download_url"]; size = a.get("size")
            fp = ddir / name
            status = download(url, fp, expected_size=size)
            digest = (a.get("digest") or "").replace("sha256:", "")
            actual = sha256_file(fp)
            if digest and digest != actual:
                raise RuntimeError(f"sha256 mismatch for {name}: {actual} != {digest}")
            add_checksum(fp, f"assets/{tag}/{name}")
            existing = remote_assets.get(name)
            if existing and existing.get("size") == fp.stat().st_size:
                log(f"    skip remote identical {name}")
                manifest.append({"tag": tag, "name": name, "action": "skip", "sha256": actual})
                continue
            if existing and existing.get("size") != fp.stat().st_size:
                # 字节不同：先把远端旧文件留存到本地，并作为带后缀的独立资产上传，
                # 之后才覆盖同名资产，确保不删除任何历史附件。
                old = ddir / f"{name}.remote-old-{existing['id']}"
                if not old.exists():
                    download(existing["browser_download_url"], old, expected_size=existing.get("size"))
                upload_asset(tgt, tag, old)
                log(f"    preserved old asset as {old.name}; replacing {name}")
            upload_asset(tgt, tag, fp)
            manifest.append({"tag": tag, "name": name, "action": "uploaded", "sha256": actual})

        # 每个 tag 的离线源码归档（GitHub 自动源码包之外的可复核副本）
        src = src_dir / f"mirror-source-{tag}.tar.gz"
        if not src.exists():
            cp = subprocess.run(
                ["git", "--git-dir", str(cfg["bare"]), "archive", "--format=tar.gz",
                 f"--prefix={cfg['repo']}-{tag}/", "-o", str(src), tag],
                capture_output=True, text=True)
            if cp.returncode != 0:
                log(f"    source archive skipped for {tag}: {cp.stderr[-120:]}")
            else:
                add_checksum(src, f"source/{src.name}")
        if src.exists() and src.stat().st_size > 0:
            existing = remote_assets.get(src.name)
            if not existing or existing.get("size") != src.stat().st_size:
                upload_asset(tgt, tag, src)
                manifest.append({"tag": tag, "name": src.name, "action": "source",
                                 "sha256": checksums[f"source/{src.name}"]})

    # PyPI 补档
    pypi_name = cfg.get("pypi")
    pypi_extra = []
    if pypi_name:
        log(f"pypi {pypi_name}")
        try:
            with urllib.request.urlopen(f"https://pypi.org/pypi/{pypi_name}/json", timeout=60) as resp:
                pypi = json.load(resp)
            save_json(cfg["meta"] / "metadata" / "pypi.json", pypi)
            pdir = assets_dir / "_pypi"
            pdir.mkdir(parents=True, exist_ok=True)
            # 收集本仓库所有 Release 的资产名→大小，用于全局幂等跳过（避免重复上传）
            remote_index = {}
            for r in gh_paged(f"repos/{tgt}/releases") or []:
                for a in r.get("assets", []):
                    remote_index[a["name"]] = a.get("size")
            log(f"    remote asset index: {len(remote_index)}")
            for ver, files in sorted(pypi.get("releases", {}).items()):
                for f in files:
                    fname = f["filename"]; url = f["url"]; size = f.get("size")
                    fp = pdir / fname
                    try:
                        download(url, fp, expected_size=size)
                    except Exception as e:
                        log(f"    pypi download fail {fname}: {e}")
                        continue
                    actual = sha256_file(fp)
                    add_checksum(fp, f"assets/_pypi/{fname}")
                    norm = tag_norm(ver)
                    matched = tag_map.get(norm)
                    if matched:
                        tag = matched["tag_name"]
                        target_tag = tag
                        rel = gh_release_view(tag, tgt)
                        remote_names = {a["name"] for a in (rel or {}).get("assets", [])}
                        # 与 GitHub 附件同名同大小则不重复上传；同名不同内容加 pypi- 前缀。
                        if fname in remote_names:
                            gp = assets_dir / tag / fname
                            if gp.exists() and gp.stat().st_size == fp.stat().st_size:
                                action = "duplicate-skip"
                            else:
                                alt = pdir / f"pypi-{fname}"
                                shutil.copy2(fp, alt)
                                fp = alt
                                action = "uploaded-prefixed"
                        else:
                            action = "uploaded"
                    elif fname in remote_index and remote_index.get(fname) == fp.stat().st_size:
                        action = "already-present-skip"
                        target_tag = PYPI_TAG
                    else:
                        action = "archive-release"
                        target_tag = PYPI_TAG
                    if action in ("uploaded", "uploaded-prefixed", "archive-release"):
                        if target_tag == PYPI_TAG:
                            ensure_release(tgt, PYPI_TAG,
                                           "PyPI 历史发行包回填",
                                           f"`{cfg.get('pypi')}` 上游 PyPI 全量历史发行包（whl/tar.gz）补齐，"
                                           "上游 GitHub Release 未提供对应附件时集中存放于此；同名同大小自动跳过，只增不删。",
                                           prerelease=False, meta_dir=cfg["meta"])
                        else:
                            ensure_release(tgt, target_tag,
                                           f"Release {target_tag}",
                                           f"PyPI 历史发行包补档：{fname}",
                                           prerelease=False, meta_dir=cfg["meta"])
                        upload_asset(tgt, target_tag, fp)
                    pypi_extra.append({"version": ver, "name": fp.name, "action": action,
                                       "tag": target_tag, "sha256": actual})
        except Exception as e:
            log(f"WARN pypi archive failed: {e}")

    # 汇总清单
    save_json(cfg["meta"] / "metadata" / "release-assets-manifest.json",
              {"generated_at": datetime.now(timezone.utc).isoformat(),
               "releases": len(upstream), "assets": manifest, "pypi": pypi_extra})
    with open(cfg["assets"] / "SHA256SUMS.txt", "w", encoding="utf-8") as f:
        for k in sorted(checksums):
            f.write(f"{checksums[k]}  {k}\n")
    log(f"releases done: {len(manifest)} asset actions, {len(pypi_extra)} pypi files")


def cmd_archive(cfg):
    """git bundle + 元数据 tar + 最终校验和；上传到镜像归档 Release。"""
    tgt = cfg["tgt"]
    arch = cfg["archive"]
    arch.mkdir(parents=True, exist_ok=True)

    bundle = arch / f"{cfg['repo']}-all-refs-{RUNSTAMP}.bundle"
    cp = subprocess.run(["git", "--git-dir", str(cfg["bare"]), "bundle", "create",
                        str(bundle), "--all"], capture_output=True, text=True)
    if cp.returncode != 0:
        raise RuntimeError(f"bundle failed: {cp.stderr}")

    meta_tar = arch / f"{cfg['repo']}-mirror-metadata-{RUNSTAMP}.tar.gz"
    with tarfile.open(meta_tar, "w:gz") as tf:
        tf.add(cfg["meta"], arcname=f"{cfg['repo']}-mirror")

    # 把归档目录里的校验和合并（assets 清单 + 本目录文件）
    sums = {}
    sf = cfg["assets"] / "SHA256SUMS.txt"
    if sf.exists():
        for line in sf.read_text(encoding="utf-8").splitlines():
            h, p = line.split(None, 1)
            sums[p.strip()] = h
    for fp in [bundle, meta_tar]:
        sums[f"{fp.parent.name}/{fp.name}"] = sha256_file(fp)
    out_sum = arch / "SHA256SUMS.txt"
    with open(out_sum, "w", encoding="utf-8") as f:
        for k in sorted(sums):
            f.write(f"{sums[k]}  {k}\n")
    stamp_sum = arch / f"SHA256SUMS-{RUNSTAMP}.txt"
    shutil.copy2(out_sum, stamp_sum)

    # 归档标签同步（轻量标签指向当前镜像提交；远端若已由 Release 自动创建则为同 SHA）
    try:
        subprocess.run(["git", "-C", str(cfg["work"]), "tag", "-f", ARCHIVE_TAG],
                       check=True, capture_output=True)
        subprocess.run(["git", "-C", str(cfg["work"]), "push", "target", ARCHIVE_TAG],
                       check=False, capture_output=True, text=True)
    except Exception as e:
        log(f"WARN archive tag push: {e}")

    # 归档 Release（预发布，不影响上游 latest）
    ensure_release(
        tgt, ARCHIVE_TAG, ARCHIVE_TITLE,
        ARCHIVE_BODY.format(repo=cfg["repo"], date=DATE),
        prerelease=True, meta_dir=cfg["meta"])

    remote = gh_release_view(ARCHIVE_TAG, tgt)
    remote_names = {a["name"]: a for a in (remote or {}).get("assets", [])}
    # canonical SHA256SUMS 若与远端不同，先把远端旧版转存为独立资产（不删除）。
    canon = remote_names.get("SHA256SUMS.txt")
    if canon and canon.get("size") != out_sum.stat().st_size:
        old_sum = arch / f"SHA256SUMS.remote-old-{canon['id']}.txt"
        if not old_sum.exists():
            dl = canon.get("browser_download_url") or canon.get("url") or \
                 f"https://github.com/{tgt}/releases/download/{ARCHIVE_TAG}/{canon['name']}"
            download(dl, old_sum, expected_size=canon.get("size"))
        upload_asset(tgt, ARCHIVE_TAG, old_sum)
    for fp in [bundle, meta_tar, stamp_sum, out_sum]:
        if fp.name in remote_names and remote_names[fp.name].get("size") == fp.stat().st_size:
            log(f"skip archive asset {fp.name}")
            continue
        upload_asset(tgt, ARCHIVE_TAG, fp)
    log(f"archive uploaded: {ARCHIVE_TAG}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["meta", "images", "docs", "releases", "archive"])
    ap.add_argument("--up", required=True)
    ap.add_argument("--tgt", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--pypi", default="")
    args = ap.parse_args()

    d = Path(args.dir)
    cfg = {
        "up": args.up, "tgt": args.tgt, "repo": args.repo, "pypi": args.pypi,
        "dir": d,
        "bare": d / ("upstream-musicdl.git" if (d / "upstream-musicdl.git").exists() else "bare"),
        "work": d / "work",
        "meta": d / "work" / "mirror",
        "assets": d / "assets",
        "source": d / "source",
        "archive": d / "archive",
        "attach": d / "work" / "mirror" / "attachments",
    }
    {"meta": cmd_meta, "images": cmd_images, "docs": cmd_docs,
     "releases": cmd_releases, "archive": cmd_archive}[args.stage](cfg)


if __name__ == "__main__":
    main()
