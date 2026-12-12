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

FAILED: list = []
PASSED = 0


def check(name):
    def deco(fn):
        global PASSED
        try:
            fn()
        except Exception:
            FAILED.append(name)
            print(f"FAIL  {name}")
            traceback.print_exc()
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


@check("version is 2.x")
def _():
    assert M.VERSION.startswith("2."), M.VERSION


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


@check("single-file build in releases/2.0 matches root")
def _():
    single = ROOT / "releases" / "2.0" / "local_agent.py"
    assert single.is_file(), "нет releases/2.0/local_agent.py"
    assert single.read_bytes() == TARGET.read_bytes(), "single-file сборка устарела"


def main():
    print(f"\n{PASSED} passed, {len(FAILED)} failed")
    if FAILED:
        print("Провалены:", ", ".join(FAILED))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
