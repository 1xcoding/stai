#!/usr/bin/env python3
"""Быстрые автотесты stai — на стандартной библиотеке, без сети и моделей.

Запуск: python tests/selftest.py   (в CI — до сборки exe)
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "local_agent.py"

# CI на Windows: консоль в cp1252, а сообщения и имена тестов — по-русски
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

print(f"python {sys.version.split()[0]} on {sys.platform}")

FAILED: list = []
PASSED = 0


def check(name):
    def deco(fn):
        global PASSED
        try:
            fn()
        except BaseException:
            FAILED.append(name)
            print(f"FAIL  {name}")
            traceback.print_exc()
            sys.stdout.flush()
        else:
            PASSED += 1
            print(f"ok    {name}")
        return fn
    return deco


def load_module():
    spec = importlib.util.spec_from_file_location("stai_selftest", TARGET)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["stai_selftest"] = mod
    spec.loader.exec_module(mod)
    return mod


M = load_module()


@check("version is 2.1")
def _():
    assert M.VERSION.startswith("2.1"), M.VERSION


@check("parse_tool_calls: basic")
def _():
    text = '<tool_call>{"name": "read_file", "arguments": {"path": "a.txt"}}</tool_call>'
    clean, calls = M.parse_tool_calls(text, ["read_file"])
    assert len(calls) == 1 and calls[0].name == "read_file", calls
    assert calls[0].args == {"path": "a.txt"}, calls[0].args
    assert clean == "", repr(clean)


@check("parse_tool_calls: multiple + unknown")
def _():
    text = ('<tool_call>{"name": "list_dir", "arguments": {"path": ""}}</tool_call>'
            '<tool_call>{"name": "nope", "arguments": {}}</tool_call>')
    clean, calls = M.parse_tool_calls(text, ["list_dir"])
    assert len(calls) == 2, calls
    assert calls[0].name == "list_dir"
    assert calls[1].error, "unknown tool must carry error"


@check("parse_hf_ref")
def _():
    r = M.parse_hf_ref("https://huggingface.co/bartowski/Qwen2.5-Coder-7B-Instruct-GGUF")
    assert r and r.repo_id == "bartowski/Qwen2.5-Coder-7B-Instruct-GGUF", r
    r2 = M.parse_hf_ref("https://huggingface.co/org/repo/resolve/main/m.gguf")
    assert r2 and r2.repo_id == "org/repo" and r2.file.endswith("m.gguf"), r2


@check("html_to_text")
def _():
    out = M.html_to_text("<html><body><h1>Заголовок</h1><p>Текст</p><script>x=1</script></body></html>")
    assert "Заголовок" in out and "Текст" in out and "x=1" not in out, out


@check("fmt_bytes")
def _():
    assert M.fmt_bytes(0) == "0 Б"
    assert M.fmt_bytes(1024).endswith("КБ")


@check("parse_patch applies a hunk")
def _():
    diff = "--- a/f.txt\n+++ b/f.txt\n@@ -1,2 +1,2 @@\n hello\n-world\n+WORLD\n"
    parsed = M.parse_patch(diff)
    assert parsed, "patch not parsed"


@check("tools: read/write/edit/list/glob/grep")
def _():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        (td / "a.txt").write_text("hello\nworld\n", encoding="utf-8")
        j = M.UndoJournal(td / "undo")
        t = M.AgentTools(td, j, approve=False)
        t.new_turn()
        ok_, out = t.t_read(path="a.txt")
        assert ok_ and "hello" in out, out
        ok_, out = t.t_write(path="b.txt", content="один\nдва\n")
        assert ok_, out
        ok_, out = t.t_edit(path="a.txt", old_string="world", new_string="WORLD")
        assert ok_ and "WORLD" in (td / "a.txt").read_text(encoding="utf-8")
        ok_, out = t.t_list(path="")
        assert ok_ and "b.txt" in out, out
        ok_, out = t.t_glob(pattern="**/*.txt")
        assert ok_ and "a.txt" in out, out
        ok_, out = t.t_grep(pattern="WORLD", path="")
        assert ok_ and "a.txt" in out, out


@check("undo: only last turn is reverted")
def _():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        j = M.UndoJournal(td / "undo")
        t = M.AgentTools(td, j, approve=False)
        t.new_turn()
        t.t_write(path="turn1.txt", content="1")
        j.flush()
        t.new_turn()
        t.t_write(path="turn2.txt", content="2")
        j.flush()
        n = j.undo_last()
        assert n == 1, n
        assert (td / "turn1.txt").exists(), "первый ход не должен откатываться"
        assert not (td / "turn2.txt").exists(), "второй ход должен откатиться"
        j.undo_last()
        assert not (td / "turn1.txt").exists()


@check("undo: edit restores original content")
def _():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        p = td / "f.txt"
        p.write_text("исходник\n", encoding="utf-8")
        j = M.UndoJournal(td / "undo")
        t = M.AgentTools(td, j, approve=False)
        t.new_turn()
        t.t_edit(path="f.txt", old_string="исходник", new_string="правка")
        j.flush()
        assert "правка" in p.read_text(encoding="utf-8")
        assert j.undo_last() == 1
        assert p.read_text(encoding="utf-8") == "исходник\n"


@check("launcher template is valid python")
def _():
    compile(M.LAUNCHER_TEMPLATE, "<launcher>", "exec")


@check("--help works on a non-UTF8 console (cp1252)")
def _():
    import os
    import subprocess
    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    res = subprocess.run([sys.executable, str(TARGET), "--help"],
                         capture_output=True, env=env, timeout=120)
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")[-800:]


@check("frozen helpers exist")
def _():
    assert callable(M.app_dir) and callable(M.main_script_path)
    assert M.app_dir().is_dir()


@check("single-file build in releases/2.1 matches root")
def _():
    single = ROOT / "releases" / "2.1" / "local_agent.py"
    assert single.is_file(), "нет releases/2.1/local_agent.py"
    assert single.read_bytes() == TARGET.read_bytes(), "single-file сборка устарела"


@check("json parser tolerates single quotes / trailing commas")
def _():
    for src in ["<tool_call>{'name': 'read_file', 'arguments': {'path': 'a'}}</tool_call>",
                '<tool_call>{"name":"read_file","arguments":{"path":"a",}}</tool_call>']:
        clean, calls = M.parse_tool_calls(src, ["read_file"])
        assert len(calls) == 1 and calls[0].name == "read_file", (src, calls)
        assert calls[0].args == {"path": "a"}, calls[0].args


@check("unclosed tool_call keeps trailing text")
def _():
    clean, calls = M.parse_tool_calls(
        '<tool_call>{"name":"read_file","arguments":{"path":"a"}} ХВОСТ', ["read_file"])
    assert len(calls) == 1
    assert clean.strip() == "ХВОСТ", repr(clean)


@check("config validation fixes broken types")
def _():
    with tempfile.TemporaryDirectory() as td:
        P = M.home_paths(Path(td) / "h")
        M.ensure_dirs(P)
        P["config"].write_text('{"ctx":"много","threads":"abc","approve":"нет"}', encoding="utf-8")
        cfg = M.load_config(P)
        assert cfg["ctx"] == 0 and cfg["threads"] == 0 and cfg["approve"] is False, cfg


@check("broken config is backed up")
def _():
    with tempfile.TemporaryDirectory() as td:
        P = M.home_paths(Path(td) / "h")
        M.ensure_dirs(P)
        P["config"].write_text("{oops", encoding="utf-8")
        M.load_config(P)
        assert P["config"].with_suffix(".json.broken").is_file()


@check("write_file refuses directories and preserves CRLF")
def _():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "d").mkdir()
        (root / "w.txt").write_bytes(b"a\r\nb\r\n")
        j = M.UndoJournal(root / "undo")
        t = M.AgentTools(root, j, approve=False)
        okd, msg = t.t_write(path="d", content="x")
        assert not okd, msg
        okw, _ = t.t_write(path="w.txt", content="c\nd\n")
        assert okw
        assert b"\r\n" in (root / "w.txt").read_bytes()


@check("undo restores deleted file and folder")
def _():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "f.txt").write_text("data", encoding="utf-8")
        (root / "dir").mkdir()
        (root / "dir" / "x.py").write_text("x = 1\n", encoding="utf-8")
        j = M.UndoJournal(root / "undo")
        t = M.AgentTools(root, j, approve=False)
        t.new_turn()
        assert t.t_delete(path="f.txt")[0]
        assert t.t_delete(path="dir", recursive=True)[0]
        j.flush()
        assert j.undo_last() == 2
        assert (root / "f.txt").read_text(encoding="utf-8") == "data"
        assert (root / "dir" / "x.py").is_file()


@check("sandbox blocks paths outside workdir")
def _():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "proj"
        root.mkdir()
        j = M.UndoJournal(Path(td) / "undo")
        t = M.AgentTools(root, j, approve=False, sandbox=True)
        ok_, msg = t.t_read(path="../../etc/passwd")
        assert not ok_, msg
        ok_, msg = t.t_write(path="../escape.txt", content="x")
        assert not ok_, msg


@check("23+ tools registered")
def _():
    with tempfile.TemporaryDirectory() as td:
        j = M.UndoJournal(Path(td) / "undo")
        t = M.AgentTools(Path(td), j, approve=False)
        assert len(t.tools) >= 27, len(t.tools)


@check("search_code ranks and finds")
def _():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "a.py").write_text("def important_thing():\n    pass\n", encoding="utf-8")
        (root / "b.txt").write_text("nothing here\n", encoding="utf-8")
        hits = M.search_code(root, "important_thing")
        assert hits and hits[0].line == 1, hits


@check("project_profile detects python project")
def _():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
        (root / "tests").mkdir()
        prof = M.project_profile(root)
        assert any("Python" in k for k in prof.kinds), prof.kinds
        assert prof.has_tests


@check("secrets_scan finds a token and ignores clean code")
def _():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "bad.py").write_text("KEY = 'sk-" + "a" * 28 + "'\n", encoding="utf-8")
        (root / "good.py").write_text("print('hi')\n", encoding="utf-8")
        found = M.scan_secrets(root)
        assert len(found) == 1 and found[0].pattern.startswith("OpenAI"), found


@check("memory remember/read roundtrip")
def _():
    with tempfile.TemporaryDirectory() as td:
        P = {"home": Path(td)}
        assert M.append_memory(P, "проект на Python")
        mem = M.read_memory(P)
        assert "проект на Python" in mem
        assert M.parse_memory_bullets(mem)


@check("sessions save/load/list roundtrip")
def _():
    with tempfile.TemporaryDirectory() as td:
        P = {"home": Path(td)}
        msgs = [{"role": "user", "content": "привет"},
                {"role": "assistant", "content": "здравствуйте"}]
        M.save_session(P, "20260101-000000-00001", msgs, {"x": 1})
        loaded = M.load_session(P, "20260101-000000-00001")
        assert loaded == msgs
        assert any(s["id"] == "20260101-000000-00001" for s in M.list_sessions(P))


@check("fit_messages respects budget and avoids leading tool")
def _():
    msgs = [{"role": "user", "content": "a" * 4000},
            {"role": "assistant", "content": "b" * 4000},
            {"role": "tool", "content": "c" * 4000},
            {"role": "user", "content": "short"}]
    out, dropped = M.fit_messages(msgs, 600)
    assert dropped > 0
    assert out and out[0]["role"] != "tool", out


@check("diff helpers")
def _():
    d = M.unified_diff_text("a\nb\n", "a\nc\n", "f.txt")
    assert "-b" in d and "+c" in d
    assert M.diff_stats("a\nb\n", "a\nc\n") == (1, 1)
    assert "изменений нет" in M.diff_preview("a\n", "a\n")


@check("git helpers do not crash without repo")
def _():
    with tempfile.TemporaryDirectory() as td:
        assert not M.git_available(Path(td))
        info = M.git_info(Path(td))
        assert info["ok"] is False


@check("scaffold templates")
def _():
    with tempfile.TemporaryDirectory() as td:
        n = M.scaffold_template("python-cli", "demo-app", Path(td))
        assert n >= 4
        assert (Path(td) / "pyproject.toml").is_file()
        assert (Path(td) / "src" / "demo_app" / "cli.py").is_file()


@check("run_tests detects pytest project")
def _():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "requirements.txt").write_text("", encoding="utf-8")
        (root / "tests").mkdir()
        (root / "tests" / "test_ok.py").write_text("def test_a():\n    assert 1 == 1\n",
                                                   encoding="utf-8")
        assert M.detect_test_runner(root) == "pytest"


@check("validate_config clamps temperature")
def _():
    cfg = {"temperature": 99, "flash_attn": "maybe", "extra_args": "x"}
    fixes = M.validate_config(cfg)
    assert fixes and cfg["temperature"] == 0.2 and cfg["flash_attn"] == "auto"
    assert cfg["extra_args"] == []


@check("check_dangerous flags rm -rf /")
def _():
    assert M.check_dangerous("rm -rf / --no-preserve-root")
    assert M.check_dangerous("git push --force origin main")
    assert not M.check_dangerous("ls -la")


@check("export_markdown")
def _():
    md = M.export_markdown([{"role": "user", "content": "привет"},
                            {"role": "assistant", "content": "ответ"}])
    assert "Пользователь" in md and "Агент" in md and "привет" in md


@check("todo_write normalizes statuses")
def _():
    with tempfile.TemporaryDirectory() as td:
        j = M.UndoJournal(Path(td) / "undo")
        t = M.AgentTools(Path(td), j, approve=False)
        ok_, _msg = t.t_todo(todos=[{"content": "a", "status": "completed"}, "просто строка"])
        assert ok_ and len(t.todos) == 2


def main():
    print(f"\n{PASSED} passed, {len(FAILED)} failed")
    if FAILED:
        print("Провалены:", ", ".join(FAILED))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
