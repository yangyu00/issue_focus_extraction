"""直连大模型客户端（OpenAI 兼容 /v1/chat/completions）。

向模型服务发 chat/completions 请求，支持「按 TPM 的滑动窗口限流 + QPS 辅助限流」、
重试与非流式 / 流式 SSE。
提示词全部来自 prompts/ 本地文件；<think> 清洗复用 common.strip_think()。

限流口径：模型服务的限制是每分钟 token 数（TPM），不是请求数。因此
8 字段提取与 QA 聚类共用同一个全局 60s 滑动窗口，每次请求先按
「输入估算 + 输出预留」占额度，额度不足就排队等待最早一笔过期；
响应带回 usage 时再用实际 total_tokens 校正，避免估算偏差长期累积。
"""
import json
import math
import re
import time
from collections import deque
from threading import Lock

import requests

from xiaoxin_work_order.common import strip_think
from xiaoxin_work_order.config import (
    LLM_API_KEY,
    LLM_INPUT_TOKENS_PER_CHAR,
    LLM_MAX_RETRIES,
    LLM_MODEL,
    LLM_OUTPUT_TOKEN_RESERVE,
    LLM_QPS,
    LLM_STREAM,
    LLM_TEMPERATURE,
    LLM_TIMEOUT,
    LLM_TPM,
    LLM_TPM_SAFETY,
    LLM_TPM_WINDOW,
    LLM_URL,
    QA_LLM_API_KEY,
    QA_LLM_MODEL,
)
from xiaoxin_work_order.logging_setup import logger

MESSAGE_OVERHEAD_TOKENS = 24  # role / 消息封装等固定开销


def estimate_tokens(text, *, per_char=None, overhead=MESSAGE_OVERHEAD_TOKENS):
    """保守估算一段文本的 token 数，不依赖 tokenizer。

    中文按 1 字 1 token 高估，英文/数字/标点按 1 字符 1 token 高估，
    只会多留余量、不会低估导致打穿 TPM；服务端返回 usage 时再校正。
    """
    ratio = LLM_INPUT_TOKENS_PER_CHAR if per_char is None else per_char
    return int(math.ceil(len(text or "") * ratio)) + overhead


class RateLimiter:
    """全局线程安全 QPS 限流：每秒最多 max_calls_per_second 次请求。"""

    def __init__(self, max_calls_per_second):
        self.interval = 1.0 / max_calls_per_second if max_calls_per_second > 0 else 0
        self.lock = Lock()
        self.next_allowed_time = 0.0

    def wait(self):
        if self.interval <= 0:
            return
        with self.lock:
            now = time.time()
            if now < self.next_allowed_time:
                time.sleep(self.next_allowed_time - now)
                self.next_allowed_time += self.interval
            else:
                self.next_allowed_time = now + self.interval


class TokenRateLimiter:
    """按 token 计的滑动窗口限流（全局、线程安全）。

    - capacity = TPM × safety，留出 buffer 给估算误差与失败重试。
    - acquire() 先占「输入估算 + 输出预留」，额度不够就 sleep 到最早一笔过期。
    - correct() 用服务端 usage 的实际 total_tokens 改写该笔占用。
    - 叠加 QPS 限流，避免瞬时并发脉冲；单笔超过 capacity 时退化为独占整个窗口，
      不会死等。clock / sleep 可注入，便于离线单测。
    """

    def __init__(self, tpm, window=60.0, safety=0.9, qps=0.0,
                 clock=time.time, sleep=time.sleep):
        self.capacity = max(1.0, float(tpm) * float(safety))
        self.window = float(window)
        self.qps = RateLimiter(qps) if qps and qps > 0 else None
        self._clock = clock
        self._sleep = sleep
        self._events = deque()  # 元素为 [timestamp, tokens]，可变以便校正
        self._lock = Lock()

    def _purge(self, now):
        while self._events and now - self._events[0][0] >= self.window:
            self._events.popleft()

    def acquire(self, est_tokens):
        """占用 est_tokens 额度，返回可校正的 ticket。"""
        est = max(1, int(est_tokens))
        while True:
            with self._lock:
                now = self._clock()
                self._purge(now)
                used = sum(e[1] for e in self._events)
                # 单笔本身超过配额时不死等：窗口清空后独占一个窗口
                limit = max(self.capacity, est)
                if used + est <= limit:
                    ticket = [now, est]
                    self._events.append(ticket)
                    wait = 0.0
                else:
                    wait = max(0.05, self._events[0][0] + self.window - now) \
                        if self._events else 0.5
            if wait:
                self._sleep(wait)
                continue
            if self.qps is not None:
                self.qps.wait()
            return ticket

    def correct(self, ticket, actual_tokens):
        """用服务端 usage 校正某一笔占用；事件已过期被清掉时无副作用。"""
        if ticket is None or actual_tokens is None:
            return
        with self._lock:
            ticket[1] = max(1, int(actual_tokens))


_LIMITER = TokenRateLimiter(
    tpm=LLM_TPM,
    window=LLM_TPM_WINDOW,
    safety=LLM_TPM_SAFETY,
    qps=LLM_QPS,
)


def extract_json_block(text):
    """从模型文本里抽出 JSON 对象（供 QA 聚类结果解析）。"""
    cleaned = strip_think(text)
    match = re.search(r"```json\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if match:
        return match.group(1)
    match = re.search(r"(\{.*\})", cleaned, re.DOTALL)
    if match:
        return match.group(1)
    return cleaned.strip()


def _content_from_message(message):
    if isinstance(message, str):
        return message
    if isinstance(message, dict):
        return message.get("content") or message.get("text") or ""
    return ""


def _usage_from_data(data):
    """从响应体取 total_tokens；缺失时由 prompt/completion 相加，都没有则返回 None。"""
    if not isinstance(data, dict):
        return None
    usage = data.get("usage") or {}
    total = usage.get("total_tokens")
    if total is None:
        pt = usage.get("prompt_tokens") or 0
        ct = usage.get("completion_tokens") or 0
        total = (pt + ct) or None
    return int(total) if total else None


def _api_key_for(model):
    """按模型名选用 API Key。

    QA_LLM_API_KEY 是形式上的独立变量，默认与 LLM_API_KEY 同值，因此当前
    无论落在哪个分支，实际请求头都不变。注意：两个模型名相同时无法靠名字
    区分用途，此时两条链路都会命中 QA 分支；若日后两个 Key 取值不同，请给
    QA 换一个不同的模型名，或用 chat(api_key=...) 显式指定。
    """
    if model == QA_LLM_MODEL:
        return QA_LLM_API_KEY
    return LLM_API_KEY


def _request_once(prompt, model, temperature, stream, timeout, api_key, output_reserve):
    headers = {
        "Content-Type": "application/json;charset=utf-8",
        "Authorization": f"Bearer {api_key}",
    }
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "stream": bool(stream),
    }
    if stream:
        payload["stream_options"] = {"include_usage": True}

    est = estimate_tokens(prompt) + max(0, int(output_reserve))
    ticket = _LIMITER.acquire(est)

    if not stream:
        resp = requests.post(LLM_URL, headers=headers, json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise ValueError(f"模型返回无 choices: {str(data)[:300]}")
        content = _content_from_message(choices[0].get("message"))
        if not content:
            content = _content_from_message(choices[0].get("delta"))
        return content, _usage_from_data(data), ticket

    pieces = []
    usage = None
    with requests.post(
        LLM_URL, headers=headers, json=payload, timeout=timeout, stream=True
    ) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if not line:
                continue
            decoded = line.decode("utf-8")
            if not decoded.startswith("data:"):
                continue
            data_str = decoded[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            # 流式最后一个 chunk 通常只有 usage、没有 choices
            if chunk.get("usage"):
                usage = _usage_from_data(chunk)
            for choice in chunk.get("choices") or []:
                content = _content_from_message(choice.get("delta"))
                if not content:
                    content = _content_from_message(choice.get("message"))
                if content:
                    pieces.append(content)
    return "".join(pieces), usage, ticket


def chat(prompt, *, model=None, temperature=None, stream=None, timeout=None,
         max_retries=None, api_key=None, output_reserve=None):
    """发送一条完整提示词（单 user 消息，输入嵌在提示词里），返回清洗后的文本。

    所有可选参数统一用 ``is None`` 回退默认值：显式传 0 / False 不会被悄悄吞掉。
    api_key 显式给出时优先；否则由 _api_key_for(model) 按模型名选用。
    output_reserve 用于覆盖单次请求预留的输出 token（QA 聚类输出更大，需要单独给）。
    """
    model = LLM_MODEL if model is None else model
    key = api_key if api_key is not None else _api_key_for(model)
    temperature = LLM_TEMPERATURE if temperature is None else temperature
    stream = LLM_STREAM if stream is None else stream
    timeout = LLM_TIMEOUT if timeout is None else timeout
    max_retries = LLM_MAX_RETRIES if max_retries is None else max_retries
    reserve = LLM_OUTPUT_TOKEN_RESERVE if output_reserve is None else output_reserve

    last_exc = None
    for attempt in range(1, max_retries + 1):
        try:
            content, usage, ticket = _request_once(
                prompt, model, temperature, stream, timeout, key, reserve
            )
            _LIMITER.correct(ticket, usage)
            result = strip_think(content).strip()
            if not result:
                raise ValueError("模型返回空内容")
            return result
        except Exception as e:  # noqa: BLE001 - 网络/解析异常统一重试
            last_exc = e
            logger.warning(f"模型请求失败（第 {attempt}/{max_retries} 次）: {e}")
            if attempt < max_retries:
                time.sleep(1)

    raise RuntimeError(f"模型请求在 {max_retries} 次尝试后仍失败，最后错误: {last_exc}")
