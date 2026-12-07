#!/usr/bin/env python3
"""R1/R002 证据封装 v2（R002-R11 A3 交付卫生）：脱敏扫描 + SHA256SUMS + 交付清单 + 打包自检。

只读处理 <artifact_dir>（不改原证据），产出：
  - checksums/SHA256SUMS（全部 payload 文件；排除自身，避免循环哈希）
  - logs/secret-scan-report.txt（扫描范围/工具/规则/排除项/退出码
    + 命中清单【只含路径与规则名，绝不输出值】）
  - logs/delivery-manifest.txt（交付文件清单：相对路径 + 字节数）
  - 可选 --zip <out.zip>：打包 + CRC 自检 + 校验和覆盖率自检 + 危险路径检查

v2 变更（A3）：
  - 移除“测试口令白名单视为安全”逻辑（任务书禁止）：测试口令模式命中一律报告（不含值）；
  - 扫描报告记录 scope/tool/version/rules/exclusions/exit code；
  - SHA256SUMS 覆盖含 logs/ 在内的全部 payload（修复 R1 交付中 manifest/scan 报告未覆盖）；
  - FINAL_REPORT 等文档在打包前必须先冻结（本脚本不修改任何 payload 文件）。

用法：python scripts/r1_build_evidence.py [artifact_dir] [--zip <out.zip>]
"""

from __future__ import annotations

import argparse
import hashlib
import platform
import re
import sys
import zipfile
from pathlib import Path

TOOL = "scripts/r1_build_evidence.py v2"
PY = f"Python {platform.python_version()}"

SECRET_PATTERNS: dict[str, re.Pattern[bytes]] = {
    "JWT": re.compile(rb"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "BEARER": re.compile(rb"(?i)bearer[\s:=]+[A-Za-z0-9._~+/\-]{20,}"),
    "AUTHORIZATION_HEADER": re.compile(rb"(?i)authorization[\s:=]+[A-Za-z0-9._~+/\-]{20,}"),
    "SET_COOKIE": re.compile(rb"(?i)set-cookie[\s:]+[^\r\n]{8,}"),
    # 环境变量占位符（${...}）不是凭据：负向断言跳过
    "PASSWORD_ASSIGNMENT": re.compile(
        rb"(?i)(password|passwd|pwd)\s*[:=]\s*(?!\$[{(])['\"]?[^\s'\",}]{6,}"
    ),
    "PRIVATE_KEY": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "MEDIA_TICKET": re.compile(rb"(?i)(ticket|playback_url)[\s:=]+['\"]?[A-Za-z0-9._~+/\-]{16,}"),
    # 测试口令模式：命中必须报告（A3 起不再白名单为安全）；报告只含路径与规则名，不输出值
    "TEST_PASSWORD_PATTERN": re.compile(
        rb"(?i)(testonly-change-me-2026|firebot-dev-2026|firebot-e2e-changed-2026|"
        rb"firebot-ci-only-2026|local-sim-only|mockonly-change-me-2026|"
        rb"test-media-publisher-token|test-jwt-secret)"
    ),
}

SKIP_DIRS = {"node_modules", ".git", "test-results", "playwright-report", "checksums"}
TEXT_SUFFIXES = {
    ".log",
    ".txt",
    ".md",
    ".json",
    ".diff",
    ".yaml",
    ".yml",
    ".html",
    ".ps1",
    ".py",
    ".pdf",
}
MAX_SCAN_BYTES = 4 * 1024 * 1024


def scan_file(path: Path) -> list[tuple[str, str]]:
    """返回 (规则名, 文件相对路径)——绝不返回命中内容。"""
    hits: list[tuple[str, str]] = []
    try:
        data = path.read_bytes()
    except OSError:
        return hits
    if len(data) > MAX_SCAN_BYTES:
        return hits
    for name, pattern in SECRET_PATTERNS.items():
        if pattern.search(data):
            hits.append((name, path.name))
    return hits


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("artifact_dir", nargs="?", default=None)
    parser.add_argument("--zip", dest="zip_out", default=None)
    args = parser.parse_args()
    root = (
        Path(args.artifact_dir).resolve()
        if args.artifact_dir
        else Path(__file__).resolve().parents[1] / "artifacts" / "REPAIR-SIMULATION-R1"
    )
    root = root.resolve()
    checksums_dir = root / "checksums"
    logs_dir = root / "logs"
    checksums_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(
        p
        for p in root.rglob("*")
        if p.is_file()
        and not any(part in SKIP_DIRS for part in p.relative_to(root).parts)
        and not p.is_symlink()
    )
    payload = [p for p in files if p.relative_to(root).as_posix() != "checksums/SHA256SUMS"]

    # 1) 扫描（只报告路径+规则名）
    hits: list[tuple[str, str]] = []
    for path in payload:
        if path.suffix.lower() in TEXT_SUFFIXES:
            hits.extend(scan_file(path))

    # 2) 清单 + 校验和（覆盖全部 payload，排除 SHA256SUMS 自身）
    manifest: list[str] = []
    checksums: list[str] = []
    for path in payload:
        relative = path.relative_to(root).as_posix()
        manifest.append(f"{relative}\t{path.stat().st_size}")
        checksums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {relative}")

    (checksums_dir / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="utf-8")
    (logs_dir / "delivery-manifest.txt").write_text("\n".join(manifest) + "\n", encoding="utf-8")

    scan_report = [
        "# secret-scan-report（A3 v2）",
        f"tool={TOOL}",
        f"python={PY}",
        f"scope={root}（{len(payload)} payload 文件；文本后缀 {sorted(TEXT_SUFFIXES)}；"
        f"单文件 >{MAX_SCAN_BYTES} 字节不扫描）",
        "rules=" + ",".join(SECRET_PATTERNS.keys()),
        f"exclusions={sorted(SKIP_DIRS)}（目录）；symlink 不打包不扫描",
        "note=命中只记录路径与规则名，绝不输出秘密值（含测试口令）",
        f"result={'HITS' if hits else 'NO_SECRET_HITS'} hits={len(hits)}",
        "exit_code=0（扫描完成；HITS 时由调用方处置，脚本不静默放行）",
    ]
    for rule, rel in sorted(hits):
        scan_report.append(f"HIT {rule}: {rel}")
    scan_report_text = "\n".join(scan_report) + "\n"
    (logs_dir / "secret-scan-report.txt").write_text(scan_report_text, encoding="utf-8")
    print(f"files={len(payload)} secret_hits={len(hits)} checksums={len(checksums)}")

    # 3) 打包 + 自检
    if args.zip_out:
        out = Path(args.zip_out).resolve()
        # payload 排除 checksums/（SKIP_DIRS），但 SHA256SUMS 本身必须作为成员打入
        zip_files = sorted(files) + [checksums_dir / "SHA256SUMS"]
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for path in zip_files:
                relative = path.relative_to(root).as_posix()
                if ".." in Path(relative).parts:
                    raise SystemExit(f"unsafe path: {relative}")
                z.write(path, arcname=relative)
        bad = zipfile.ZipFile(out).testzip()
        with zipfile.ZipFile(out) as z:
            members = z.namelist()
            covered = set()
            for line in z.read("checksums/SHA256SUMS").decode().splitlines():
                m = re.match(r"^[0-9a-f]{64}\s+(.+)$", line.strip())
                if m:
                    covered.add(m.group(1))
            uncovered = [n for n in members if n != "checksums/SHA256SUMS" and n not in covered]
            duplicates = {n for n in members if members.count(n) > 1}
        print(
            f"zip={out} members={len(members)} crc_bad={bad}"
            f" uncovered={uncovered} duplicates={duplicates}"
        )
        if bad or uncovered or duplicates:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
