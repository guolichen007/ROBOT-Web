#!/usr/bin/env python3
"""REPAIR-SIMULATION-R1 证据封装（Phase 8）：脱敏扫描 + SHA256SUMS + 交付清单。

只读处理 artifacts/REPAIR-SIMULATION-R1/（不改原证据），产出：
  - checksums/SHA256SUMS（全部证据文件）
  - logs/secret-scan-report.txt（JWT/Bearer/Cookie/password/ticket/私钥模式命中清单）
  - logs/delivery-manifest.txt（交付文件清单）

用法：python scripts/r1_build_evidence.py [artifact_dir]
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

SECRET_PATTERNS = {
    "JWT": re.compile(rb"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "BEARER": re.compile(rb"(?i)bearer[\s:=]+[A-Za-z0-9._~+/\-]{20,}"),
    "AUTHORIZATION_HEADER": re.compile(rb"(?i)authorization[\s:=]+[A-Za-z0-9._~+/\-]{20,}"),
    "SET_COOKIE": re.compile(rb"(?i)set-cookie[\s:]+[^\r\n]{8,}"),
    "PASSWORD": re.compile(rb"(?i)(password|passwd|pwd)\s*[:=]\s*['\"]?[^\s'\",}]{6,}"),
    "PRIVATE_KEY": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "MEDIA_TICKET": re.compile(rb"(?i)(ticket|playback_url)[\s:=]+['\"]?[A-Za-z0-9._~+/\-]{16,}"),
    # 测试专用口令（本地模拟值）允许出现，但必须显式登记于白名单：
    "ALLOWED_TEST_PASSWORD": re.compile(
        rb"TestOnly-ChangeMe-2026!|Firebot-E2E-Changed-2026!|Firebot-CI-Only-2026!|"
        rb"Firebot-Dev-2026!|local-sim-only-not-a-real-credential|"
        rb"test-media-publisher-token-2026|test-jwt-secret-at-least-32-bytes-long"
    ),
}

SKIP_DIRS = {"node_modules", ".git", "test-results", "playwright-report", "checksums"}
TEXT_SUFFIXES = {".log", ".txt", ".md", ".json", ".diff", ".yaml", ".yml", ".html", ".ps1", ".py"}


def scan_file(path: Path) -> list[str]:
    hits: list[str] = []
    try:
        data = path.read_bytes()
    except OSError:
        return hits
    if len(data) > 4 * 1024 * 1024:
        return hits  # 大文件不进文本扫描（交付包不含二进制大对象）
    for name, pattern in SECRET_PATTERNS.items():
        if name == "ALLOWED_TEST_PASSWORD":
            continue
        for match in pattern.finditer(data):
            context = data[max(0, match.start() - 20):match.end() + 20].decode("utf-8", "replace")
            hits.append(f"{name}: ...{context}...")
    return hits


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:  # noqa: BLE001
        pass
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        __file__
    ).resolve().parents[1] / "artifacts" / "REPAIR-SIMULATION-R1"
    checksums_dir = root / "checksums"
    logs_dir = root / "logs"
    checksums_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in root.rglob("*") if p.is_file())
    files = [p for p in files if not any(part in SKIP_DIRS for part in p.parts)]
    allowed = SECRET_PATTERNS["ALLOWED_TEST_PASSWORD"]

    def _allowed_overlap(data: bytes, start: int, end: int) -> bool:
        for match in allowed.finditer(data):
            if match.start() < end and match.end() > start:
                return True
        return False

    scan_report: list[str] = []
    manifest: list[str] = []
    checksums: list[str] = []
    for path in files:
        relative = path.relative_to(root).as_posix()
        if path.suffix.lower() in TEXT_SUFFIXES:
            data = path.read_bytes()
            for name, pattern in SECRET_PATTERNS.items():
                if name == "ALLOWED_TEST_PASSWORD":
                    continue
                for match in pattern.finditer(data):
                    if _allowed_overlap(data, match.start(), match.end()):
                        continue  # 已登记的测试专用口令（本地模拟值）不算凭据泄漏
                    context = data[max(0, match.start() - 20):match.end() + 20].decode(
                        "utf-8", "replace"
                    )
                    scan_report.append(f"{relative}: {name}: ...{context}...")
        manifest.append(f"{relative}\t{path.stat().st_size}")
        checksums.append(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {relative}"
        )

    (logs_dir / "secret-scan-report.txt").write_text(
        "\n".join(scan_report) or "NO_SECRET_HITS\n", encoding="utf-8"
    )
    (logs_dir / "delivery-manifest.txt").write_text(
        "\n".join(manifest) + "\n", encoding="utf-8"
    )
    (checksums_dir / "SHA256SUMS").write_text(
        "\n".join(checksums) + "\n", encoding="utf-8"
    )
    print(f"files={len(files)} secret_hits={len(scan_report)} checksums={len(checksums)}")
    for line in scan_report[:20]:
        print("HIT:", line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
