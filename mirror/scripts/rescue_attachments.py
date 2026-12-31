#!/usr/bin/env python3
"""对附件抓取失败项做最后补救：

1. GitHub contents API 链接按 ref/path 从本地 Git 历史导出；
2. 普通外链尝试 HTTPS 升级和 Internet Archive 最近快照；
3. 所有结果写入 rescue 清单，不覆盖首次抓取文件。
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse, parse_qs

import requests


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ext_for(url: str, ctype: str | None) -> str:
    ext = Path(urlparse(url).path).suffix.lower()
    if ext and len(ext) <= 12:
        return ext
    if ctype:
        ct = ctype.split(";", 1)[0]
        guessed = {
            "application/json": ".json",
            "text/javascript": ".js",
            "application/javascript": ".js",
            "text/html": ".html",
            "text/xml": ".xml",
            "application/xml": ".xml",
            "application/pdf": ".pdf",
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/gif": ".gif",
            "image/svg+xml": ".svg",
        }.get(ct)
        if guessed:
            return guessed
    return ".bin"


def save_bytes(dst: Path, data: bytes) -> dict:
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    return {"bytes": len(data), "sha256": sha256_file(dst)}


def git_export(bare: Path, ref: str, path: str, out: Path) -> dict:
    p = subprocess.run(
        ["git", "--git-dir", str(bare), "show", f"{ref}:{path}"],
        capture_output=True,
        timeout=120,
    )
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "ignore")[:300])
    return save_bytes(out, p.stdout)


def download(url: str, out: Path, session: requests.Session) -> dict:
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept": "*/*",
    }
    with session.get(url, headers=headers, timeout=(20, 180), allow_redirects=True) as r:
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}")
        ext = ext_for(r.url, r.headers.get("content-type"))
        if out.suffix != ext:
            out = out.with_suffix(ext)
        info = save_bytes(out, r.content)
        info.update(final_url=r.url, status=r.status_code,
                   content_type=r.headers.get("content-type"), ext=ext)
        return info


def wayback(url: str, session: requests.Session) -> dict | None:
    api = "https://archive.org/wayback/available"
    r = session.get(api, params={"url": url}, timeout=60)
    if r.status_code != 200:
        return None
    data = r.json()
    snap = data.get("archived_snapshots", {}).get("closest")
    if not snap or not snap.get("available") or not snap.get("url"):
        return None
    return {
        "snapshot_url": snap["url"],
        "timestamp": snap.get("timestamp"),
        "status": snap.get("status"),
    }


def main() -> int:
    run = Path("/home/user/ss-panel-uim-mirror-20270101")
    bare = run / "bare"
    attach = run / "work" / "mirror" / "attachments"
    rescue = attach / "rescue"
    files_dir = rescue / "files"
    git_dir = rescue / "git-contents"
    files_dir.mkdir(parents=True, exist_ok=True)
    git_dir.mkdir(parents=True, exist_ok=True)

    summary = json.loads((attach / "extra-summary.json").read_text(encoding="utf-8"))
    failed = summary.get("failed_urls", [])
    records = []
    session = requests.Session()

    for item in failed:
        url = item["url"]
        digest = hashlib.sha256(url.encode()).hexdigest()[:16]
        rec = {
            "original_url": url,
            "sources": item.get("sources", []),
            "attempted_at": now(),
            "ok": False,
            "attempts": [],
        }
        parsed = urlparse(url)

        # GitHub contents API：从本地 Git 历史导出对应文件。
        if parsed.hostname == "api.github.com" and "/contents/" in parsed.path:
            m = re.search(r"/contents/(.+)$", parsed.path)
            ref = parse_qs(parsed.query).get("ref", [None])[0]
            if m and ref:
                path = unquote(m.group(1)).strip("/")
                safe_path = path.replace("/", "__")
                out = git_dir / ref[:12] / safe_path
                try:
                    info = git_export(bare, ref, path, out)
                    rec.update(ok=True, method="git-history", file=str(out.relative_to(attach)), **info)
                except Exception as e:  # noqa: BLE001
                    rec["attempts"].append({"method": "git-history", "error": str(e)[:300]})
            else:
                rec["attempts"].append({"method": "git-history", "error": "missing ref/path"})
            records.append(rec)
            continue

        # 普通外链：先试 HTTPS 升级，再试 Wayback。
        candidates = []
        if url.startswith("http://"):
            candidates.append(("https-upgrade", "https://" + url[7:]))
        candidates.append(("original-browser", url))

        for method, candidate in candidates:
            out = files_dir / f"{digest}.bin"
            try:
                info = download(candidate, out, session)
                rec.update(ok=True, method=method, file=str(Path(info["final_url"]).name and out.relative_to(attach)), **{k: v for k, v in info.items() if k not in ("ext",)})
                rec["file"] = str(out.relative_to(attach))
                rec["attempts"].append({"method": method, "ok": True, "status": info.get("status")})
                break
            except Exception as e:  # noqa: BLE001
                rec["attempts"].append({"method": method, "error": str(e)[:300]})

        if not rec["ok"]:
            try:
                snap = wayback(url, session)
                if snap:
                    out = files_dir / f"{digest}-wayback.bin"
                    info = download(snap["snapshot_url"], out, session)
                    rec.update(
                        ok=True,
                        method="wayback",
                        file=str(out.relative_to(attach)),
                        wayback=snap,
                        **{k: v for k, v in info.items() if k not in ("ext",)},
                    )
                    rec["attempts"].append({"method": "wayback", "ok": True, **snap})
                else:
                    rec["attempts"].append({"method": "wayback", "ok": False, "error": "no snapshot"})
            except Exception as e:  # noqa: BLE001
                rec["attempts"].append({"method": "wayback", "error": str(e)[:300]})

        records.append(rec)
        print(("OK " if rec["ok"] else "MISS") + f" {url[:120]}")

    (rescue / "rescue-manifest.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in records) + "\n",
        encoding="utf-8",
    )
    ok = sum(x["ok"] for x in records)
    report = {
        "generated_at": now(),
        "original_failed": len(failed),
        "rescued": ok,
        "still_unavailable": len(records) - ok,
        "unavailable": [
            {"url": x["original_url"], "sources": x["sources"], "attempts": x["attempts"]}
            for x in records if not x["ok"]
        ],
    }
    (rescue / "rescue-summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
