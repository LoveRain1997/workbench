# -*- coding: utf-8 -*-
"""job 运行期遥测增强：思维链滚动流 + 实际提交提示词（2026-11-25 用户需求）。

- thinking/lastPrompt：内存 only，GET /api/jobs/{id} 快照可读；jobs.json 快照不落盘
- llm.client 思维链 sink 由 glue.gateway 接线到 robust.jobs.push_thinking
- 单元断点缓存命中必须在日志流留显式行（用户可感知「第一段记住了」）
"""

import json

import pytest

from robust import jobs as wb_jobs


@pytest.fixture()
def jobs_env(tmp_path, monkeypatch):
    """隔离 job 表：快照指到临时目录，内存表清空。"""
    f = tmp_path / "jobs.json"
    monkeypatch.setattr(wb_jobs, "JOBS_FILE", f)
    monkeypatch.setattr(wb_jobs, "_jobs", {})
    monkeypatch.setattr(wb_jobs, "_order", [])
    monkeypatch.setattr(wb_jobs, "_thinking", {})
    monkeypatch.setattr(wb_jobs, "_prompts", {})
    return f


class TestTelemetry:
    def test_thinking_and_prompt_in_snapshot_not_in_file(self, jobs_env):
        seen = {}

        def work():
            wb_jobs.logline("单元循环开始")
            wb_jobs.thinking_reset("cast:C01")
            wb_jobs.push_thinking("先分析角色")
            wb_jobs.push_thinking("，再填 JSON 结构")
            wb_jobs.set_prompt("角色卡 · C01", 1200, "【规则】…【单元】C01" * 10, unit_id="cast:C01")
            cur = wb_jobs.current_job()                    # 运行中取本任务（submit 尚未返回 jobId，避免竞态 KeyError）
            seen["during"] = cur

        ref = {}

        def _capture(job, fn):
            # 复用 submit 但拦截快照：直接手工驱动 _run 逻辑太重——用 submit 后轮询
            return None

        r = wb_jobs.submit("pipeline", "原神穿越", work, stage="cast")
        ref["jobId"] = r["jobId"]
        import time as _t
        for _ in range(50):
            j = wb_jobs.get(r["jobId"])
            if j and j.get("done"):
                break
            _t.sleep(0.05)
        j = wb_jobs.get(r["jobId"])
        assert j["status"] == "done"
        # 快照含思维链与提示词（done 后仍可回看）
        assert j["thinking"] == "先分析角色，再填 JSON 结构"
        assert j["lastPrompt"]["userChars"] == len("【规则】…【单元】C01" * 10)
        assert j["lastPrompt"]["unitId"] == "cast:C01"
        assert j["lastPrompt"]["preview"].startswith("【规则】")
        # 运行中快照同样可读
        assert seen["during"] is not None
        # 快照文件不落盘这两个字段（重启即丢，任务已死无续看价值）
        disk = json.loads(jobs_env.read_text(encoding="utf-8"))["jobs"]
        row = next(x for x in disk if x["jobId"] == r["jobId"])
        assert "thinking" not in row and "lastPrompt" not in row

    def test_thinking_buffer_capped(self, jobs_env):
        wb_jobs.THINK_MAX
        text = "x" * (wb_jobs.THINK_MAX + 5000)

        def work():
            wb_jobs.push_thinking(text)

        r = wb_jobs.submit("pipeline", "p", work)
        import time as _t
        for _ in range(50):
            if wb_jobs.get(r["jobId"]) and wb_jobs.get(r["jobId"]).get("done"):
                break
            _t.sleep(0.05)
        j = wb_jobs.get(r["jobId"])
        assert len(j["thinking"]) == wb_jobs.THINK_MAX
        assert j["thinking"] == text[-wb_jobs.THINK_MAX:]

    def test_outside_job_context_noop(self, jobs_env):
        # 无 job 上下文时安全 no-op（同步端点直跑不受影响）
        wb_jobs.push_thinking("orphan")
        wb_jobs.set_prompt("x", 1, "y")
        wb_jobs.thinking_reset()
        assert wb_jobs._thinking == {} and wb_jobs._prompts == {}


class TestSinkWiring:
    def test_gateway_wires_client_sink_to_jobs(self):
        """gateway 导入后 client 的思维链 sink 指向 jobs.push_thinking。"""
        import llm.client as lc
        import glue.gateway  # noqa: F401 —— 导入即接线
        assert lc._thinking_sink is wb_jobs.push_thinking

    def test_emit_through_sink_into_job(self, jobs_env):
        import llm.client as lc
        import glue.gateway  # noqa: F401
        holder = {}

        def work():
            wb_jobs.thinking_reset()
            lc._emit_thinking("推理增量 1")
            lc._emit_thinking("")
            lc._emit_thinking("推理增量 2")

        r = wb_jobs.submit("pipeline", "p", work)
        import time as _t
        for _ in range(50):
            if wb_jobs.get(r["jobId"]) and wb_jobs.get(r["jobId"]).get("done"):
                break
            _t.sleep(0.05)
        j = wb_jobs.get(r["jobId"])
        assert j["thinking"] == "推理增量 1推理增量 2"
        assert holder == {}
