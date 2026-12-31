#!/usr/bin/env python3
"""补齐 GitHub 仓库级附加元数据和 PR 时间线。

只写入归档目录；重复执行采用原子覆盖同名 JSON，不删除历史文件。
无法访问的资源记录到 failures.jsonl，便于断点续跑和审计。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class GitHub:
    def __init__(self, owner_repo: str):
        self.owner_repo = owner_repo
        self.token = ""

    def _run(self, args: list[str], timeout: int = 240) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["gh", *args],
            text=True,
            capture_output=True,
            timeout=timeout,
        )

    def json(self, path: str, accept: str | None = None) -> Any:
        args = ["api", path]
        if accept:
            args += ["-H", f"Accept: {accept}"]
        cp = self._run(args)
        if cp.returncode != 0:
            raise RuntimeError((cp.stderr or cp.stdout or "gh api failed")[:500])
        return json.loads(cp.stdout) if cp.stdout.strip() else None

    def paged(self, path: str) -> list[Any]:
        sep = "&" if "?" in path else "?"
        page = 1
        out: list[Any] = []
        while True:
            cp = self._run(["api", f"{path}{sep}per_page=100&page={page}"])
            if cp.returncode != 0:
                err = (cp.stderr or cp.stdout or "")
                if "422" in err or "pagination is limited" in err:
                    raise RuntimeError("pagination limited: " + err[:300])
                raise RuntimeError(err[:500])
            chunk = json.loads(cp.stdout or "[]")
            if not isinstance(chunk, list):
                raise RuntimeError(f"expected list, got {type(chunk).__name__}")
            if not chunk:
                break
            out.extend(chunk)
            if len(chunk) < 100:
                break
            page += 1
            if page > 200:
                break
        return out

    def token_value(self) -> str:
        if self.token:
            return self.token
        cp = self._run(["auth", "token"])
        if cp.returncode != 0:
            raise RuntimeError("cannot read gh token")
        self.token = cp.stdout.strip()
        return self.token

    def download(self, url: str, dst: Path) -> None:
        import requests

        dst.parent.mkdir(parents=True, exist_ok=True)
        headers = {"Authorization": f"Bearer {self.token_value()}"}
        with requests.get(url, headers=headers, stream=True, timeout=(20, 300)) as r:
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}")
            tmp = dst.with_suffix(dst.suffix + ".part")
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1024 * 1024):
                    if chunk:
                        f.write(chunk)
            tmp.replace(dst)


def save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--up", required=True, help="owner/repo")
    ap.add_argument("--dir", required=True, help="mirror run directory")
    args = ap.parse_args()

    root = Path(args.dir) / "work" / "mirror"
    meta = root / "metadata"
    timeline_dir = root / "timeline"
    actions_dir = root / "actions"
    logs_dir = actions_dir / "logs"
    for d in (meta, timeline_dir, actions_dir, logs_dir):
        d.mkdir(parents=True, exist_ok=True)

    gh = GitHub(args.up)
    failures: list[dict[str, str]] = []
    summary: dict[str, Any] = {
        "upstream": args.up,
        "generated_at": now_iso(),
        "resources": {},
        "timeline_threads": 0,
        "action_runs": 0,
        "action_logs": 0,
        "failures": 0,
    }

    def record(name: str, exc: Exception) -> None:
        item = {"resource": name, "error": str(exc)[:500], "at": now_iso()}
        failures.append(item)
        with (meta / "extra-failures.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")

    def fetch_list(name: str, path: str, object_key: str | None = None) -> Any:
        try:
            if object_key:
                data = gh.json(path)
                save_json(meta / f"{name}.json", data)
                value = data.get(object_key, []) if isinstance(data, dict) else []
                summary["resources"][name] = len(value) if isinstance(value, list) else data.get("total_count")
                return data
            data = gh.paged(path)
            save_json(meta / f"{name}.json", data)
            summary["resources"][name] = len(data)
            return data
        except Exception as e:  # noqa: BLE001
            record(name, e)
            summary["resources"][name] = f"error: {e}"
            return []

    # 基础引用和完整提交历史。
    fetch_list("branches", f"repos/{args.up}/branches")
    fetch_list("all-commits", f"repos/{args.up}/commits")
    fetch_list("pull-requests-full", f"repos/{args.up}/pulls?state=all")

    # 可选的仓库运维/集成资源；没有权限或资源不存在时只记录，不影响 Git/PR 主数据。
    fetch_list("hooks", f"repos/{args.up}/hooks")
    fetch_list("deployments", f"repos/{args.up}/deployments")
    fetch_list("deploy-keys", f"repos/{args.up}/keys")
    fetch_list("actions-workflows", f"repos/{args.up}/actions/workflows", "workflows")
    fetch_list("actions-runs", f"repos/{args.up}/actions/runs", "workflow_runs")
    fetch_list("repository-traffic-clones", f"repos/{args.up}/traffic/clones")
    fetch_list("repository-traffic-views", f"repos/{args.up}/traffic/views")
    fetch_list("repository-traffic-popular-paths", f"repos/{args.up}/traffic/popular/paths")
    fetch_list("repository-traffic-popular-referrers", f"repos/{args.up}/traffic/popular/referrers")

    # 分支保护可能需要管理员权限；逐个分支尽力归档。
    branches = []
    bp_path = meta / "branches.json"
    if bp_path.exists():
        try:
            branches = json.loads(bp_path.read_text(encoding="utf-8"))
        except Exception:
            branches = []
    protection: dict[str, Any] = {}
    for b in branches:
        name = b.get("name")
        if not name:
            continue
        safe = name.replace("/", "__")
        try:
            protection[name] = gh.json(
                f"repos/{args.up}/branches/{name}/protection",
                accept="application/vnd.github.luke-cage-preview+json",
            )
            save_json(meta / "branch-protection" / f"{safe}.json", protection[name])
        except Exception as e:  # noqa: BLE001
            protection[name] = {"error": str(e)[:300]}
            record(f"branch-protection:{name}", e)
    save_json(meta / "branch-protection-index.json", protection)

    # 每个 Issue/PR 的完整时间线。
    index_path = root / "metadata" / "issues-index.json"
    numbers: list[int] = []
    if index_path.exists():
        try:
            numbers = [int(x["number"]) for x in json.loads(index_path.read_text(encoding="utf-8"))]
        except Exception:
            numbers = []
    if not numbers:
        prs = meta / "pull-requests-full.json"
        if prs.exists():
            numbers = [int(x["number"]) for x in json.loads(prs.read_text(encoding="utf-8"))]

    for n in numbers:
        try:
            data = gh.json(
                f"repos/{args.up}/issues/{n}/timeline",
                accept="application/vnd.github.mockingbird-preview+json",
            )
            save_json(timeline_dir / f"{n:04d}-timeline.json", data)
            summary["timeline_threads"] += 1
        except Exception as e:  # noqa: BLE001
            record(f"timeline#{n}", e)

    # Actions 任务和日志（若仓库实际使用 Actions）。
    runs_path = meta / "actions-runs.json"
    runs: list[dict[str, Any]] = []
    if runs_path.exists():
        try:
            runs = json.loads(runs_path.read_text(encoding="utf-8"))
            # API 包装可能是 {"total_count":..., "workflow_runs":[...]}；fetch_list 已存数组。
            if isinstance(runs, dict):
                runs = runs.get("workflow_runs", [])
        except Exception:
            runs = []

    for run in runs:
        run_id = run.get("id")
        if not run_id:
            continue
        summary["action_runs"] += 1
        try:
            jobs = gh.paged(f"repos/{args.up}/actions/runs/{run_id}/jobs")
            save_json(actions_dir / f"{run_id}-jobs.json", jobs)
        except Exception as e:  # noqa: BLE001
            record(f"actions-jobs#{run_id}", e)

        log_zip = logs_dir / f"{run_id}.zip"
        if log_zip.exists() and log_zip.stat().st_size > 0:
            summary["action_logs"] += 1
            continue
        try:
            gh.download(
                f"https://api.github.com/repos/{args.up}/actions/runs/{run_id}/logs",
                log_zip,
            )
            summary["action_logs"] += 1
        except Exception as e:  # noqa: BLE001
            record(f"actions-logs#{run_id}", e)

    summary["failures"] = len(failures)
    save_json(meta / "extra-metadata-summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
