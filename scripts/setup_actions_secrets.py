#!/usr/bin/env python3
"""一键配置 wxread2 在 GitHub Actions 上需要的两条 secret（Gist 方案）。

适用于**公开仓库**：cookie 不能提交到分支上，只能存到私有的 Gist。

它会做三件事：
  1. 检查 token 是否具备 gist 权限
  2. 建一个 secret gist 用来存放 cookies.json，拿到 GH_GIST_ID
  3. 把 GH_GIST_ID / GH_GIST_TOKEN 加密后写进仓库的 Actions secrets

用法：
    pip install requests pynacl
    python scripts/setup_actions_secrets.py

token 获取顺序：--token 参数 > 环境变量 GITHUB_TOKEN > 系统凭据管理器 > 交互式输入。
交互式输入不会回显，也不会进 shell history。

注意：GitHub 没有创建 PAT 的接口，token 本身必须你手动生成一次：
    https://github.com/settings/tokens/new?scopes=gist&description=wxread2-gist
"""
from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import subprocess
import sys

import requests

API = "https://api.github.com"
GIST_FILENAME = "wxread_cookies.json"
DEFAULT_REPO = "huanli1997/wxread2"
PAT_URL = "https://github.com/settings/tokens/new?scopes=gist&description=wxread2-gist"

REQUIRED_SCOPES = ("gist", "repo")


def die(message: str) -> None:
    print(f"\n[×] {message}\n", file=sys.stderr)
    sys.exit(1)


def ok(message: str) -> None:
    print(f"[✓] {message}")


# ---------- token ----------


def token_from_credential_manager() -> str:
    """从 git 凭据管理器里捞已存的 github token（有就用，省一次粘贴）。"""
    try:
        proc = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True,
            text=True,
            timeout=15,
            env={**os.environ, "GCM_INTERACTIVE": "never"},
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in proc.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    return ""


def resolve_token(cli_token: str) -> str:
    token = cli_token or os.getenv("GITHUB_TOKEN", "")
    if token:
        return token.strip()

    cached = token_from_credential_manager()
    if cached:
        print(f"[i] 从系统凭据管理器读到 token（{cached[:4]}***，长度 {len(cached)}）")
        return cached

    print("[i] 没找到可用的 token，请输入（不回显）：")
    return getpass.getpass("    GITHUB_TOKEN: ").strip()


def check_token(token: str) -> tuple[str, set[str]]:
    """返回登录名和 scope 集合。"""
    resp = requests.get(
        f"{API}/user",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        timeout=20,
    )
    if resp.status_code == 401:
        die("token 无效或已过期，请重新生成。")
    resp.raise_for_status()

    scopes = {
        s.strip()
        for s in resp.headers.get("x-oauth-scopes", "").split(",")
        if s.strip()
    }
    return resp.json()["login"], scopes


# ---------- gist ----------


def create_gist(token: str) -> str:
    resp = requests.post(
        f"{API}/gists",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        json={
            "description": "wxread2 登录态存储（勿分享链接）",
            "public": False,
            "files": {GIST_FILENAME: {"content": json.dumps({"cookies": {}})}},
        },
        timeout=20,
    )
    if resp.status_code == 403:
        die("创建 Gist 被拒绝，token 可能缺少 gist 权限。")
    resp.raise_for_status()
    gist = resp.json()
    ok(f"已创建 secret gist：{gist['html_url']}")
    print("    ⚠ 这个链接等同于你的登录凭证，不要外发、不要截图")
    return gist["id"]


# ---------- secrets ----------


def put_secret(token: str, repo: str, name: str, value: str) -> None:
    from nacl import encoding, public

    resp = requests.get(
        f"{API}/repos/{repo}/actions/secrets/public-key",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        timeout=20,
    )
    if resp.status_code == 404:
        die(f"仓库 {repo} 不存在，或 token 无权访问。")
    resp.raise_for_status()
    key_info = resp.json()

    sealed = public.SealedBox(
        public.PublicKey(key_info["key"].encode(), encoding.Base64Encoder())
    ).encrypt(value.encode())
    encrypted_value = base64.b64encode(sealed).decode()

    resp = requests.put(
        f"{API}/repos/{repo}/actions/secrets/{name}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        json={"encrypted_value": encrypted_value, "key_id": key_info["key_id"]},
        timeout=20,
    )
    if resp.status_code not in (201, 204):
        die(f"写入 secret {name} 失败：HTTP {resp.status_code} {resp.text[:200]}")
    ok(f"已写入 secret：{name}")


def list_secrets(token: str, repo: str) -> list[str]:
    resp = requests.get(
        f"{API}/repos/{repo}/actions/secrets",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        timeout=20,
    )
    if resp.status_code != 200:
        return []
    return [s["name"] for s in resp.json().get("secrets", [])]


# ---------- main ----------


def detect_repo(explicit: str) -> str:
    if explicit:
        return explicit
    try:
        out = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return DEFAULT_REPO

    if "github.com" in out:
        tail = out.split("github.com")[-1].lstrip(":/")
        if tail.endswith(".git"):
            tail = tail[:-4]
        if tail.count("/") == 1:
            return tail
    return DEFAULT_REPO


def main() -> int:
    parser = argparse.ArgumentParser(description="配置 wxread2 的 Actions secrets（Gist 方案）")
    parser.add_argument("--repo", default="", help=f"owner/name，默认自动识别，兜底 {DEFAULT_REPO}")
    parser.add_argument("--token", default="", help="GitHub PAT（需 gist + repo 权限）")
    parser.add_argument("--gist-id", default="", help="复用已有 gist，不传则新建")
    args = parser.parse_args()

    try:
        import nacl  # noqa: F401
    except ImportError:
        die("缺少 pynacl，先执行：pip install requests pynacl")

    repo = detect_repo(args.repo)
    print(f"[i] 目标仓库：{repo}")

    token = resolve_token(args.token)
    if not token:
        die("没有拿到 token。")

    login, scopes = check_token(token)
    print(f"[i] 已登录：{login}，权限：{', '.join(sorted(scopes)) or '无'}")

    missing = [s for s in REQUIRED_SCOPES if s not in scopes]
    if "gist" in missing:
        die(
            "这个 token 没有 gist 权限，无法创建 / 读写 Gist。\n"
            f"    请打开下面链接，只勾 gist，生成后重新运行本脚本：\n    {PAT_URL}"
        )
    if "repo" in missing:
        die("这个 token 没有 repo 权限，无法写入仓库 secret。")

    gist_id = args.gist_id or create_gist(token)
    ok(f"GH_GIST_ID = {gist_id}")

    put_secret(token, repo, "GH_GIST_ID", gist_id)
    put_secret(token, repo, "GH_GIST_TOKEN", token)

    names = list_secrets(token, repo)
    print(f"\n[i] 当前仓库已有的 secrets：{', '.join(sorted(names)) or '（读取失败）'}")

    print(
        "\n下一步：\n"
        "  1. 打开 Actions 页面，手动跑一次 wxread\n"
        f"     https://github.com/{repo}/actions/workflows/deploy.yml\n"
        "  2. 跑完回 Gist 看内容，应从 {\"cookies\": {}} 变成带 wr_skey / wr_rt 的 json\n"
        "  3. 别忘了补 WXREAD_CURL_BASH 这个 secret（抓包的 curl）\n"
        "  4. 最后配 cron-job.org 这个外部定时器——GitHub 自己的 schedule 不可靠，\n"
        "     只靠它会出现整天空缺，详见 README 的「触发」一节\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
