#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ssh/scripts/remote_common.py - 远程节点操作公共模块

职责：
  1. 提供统一的项目根目录、日志初始化与 .env 加载（复用 scripts/env_helper.py）；
  2. 封装基于 paramiko 的 SSH/SFTP 远程执行能力（含 sudo 口令自动应答）；
  3. 提供 TCP 端口探测等常用小工具。

所有敏感配置统一从项目根目录 .env 读取，禁止在代码中硬编码。
"""

from __future__ import annotations

import logging
import os
import socket
import sys
from pathlib import Path

SSH_SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SSH_SCRIPTS_DIR.parent.parent
SHARED_SCRIPTS_DIR = PROJECT_ROOT / "scripts"

# 复用项目通用脚本目录中的环境引导与日志组件
if str(SHARED_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_SCRIPTS_DIR))

try:
    from env_helper import init_env, setup_logger  # noqa: E402
except ImportError:  # 极端情况下（缺少 .venv）退回最简实现

    def init_env() -> str:
        return str(PROJECT_ROOT / ".env")

    def setup_logger(name: str = "DGX-Ops", level: int = logging.INFO) -> logging.Logger:
        logging.basicConfig(
            level=level,
            format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        return logging.getLogger(name)


import paramiko  # noqa: E402

LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(name)s] %(message)s"


def shlex_quote(text: str) -> str:
    """等价于 shlex.quote，用于拼装远端 bash -lc 命令。"""
    return "'" + text.replace("'", "'\"'\"'") + "'"


class RemoteNode:
    """SSH 远程节点操作封装。"""

    def __init__(
        self,
        host: str,
        user: str,
        password: str = "",
        key_filename: str | None = None,
        port: int = 22,
        timeout: int = 20,
    ) -> None:
        self.host = host
        self.user = user
        self.password = password
        self.key_filename = key_filename
        self.port = port
        self.timeout = timeout
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    def connect(self) -> None:
        self.client.connect(
            hostname=self.host,
            port=self.port,
            username=self.user,
            password=self.password or None,
            key_filename=self.key_filename,
            timeout=self.timeout,
            banner_timeout=self.timeout,
            auth_timeout=self.timeout,
            look_for_keys=False,
            allow_agent=False,
        )
        transport = self.client.get_transport()
        if transport is not None:
            transport.set_keepalive(30)

    def run(self, command: str, sudo: bool = False, timeout: int = 600) -> tuple[int, str, str]:
        """执行远端命令，返回 (退出码, 标准输出, 标准错误)。sudo 时自动应答登录口令。"""
        wrapped = f"bash -lc {shlex_quote(command)}"
        if sudo:
            wrapped = f"sudo -S -p '' {wrapped}"
        stdin, stdout, stderr = self.client.exec_command(wrapped, timeout=timeout)
        if sudo:
            stdin.write(self.password + "\n")
            stdin.flush()
        exit_code = stdout.channel.recv_exit_status()
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        err = "\n".join(line for line in err.splitlines() if "[sudo] password for" not in line).strip()
        return exit_code, out, err

    def upload_text(self, remote_path: str, content: str, mode: int = 0o755) -> str:
        """上传文本文件（脚本/配置），自动转换换行符。"""
        sftp = self.client.open_sftp()
        try:
            parent = os.path.dirname(remote_path)
            if parent:
                self.run(f"mkdir -p {shlex_quote(parent)}")
            with sftp.open(remote_path, "w") as handle:
                handle.write(content.replace("\r\n", "\n"))
            sftp.chmod(remote_path, mode)
        finally:
            sftp.close()
        return remote_path

    def download_file(self, remote_path: str, local_path: str) -> None:
        sftp = self.client.open_sftp()
        try:
            sftp.get(remote_path, local_path)
        finally:
            sftp.close()

    def has_sudo(self) -> bool:
        """校验当前账号能否以 sudo 执行命令。"""
        code, _, _ = self.run("true", sudo=True, timeout=60)
        return code == 0

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:  # noqa: BLE001
            pass


def tcp_probe(host: str, port: int, timeout: float = 5.0) -> bool:
    """检测目标 TCP 端口是否可建立连接。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
