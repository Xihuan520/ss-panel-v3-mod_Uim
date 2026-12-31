#!/usr/bin/env python3
"""校验 Git 引用、PR 元数据、附件清单、源码归档和关键文件。"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 180) -> tuple[int, str, str]:
    p = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def parse_refs(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        sha, ref = line.split("\t", 1) if "\t" in line else line.split(None, 1)
        out[ref.strip()] = sha.strip()
    return out


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--target", required=True)
    args = ap.parse_args()

    run_dir = Path(args.dir)
    bare = run_dir / "bare"
    work = run_dir / "work"
    mirror = work / "mirror"
    report_dir = mirror / "validation"
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, object] = {"generated_at": now(), "target": args.target}

    # Git refs.
    # 上游原始 heads/tags。PR 引用在目标端映射为 refs/heads/pr/N[ -merge]，
    # 因此需要把 bare 的 refs/pull/N/{head,merge} 还原成目标分支名后比较。
    rc, local_out, err = run([
        "git", "--git-dir", str(bare), "for-each-ref",
        "--format=%(objectname)\t%(refname)", "refs/heads", "refs/tags",
    ])
    if rc != 0:
        errors.append(f"read local refs failed: {err[:300]}")
        local_refs = {}
    else:
        local_refs = parse_refs(local_out)

    rc, pull_out, pull_err = run([
        "git", "--git-dir", str(bare), "for-each-ref",
        "--format=%(objectname)\t%(refname)", "refs/pull",
    ])
    if rc == 0:
        for ref, sha in parse_refs(pull_out).items():
            m = re.fullmatch(r"refs/pull/(\d+)/(head|merge)", ref)
            if not m:
                continue
            number, kind = m.group(1), m.group(2)
            suffix = "-merge" if kind == "merge" else ""
            local_refs[f"refs/heads/pr/{number}{suffix}"] = sha
    else:
        warnings.append(f"read PR refs failed: {pull_err[:200]}")

    # 归档 Release 会在工作仓库创建/移动 mirror-nightly-* 标签；它不是上游标签。
    rc, work_tags_out, _ = run([
        "git", "-C", str(work), "for-each-ref",
        "--format=%(objectname)\t%(refname)", "refs/tags",
    ])
    if rc == 0:
        local_refs.update(parse_refs(work_tags_out))

    rc, remote_out, err = run(["git", "ls-remote", f"https://github.com/{args.target}.git"])
    if rc != 0:
        errors.append(f"read remote refs failed: {err[:300]}")
        remote_refs = {}
    else:
        remote_all = parse_refs(remote_out)
        remote_refs = {
            k: v for k, v in remote_all.items()
            if k.startswith("refs/heads/") or k.startswith("refs/tags/")
        }

    missing_remote = sorted(set(local_refs) - set(remote_refs))
    changed = sorted(
        k for k in set(local_refs) & set(remote_refs)
        if local_refs[k] != remote_refs[k]
    )
    extra_remote = sorted(set(remote_refs) - set(local_refs))
    if missing_remote:
        errors.append(f"missing remote refs: {missing_remote[:20]}")
    if changed:
        errors.append(f"changed refs: {changed[:20]}")
    if extra_remote:
        warnings.append(f"extra remote refs not in local mirror: {extra_remote[:20]}")
    pr_heads = [k for k in local_refs if re.fullmatch(r"refs/heads/pr/\d+", k)]
    pr_merges = [k for k in local_refs if re.fullmatch(r"refs/heads/pr/\d+-merge", k)]
    checks["git"] = {
        "local_expected_refs": len(local_refs),
        "remote_heads_tags": len(remote_refs),
        "pr_heads": len(pr_heads),
        "pr_merge_refs": len(pr_merges),
        "missing_remote": missing_remote,
        "changed": changed,
        "extra_remote": extra_remote,
    }

    # PR/Issue metadata.
    stats = read_json(mirror / "STATS.json", {})
    issue_dir = mirror / "issues"
    pr_dir = mirror / "pulls"
    issue_files = list(issue_dir.glob("*.json")) if issue_dir.exists() else []
    pr_files = list(pr_dir.glob("*.json")) if pr_dir.exists() else []
    if stats.get("pulls", 0) != len(pr_files):
        errors.append(f"PR count mismatch: stats={stats.get('pulls')} files={len(pr_files)}")
    if stats.get("issues", 0) != len(issue_files):
        errors.append(f"Issue count mismatch: stats={stats.get('issues')} files={len(issue_files)}")
    if stats.get("failures", 0):
        warnings.append(f"mirror meta failures: {stats.get('failures')}")
    checks["threads"] = {
        "stats": stats,
        "issue_files": len(issue_files),
        "pr_files": len(pr_files),
    }

    # Extra metadata.
    extra_summary = read_json(mirror / "metadata" / "extra-metadata-summary.json", {})
    if extra_summary.get("failures", 0):
        warnings.append(f"extra metadata failures: {extra_summary.get('failures')}")
    checks["extra_metadata"] = extra_summary

    # Attachments.
    attachment_records = []
    for name in ("manifest.jsonl", "extra-manifest.jsonl"):
        p = mirror / "attachments" / name
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        attachment_records.append(json.loads(line))
                    except Exception:
                        pass
    ok = sum(1 for x in attachment_records if x.get("ok"))
    failed = [x for x in attachment_records if not x.get("ok")]
    # 去重按 URL。
    unique: dict[str, dict] = {}
    for rec in attachment_records:
        unique.setdefault(rec.get("url", ""), rec)
    checks["attachments"] = {
        "records": len(attachment_records),
        "unique_urls": len(unique),
        "ok": ok,
        "failed": len(failed),
        "failed_urls": [
            {"url": x.get("url"), "error": x.get("error") or x.get("status")}
            for x in failed[:100]
        ],
        "extra_summary": read_json(mirror / "attachments" / "extra-summary.json", {}),
    }
    if failed:
        warnings.append(f"{len(failed)} attachment URLs failed after retries; evidence in attachments/errors")

    rescue_summary = read_json(
        mirror / "attachments" / "rescue" / "rescue-summary.json", {}
    )
    if rescue_summary:
        checks["attachments"]["rescue"] = rescue_summary
        if rescue_summary.get("still_unavailable", 0):
            warnings.append(
                f"{rescue_summary['still_unavailable']} external legacy URLs unavailable; "
                "see attachments/rescue/rescue-summary.json"
            )

    # Source snapshot and checksums.
    source_dir = run_dir / "source"
    source_files = sorted(source_dir.glob("*.tar.gz")) if source_dir.exists() else []
    source_info = []
    for f in source_files:
        source_info.append({"name": f.name, "bytes": f.stat().st_size, "sha256": sha256(f)})
    checks["source_archives"] = source_info

    # Required docs/scripts.
    required = [
        mirror / "INDEX.md",
        work / "MIRROR.md",
        mirror / "metadata" / "repo.json",
        mirror / "metadata" / "issues-index.json",
        mirror / "metadata" / "releases.json",
        mirror / "metadata" / "release-assets-manifest.json",
        work / "mirror" / "scripts" / "run-all.sh",
    ]
    missing_files = [str(p.relative_to(work)) for p in required if not p.exists()]
    if missing_files:
        errors.append(f"missing required files: {missing_files}")
    checks["required_files"] = {"missing": missing_files, "checked": [str(p.relative_to(work)) for p in required]}

    status = "failed" if errors else ("completed_with_warnings" if warnings else "completed")
    report = {
        "status": status,
        "generated_at": now(),
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
    }
    (report_dir / f"validation-{stamp}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (report_dir / "validation-latest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    md = [
        "# 镜像完整性校验",
        "",
        f"- 状态：**{status}**",
        f"- 生成时间：{report['generated_at']}",
        f"- 目标仓库：https://github.com/{args.target}",
        "",
        "## Git 引用",
        f"- 本地预期引用（含 PR 映射和归档标签）：{checks['git']['local_expected_refs']}",
        f"- 远端 heads/tags：{checks['git']['remote_heads_tags']}",
        f"- PR 分支：{checks['git']['pr_heads']}；PR 合并引用：{checks['git']['pr_merge_refs']}",
        "",
        "## 协作记录",
        f"- Issue：{stats.get('issues', 0)}；PR：{stats.get('pulls', 0)}",
        f"- 元数据失败：{stats.get('failures', 0)}",
        "",
        "## 附件",
        f"- 去重 URL：{len(unique)}；成功：{ok}；失败：{len(failed)}",
        "",
        "## 源码归档",
    ]
    for item in source_info:
        md.append(f"- `{item['name']}` ({item['bytes']} bytes) `{item['sha256']}`")
    if not source_info:
        md.append("- 未生成源码归档")
    if errors:
        md += ["", "## 错误", *[f"- {x}" for x in errors]]
    if warnings:
        md += ["", "## 警告", *[f"- {x}" for x in warnings]]
    (report_dir / "VALIDATION.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
