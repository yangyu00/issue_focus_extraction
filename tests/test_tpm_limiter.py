#!/usr/bin/env python3
"""离线验证按 token 的滑动窗口限流（注入时钟，不真实 sleep、不访问模型服务）。

    python tests/test_tpm_limiter.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _bootstrap  # noqa: E402, F401 - 统一把仓库根加入 sys.path

from xiaoxin_work_order.llm.client import TokenRateLimiter, estimate_tokens  # noqa: E402


def make_limiter(tpm):
    clock = [0.0]
    slept = []

    def fake_sleep(seconds):
        clock[0] += seconds
        slept.append(seconds)

    lim = TokenRateLimiter(
        tpm=tpm, window=60.0, safety=1.0, qps=0,
        clock=lambda: clock[0], sleep=fake_sleep,
    )
    return lim, clock, slept


def test_window_blocks_over_quota():
    lim, clock, slept = make_limiter(100000)
    for _ in range(5):
        lim.acquire(20000)
    assert not slept, "前 5 笔合计 100000，应无需等待"
    lim.acquire(20000)
    assert slept and clock[0] >= 60, "第 6 笔必须等到最早一笔过期"
    print("[OK] 100000 TPM：5 笔/分钟，第 6 笔等 60s 窗口滚动")


def test_usage_correction_releases_budget():
    lim, _clock, slept = make_limiter(100000)
    tickets = [lim.acquire(20000) for _ in range(5)]
    for ticket in tickets:
        lim.correct(ticket, 10000)  # 服务端实际只用了 10000
    lim.acquire(20000)
    assert not slept, "校正后已用 50000，第 6 笔应立即放行"
    print("[OK] usage 校正：实际 token 少于估算时释放额度")


def test_single_request_over_capacity_does_not_deadlock():
    lim, clock, _slept = make_limiter(100000)
    lim.acquire(120000)  # 单笔超过配额：窗口清空后独占
    lim.acquire(1000)
    assert clock[0] >= 60, "后续请求必须等大请求窗口过期"
    print("[OK] 单笔超配额：退化为独占窗口，不死等")


def test_estimate_is_conservative():
    assert estimate_tokens("中文" * 50) >= 100
    print("[OK] token 估算：1 字符 ≥ 1 token，只高估不低估")


if __name__ == "__main__":
    test_window_blocks_over_quota()
    test_usage_correction_releases_budget()
    test_single_request_over_capacity_does_not_deadlock()
    test_estimate_is_conservative()
    print("TPM_LIMITER_TESTS_PASSED")
