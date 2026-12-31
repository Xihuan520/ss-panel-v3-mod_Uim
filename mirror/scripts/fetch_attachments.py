#!/usr/bin/env python3
"""抓取 Issue/PR、Release、Markdown 与源码文档中的附件和外链文件。

设计原则：
- 只下载可识别的图片/视频/压缩包/文档/数据库等附件，不抓取普通网页；
- 同名 URL 已成功时跳过，失败响应保存到 errors/ 作为证据；
- 输出 JSONL 清单和汇总，重复运行不删除既有文件。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

URL_RE = re.compile(r"https?://[^\s\"'<>]+")
MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
KNOWN_HOSTS = {
    "user-images.githubusercontent.com",
    "githubusercontent.com",
    "objects.githubusercontent.com",
    "private-user-images.githubusercontent.com",
    "camo.githubusercontent.com",
    "raw.githubusercontent.com",
    "github.com",
}
ATTACH_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".avif",
    ".mp4", ".mov", ".webm", ".m4v", ".avi", ".mkv", ".mp3", ".wav", ".m4a",
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".jar", ".apk", ".aab",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".txt", ".md",
    ".json", ".xml", ".yaml", ".yml", ".sql", ".db", ".sqlite", ".sqlite3", ".jsonl",
    ".deb", ".rpm", ".exe", ".msi", ".dmg", ".pkg", ".iso", ".log", ".dump",
}
TEXT_EXT = {".json", ".md", ".txt", ".yml", ".yaml", ".csv", ".sql", ".php", ".js", ".vue", ".html", ".css"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def clean_url(u: str) -> str:
    u = u.strip().rstrip(".,;:!?")
    # 去掉 Markdown 链接中未配对的右括号。
    while u.endswith(")") and u.count("(") < u.count(")"):
        u = u[:-1]
    return u


def extension_for(url: str, content_type: str | None) -> str:
    path = urlparse(url).path
    ext = Path(path).suffix.lower()
    if ext and len(ext) <= 12:
        return ext
    if content_type:
        ct = content_type.split(";", 1)[0].strip().lower()
        guessed = mimetypes.guess_extension(ct)
        if guessed:
            return guessed
    return ".bin"


def is_attachment(url: str, markdown_image: bool) -> bool:
    try:
        p = urlparse(url)
    except ValueError:
        return False
    if p.scheme not in {"http", "https"} or not p.netloc:
        return False
    host = p.netloc.lower()
    path = p.path.lower()
    if markdown_image:
        return True
    if host in KNOWN_HOSTS:
        if host == "github.com":
            if any(x in path for x in ("/assets/", "/user-attachments/", "/releases/download/", "/attachments/")):
                return True
            # GitHub 源码文件不按附件下载；源码已由 Git bundle/源码包完整保留。
            if "/blob/" in path or "/raw/" in path:
                return False
        else:
            return True
    ext = Path(path).suffix.lower()
    return ext in ATTACH_EXT


def load_existing_standard_manifest(attach_dir: Path) -> dict[str, dict]:
    result: dict[str, dict] = {}
    path = attach_dir / "manifest.jsonl"
    if not path.exists():
        return result
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
            if rec.get("ok") and rec.get("url"):
                result[rec["url"]] = rec
        except Exception:
            pass
    return result


def discover(root: Path, work: Path) -> dict[str, dict]:
    urls: dict[str, dict] = {}

    def add(url: str, source: str, image: bool = False) -> None:
        url = clean_url(url)
        if not url.startswith("http"):
            return
        if not is_attachment(url, image):
            return
        item = urls.setdefault(url, {"url": url, "sources": set(), "markdown_image": False})
        item["sources"].add(source)
        item["markdown_image"] = item["markdown_image"] or image

    # 1) 所有结构化 Issue/PR/Release 元数据。
    for jf in root.rglob("*.json"):
        try:
            text = jf.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        rel = str(jf.relative_to(work))
        for m in MD_IMAGE_RE.finditer(text):
            add(m.group(1).split()[0], rel, True)
        for m in URL_RE.finditer(text):
            add(m.group(0), rel)

    # 2) 源码和文档中的 Markdown/HTML 附件链接。
    git_dir = work / ".git"
    for f in work.rglob("*"):
        if not f.is_file() or git_dir in f.parents:
            continue
        if f.suffix.lower() not in TEXT_EXT and f.suffix.lower() not in ATTACH_EXT:
            continue
        try:
            if f.stat().st_size > 8 * 1024 * 1024:
                continue
            text = f.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        rel = str(f.relative_to(work))
        for m in MD_IMAGE_RE.finditer(text):
            add(m.group(1).split()[0], rel, True)
        for m in URL_RE.finditer(text):
            add(m.group(0), rel)

    for item in urls.values():
        item["sources"] = sorted(item["sources"])
    return urls


def fetch_one(item: dict, attach_dir: Path, errors_dir: Path, standard: dict) -> dict:
    url = item["url"]
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    sources = item["sources"]

    old = standard.get(url)
    if old and old.get("file"):
        fp = attach_dir / old["file"]
        if fp.exists() and fp.stat().st_size > 0:
            return {
                "url": url, "sources": sources, "file": fp.name, "ok": True,
                "status": "cached-standard", "bytes": fp.stat().st_size,
                "sha256": sha256_file(fp), "fetched_at": now(),
            }

    ext = Path(urlparse(url).path).suffix.lower() or ".bin"
    fp = attach_dir / f"{digest}{ext}"
    if fp.exists() and fp.stat().st_size > 0:
        return {
            "url": url, "sources": sources, "file": fp.name, "ok": True,
            "status": "cached", "bytes": fp.stat().st_size,
            "sha256": sha256_file(fp), "fetched_at": now(),
        }

    last_error = ""
    for attempt in range(4):
        try:
            with requests.get(
                url,
                headers={"User-Agent": "Xihuan520-Mirror-Attachment-Archiver/1.0"},
                stream=True,
                timeout=(20, 180),
                allow_redirects=True,
            ) as r:
                if r.status_code in {429, 500, 502, 503, 504}:
                    last_error = f"HTTP {r.status_code}"
                    time.sleep(2 + attempt * 3)
                    continue
                if r.status_code >= 400:
                    last_error = f"HTTP {r.status_code}"
                    body = r.content[:200_000]
                    ef = errors_dir / f"{digest}.error"
                    ef.write_bytes(body)
                    return {
                        "url": url, "sources": sources, "file": ef.name, "ok": False,
                        "status": r.status_code, "content_type": r.headers.get("content-type"),
                        "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                        "error": last_error, "fetched_at": now(),
                    }
                ctype = r.headers.get("content-type", "")
                if not ext or ext == ".bin":
                    ext = extension_for(url, ctype)
                    fp = attach_dir / f"{digest}{ext}"
                expected = r.headers.get("content-length")
                if expected and int(expected) > 5 * 1024 * 1024 * 1024:
                    raise RuntimeError(f"refuse file >5GiB: {expected}")
                tmp = fp.with_suffix(fp.suffix + ".part")
                size = 0
                with tmp.open("wb") as out:
                    for chunk in r.iter_content(1024 * 1024):
                        if not chunk:
                            continue
                        out.write(chunk)
                        size += len(chunk)
                tmp.replace(fp)
                return {
                    "url": url, "sources": sources, "file": fp.name, "ok": True,
                    "status": r.status_code, "content_type": ctype, "bytes": size,
                    "sha256": sha256_file(fp), "fetched_at": now(),
                }
        except Exception as e:  # noqa: BLE001
            last_error = f"{type(e).__name__}: {e}"[:300]
            time.sleep(1 + attempt * 2)

    ef = errors_dir / f"{digest}.error"
    ef.write_text(last_error, encoding="utf-8")
    return {
        "url": url, "sources": sources, "file": ef.name, "ok": False,
        "status": "network-error", "bytes": ef.stat().st_size if ef.exists() else 0,
        "error": last_error, "fetched_at": now(),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()

    run = Path(args.dir)
    work = run / "work"
    root = work / "mirror"
    attach = root / "attachments"
    errors = attach / "errors"
    attach.mkdir(parents=True, exist_ok=True)
    errors.mkdir(parents=True, exist_ok=True)

    urls = discover(root, work)
    standard = load_existing_standard_manifest(attach)
    todo = [x for x in urls.values() if x["url"] not in standard]
    print(f"attachment candidates={len(urls)}; standard cached={len(urls)-len(todo)}; fetching={len(todo)}")

    records = []
    manifest = attach / "extra-manifest.jsonl"
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(fetch_one, item, attach, errors, standard) for item in todo]
        for i, fut in enumerate(as_completed(futs), 1):
            rec = fut.result()
            records.append(rec)
            with manifest.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if i % 20 == 0:
                print(f"  {i}/{len(todo)}")

    ok = sum(bool(x.get("ok")) for x in records)
    failed = [x for x in records if not x.get("ok")]
    summary = {
        "generated_at": now(),
        "candidates": len(urls),
        "newly_fetched": len(records),
        "ok": ok,
        "failed": len(failed),
        "standard_cached": len(urls) - len(todo),
        "failed_urls": [{"url": x["url"], "error": x.get("error"), "sources": x.get("sources")} for x in failed],
    }
    (attach / "extra-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
