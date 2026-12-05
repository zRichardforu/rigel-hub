"""Scripted inference tests for Work bounds, validation and ambiguous recovery; no hardware claims."""
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from backend.config.schema import AppConfig
from backend.database.db import Database
from backend.inference.client import StreamChunk
from backend.work.agent import AutonomousWorkAgent, EFFORTS
from backend.work.store import WorkStore
from backend.work.worker import WorkJobContext


class ScriptedInference:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.client = self

    @asynccontextmanager
    async def acquire_turn_lock(self):
        yield

    async def stream_chat(self, payload, **kwargs):
        yield StreamChunk(content=next(self.replies), usage={"completion_tokens": 30})


class FakeContainer:
    cfg = AppConfig()

    def __init__(self, ok=True):
        self.commands = []
        self.ok = ok

    async def run_command(self, project, command, **kwargs):
        self.commands.append(command)
        return {"ok": self.ok, "exit_code": 0 if self.ok else 1, "stdout": "scripted test fixture", "stderr": ""}


def context(tmp_path, effort="medium", state=None):
    store = WorkStore(Database(tmp_path / "hub.db"), tmp_path)
    project = store.create_project("Agent test")
    job = store.create_job(project_id=project["id"], goal="Build and test", model_id="fixture", thinking_effort=effort, initial_state=state)
    manager = SimpleNamespace(publish_event=lambda jid, kind, payload: store.append_event(jid, kind, payload))
    return WorkJobContext(job["id"], project, job, store, manager)


def tool(name, args):
    return '<rigel_tool>' + json.dumps({"name": name, "arguments": args}) + '</rigel_tool>'


@pytest.mark.asyncio
async def test_verified_work_loop_and_durable_journal(tmp_path):
    ctx = context(tmp_path)
    rt = FakeContainer()
    agent = AutonomousWorkAgent(rt, ScriptedInference([tool("run_tests", {"command": "ctest --output-on-failure"}), "Tests succeeded."]))
    assert await agent(ctx) == "Tests succeeded."
    assert rt.commands == ["ctest --output-on-failure"]
    saved = ctx.store.get_job(ctx.job_id)["state"]
    assert saved["verified"] is True
    assert saved["pending_operation"] is None
    assert saved["tools_used"] == 1
    assert len(ctx.store.list_checkpoints(job_id=ctx.job_id)) == 2


@pytest.mark.asyncio
async def test_failed_process_never_validates_completion(tmp_path):
    ctx = context(tmp_path, "off")
    agent = AutonomousWorkAgent(FakeContainer(ok=False), ScriptedInference([tool("run_tests", {"command": "ctest"})]))
    with pytest.raises(RuntimeError, match="failure budget"):
        await agent(ctx)
    assert ctx.state["verified"] is False


@pytest.mark.asyncio
async def test_ambiguous_operation_is_not_replayed(tmp_path):
    ctx = context(tmp_path, state={"pending_operation": {"name": "run_command", "arguments": {"command": "external-effect"}}})
    rt = FakeContainer()
    with pytest.raises(RuntimeError, match="automatic replay is blocked"):
        await AutonomousWorkAgent(rt, ScriptedInference([]))(ctx)
    assert rt.commands == []


def test_effort_policies_increase_real_budgets():
    policies = list(EFFORTS.values())
    for key in ("tools", "tokens", "seconds", "failures"):
        assert all(getattr(a, key) < getattr(b, key) for a, b in zip(policies, policies[1:]))


@pytest.mark.asyncio
async def test_real_container_agent_repairs_cpp_project(tmp_path):
    """Scripted model decisions, actual isolated source writes, compiler, CTest and repair."""
    from backend.work.container import PodmanWorkRuntime
    ctx = context(tmp_path, "high")
    rt = PodmanWorkRuntime(AppConfig(), ctx.store)
    if not rt.image_exists():
        pytest.skip("Work image unavailable")
    files = {
        "calculator.hpp": "#pragma once\nint add(int a, int b);\n",
        "calculator.cpp": '#include "calculator.hpp"\nint add(int a, int b) { return BROKEN; }\n',
        "main.cpp": '#include "calculator.hpp"\n#include <iostream>\nint main() { std::cout << add(2, 3) << "\\n"; }\n',
        "tests/test_calculator.cpp": '#include "calculator.hpp"\nint main() { return add(2,3) == 5 && add(-2,2) == 0 ? 0 : 1; }\n',
        "CMakeLists.txt": "cmake_minimum_required(VERSION 3.16)\nproject(calculator LANGUAGES CXX)\nadd_library(calculator calculator.cpp)\ntarget_include_directories(calculator PUBLIC .)\nadd_executable(calc main.cpp)\ntarget_link_libraries(calc PRIVATE calculator)\nenable_testing()\nadd_executable(calc_tests tests/test_calculator.cpp)\ntarget_link_libraries(calc_tests PRIVATE calculator)\nadd_test(NAME arithmetic COMMAND calc_tests)\n",
        "README.md": "# Calculator\nBuild with cmake -S . -B build && cmake --build build. Run ctest --test-dir build.\n",
    }
    build = "cmake -S . -B build && cmake --build build && ctest --test-dir build --output-on-failure && test \"$(./build/calc)\" = 5"
    replies = [tool("write_file", {"path": path, "content": content}) for path, content in files.items()]
    replies += [tool("run_tests", {"command": build}), tool("read_file", {"path": "calculator.cpp"}), tool("edit_file", {"path": "calculator.cpp", "old": "BROKEN", "new": "a + b"}), tool("run_tests", {"command": build}), "Compiler error repaired; CTest and executable passed."]
    try:
        result = await AutonomousWorkAgent(rt, ScriptedInference(replies))(ctx)
        assert "repaired" in result
        logs = ctx.store.list_terminal_logs(job_id=ctx.job_id)
        builds = [log for log in logs if log["command"] == build]
        assert len(builds) == 2
        assert builds[0]["exit_code"] != 0 and "BROKEN" in builds[0]["stderr"]
        assert builds[1]["exit_code"] == 0 and "100% tests passed" in builds[1]["stdout"]
        assert set(files) <= {str(p.relative_to(ctx.project["root_path"])) for p in __import__('pathlib').Path(ctx.project["root_path"]).rglob('*') if p.is_file()}
    finally:
        await rt.stop_all_containers()


@pytest.mark.asyncio
async def test_resume_preserves_remaining_calls_without_repeating_command(tmp_path):
    from backend.work.worker import WorkPauseSignal
    ctx = context(tmp_path)

    class PauseAfterFirstCommand(FakeContainer):
        async def run_command(self, project, command, **kwargs):
            result = await super().run_command(project, command, **kwargs)
            if len(self.commands) == 1:
                ctx.pause_ev.set()
            return result

    rt = PauseAfterFirstCommand()
    first = tool("run_command", {"command": "write-once"}) + tool("run_tests", {"command": "verify-once"})
    with pytest.raises(WorkPauseSignal):
        await AutonomousWorkAgent(rt, ScriptedInference([first]))(ctx)
    assert rt.commands == ["write-once"]
    assert len(ctx.state["pending_calls"]) == 1
    ctx.pause_ev.clear()
    assert await AutonomousWorkAgent(rt, ScriptedInference(["Verified."]))(ctx) == "Verified."
    assert rt.commands == ["write-once", "verify-once"]


@pytest.mark.asyncio
async def test_missing_export_blocks_completion_and_model_links_are_not_returned(tmp_path):
    ctx = context(tmp_path)
    ctx.job["goal"] = "Export the calculator as a downloadable ZIP"
    replies = [tool("run_tests", {"command": "ctest"}), "Download [project.zip](/project.zip)."]
    with pytest.raises(RuntimeError, match="deliverable is still pending"):
        await AutonomousWorkAgent(FakeContainer(), ScriptedInference(replies))(ctx)
    assert not any(c["trigger_kind"] == "completed" for c in ctx.store.list_checkpoints(job_id=ctx.job_id))


def test_progress_writes_preserve_followups_received_during_operation(tmp_path):
    ctx = context(tmp_path)
    fresh = dict(ctx.state)
    fresh["pending_followups"] = ["Also test negative inputs"]
    ctx.store.update_job(ctx.job_id, state=fresh)
    ctx.save_state(step=1)
    ctx.set_status("planning")
    assert ctx.drain_followups() == ["Also test negative inputs"]
    assert ctx.drain_followups() == []


@pytest.mark.asyncio
async def test_zero_discovered_tests_do_not_verify_work(tmp_path):
    ctx = context(tmp_path, 'off')
    class EmptyTests(FakeContainer):
        async def run_command(self, project, command, **kwargs):
            return {'ok': True, 'exit_code': 0, 'stdout': '', 'stderr': 'Ran 0 tests in 0.000s\nOK\n'}
    with pytest.raises(RuntimeError, match='failure budget'):
        await AutonomousWorkAgent(EmptyTests(), ScriptedInference([tool('run_tests', {'command': 'python3 -m unittest discover'})]))(ctx)
    assert ctx.state['verified'] is False
    assert ctx.state['test_results'][-1]['exit_code'] == 0


@pytest.mark.asyncio
async def test_real_batch_files_verified_export_finishes_without_extra_model_turn(tmp_path):
    import io
    import zipfile
    from pathlib import Path
    from backend.work.container import PodmanWorkRuntime
    ctx = context(tmp_path, 'medium')
    ctx.job['goal'] = 'Create hello.py and helper.py, test them, export a ZIP download'
    rt = PodmanWorkRuntime(AppConfig(), ctx.store)
    if not rt.image_exists(): pytest.skip('Work image unavailable')
    replies = [tool('write_files', {'files': {'hello.py':'from helper import square\nprint(square(169))\n', 'helper.py':'def square(n): return n*n\n'}}),
               tool('run_tests', {'command':'python3 hello.py'}), tool('export_project', {})]
    class NativeCapableFixture(ScriptedInference):
        def __init__(self, replies):
            super().__init__(replies)
            self.payloads = []
        def supports_native_tools(self):
            return True
        async def stream_chat(self, payload, **kwargs):
            self.payloads.append(payload)
            async for chunk in super().stream_chat(payload, **kwargs):
                yield chunk
    inference = NativeCapableFixture(replies)
    try:
        result = await AutonomousWorkAgent(rt, inference)(ctx)
        assert len(inference.payloads) == 2
        assert '<rigel_tool>' not in inference.payloads[0]['messages'][0]['content']
        assert inference.payloads[1]['tool_choice'] == 'auto'
        assert [t['function']['name'] for t in inference.payloads[1]['tools']] == ['run_tests']
        assert '/api/work/artifacts/' in result
        assert ctx.state['completion_source']=='verified_tools_and_artifacts'
        assert ctx.state['pending_task']['resolved'] is True
        artifact = ctx.store.list_work_artifacts(job_id=ctx.job_id)[0]
        with zipfile.ZipFile(artifact['storage_path']) as archive:
            assert set(archive.namelist())=={'hello.py','helper.py'}
            assert archive.testzip() is None
    finally:
        await rt.stop_all_containers()


@pytest.mark.asyncio
async def test_malformed_native_call_is_replaced_by_a_new_model_decision(tmp_path):
    ctx = context(tmp_path)
    rt = FakeContainer()
    class NativeThenValid(ScriptedInference):
        def __init__(self):self.turn=0;self.client=self
        async def stream_chat(self,payload,**kwargs):
            self.turn+=1
            if self.turn==1:
                yield StreamChunk(tool_calls=[{'index':0,'id':'broken','function':{'name':'write_file','arguments':'{"path":"x.py","content":"truncated'}}])
            elif self.turn==2:
                assert any(m.get('role')=='tool' and m.get('tool_call_id')=='broken' for m in payload['messages'])
                yield StreamChunk(content=tool('run_tests', {'command':'ctest'}))
            else:yield StreamChunk(content='Verified after recovery.')
    inference=NativeThenValid()
    assert await AutonomousWorkAgent(rt,inference)(ctx)=='Verified after recovery.'
    assert inference.turn==3
    assert rt.commands==['ctest']
    assert ctx.state['protocol_errors']==1


@pytest.mark.asyncio
async def test_reasoning_tool_examples_are_not_executed(tmp_path):
    ctx = context(tmp_path)
    rt = FakeContainer()
    text = '<think>' + tool('run_command', {'command':'must-not-run'}) + '</think>' + tool('run_tests', {'command':'ctest'})
    assert await AutonomousWorkAgent(rt, ScriptedInference([text,'Verified.']))(ctx)=='Verified.'
    assert rt.commands==['ctest']


@pytest.mark.asyncio
async def test_work_template_json_envelope_and_quoted_example(tmp_path):
    ctx = context(tmp_path / 'valid')
    rt = FakeContainer()
    decision = '```json\n' + json.dumps({'name':'run_tests','arguments':{'command':'ctest'}}) + '\n```'
    assert await AutonomousWorkAgent(rt, ScriptedInference([decision+'\nThis invokes the verification tool.','Verified.']))(ctx) == 'Verified.'
    assert rt.commands == ['ctest']
    for suffix, text in [('quoted', 'Example only:\n' + decision), ('data', '```json\n{"name":"run_tests","content":"ordinary data"}\n```')]:
        ctx = context(tmp_path / suffix, 'off')
        rt = FakeContainer()
        with pytest.raises(RuntimeError, match='failure budget'):
            await AutonomousWorkAgent(rt, ScriptedInference([text]))(ctx)
        assert rt.commands == []
