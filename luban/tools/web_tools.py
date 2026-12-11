"""带 SSRF 防护的公网网页抓取（`web_fetch`）LangChain 工具实现。

本模块解决 Agent 访问外部网页时可能误触本机服务、内网地址或云厂商元数据接口（SSRF）的风险，
同时控制单次响应的读取体积防止大文件耗尽内存或上下文。核心设计包括：
1. `validate_public_http_url` 仅放行 `http`/`https` 协议，拒绝 `localhost`、字面量内网/回环 IP，
   并在发起连接前通过 DNS 解析检查全部返回地址，拦截私网、回环、链路本地、CGNAT（`100.64.0.0/10`）、
   多播、保留及未指定地址（含 IPv4 映射的 IPv6 地址）；
2. `web_fetch` 禁用 `httpx` 自动重定向，改为最多 5 跳的手动循环，且每一跳都重新执行
   `validate_public_http_url` 校验，防止公网地址重定向到内网目标；
3. 使用流式分块读取并同时限制最大字节数与最大返回字符数（默认 20,000、范围 1~100,000）。
"""

from __future__ import annotations

import ipaddress
import json
import socket
from urllib.parse import urljoin, urlsplit

import httpx
from langchain_core.tools import BaseTool, tool

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_CGNAT_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")
_MAX_REDIRECTS = 5
_DEFAULT_MAX_CHARS = 20000
_MIN_MAX_CHARS = 1
_MAX_ALLOWED_CHARS = 100000
_DEFAULT_TIMEOUT = 15.0


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """判断目标 IP 地址是否属于禁止访问的非公网地址段。

    功能描述:
        若为 IPv4 映射的 IPv6 地址，先递归检查其映射的 IPv4 地址；随后拦截私网、回环、
        链路本地、多播、保留、未指定地址，以及位于 `_CGNAT_NETWORK`（`100.64.0.0/10`）的
        IPv4 地址。

    Args:
        ip: 待校验的 IPv4 或 IPv6 地址对象。

    Returns:
        属于受限地址段返回 `True`，属于允许访问的公网地址返回 `False`。
    """
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_blocked_ip(ip.ipv4_mapped)
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    return isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK


def validate_public_http_url(url: str) -> str | None:
    """校验 URL 是否使用 `http`/`https` 且仅解析到允许访问的公网 IP 地址。

    功能描述:
        依次校验协议白名单、主机名非空、`localhost` / `*.localhost` 黑名单、字面量 IP 拦截，
        以及通过 `socket.getaddrinfo` 解析得到的全部 IP 地址，只要存在任意一个受限地址或
        DNS 解析失败即判定拦截。

    Args:
        url: 待检查的目标 URL 字符串。

    Returns:
        校验通过可安全请求时返回 `None`；被拦截时返回描述拦截原因的英文错误说明。
    """
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        return f"Blocked URL scheme {parsed.scheme!r}: only http and https are allowed."

    hostname = parsed.hostname
    if not hostname:
        return "Blocked URL: missing hostname."

    lowered = hostname.lower().rstrip(".")
    if lowered == "localhost" or lowered.endswith(".localhost"):
        return f"Blocked URL host {hostname!r}: loopback/local addresses are not allowed."

    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_blocked_ip(literal_ip):
            return f"Blocked URL target {hostname!r}: private/loopback/link-local IP is forbidden."
        return None

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        return f"Blocked URL host {hostname!r}: DNS resolution failed ({exc})."

    if not addr_infos:
        return f"Blocked URL host {hostname!r}: DNS returned no addresses."

    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            return f"Blocked URL host {hostname!r}: unparseable resolved address {raw_ip!r}."
        if _is_blocked_ip(resolved_ip):
            return (
                f"Blocked URL host {hostname!r}: resolved to forbidden "
                f"private/loopback/link-local IP {raw_ip}."
            )

    return None


def create_web_fetch_tool() -> BaseTool:
    """创建带 SSRF 防护与体积限制的 `web_fetch` 工具实例。

    功能描述:
        封装基于 `httpx.stream` 的手动重定向抓取流程：先将 `max_chars` 限制在
        `_MIN_MAX_CHARS` 至 `_MAX_ALLOWED_CHARS` 之间并计算字节上限，随后最多跟随
        `_MAX_REDIRECTS` 次重定向，每跳均先通过 `validate_public_http_url` 校验再发请求，
        最终返回包含状态码、内容类型、截断标记与正文片段的结构化 JSON 字符串。

    Returns:
        可直接注册给 LangChain / DeepAgents 使用的 `BaseTool` 实例（工具名 `web_fetch`）。
    """

    @tool("web_fetch")
    def web_fetch_tool(url: str, max_chars: int = _DEFAULT_MAX_CHARS) -> str:
        """Fetch text content from a public HTTP/HTTPS URL with SSRF protection.

        Args:
            url: Target public http:// or https:// URL.
            max_chars: Maximum response characters to return (clamped to 1..100000).
        """
        clamped_chars = max(_MIN_MAX_CHARS, min(_MAX_ALLOWED_CHARS, max_chars))
        max_bytes = min(2_000_000, max(65_536, clamped_chars * 4))
        current_url = url.strip()

        for _ in range(_MAX_REDIRECTS + 1):
            if (err := validate_public_http_url(current_url)) is not None:
                return json.dumps(
                    {"success": False, "url": current_url, "error": err},
                    ensure_ascii=False,
                )

            try:
                with httpx.stream(
                    "GET",
                    current_url,
                    timeout=_DEFAULT_TIMEOUT,
                    follow_redirects=False,
                    headers={"User-Agent": "Luban/0.1"},
                ) as response:
                    if 300 <= response.status_code < 400 and (
                        location := response.headers.get("location")
                    ):
                        current_url = urljoin(current_url, location)
                        continue

                    chunks: list[bytes] = []
                    total_bytes = 0
                    byte_truncated = False
                    for chunk in response.iter_bytes(chunk_size=16_384):
                        if not chunk:
                            continue
                        remaining = max_bytes - total_bytes
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            byte_truncated = True
                            break
                        chunks.append(chunk)
                        total_bytes += len(chunk)

                    encoding = response.encoding or "utf-8"
                    body = b"".join(chunks).decode(encoding, errors="replace")
                    truncated = byte_truncated or len(body) > clamped_chars
                    return json.dumps(
                        {
                            "success": 200 <= response.status_code < 400,
                            "url": str(response.url),
                            "status_code": response.status_code,
                            "content_type": response.headers.get("content-type", ""),
                            "truncated": truncated,
                            "content": body[:clamped_chars],
                            "error": (
                                None
                                if 200 <= response.status_code < 400
                                else f"HTTP status {response.status_code}"
                            ),
                        },
                        ensure_ascii=False,
                    )
            except httpx.HTTPError as exc:
                return json.dumps(
                    {"success": False, "url": current_url, "error": f"HTTP fetch failed: {exc}"},
                    ensure_ascii=False,
                )

        return json.dumps(
            {
                "success": False,
                "url": current_url,
                "error": f"Blocked URL: exceeded maximum of {_MAX_REDIRECTS} redirects.",
            },
            ensure_ascii=False,
        )

    return web_fetch_tool
