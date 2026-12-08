"""统一的 HTTP POST：绕开失效的系统代理。

真实环境里很常见的一种故障：机器上设置了 HTTP(S)_PROXY 指向一个已经不通的
代理（VPN 退出、公司网关下线），而 requests 默认会读取这两个环境变量，
于是所有外网请求都变成 `502 Bad Gateway` / `Tunnel connection failed`，
看起来像「Key 错了」或者「服务商挂了」。

策略：默认先直连，失败再尝试系统代理；`HTTP_TRUST_ENV=1` 时反过来。
4xx/5xx 属于业务错误（Key 无效、模型不存在），直接抛给调用方，不换通道重试。
"""
from __future__ import annotations

import logging

import requests

from .. import config

log = logging.getLogger("net")


def _channel_order() -> list[bool]:
    """返回尝试顺序，True 表示信任系统代理，False 表示直连。"""
    return [True, False] if config.HTTP_TRUST_ENV else [False, True]


def post(url: str, *, headers: dict | None = None, payload: dict | None = None,
         timeout: int | None = None, stream: bool = False) -> requests.Response:
    """POST JSON，返回已确认 2xx 的响应；网络层失败时在直连/代理间自动切换。"""
    attempts = _channel_order()
    last_error: Exception | None = None

    for index, use_proxy in enumerate(attempts):
        session = requests.Session()
        session.trust_env = use_proxy
        try:
            resp = session.post(
                url,
                headers=headers,
                json=payload,
                timeout=timeout or config.LLM_TIMEOUT,
                stream=stream,
            )
            resp.raise_for_status()
            if index > 0:
                log.warning("已切换到%s访问 %s", "系统代理" if use_proxy else "直连", url)
            return resp
        except requests.HTTPError:
            raise  # 鉴权 / 参数类错误，换通道没有意义
        except Exception as exc:
            last_error = exc
            if index < len(attempts) - 1:
                log.warning("%s 访问失败（%s），尝试另一条通道",
                            "系统代理" if use_proxy else "直连", type(exc).__name__)

    raise last_error if last_error else RuntimeError(f"请求失败: {url}")
