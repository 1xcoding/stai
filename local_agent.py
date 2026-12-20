#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
local_agent.py - локальный движок LLM с ИИ-агентом в стиле Claude Code.

Что делает:
  1. Проверяет, установлен ли llama.cpp (llama-server), и при необходимости
     скачивает готовую сборку под вашу ОС.
  2. Спрашивает ссылку на модель Hugging Face (прямая ссылка на .gguf или
     страница репозитория - тогда покажет список файлов на выбор),
     скачивает её с прогресс-баром и возможностью продолжить прерванную загрузку.
  3. Запускает llama-server и открывает ТЕРМИНАЛЬНЫЙ чат с агентом, который умеет:
       read_file / write_file / edit_file / apply_patch / list_dir / glob /
       grep / run_shell / web_fetch / todo_write
     Все изменения файлов записываются в журнал и откатываются командой /undo.

Зависимости: только стандартная библиотека Python 3.8+ (Windows / Linux / macOS).
Необязательные пакеты (psutil, certifi) ставятся автоматически при первом запуске.

Запуск ОДНОЙ командой:
    python local_agent.py        # первый запуск: выбор папки, установка, команда stai
    stai                         # все следующие запуски - из любого каталога

При первом запуске программа:
  - спрашивает ОДНУ папку программы и запоминает её;
  - создаёт в ней структуру: llama.cpp, models, undo, logs, workspace, venv;
  - ставит необязательные зависимости в venv и перезапускается уже в нём;
  - прописывает команду stai в PATH (Windows: %LOCALAPPDATA%\\Microsoft\\WindowsApps;
    если запись недоступна - своя папка плюс PATH пользователя; резерв - профиль PowerShell).

Запуск вручную:
    python local_agent.py --set-home       # заново выбрать папку программы
    python local_agent.py --home D:/ai     # указать папку разово и запомнить
    python local_agent.py --server-only    # поднять llama-server как API, без чата
    python local_agent.py --no-bootstrap   # ничего не ставить и не прописывать

Команды в чате: /help  /tools  /undo  /history  /files  /cwd <путь>
                /yes  /ask  /new  /clear  /stats  /server  /mascot  /exit

Где всё лежит (единая папка программы; выбор запоминается в
.local-agent-home.json рядом со скриптом):
    Windows: %APPDATA%\\local-agent  (по умолчанию; либо папка рядом со скриптом)
    Linux/macOS: ~/.local/share/local-agent
    Переопределить: --home, $LOCAL_AGENT_HOME, --set-home
"""

from __future__ import annotations

import argparse
import ast
import base64
import difflib
import fnmatch
import hashlib
import json
import os
import platform
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------- #
#                              КОНСТАНТЫ / ОБЩЕЕ
# --------------------------------------------------------------------------- #

APP_NAME = "local-agent"
VERSION = "2.3.0"
USER_AGENT = f"{APP_NAME}/{VERSION} (+python urllib)"
IS_WINDOWS = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")
IS_MAC = sys.platform == "darwin"

HF = "https://huggingface.co"
LLAMA_RELEASES_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest"
LLAMA_RELEASES_PAGE = "https://github.com/ggml-org/llama.cpp/releases/latest/download"
LLAMA_RELEASES_ALL = "https://github.com/ggml-org/llama.cpp/releases"
LLAMA_BUILD_PAGE = "https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md"

MAX_READ_CHARS = 120_000      # сколько символов файла отдавать модели за раз
MAX_TOOL_RESULT = 200_000     # общий предел текста в одном ответе инструмента
MAX_AGENT_STEPS = 60          # максимум итераций агента на один ход
SHELL_TIMEOUT = 180           # секунд на команду run_shell
MAX_HISTORY_MESSAGES = 60     # сколько сообщений держим в контексте
MAX_TOKENS_GUESS = 4          # грубая оценка: символов на токен (для авто-обрезки)
MAX_SESSIONS = 200            # сколько сессий хранить
MAX_NOTES = 500               # строк памяти проекта
DEFAULT_PROFILE = "default"

SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

SYSTEM_PROMPT = """\
Ты — автономный ассистент-инженер, работающий прямо в терминале пользователя.
У тебя есть доступ к инструментам, чтобы читать, создавать и изменять файлы,
искать по коду, выполнять команды в оболочке и скачивать страницы из интернета.

Правила работы:
- Чтобы что-то сделать, ты ОБЯЗАН вернуть ровно один блок с вызовом инструмента
  в таком формате:

  <tool_call>
  {"name": "read_file", "arguments": {"path": "src/app.py"}}
  </tool_call>

  Ничего, кроме этого блока (допустимы короткая мысль перед ним и несколько
  блоков подряд, если нужны независимые вызовы). Без инструментов ты не узнаешь
  содержимое файлов — догадки запрещены.
- Несколько вызовов, которые не зависят друг от друга, можно отправить в одном
  ответе: каждый в своём блоке <tool_call>.
- Доступные инструменты: {tools}

Правила безопасной работы:
- Сначала исследуй проект (list_dir, glob, grep, read_file), потом действуй.
- Для правки существующих файлов предпочитай edit_file или apply_patch,
  write_file — для новых файлов и полной перезаписи.
- Перед завершением проверяй результат: запускай тесты/сборку через run_shell,
  если это возможно.
- Не удаляй чужие данные без явной просьбы, не запускай необратимых команд.
- Для задач из нескольких шагов используй todo_write, чтобы отмечать прогресс.
- Перед сдачей работы полезно прогнать review (ревью diff) и auto_fix (оформление),
  а синтаксис проверяет lint.
- Файлы относительны к рабочей папке проекта.
- Когда задача выполнена, кратко отчитайся: что сделано, какие файлы затронуты,
  что осталось. Не вызывай инструменты в финальном ответе.
- Отвечай на языке пользователя, компактно и по делу.
"""

# --------------------------------------------------------------------------- #
#                                   ЦВЕТА
# --------------------------------------------------------------------------- #

def enable_vt_mode() -> bool:
    """Включает escape-последовательности (цвета) в консоли Windows 10+."""
    if IS_WINDOWS and _live_terminal():
        try:
            import ctypes
            k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            for handle in (-11, -12):
                h = k32.GetStdHandle(handle)
                mode = ctypes.c_uint32()
                if k32.GetConsoleMode(h, ctypes.byref(mode)):
                    k32.SetConsoleMode(h, mode.value | 0x0004)
        except Exception:
            return False
    return True


def _live_terminal() -> bool:
    try:
        return sys.stdout is not None and sys.stdout.isatty()
    except Exception:
        return False


class C:
    """Цвета. При отсутствии TTY или NO_COLOR выводятся пустые строки."""

    enabled = bool(_live_terminal()) and not os.environ.get("NO_COLOR")

    # заготовки на случай вызова _colors() до инициализации атрибутов
    RESET = BOLD = DIM = ITALIC = UNDERLINE = ""
    RED = GREEN = YELLOW = BLUE = MAGENTA = CYAN = WHITE = GREY = ""
    BRED = BGREEN = BYELLOW = BBLUE = BMAGENTA = BCYAN = BWHITE = ""

    @classmethod
    def _w(cls, code: str) -> str:
        return f"\x1b[{code}m" if cls.enabled else ""

    def __new__(cls, *_a: Any, **_k: Any) -> "C":  # статический класс
        raise TypeError("C не инстанцируется")


def _colors() -> None:
    names = {
        "RESET": "0", "BOLD": "1", "DIM": "2", "ITALIC": "3", "UNDERLINE": "4",
        "RED": "31", "GREEN": "32", "YELLOW": "33", "BLUE": "34",
        "MAGENTA": "35", "CYAN": "36", "WHITE": "37", "GREY": "90",
        "BRED": "91", "BGREEN": "92", "BYELLOW": "93", "BBLUE": "94",
        "BMAGENTA": "95", "BCYAN": "96", "BWHITE": "97",
    }
    for k, v in names.items():
        setattr(C, k, C._w(v))


_colors()


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def _win_size() -> Tuple[int, int]:
    try:
        size = shutil.get_terminal_size((100, 30))
        return max(40, size.columns), size.lines
    except Exception:
        return 100, 30


def _disp_width(s: str) -> int:
    w = 0
    for ch in s:
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            w += 2
        else:
            w += 1
    return w


def _clip(s: str, width: int) -> str:
    out = []
    w = 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > width:
            break
        out.append(ch)
        w += cw
    return "".join(out)


def _tint(text: str, color: str) -> str:
    return f"{color}{text}{C.RESET}"


def banner() -> None:
    art = r"""
  _                _     _                _   
 | |   ___   ___  | |   / \   __ _  ___ _ __ | |_ 
 | |  / _ \ / __| | |  / _ \ / _` |/ _ \ '_ \| __|
 | |_| (_) | (__  | | / ___ \ (_| |  __/ | | | |_ 
 |_(_)\___/ \___| |_|/_/   \_\__, |\___|_| |_|\__|
                             |___/                """
    w, _ = _win_size()
    print(_tint(art, C.BCYAN))
    title = f"{APP_NAME} v{VERSION} — локальные модели + ИИ-агент"
    print(_tint(title, C.BOLD))
    print(_tint("─" * min(w, _disp_width(title)), C.GREY))
    print()


def rule(title: str = "") -> None:
    w, _ = _win_size()
    if title:
        print(f"\n{C.BCYAN}── {title} " + "─" * max(0, w - _disp_width(title) - 5) + C.RESET)
    else:
        print(f"{C.GREY}" + "─" * min(w, 100) + C.RESET)


def note(msg: str) -> None:
    print(f"{C.BBLUE}ℹ{C.RESET} {msg}")


def ok(msg: str) -> None:
    print(f"{C.BGREEN}✔{C.RESET} {msg}")


def warn(msg: str) -> None:
    print(f"{C.BYELLOW}⚠{C.RESET} {msg}")


def err(msg: str) -> None:
    print(f"{C.BRED}✖{C.RESET} {msg}", file=sys.stderr)


# --------------------------------------------------------------------------- #
#                                 ASCII-ГРАФИКА
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
#                          МАСКОТ «НЕЙРО» 🐱
# --------------------------------------------------------------------------- #

MASCOT_NAME = "Нейро"


class Mascot:
    """Рисует и анимирует маскота Нейро в терминале."""

    FACES = {
        "idle":    "=^.^=",
        "happy":   "=^o^=",
        "wink":    "=^-^=",
        "think":   "=.-.=",
        "works":   "=o.o=",
        "blink":   "=-.-=",
        "error":   "=x.x=",
        "sleep":   "=u.u=",
        "wow":     "=O.O=",
        "sad":     "=T.T=",
        "proud":   "=^v^=",
        "box":     ("/\\_/\\", "( o.o )", " > ^ <"),
    }
    SPIN = SPINNER_FRAMES
    tty = False
    enabled = True
    face = "idle"

    # -- маленькие формы --------------------------------------------------- #
    @classmethod
    def line(cls, face: Optional[str] = None) -> str:
        return cls.FACES.get(face or cls.face, cls.FACES["idle"])

    @classmethod
    def say(cls, text: str = "", face: Optional[str] = None) -> None:
        """Реакция маскота на событие агента (одна строка после ответа)."""
        if not cls.tty:
            return
        f = face or cls.face
        color = C.RED if f in ("error", "sad") else (C.CYAN if f in ("think", "works") else C.MAGENTA)
        msg = _clip(text, max(20, _win_size()[0] - 20)) if text else ""
        sys.stdout.write(f"  {color}{cls.line(f)}{C.RESET} {C.GREY}{msg}{C.RESET}\n")
        sys.stdout.flush()

    @classmethod
    def box(cls, width: int = 0) -> str:
        top, face, paws = cls.FACES["box"]
        return "\n".join([f"  {C.BMAGENTA}{top}{C.RESET}",
                          f"  {C.BMAGENTA}{face}{C.RESET}",
                          f"  {C.BMAGENTA}{paws}{C.RESET}"])

    # -- кадры для анимаций ------------------------------------------------ #
    @staticmethod
    def chase_frame(pos: int, width: int) -> str:
        """Кот бежит по строке (pos 0..2*width): туда, затем обратно."""
        width = max(10, width)
        if pos < width:
            idx, trail_side, run = pos, -1, "happy"
        else:
            idx, trail_side, run = 2 * width - pos, +1, "wink"
        trail = " " * max(0, width - idx) if trail_side < 0 else ""
        right = "" if trail_side < 0 else " " * max(0, width - idx)
        dots = "·" * min(idx, 6)
        if trail_side < 0:
            return f"{trail}{dots}{C.BMAGENTA}{Mascot.line(run)}{C.RESET}{right}"
        return f"{trail}{C.BMAGENTA}{Mascot.line(run)}{C.RESET}{dots}{right}"

    @staticmethod
    def jump_frame(stage: int) -> str:
        """Прыжок: присед → вверх → вниз, с искрами."""
        seq = [
            ("  ᵕᵕ ", "=.-.="),
            (" ✧   ", "=^o^="),
            ("   ✧ ", "=^v^="),
            (" ᵕᵕ  ", "=^.^="),
        ]
        sparks, art = seq[stage % len(seq)]
        return f"{C.BYELLOW}{sparks}{C.RESET}{C.BMAGENTA}{art}{C.RESET}"

    @staticmethod
    def wave_frame(step: int) -> str:
        """Машет лапой: \\ / \\ /"""
        paws = ("\\", "/")
        phase = paws[step % 2]
        body = Mascot.line("happy" if step % 4 < 2 else "wink")
        return f"  {C.BCYAN}{phase}{C.RESET} {C.BMAGENTA}{body}{C.RESET}"

    @staticmethod
    def sleep_frame(step: int) -> str:
        """Спит и «дышит» (z летают)."""
        zs = ["   ", "  z", " zz", "zzz"][step % 4]
        return f"  {C.BMAGENTA}{Mascot.line('sleep')}{C.RESET} {C.GREY}{zs}{C.RESET}"

    # -- анимации ---------------------------------------------------------- #
    @staticmethod
    def _frame(line: Optional[str], seconds: float) -> None:
        """Рисует кадр в текущей строке (перезапись + обрезка остатка)."""
        if line is None:
            sys.stdout.write("\r" + " " * max(1, _win_size()[0] - 1) + "\r")
        else:
            body = line + C.RESET
            pad = max(0, _win_size()[0] - 1 - _disp_width(strip_ansi(body)))
            sys.stdout.write("\r" + body + " " * pad + "\r")
        sys.stdout.flush()
        if seconds:
            time.sleep(seconds)

    @classmethod
    def _play(cls, render: Callable[[int], str], frames: int, delay: float,
              final: str) -> None:
        try:
            for i in range(frames):
                cls._frame(render(i), delay)
        except KeyboardInterrupt:
            pass
        cls._frame(final, 0)

    @classmethod
    def intro(cls) -> None:
        """«Нейро на связи» печатается по буквам + подмигивание."""
        text = f"{MASCOT_NAME} на связи"
        if not cls.tty:
            print(f"  =^.^= {text}")
            return

        def render(i: int) -> str:
            shown = text[: min(i, len(text))]
            cursor = "▌" if i < len(text) else ""
            face = "wink" if i >= len(text) else "idle"
            return (f"  {C.BMAGENTA}{cls.line(face)}{C.RESET} " +
                    _tint(shown, C.BOLD) + _tint(cursor, C.MAGENTA))

        cls._play(render, len(text) + 8, 0.035,
                  f"  {C.BMAGENTA}{cls.line('happy')}{C.RESET} {C.BOLD}{text}{C.RESET}")

    @classmethod
    def wave(cls, rounds: int = 2) -> None:
        """Машет лапой (в ответ на приветствие пользователя)."""
        if not cls.tty:
            return
        cls._play(lambda i: cls.wave_frame(i),
                  rounds * 4, 0.12,
                  f"  {C.BMAGENTA}{cls.line('happy')}{C.RESET}")

    @classmethod
    def run(cls) -> None:
        """Кот пробегает по экрану — во время загрузки llama.cpp / модели."""
        if not cls.tty:
            return
        width = max(20, min(56, _win_size()[0] - 8))
        cls._play(lambda i: cls.chase_frame(i, width),
                  width * 2 + 1, 0.012,
                  f"  {C.BMAGENTA}{cls.line('idle')}{C.RESET}")

    @classmethod
    def jump(cls, face: str = "happy") -> None:
        """Радостный прыжок с искрами — после успешной задачи."""
        if not cls.tty:
            return
        cls._play(lambda i: cls.jump_frame(i), 8, 0.09,
                  f"  {C.BMAGENTA}{cls.line(face)}{C.RESET}")

    @classmethod
    def sleep(cls, seconds: float = 1.2) -> None:
        """«Спит» — когда что-то долго не происходит."""
        if not cls.tty:
            return
        cls._play(lambda i: cls.sleep_frame(i), int(seconds / 0.25), 0.25,
                  f"  {C.BMAGENTA}{cls.line('sleep')}{C.RESET}")

    @classmethod
    def draw_help(cls) -> None:
        print(f"  {C.BMAGENTA}{cls.line('idle')}{C.RESET} {C.BOLD}{MASCOT_NAME}{C.RESET}"
              f" — кот-помощник: читает, пишет и правит файлы, ищет код и запускает команды.")


class MascotAnim:
    """Живая строка-анимация маскота в одной строке терминала."""

    def __init__(self, label: str = "думаю", working: bool = True,
                 force_tty: bool = False) -> None:
        self.label = label
        self.working = working
        self.stop_ev = threading.Event()
        # анимация не рисуется, если терминал не интерактивный
        self.tty = bool(force_tty or (_live_terminal() and Mascot.enabled))
        self.live = bool(_live_terminal()) and Mascot.enabled
        self.t0 = time.time()
        self.th = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> "MascotAnim":
        if self.live:
            self.th.start()
        elif self.working and not self.tty:
            print(f"  {self.label}…", flush=True)
        return self

    def _frame(self, i: int) -> Tuple[str, str]:
        # 12 тактов: думает → барабанит лапами → мигает → думает → мигает
        beat = i % 12
        spin = Mascot.SPIN[i % len(Mascot.SPIN)]
        if not self.working:
            if beat == 5 or beat == 11:
                return Mascot.line("blink"), spin
            return Mascot.line("idle"), Mascot.SPIN[(i * 2) % len(Mascot.SPIN)]
        if beat < 2:
            return Mascot.line("think"), spin
        if beat < 5:
            return Mascot.line("works"), spin
        if beat == 5:
            return Mascot.line("blink"), spin
        if beat < 9:
            return Mascot.line("think"), Mascot.SPIN[(i * 3) % len(Mascot.SPIN)]
        if beat == 10:
            return Mascot.line("blink"), spin
        return Mascot.line("idle"), spin

    def _build_line(self, i: int) -> str:
        art, spin = self._frame(i)
        dt = time.time() - self.t0
        return (f"  {C.BMAGENTA}{art}{C.RESET} {C.BCYAN}{spin}{C.RESET} "
                f"{self.label}… {C.GREY}{dt:4.0f}с{C.RESET}")

    def _run(self) -> None:
        i = 0
        while not self.stop_ev.is_set():
            if self.tty:
                try:
                    self._frame_draw(self._build_line(i))
                except Exception:
                    return
            i += 1
            time.sleep(0.09)

    def _frame_draw(self, line: str) -> None:
        pad = max(0, _win_size()[0] - 1 - _disp_width(strip_ansi(line)))
        sys.stdout.write("\r" + line + C.RESET + " " * pad)
        sys.stdout.flush()

    def stop(self) -> None:
        if self.stop_ev.is_set():
            return
        self.stop_ev.set()
        if self.th.is_alive():
            self.th.join(timeout=1)
        if self.tty:
            try:
                sys.stdout.write("\r" + " " * max(10, _win_size()[0] - 1) + "\r")
                sys.stdout.flush()
            except Exception:
                pass

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

    def celebrate(self, face: str = "happy", text: str = "") -> None:
        """Короткая реакция маскота вместо строки анимации."""
        self.stop()
        if not text:
            return
        if self.tty:
            sys.stdout.write(f"  {C.BMAGENTA}{Mascot.line(face)}{C.RESET} "
                             f"{C.GREY}{_clip(text, 100)}{C.RESET}\n")
        else:
            sys.stdout.write(f"  {text}\n")
        sys.stdout.flush()


# --------------------------------------------------------------------------- #
#                ДОМАШНЯЯ ДИРЕКТОРИЯ: ВСЁ ПРОГРАММЫ В ОДНОМ МЕСТЕ
# --------------------------------------------------------------------------- #

IS_FROZEN = bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Папка программы: каталог exe в сборке, каталог скрипта в исходниках."""
    if IS_FROZEN:
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def main_script_path() -> Path:
    """Что запускать повторно/прописывать в launcher: exe или local_agent.py."""
    return Path(sys.executable).resolve() if IS_FROZEN else Path(__file__).resolve()


HOME_POINTER = app_dir() / ".local-agent-home.json"
HOME_DIR_MARKERS = ("llama.cpp", "models", "tmp", "undo", "config.json", "venv")
SCRIPTS_DIR = app_dir() / "scripts"
STAI_SHIM_MARK = ".stai-shim.json"

# Встроенный шаблон launcher'а: нужен, когда scripts/stai.py отсутствует
# (запуск одним файлом). Логика поиска local_agent.py совпадает с scripts/stai.py.
LAUNCHER_TEMPLATE = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stai - точка входа команды `stai` (сгенерировано local_agent.py)."""
from __future__ import annotations
import json, os, runpy, sys
from pathlib import Path
HERE = Path(__file__).resolve()
def _candidates():
    out = []
    for env_name in ("LOCAL_AGENT_MAIN", "LOCAL_AGENT_SCRIPT"):
        val = os.environ.get(env_name, "").strip()
        if val:
            out.append(Path(val).expanduser())
    try:
        state = json.loads((HERE.parent.parent / "state.json").read_text(encoding="utf-8"))
        if isinstance(state, dict):
            saved = str(state.get("main_script") or "").strip()
            if saved:
                out.append(Path(saved).expanduser())
    except Exception:
        pass
    bases = [Path.cwd(), HERE.parent, HERE.parent.parent,
             HERE.parent.parent.parent, HERE.parent.parent.parent.parent]
    for base in bases:
        for depth in range(4):
            out.append(base.joinpath(*([".."] * depth)) / "local_agent.py")
    return out
main_script = None
for cand in _candidates():
    try:
        if cand.is_file():
            main_script = cand.resolve()
            break
    except OSError:
        continue
if main_script is None:
    sys.stderr.write("Не найден local_agent.py. Укажите: LOCAL_AGENT_MAIN=/путь/local_agent.py\\n")
    raise SystemExit(2)
sys.argv = [str(main_script), *sys.argv[1:]]
try:
    runpy.run_path(str(main_script), run_name="__main__")
except KeyboardInterrupt:
    raise SystemExit(130)
'''
VENV_EXE_WIN = ("Scripts", "python.exe")
VENV_EXE_POSIX = ("bin", "python")
ALIAS_UNIX_NAMES = ("stai", "stai.sh")


def resolve_home() -> Optional[Path]:
    """Папка из окружения или запомненного выбора. None => первый запуск."""
    env = os.environ.get("LOCAL_AGENT_HOME", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    try:
        data = json.loads(HOME_POINTER.read_text(encoding="utf-8"))
        saved = str((data or {}).get("home") or "").strip()
        if saved:
            return Path(saved).expanduser().resolve()
    except Exception:
        pass
    return None


def default_home() -> Path:
    """Куда ставим «по умолчанию» — стандартный каталог приложения."""
    if IS_WINDOWS:
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_NAME
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


def portable_home() -> Path:
    """Домашняя папка рядом со скриптом (режим «на флешке»)."""
    return app_dir() / APP_NAME


def candidate_homes() -> List[Path]:
    """Разумные варианты папки для режима «сразу Enter»."""
    out: List[Path] = []
    if IS_WINDOWS:
        # Windows ограничивает путь для длинных имён > 260 символов, папка в профиле
        # обычно заметно короче — поэтому на первом месте %APPDATA%\local-agent
        out.append(default_home())
        out.append(portable_home())
        if Path.home().is_dir():
            out.append(Path.home() / APP_NAME)
    else:
        out.extend([default_home(), portable_home()])
    uniq: List[Path] = []
    for p in out:
        try:
            rp = p.resolve()
        except Exception:
            continue
        if rp not in uniq:
            uniq.append(rp)
    return uniq


def home_paths(home: Optional[Path] = None) -> Dict[str, Path]:
    """ЕДИНАЯ папка программы: модели, бинарники, конфиг, логи, откаты, venv."""
    home = Path(home).expanduser().resolve() if home else resolve_home()
    if home is None:
        home = default_home()
    return {
        "home": home,
        "bin": home / "llama.cpp",
        "models": home / "models",
        "tmp": home / "tmp",
        "workspace": home / "workspace",
        "config": home / "config.json",
        "undo": home / "undo",
        "last_model": home / "last_model.txt",
        "logs": home / "logs",
        "venv": home / "venv",
        "state": home / "state.json",
    }


def ensure_dirs(P: Dict[str, Path]) -> None:
    for key in ("home", "bin", "models", "tmp", "workspace", "undo", "logs"):
        try:
            P[key].mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise RuntimeError(f"Не удалось создать папку {P[key]}: {e}") from e


def save_home_pointer(home: Path) -> bool:
    """Запоминает выбор каталога рядом со скриптом, чтобы следующий запуск был молчаливым."""
    try:
        HOME_POINTER.parent.mkdir(parents=True, exist_ok=True)
        prev: Dict[str, Any] = {}
        if HOME_POINTER.is_file():
            try:
                prev = json.loads(HOME_POINTER.read_text(encoding="utf-8")) or {}
            except Exception:
                prev = {}
        prev.update({"home": str(home), "updated": datetime.now().isoformat(timespec="seconds")})
        tmp = HOME_POINTER.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(prev, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, HOME_POINTER)
        return True
    except Exception as e:
        warn(f"Не удалось сохранить выбор каталога ({HOME_POINTER}): {e}")
        return False


def load_state(P: Dict[str, Path]) -> Dict[str, Any]:
    try:
        data = json.loads(P["state"].read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(P: Dict[str, Path], state: Dict[str, Any]) -> None:
    try:
        ensure_dirs(P)
        tmp = P["state"].with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, P["state"])
    except Exception as e:
        warn(f"Не удалось сохранить состояние: {e}")


def dir_is_ours(home: Path) -> bool:
    if not home.is_dir():
        return False
    try:
        return any((home / m).exists() for m in HOME_DIR_MARKERS)
    except OSError:
        return False


def dir_is_emptyish(home: Path) -> bool:
    if not home.exists():
        return True
    try:
        return not any(home.iterdir())
    except OSError:
        return False


def dir_writable(home: Path) -> bool:
    probe = None
    try:
        home.mkdir(parents=True, exist_ok=True)
        probe = home / f".write-test-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        try:
            if probe is not None:
                probe.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _canon(p: Path) -> Tuple[str, ...]:
    return tuple(x.lower() for x in p.resolve().parts)


def _is_inside(child: Path, parent: Path) -> bool:
    c, p = _canon(child), _canon(parent)
    return len(c) >= len(p) and c[: len(p)] == p


def _copy_tree(src: Path, dst: Path, log: Optional[Callable[[str], None]] = None) -> int:
    dst.mkdir(parents=True, exist_ok=True)
    n = 0
    for item in src.iterdir():
        target = dst / item.name
        try:
            if item.is_dir():
                n += _copy_tree(item, target, log)
            else:
                shutil.copy2(item, target)
                n += 1
        except OSError as e:
            if log:
                log(f"пропуск {item}: {e}")
    return n


def migrate_home(src: Path, dst: Path) -> int:
    """Переносит содержимое старой папки программы в новую (модели не копируются дважды)."""
    if not src.exists():
        return 0
    moved = 0
    for item in src.iterdir():
        target = dst / item.name
        try:
            if item.is_dir():
                if target.exists():
                    moved += _copy_tree(item, target, warn)
                else:
                    try:
                        shutil.move(str(item), str(target))
                        moved += 1
                    except OSError:
                        moved += _copy_tree(item, target, warn)
            else:
                if target.exists():
                    continue
                shutil.copy2(item, target)
                moved += 1
        except OSError as e:
            warn(f"Не удалось перенести {item.name}: {e}")
    return moved


def setup_home_interactive(path_arg: str = "") -> Path:
    """Первичная настройка: выбрать ОДНУ папку программы и запомнить её."""
    rule("Папка программы")
    print(f"  {C.GREY}Всё будет храниться в одном каталоге: llama.cpp, модели, конфиг,")
    print(f"  логи, журнал откатов, venv и рабочая папка агента.{C.RESET}")

    if path_arg:
        home = Path(path_arg).expanduser()
        if not dir_writable(home):
            err(f"В папку нельзя писать: {home}")
            raise SystemExit(1)
        save_home_pointer(home)
        ok(f"Папка программы: {home.resolve()}")
        return home.resolve()

    suggested = candidate_homes()
    for i, cand in enumerate(suggested, 1):
        mark = ""
        if dir_is_ours(cand):
            mark = f"  {C.GREEN}← уже настроена{C.RESET}"
        elif not dir_is_emptyish(cand):
            mark = f"  {C.GREY}(папка не пуста){C.RESET}"
        print(f"  {C.CYAN}{i}{C.RESET}) {cand}{mark}")
    print(f"  {C.CYAN}{len(suggested) + 1}{C.RESET}) указать свой путь")

    while True:
        v = ask("Выберите папку программы", "1")
        try:
            n = int(v)
        except ValueError:
            n = -1
        if 1 <= n <= len(suggested):
            home = suggested[n - 1]
        elif n == len(suggested) + 1:
            raw = ask("Полный путь к папке")
            if not raw:
                err("Пустой путь.")
                continue
            home = Path(raw).expanduser()
        else:
            err("Введите номер из списка.")
            continue

        home = home.resolve()
        # сначала проверяем, что папка вообще доступна на запись,
        # и только потом спрашиваем об уже существующих данных
        if not dir_writable(home):
            err(f"В папку нельзя писать: {home}. Выберите другую.")
            continue
        if dir_is_ours(home) and not ask_yes_no(
                f"В {home} уже есть данные программы — использовать их?", True):
            continue
        break

    # перенос из старой папки по умолчанию, если она есть и это другая папка
    legacy = default_home().resolve()
    if legacy != home and dir_is_ours(legacy):
        if ask_yes_no(f"Перенести данные из {legacy}?", True):
            n = migrate_home(legacy, home)
            if n:
                ok(f"Перенесено объектов: {n}")

    ensure_dirs(home_paths(home))
    save_home_pointer(home)
    ok(f"Папка программы: {home}")
    return home


# --------------------------------------------------------------------------- #
#           ЗАПУСК ОДНОЙ КОМАНДОЙ: ЗАВИСИМОСТИ, VENV И АЛИАС `stai`
# --------------------------------------------------------------------------- #

CORE_DEPS: List[Tuple[str, str]] = []   # (модуль, pip-имя); ядро работает на stdlib
OPTIONAL_DEPS: List[Tuple[str, str]] = [
    ("psutil", "psutil"),               # детектор железа в _hw_probe.py
    ("certifi", "certifi"),             # надёжный HTTPS на macOS/Windows
]
SKIP_BOOTSTRAP_ENV = "LOCAL_AGENT_NO_BOOTSTRAP"
LAUNCHERS = (".cmd", ".bat", ".sh", ".ps1", ".py")
REQUIRED_PY = (3, 8)


def module_available(name: str) -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def missing_modules(deps: Sequence[Tuple[str, str]]) -> List[Tuple[str, str]]:
    return [(m, p) for m, p in deps if not module_available(m)]


def venv_python(P: Dict[str, Path]) -> Optional[Path]:
    for parts in (VENV_EXE_WIN, VENV_EXE_POSIX):
        cand = P["venv"].joinpath(*parts)
        if cand.is_file():
            return cand
    return None


def running_in_venv(P: Dict[str, Path]) -> bool:
    vp = venv_python(P)
    if not vp:
        return False
    try:
        return Path(sys.executable).resolve() == vp.resolve()
    except Exception:
        return False


def pip_install(py: Path, packages: Sequence[str], timeout: int = 600) -> Tuple[bool, str]:
    if not packages:
        return True, ""
    cmd = [str(py), "-m", "pip", "install", "--disable-pip-version-check",
           "--no-input", *packages]
    note("Устанавливаю: " + " ".join(packages))
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL)
    except Exception as e:
        return False, str(e)
    if res.returncode != 0:
        tail = strip_ansi((res.stderr or res.stdout or "")).strip().splitlines()[-12:]
        return False, "\n".join(tail)
    return True, ""


def create_venv(P: Dict[str, Path]) -> Optional[Path]:
    """Создаёт venv в папке программы. Возвращает python из него или None."""
    note(f"Создаю виртуальное окружение в {P['venv']}…")
    P["venv"].parent.mkdir(parents=True, exist_ok=True)
    try:
        res = subprocess.run([sys.executable, "-m", "venv", str(P["venv"])],
                             capture_output=True, text=True, timeout=300,
                             stdin=subprocess.DEVNULL)
        if res.returncode != 0:
            warn("venv не создался: " + strip_ansi((res.stderr or "").strip().splitlines()[-1]
                                                   if res.stderr.strip() else "неизвестная ошибка"))
            return None
    except Exception as e:
        warn(f"venv не создался: {e}")
        return None
    py = venv_python(P)
    if not py:
        warn("venv создан, но python внутри не найден.")
        return None
    # в venv без pip доустанавливаем его
    try:
        chk = subprocess.run([str(py), "-m", "pip", "--version"], capture_output=True,
                             text=True, timeout=120, stdin=subprocess.DEVNULL)
        if chk.returncode != 0:
            subprocess.run([str(py), "-m", "ensurepip", "--upgrade"], capture_output=True,
                           text=True, timeout=180, stdin=subprocess.DEVNULL)
    except Exception:
        pass
    ok(f"Виртуальное окружение готово: {py}")
    return py


def package_initialized(P: Dict[str, Path]) -> bool:
    st = load_state(P)
    return bool(st.get("initialized")) and bool(st.get("alias"))


def bootstrap(P: Dict[str, Path], auto: bool = True) -> None:
    """Первый запуск: поставить зависимости в venv, настроить окружение, прописать `stai`.

    Вызывается один раз. Если создаётся venv, скрипт перезапускает сам себя
    интерпретатором из venv (через env-флаг — без зацикливания), поэтому все
    последующие запуски требуют только одной команды: stai.
    """
    rule("Первичная настройка")
    if sys.version_info[:2] < REQUIRED_PY:
        warn(f"Рекомендуется Python {REQUIRED_PY[0]}.{REQUIRED_PY[1]}+; запущен "
             f"{sys.version_info.major}.{sys.version_info.minor}. Продолжаю на stdlib.")

    state = load_state(P)
    state["main_script"] = str(main_script_path())
    save_state(P, state)

    if IS_FROZEN:
        # в exe уже лежит интерпретатор и все модули: venv/pip не нужны
        bootstrap_frozen(P)
        return

    # venv уже есть, а мы не в нём — сразу перезапускаемся в нём
    existing_venv = venv_python(P)
    if existing_venv and not running_in_venv(P):
        relaunch_in_venv(P, existing_venv)

    need_core = missing_modules(CORE_DEPS)
    need_opt = missing_modules(OPTIONAL_DEPS)

    # 1) venv: создаём, только если зависимостей реально не хватает
    if not running_in_venv(P):
        if need_core or (need_opt and auto):
            note("Ставлю зависимости один раз, чтобы запуск шёл одной командой…")
            venv_py = create_venv(P)
            if venv_py:
                relaunch_in_venv(P, venv_py)
            else:
                warn("Работаю на системном Python (без venv).")
        else:
            ok("Внешние зависимости не требуются — работаю на стандартной библиотеке.")

    got_venv = running_in_venv(P)
    if got_venv:
        miss = missing_modules(OPTIONAL_DEPS)
        if miss:
            good, tail = pip_install(Path(sys.executable), [p for _, p in miss])
            if good:
                ok("Дополнительные пакеты установлены: " + ", ".join(p for _, p in miss))
            else:
                warn(f"Часть пакетов не установилась (не критично):\n{tail}")
        else:
            ok("Зависимости на месте.")

    # 2) команда stai
    alias_ok = False
    try:
        alias_ok = register_alias(P)
    except Exception as e:
        warn(f"Не удалось прописать команду stai: {e}")

    # 3) окружение оболочки (резервный alias в профиле PowerShell + LOCAL_AGENT_HOME)
    try:
        setup_shell_env(P)
    except Exception as e:
        warn(f"Не удалось настроить окружение оболочки: {e}")

    st = load_state(P)
    st.update({
        "initialized": True,
        "python": sys.executable,
        "venv": str(P["venv"]) if got_venv else "",
        "main_script": str(main_script_path()),
        "alias": bool(alias_ok or st.get("alias")),
        "initialized_at": datetime.now().isoformat(timespec="seconds"),
    })
    save_state(P, st)

    print()
    if alias_ok:
        ok("Настройка завершена. Запуск из любого каталога: " + C.BOLD + "stai" + C.RESET)
        print(f"  {C.GREY}Если в текущем терминале команда не видна — откройте новое окно.{C.RESET}")
    else:
        warn("Команда stai не прописана. Запасной запуск одной командой:")
        print(f"  {C.GREY}{' '.join(launch_cmd())}{C.RESET}")


def bootstrap_frozen(P: Dict[str, Path]) -> None:
    """Настройка для собранного exe: без venv и pip, только alias и окружение."""
    alias_ok = False
    try:
        alias_ok = register_alias(P)
    except Exception as e:
        warn(f"Не удалось прописать команду stai: {e}")
    try:
        setup_shell_env(P)
    except Exception as e:
        warn(f"Не удалось настроить окружение оболочки: {e}")
    st = load_state(P)
    st.update({
        "initialized": True,
        "python": "",
        "venv": "",
        "main_script": str(main_script_path()),
        "alias": bool(alias_ok or st.get("alias")),
        "initialized_at": datetime.now().isoformat(timespec="seconds"),
    })
    save_state(P, st)
    print()
    if alias_ok:
        ok("Настройка завершена. Запуск из любого каталога: " + C.BOLD + "stai" + C.RESET)
        print(f"  {C.GREY}Если в текущем терминале команда не видна — откройте новое окно.{C.RESET}")
    else:
        warn("Команда stai не прописана. Запасной запуск одной командой:")
        print(f"  {C.GREY}{' '.join(launch_cmd())}{C.RESET}")


def relaunch_in_venv(P: Dict[str, Path], venv_py: Path) -> None:
    """Перезапуск того же скрипта интерпретатором из venv (без зацикливания)."""
    if IS_FROZEN:
        return  # собранная программа уже содержит всё нужное
    target = Path(__file__).resolve()
    # --home передаём только если папку задали явно/запомнили, иначе
    # перезапуск мог бы принять временное значение за пользовательский выбор
    args = [str(venv_py), str(target)]
    if os.environ.get("LOCAL_AGENT_HOME", "").strip():
        args += ["--home", str(P["home"])]
    args += sys.argv[1:]
    env = dict(os.environ)
    env["LOCAL_AGENT_BOOTSTRAPPED"] = "1"
    env["LOCAL_AGENT_HOME"] = str(P["home"])
    note(f"Перезапускаю в venv: {venv_py}")
    try:
        res = subprocess.run(args, env=env)
        raise SystemExit(res.returncode)
    except OSError as e:
        warn(f"Не удалось перезапуститься в venv ({e}) — продолжаю на {sys.executable}")


def launcher_script(P: Dict[str, Path]) -> Path:
    """Точка входа для алиаса: <домашняя папка>/scripts/stai.py."""
    return P["home"] / "scripts" / "stai.py"


def launch_cmd() -> List[str]:
    """Резервная команда на случай, если алиас не прописался."""
    if IS_FROZEN:
        return [str(main_script_path())]
    if IS_WINDOWS:
        return [sys.executable, str(Path(__file__).resolve())]
    py = sys.executable or "python3"
    return [py, str(Path(__file__).resolve())]


def _resolve_python_for_alias(P: Dict[str, Path], recorded: str = "") -> str:
    vp = venv_python(P)
    if vp:
        return str(vp)
    for cand in (recorded, sys.executable, shutil.which("python"), shutil.which("python3"),
                 shutil.which("py")):
        if cand and Path(cand).exists():
            return str(cand)
    return sys.executable or "python3"


def _install_frozen_launchers(P: Dict[str, Path]) -> List[Path]:
    """Собранная программа (exe) не нуждается в Python — шимы зовут сам exe."""
    exe = str(main_script_path())
    made: List[Path] = []
    if IS_WINDOWS:
        cmd = P["home"] / "stai.cmd"
        cmd.write_text(
            "@echo off\r\n"
            "rem local-agent launcher (autogenerated)\r\n"
            f'"{exe}" %*\r\n',
            encoding="ascii", newline="")
        made.append(cmd)
        ps1 = P["home"] / "stai.ps1"
        ps1.write_text(
            "# local-agent launcher (autogenerated)\n"
            f'& "{exe}" @args\n'
            "exit $LASTEXITCODE\n",
            encoding="utf-8-sig")
        made.append(ps1)
    else:
        sh = P["home"] / "stai.sh"
        sh.write_text(
            "#!/bin/sh\n# local-agent launcher (autogenerated)\n"
            f'exec "{exe}" "$@"\n',
            encoding="utf-8")
        try:
            sh.chmod(0o755)
        except OSError:
            pass
        made.append(sh)
    st = load_state(P)
    st["main_script"] = exe
    save_state(P, st)
    return made


def install_launchers(P: Dict[str, Path], python_exe: str) -> List[Path]:
    """Создаёт файлы-шорткаты (stai.cmd / stai.ps1 / stai.sh) в папке программы."""
    scripts = P["home"] / "scripts"
    try:
        scripts.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise RuntimeError(f"Нет доступа к {scripts}: {e}") from e
    if IS_FROZEN:
        return _install_frozen_launchers(P)
    launcher = scripts / "stai.py"
    src = SCRIPTS_DIR / "stai.py"
    if src.resolve() != launcher.resolve():
        if src.is_file():
            shutil.copy2(src, launcher)
        elif not launcher.is_file():
            # одного файла достаточно: пишем встроенный шаблон
            launcher.write_text(LAUNCHER_TEMPLATE, encoding="utf-8")
    made: List[Path] = []
    if IS_WINDOWS:
        cmd = P["home"] / "stai.cmd"
        # только ASCII: cmd.exe в OEM-кодировке неверно читает UTF-8 кириллицу
        cmd.write_text(
            "@echo off\r\n"
            "rem local-agent launcher (autogenerated)\r\n"
            f'"{python_exe}" "{launcher}" %*\r\n',
            encoding="ascii", newline="")
        made.append(cmd)
        ps1 = P["home"] / "stai.ps1"
        ps1.write_text(
            "# local-agent launcher (autogenerated)\n"
            f'& "{python_exe}" "{launcher}" @args\n'
            "exit $LASTEXITCODE\n",
            encoding="utf-8-sig")
        made.append(ps1)
    else:
        sh = P["home"] / "stai.sh"
        sh.write_text(
            "#!/bin/sh\n# local-agent launcher (autogenerated)\n"
            f'exec "{python_exe}" "{launcher}" "$@"\n',
            encoding="utf-8")
        try:
            sh.chmod(0o755)
        except OSError:
            pass
        made.append(sh)
    st = load_state(P)
    st["main_script"] = str(main_script_path())
    save_state(P, st)
    return made


def user_bin_dir() -> Path:
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Microsoft" / "WindowsApps"
    return Path.home() / ".local" / "bin"


def _dir_in_path(d: Path) -> bool:
    want = str(d).lower().rstrip("\\/")
    for item in os.environ.get("PATH", "").split(os.pathsep):
        item = item.strip().strip('"')
        if item and str(Path(item)).lower().rstrip("\\/") == want:
            return True
    return False


def _read_user_path_raw() -> str:
    """Сырое значение HKCU\\Environment\\Path (с %USERPROFILE%, без раскрытия)."""
    if not IS_WINDOWS:
        return ""
    try:
        import winreg  # type: ignore[import-not-found]
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            val, _ = winreg.QueryValueEx(k, "Path")
            return str(val or "")
    except Exception:
        return ""


def ensure_dir_in_user_path(d: Path) -> bool:
    """Добавляет папку в пользовательский PATH (HKCU), если её там нет.

    Пишется сырое REG_EXPAND_SZ-значение, поэтому %USERPROFILE% остаётся
    нераскрытым. Возвращает True, если изменение было сделано (нужен новый терминал).
    """
    if not IS_WINDOWS:
        return False
    if _dir_in_path(d):
        return False
    try:
        import winreg  # type: ignore[import-not-found]
        want = str(d)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                            winreg.KEY_READ | winreg.KEY_WRITE) as k:
            try:
                raw, kind = winreg.QueryValueEx(k, "Path")
                raw = str(raw or "")
            except FileNotFoundError:
                raw, kind = "", winreg.REG_EXPAND_SZ
            current = [p for p in raw.split(";") if p.strip()]
            low = {p.strip().lower() for p in current}
            if want.lower() in low:
                return False
            current.append(want)
            new = ";".join(current)
            winreg.SetValueEx(k, "Path", 0, kind or winreg.REG_EXPAND_SZ, new)
        os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + want
        return True
    except Exception as e:
        warn(f"Не удалось добавить {d} в PATH пользователя: {e}")
        return False


def ensure_plugin_dir() -> Optional[Path]:
    """Своя папка-«плагин» пути: всегда доступна для записи и не зависит от прав на WindowsApps."""
    try:
        if IS_WINDOWS:
            base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        else:
            base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        d = (Path(base) / APP_NAME / "bin").resolve()
        d.mkdir(parents=True, exist_ok=True)
        return d
    except OSError:
        return None


def _safe_unlink(p: Path) -> None:
    try:
        if p.is_symlink() or p.is_file():
            p.unlink()
    except OSError:
        pass


def shim_kind(target: Path) -> str:
    """Что лежит в папке PATH под именем stai: наш shim, чужой файл или ничего."""
    if not target.exists() and not target.is_symlink():
        return "free"
    try:
        if IS_WINDOWS and target.suffix.lower() == ".cmd":
            data = target.read_bytes()[:400].decode("utf-8", errors="replace")
            if "local-agent launcher" in data:
                return "ours"
        elif not IS_WINDOWS:
            data = target.read_bytes()[:400].decode("utf-8", errors="replace")
            if "local-agent launcher" in data:
                return "ours"
        mark = target.parent / STAI_SHIM_MARK
        if mark.is_file():
            try:
                data = json.loads(mark.read_text(encoding="utf-8"))
                if str(data.get("shim", "")).lower() == str(target).lower():
                    return "ours"
            except Exception:
                pass
        return "foreign"
    except OSError:
        return "foreign"


def register_alias(P: Dict[str, Path], quiet: bool = False) -> bool:
    """Прописывает команду `stai` в папку, которая уже есть в PATH.

    Windows: %LOCALAPPDATA%\\Microsoft\\WindowsApps — единственная стандартная
    пользовательская папка в PATH (чужой файл там не перезаписывается).
    POSIX: ~/.local/bin.
    """
    state = load_state(P)
    python_exe = _resolve_python_for_alias(P, str(state.get("python") or ""))
    try:
        install_launchers(P, python_exe)
    except OSError as e:
        if not quiet:
            warn(f"Не удалось создать launcher: {e}")
        return False

    target_dir = user_bin_dir()
    src = P["home"] / ("stai.cmd" if IS_WINDOWS else "stai.sh")
    if not src.is_file():
        if not quiet:
            warn("launcher не создан — пропускаю установку команды.")
        return False

    path_added = False
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        if not quiet:
            warn(f"Нет доступа к {target_dir}: {e}")
        target_dir = None  # type: ignore[assignment]
    if target_dir is not None and not _dir_in_path(target_dir):
        if ensure_dir_in_user_path(target_dir):
            path_added = True
            note(f"{target_dir} добавлен в PATH пользователя.")

    if target_dir is not None:
        dest = target_dir / src.name
        kind = shim_kind(dest)
        if kind == "foreign":
            if not quiet:
                warn(f"В {dest} уже лежит посторонний файл — не трогаю его.")
        else:
            try:
                if kind == "ours":
                    _safe_unlink(dest)
                if IS_WINDOWS:
                    shutil.copy2(src, dest)
                else:
                    try:
                        os.symlink(str(src), str(dest))
                    except OSError:
                        shutil.copy2(src, dest)
                        try:
                            dest.chmod(0o755)
                        except OSError:
                            pass
                try:
                    (target_dir / STAI_SHIM_MARK).write_text(
                        json.dumps({"shim": str(dest),
                                    "source": str(main_script_path()),
                                    "home": str(P["home"]),
                                    "updated": datetime.now().isoformat(timespec="seconds")},
                                   ensure_ascii=False, indent=2),
                        encoding="utf-8")
                except OSError:
                    pass
                st = load_state(P)
                st.update({"alias": True, "alias_kind": "path", "alias_path": str(dest)})
                if not IS_FROZEN:
                    st["python"] = python_exe
                save_state(P, st)
                if not quiet:
                    ok(f"Команда {C.BOLD}stai{C.RESET} прописана: {dest}"
                       + ("  (понадобится новое окно терминала)" if path_added else ""))
                return True
            except OSError as e:
                if not quiet:
                    warn(f"Не удалось поставить {dest}: {e}")

    # запасной путь: своя папка, которая точно доступна на запись
    plugin_dir = ensure_plugin_dir()
    dest2: Optional[Path] = None
    if plugin_dir is not None:
        dest2 = plugin_dir / src.name
        try:
            plugin_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest2)
        except OSError as e:
            if not quiet:
                warn(f"Не удалось поставить {dest2}: {e}")
        else:
            added = ensure_dir_in_user_path(plugin_dir)
            st = load_state(P)
            st.update({"alias": True, "alias_kind": "plugin", "alias_path": str(dest2)})
            if not IS_FROZEN:
                st["python"] = python_exe
            save_state(P, st)
            if not quiet:
                ok(f"Команда {C.BOLD}stai{C.RESET} прописана: {dest2}")
                if added:
                    note(f"{plugin_dir} добавлен в PATH — откройте новое окно терминала.")
            return True

    if not quiet:
        warn("Команду stai автоматически прописать не удалось — смотрите запасной вариант ниже.")
    return False


PS_PROFILE_START = "# >>> local-agent (stai) >>>"
PS_PROFILE_END = "# <<< local-agent (stai) <<<"


def ps_profile_paths() -> List[Path]:
    if not IS_WINDOWS:
        return []
    try:
        res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                              "$PROFILE.CurrentUserAllHosts"],
                             capture_output=True, text=True, timeout=20,
                             stdin=subprocess.DEVNULL)
        out = (res.stdout or "").strip().splitlines()
        if out and out[-1].strip():
            return [Path(out[-1].strip())]
    except Exception:
        pass
    return []


def setup_shell_env(P: Dict[str, Path]) -> None:
    """Резервный (и дополнительный) способ: alias-функция в профиле PowerShell.

    Профиль PowerShell при старте не исполняется, если политика запрещает скрипты
    (в этой системе так и есть), поэтому основной путь — shim в WindowsApps,
    который PowerShell находит в PATH как `stai.cmd`.
    """
    if not IS_WINDOWS:
        return
    if not (P["home"] / "stai.cmd").is_file():
        try:
            install_launchers(P, _resolve_python_for_alias(P))
        except OSError:
            return

    cmd_path = P["home"] / "stai.cmd"

    state0 = load_state(P)
    if not state0.get("main_script"):
        state0["main_script"] = str(main_script_path())
        save_state(P, state0)

    block = "\n".join([
        PS_PROFILE_START,
        f"$env:LOCAL_AGENT_HOME = '{P['home']}'",
        f"function global:stai {{ & '{cmd_path}' @args }}",
        PS_PROFILE_END,
        "",
    ])
    written = False
    for prof in ps_profile_paths():
        try:
            prof.parent.mkdir(parents=True, exist_ok=True)
            text = prof.read_text(encoding="utf-8", errors="replace") if prof.is_file() else ""
            if PS_PROFILE_START in text:
                head = text.split(PS_PROFILE_START)[0].rstrip()
                tail = ""
                if PS_PROFILE_END in text:
                    tail = text.split(PS_PROFILE_END, 1)[1].lstrip("\r\n")
                text = head + "\n" + block + tail
            else:
                text = (text.rstrip() + "\n\n" if text.strip() else "") + block
            prof.write_text(text, encoding="utf-8")
            written = True
            note(f"Профиль PowerShell обновлён: {prof}")
        except OSError as e:
            warn(f"Не удалось обновить профиль {prof}: {e}")

    # копия .cmd рядом со скриптом — работает как fallback в PATH-папках
    try:
        twin = app_dir() / "stai.cmd"
        if cmd_path.is_file() and twin != cmd_path:
            shutil.copy2(cmd_path, twin)
    except OSError:
        pass

    state = load_state(P)
    state["alias"] = state.get("alias") or written
    if written:
        state["alias_kind"] = "powershell-profile"
    save_state(P, state)


DEFAULT_CONFIG: Dict[str, Any] = {
    "ctx": 0,           # 0 => llama-server возьмёт из модели (обычно 4096-32768)
    "threads": 0,       # 0 => авто (-1 у llama-server)
    "gpu_layers": "auto",   # "auto" = определить GPU/VRAM; число = явно (-1 все слои, 0 CPU)
    "approve": True,    # спрашивать разрешение на команды оболочки/запись
    "flash_attn": "auto",
    "no_mmap": False,
    "hf_token": "",     # токен для gated-моделей (env HF_TOKEN тоже работает)
    "api_key": "",      # необязательный ключ для llama-server
    "extra_args": [],   # доп. аргументы llama-server
    "port": 0,          # 0 => свободный порт
    "readonly": False,  # только чтение: правки запрещены
    "temperature": 0.2, # температура генерации
    "auto_lint": False, # автоматический lint после правок
    "auto_tests": False,  # автоматический запуск тестов после правок
    "review_diff": False,  # авто-ревью изменений после хода
    "max_steps": 0,     # 0 => MAX_AGENT_STEPS
    "no_mascot": False, # отключить маскота и анимации
}


def load_config(P: Dict[str, Path]) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    cfg["extra_args"] = []
    try:
        if P["config"].is_file():
            data = json.loads(P["config"].read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if k in cfg:
                        cfg[k] = v
            else:
                warn(f"Конфиг {P['config']} повреждён (ожидался объект) — беру значения по умолчанию.")
    except json.JSONDecodeError as e:
        warn(f"Конфиг {P['config']} — некорректный JSON ({e}). Сохраню резервную копию.")
        try:
            shutil.copy2(P["config"], P["config"].with_suffix(".json.broken"))
        except OSError:
            pass
    except Exception as e:
        warn(f"Не удалось прочитать конфиг {P['config']}: {e}")
    fixes = validate_config(cfg)
    if fixes:
        note("Конфиг исправлен: " + "; ".join(fixes[:6])
             + (f" … ещё {len(fixes) - 6}" if len(fixes) > 6 else ""))
    # новые ключи, появившиеся в обновлении, сразу попадают в файл,
    # чтобы пользователь видел все настройки в config.json
    try:
        on_disk: Dict[str, Any] = {}
        if P["config"].is_file():
            loaded = json.loads(P["config"].read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                on_disk = loaded
        if any(k not in on_disk for k in DEFAULT_CONFIG):
            save_config(P, {k: v for k, v in cfg.items() if not str(k).startswith("_")})
    except Exception:
        pass
    return cfg


def save_config(P: Dict[str, Path], cfg: Dict[str, Any]) -> None:
    try:
        ensure_dirs(P)
        tmp = P["config"].with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, P["config"] if "config" in P else P["home"] / "config.json")
    except Exception as e:
        warn(f"Не удалось сохранить конфиг: {e}")



# --------------------------------------------------------------------------- #
#                    ПАМЯТЬ ПРОЕКТА, СЕССИИ, ПРОФИЛИ
# --------------------------------------------------------------------------- #

MEMORY_FILE = "memory.md"
NOTES_FILE = "project_notes.jsonl"
SESSION_DIR = "sessions"


def memory_paths(P: Dict[str, Path]) -> Dict[str, Path]:
    return {
        "memory": P["home"] / MEMORY_FILE,
        "notes": P["home"] / NOTES_FILE,
        "sessions": P["home"] / SESSION_DIR,
    }


def read_memory(P: Dict[str, Path]) -> str:
    """MEMORY.md — то, что пользователь хочет, чтобы агент помнил всегда."""
    try:
        path = memory_paths(P)["memory"]
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")[:20_000]
    except OSError:
        pass
    return ""


def write_memory(P: Dict[str, Path], text: str) -> None:
    path = memory_paths(P)["memory"]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def append_memory(P: Dict[str, Path], line: str) -> bool:
    """Дописывает факт в MEMORY.md (с датой). Пустые строки игнорируются."""
    line = " ".join(str(line).split()).strip()
    if not line:
        return False
    try:
        cur = read_memory(P)
    except Exception:
        cur = ""
    stamp = datetime.now().strftime("%Y-%m-%d")
    if not cur.strip():
        cur = "# Память проекта\n\n" + f"- ({stamp}) {line}\n"
    else:
        cur = cur.rstrip() + f"\n- ({stamp}) {line}\n"
    write_memory(P, cur)
    return True


def parse_memory_bullets(text: str) -> List[str]:
    out: List[str] = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if s.startswith(("- ", "* ")):
            out.append(s[2:].strip())
    return out


@dataclass
class ProjectNote:
    ts: str
    kind: str
    text: str
    path: str = ""


class ProjectNotes:
    """Журнал заметок о проекте: находки, решения, ошибки — компактно для модели."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def add(self, kind: str, text: str, path: str = "") -> None:
        text = " ".join(str(text).split()).strip()
        if not text:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            entry = {"ts": datetime.now().isoformat(timespec="seconds"),
                     "kind": kind, "text": text[:2000], "path": path}
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._trim()
        except OSError as e:
            warn(f"Заметки: {e}")

    def _trim(self) -> None:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
            if len(lines) > MAX_NOTES * 2:
                keep = lines[-MAX_NOTES:]
                self.path.write_text("\n".join(keep) + "\n", encoding="utf-8")
        except Exception:
            pass

    def all(self) -> List[ProjectNote]:
        out: List[ProjectNote] = []
        try:
            for ln in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    e = json.loads(ln)
                except json.JSONDecodeError:
                    continue
                if isinstance(e, dict):
                    out.append(ProjectNote(str(e.get("ts") or ""), str(e.get("kind") or ""),
                                           str(e.get("text") or ""), str(e.get("path") or "")))
        except OSError:
            return []
        return out

    def recent(self, n: int = 12, kind: str = "") -> List[ProjectNote]:
        items = [x for x in self.all() if not kind or x.kind == kind]
        return items[-n:]

    def search(self, query: str, limit: int = 20) -> List[ProjectNote]:
        q = (query or "").lower()
        return [x for x in self.all() if q in x.text.lower() or q in x.path.lower()][-limit:]


# ------------------------------------------------------------------ сессии ---
def sessions_dir(P: Dict[str, Path]) -> Path:
    d = memory_paths(P)["sessions"]
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_session_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + f"{random.randint(0, 99999):05d}"


def safe_session_id(session_id: str) -> str:
    """Приводит id сессии к безопасному имени файла (без ../ и разделителей)."""
    sid = re.sub(r"[^\w.-]+", "_", str(session_id or "").strip())[:80].strip("._-")
    return sid or new_session_id()


def save_session(P: Dict[str, Path], session_id: str, messages: List[Dict[str, Any]],
                 meta: Optional[Dict[str, Any]] = None) -> Path:
    """Сохраняет диалог в sessions/<id>.json (атомарно)."""
    d = sessions_dir(P)
    session_id = safe_session_id(session_id)
    path = d / f"{session_id}.json"
    payload = {
        "id": session_id,
        "saved": datetime.now().isoformat(timespec="seconds"),
        "meta": meta or {},
        "messages": messages,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    _prune_sessions(d)
    return path


def _prune_sessions(d: Path) -> None:
    try:
        files = sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for old in files[:-MAX_SESSIONS]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def list_sessions(P: Dict[str, Path], limit: int = 30) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        files = sorted(sessions_dir(P).glob("*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return out
    for f in files[:limit]:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        msgs = data.get("messages") or []
        first_user = ""
        for m in msgs:
            if m.get("role") == "user":
                first_user = str(m.get("content") or "")[:80]
                break
        out.append({"id": str(data.get("id") or f.stem), "saved": data.get("saved", ""),
                    "count": len(msgs), "first": first_user, "file": f})
    return out


def load_session(P: Dict[str, Path], session_id: str) -> Optional[List[Dict[str, Any]]]:
    session_id = safe_session_id(session_id)
    path = sessions_dir(P) / f"{session_id}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        msgs = data.get("messages")
        return msgs if isinstance(msgs, list) else None
    except Exception:
        return None


# ----------------------------------------------------------------- профили ---
def profiles_path(P: Dict[str, Path]) -> Path:
    return P["home"] / "profiles.json"


def load_profiles(P: Dict[str, Path]) -> Dict[str, Dict[str, Any]]:
    try:
        data = json.loads(profiles_path(P).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
            return data["profiles"]
    except Exception:
        pass
    return {}


def save_profile(P: Dict[str, Path], name: str, cfg: Dict[str, Any]) -> None:
    name = re.sub(r"[^\w.-]+", "_", (name or "").strip())[:40] or DEFAULT_PROFILE
    profiles = load_profiles(P)
    keep = {k: v for k, v in cfg.items()
            if k in ("ctx", "threads", "gpu_layers", "temperature", "flash_attn",
                     "no_mmap", "api_key", "extra_args", "auto_lint", "auto_tests",
                     "review_diff", "max_steps")}
    profiles[name] = {"saved": datetime.now().isoformat(timespec="seconds"), **keep}
    path = profiles_path(P)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"profiles": profiles}, ensure_ascii=False, indent=2),
                    encoding="utf-8")


def apply_profile(P: Dict[str, Path], name: str) -> Optional[Dict[str, Any]]:
    prof = load_profiles(P).get(name)
    if prof is None:
        return None
    return {k: v for k, v in prof.items() if k != "saved"}


# --------------------------------------------------------------------- git ---
def run_git(args: Sequence[str], cwd: Path, timeout: int = 120) -> Tuple[int, str]:
    try:
        res = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                             timeout=timeout, stdin=subprocess.DEVNULL,
                             encoding="utf-8", errors="replace")
        out = (res.stdout or "") + (res.stderr or "")
        return res.returncode, out.strip()
    except FileNotFoundError:
        return 127, "git не найден в PATH."
    except subprocess.TimeoutExpired:
        return 124, f"git {args[0] if args else ''}: таймаут {timeout} с."
    except Exception as e:  # noqa: BLE001
        return 1, f"git: {e}"


def git_available(cwd: Path) -> bool:
    code, _ = run_git(["rev-parse", "--is-inside-work-tree"], cwd, timeout=15)
    return code == 0


def git_info(cwd: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {"ok": False, "branch": "", "dirty": 0, "ahead": 0,
                            "behind": 0, "remote": "", "last": ""}
    if not git_available(cwd):
        return info
    info["ok"] = True
    code, branch = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd, timeout=15)
    info["branch"] = branch.splitlines()[-1].strip() if code == 0 else ""
    code, status = run_git(["status", "--porcelain"], cwd, timeout=30)
    info["dirty"] = len([ln for ln in status.splitlines() if ln.strip()]) if code == 0 else 0
    code, remote = run_git(["remote", "get-url", "origin"], cwd, timeout=15)
    info["remote"] = remote.splitlines()[-1].strip() if code == 0 else ""
    code, last = run_git(["log", "-1", "--pretty=%h %s"], cwd, timeout=15)
    info["last"] = last.splitlines()[0].strip() if code == 0 and last.strip() else ""
    if info["branch"] and info["remote"]:
        code, counts = run_git(["rev-list", "--left-right", "--count",
                                f"HEAD...@{{upstream}}"], cwd, timeout=20)
        if code == 0:
            parts = counts.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                info["ahead"], info["behind"] = int(parts[0]), int(parts[1])
    return info


def git_diff_summary(cwd: Path, staged: bool = False, limit: int = 400) -> str:
    args = ["diff", "--stat"] + (["--cached"] if staged else [])
    code, out = run_git(args, cwd, timeout=60)
    if code != 0:
        return out
    return out[:limit] if out else "Изменений нет."


def git_diff(cwd: Path, staged: bool = False, path: str = "", limit: int = 60_000) -> str:
    args = ["diff"] + (["--cached"] if staged else [])
    if path:
        args += ["--", path]
    code, out = run_git(args, cwd, timeout=90)
    if code != 0:
        return out
    if len(out) > limit:
        half = limit // 2
        out = out[:half] + "\n… [diff обрезан] …\n" + out[-half:]
    return out or "Изменений нет."


# ------------------------------------------------------------------- diff ---
def unified_diff_text(old: str, new: str, name: str = "file", context: int = 3) -> str:
    a = (old or "").splitlines(keepends=True)
    b = (new or "").splitlines(keepends=True)
    out = list(difflib.unified_diff(a, b, fromfile=f"a/{name}", tofile=f"b/{name}",
                                    n=max(0, int(context)), lineterm="\n"))
    text = "".join(out)
    return text if text else ""


def diff_stats(old: str, new: str) -> Tuple[int, int]:
    added = removed = 0
    for ln in unified_diff_text(old, new).splitlines():
        if ln.startswith("+") and not ln.startswith("+++"):
            added += 1
        elif ln.startswith("-") and not ln.startswith("---"):
            removed += 1
    return added, removed


def diff_preview(old: str, new: str, max_lines: int = 120) -> str:
    text = unified_diff_text(old, new)
    if not text:
        return "(изменений нет)"
    lines = text.splitlines()
    if len(lines) > max_lines:
        head = lines[: max_lines // 2]
        tail = lines[-(max_lines // 2):]
        return "\n".join(head + ["… (diff сокращён) …"] + tail)
    return text



# --------------------------------------------------------------------------- #
#              ДИАГНОСТИКА ПРОЕКТА, ПОИСК, БЕЗОПАСНОСТЬ, ПРАВИЛА
# --------------------------------------------------------------------------- #

PROJECT_MARKERS: List[Tuple[str, str]] = [
    ("pyproject.toml", "Python (pyproject)"),
    ("setup.py", "Python (setuptools)"),
    ("requirements.txt", "Python (pip)"),
    ("Pipfile", "Python (pipenv)"),
    ("poetry.lock", "Python (poetry)"),
    ("package.json", "Node.js"),
    ("pnpm-lock.yaml", "Node.js (pnpm)"),
    ("yarn.lock", "Node.js (yarn)"),
    ("tsconfig.json", "TypeScript"),
    ("Cargo.toml", "Rust"),
    ("go.mod", "Go"),
    ("pom.xml", "Java (Maven)"),
    ("build.gradle", "Java/Kotlin (Gradle)"),
    ("Gemfile", "Ruby"),
    ("composer.json", "PHP"),
    ("CMakeLists.txt", "C/C++ (CMake)"),
    ("Makefile", "Make"),
    ("Dockerfile", "Docker"),
    ("docker-compose.yml", "Docker Compose"),
    ("compose.yaml", "Docker Compose"),
    (".git", "git-репозиторий"),
]

SECRET_PATTERNS: List[Tuple[str, str, str]] = [
    # (имя, регулярка, совет)
    ("Private key", r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
     "удалите ключ из файла и отзовите его"),
    ("OpenAI/Anthropic key", r"\b(?:sk|sk-ant)-[A-Za-z0-9_-]{20,}",
     "отзовите ключ в панели провайдера"),
    ("AWS access key", r"\bAKIA[0-9A-Z]{16}\b", "отзовите ключ в IAM"),
    ("GitHub token", r"\bgh[pousr]_[A-Za-z0-9]{30,}\b", "отзовите токен в GitHub"),
    ("Hugging Face token", r"\bhf_[A-Za-z0-9]{30,}\b", "отзовите токен в Hugging Face"),
    ("Google API key", r"\bAIza[0-9A-Za-z_-]{35}\b", "ограничьте и отзовите ключ"),
    ("Slack token", r"\bxox[baprs]-[0-9A-Za-z-]{10,}", "отзовите токен в Slack"),
    ("Stripe key", r"\b(?:sk|pk)_(?:live|test)_[0-9A-Za-z]{20,}", "отзовите ключ в Stripe"),
    ("Generic secret", r"(?i)\b(?:api[_-]?key|secret|token|password)\b\s*[:=]\s*['\"][^'\"\s]{12,}['\"]",
     "вынесите значение в переменные окружения"),
    ("Telegram bot token", r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b", "перевыпустите токен у @BotFather"),
]

DANGEROUS_SHELL: List[Tuple[str, str]] = [
    # rm -r … — рекурсивное удаление (даже без -f разрушительно)
    (r"\brm\s+(-[a-zA-Z]+\s+)*(-[a-zA-Z]*[rR][a-zA-Z]*\s+)",
     "рекурсивное удаление каталогов"),
    (r"\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+(/|/\*|~|~/\*?|\*|\.\.?)(\s|$)",
     "удаление корня/дома/всего"),
    (r"\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+[^;|&\n]*(/\*|~\*?/?)\s*($|[;|&])",
     "удаление за пределами рабочей папки"),
    (r"\bmkfs(\.\w+)?\b", "форматирование файловой системы"),
    (r"\bdd\b[^|;]*\bof=/dev/(sd|nvme|hd|disk)", "запись напрямую на диск"),
    (r">\s*/dev/(sd|nvme|hd|disk)", "запись напрямую на диск"),
    (r":\(\)\s*\{.*\};\s*:", "форк-бомба"),
    (r"\bchmod\s+-R\s+777\s+/(\s|$)", "открытие прав на весь корень"),
    (r"\bshutdown\b|\breboot\b|\bhalt\b|\bpoweroff\b", "выключение/перезагрузка машины"),
    (r"\b(?:curl|wget)\b[^|;]*\|\s*(?:sudo\s+)?(?:ba)?sh\b", "запуск скачанного скрипта без проверки"),
    (r"\bgit\s+push\b[^;|&]*\s(?:--force|--force-with-lease|-f)\b(?!-)", "force-push перезаписывает историю"),
    (r"\bgit\s+reset\s+--hard\b", "потеря незакоммиченных правок"),
    (r"\bgit\s+clean\s+-[a-zA-Z]*[xdf]", "удаление неотслеживаемых файлов"),
    (r"\bgit\s+checkout\s+--\s+\.", "потеря незакоммиченных правок"),
    (r"\bgit\s+restore\s+(?:--staged\s+)?\.", "потеря незакоммиченных правок"),
    (r"\bDROP\s+(TABLE|DATABASE)\b", "удаление данных в БД"),
    (r"\bTRUNCATE\s+TABLE\b", "очистка таблицы"),
    (r"\bdel\s+/[sfq].*[A-Za-z]:\\", "рекурсивное удаление на Windows"),
]


@dataclass
class ProjectProfile:
    kinds: List[str]
    files: int
    dirs: int
    bytes: int
    top_ext: List[Tuple[str, int]]
    has_tests: bool
    has_ci: bool
    has_git: bool
    readme: bool
    license: str
    entrypoints: List[str]
    build_tools: List[str]
    description: str

    def as_text(self) -> str:
        return self.description


def _scan_project(root: Path, max_files: int = 20000) -> ProjectProfile:
    skip = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vscode",
            ".mypy_cache", ".pytest_cache", "dist", "build", ".next", "target", ".gradle",
            ".tox", ".ruff_cache", "coverage", ".cache", "vendor", "Pods"}
    files = 0
    dirs = 0
    total = 0
    ext: Dict[str, int] = {}
    kinds: List[str] = []
    top_names: List[str] = []
    try:
        for name, label in PROJECT_MARKERS:
            if (root / name).exists():
                kinds.append(label)
                top_names.append(name)
    except OSError:
        pass
    try:
        for cur, dnames, fnames in os.walk(root):
            dnames[:] = [d for d in dnames if d not in skip]
            dirs += len(dnames)
            for fn in fnames:
                files += 1
                try:
                    total += (Path(cur) / fn).stat().st_size
                except OSError:
                    pass
                e = Path(fn).suffix.lower() or "(без расширения)"
                ext[e] = ext.get(e, 0) + 1
                if files >= max_files:
                    break
            if files >= max_files:
                break
    except OSError:
        pass
    top_ext = sorted(ext.items(), key=lambda kv: -kv[1])[:8]
    has_tests = (root / "tests").is_dir() or (root / "test").is_dir() or \
                any(root.glob("test_*.py")) or any(root.glob("*.test.*"))
    has_ci = (root / ".github" / "workflows").is_dir() or (root / ".gitlab-ci.yml").is_file() or \
             (root / ".circleci").is_dir() or (root / "azure-pipelines.yml").is_file()
    has_git = (root / ".git").exists()
    readme = any((root / n).is_file() for n in ("README.md", "README.rst", "README.txt", "readme.md"))
    license_name = ""
    for n in ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING"):
        if (root / n).is_file():
            try:
                head = (root / n).read_text(encoding="utf-8", errors="replace")[:400].lower()
                if "mit" in head:
                    license_name = "MIT"
                elif "apache" in head:
                    license_name = "Apache-2.0"
                elif "gpl" in head:
                    license_name = "GPL"
                else:
                    license_name = n
            except OSError:
                license_name = n
            break
    entry: List[str] = []
    for cand in ("main.py", "app.py", "local_agent.py", "manage.py", "index.js", "src/main.rs",
                 "cmd/main.go", "src/index.ts", "server.py", "cli.py"):
        if (root / cand).is_file():
            entry.append(cand)
    build_tools: List[str] = []
    if (root / "packaging").is_dir():
        build_tools.append("packaging/")
    for cand in ("pyproject.toml", "setup.py", "Makefile", "Dockerfile", "CMakeLists.txt",
                 "package.json", "build.sh", "build.ps1", "stai.spec"):
        if (root / cand).is_file():
            build_tools.append(cand)
    if (root / "packaging" / "stai.spec").is_file():
        build_tools.append("PyInstaller spec")
    if has_ci:
        build_tools.append("CI")
    lines = [f"Тип проекта: {', '.join(dict.fromkeys(kinds)) or 'не определён (обычная папка)'}",
             f"Файлов: {files}, папок: {dirs}, объём: {fmt_bytes(total)}"]
    if top_ext:
        lines.append("Частые расширения: " + ", ".join(f"{e} ({n})" for e, n in top_ext))
    if entry:
        lines.append("Точки входа: " + ", ".join(entry))
    lines.append("Git: " + ("да" if has_git else "нет")
                 + (", тесты: " + ("есть" if has_tests else "нет"))
                 + (", CI: " + ("есть" if has_ci else "нет")))
    if readme:
        lines.append("README: есть")
    if license_name:
        lines.append(f"Лицензия: {license_name}")
    if build_tools:
        lines.append("Сборка: " + ", ".join(dict.fromkeys(build_tools)))
    return ProjectProfile(list(dict.fromkeys(kinds)), files, dirs, total, top_ext,
                          has_tests, has_ci, has_git, readme, license_name, entry,
                          list(dict.fromkeys(build_tools)), "\n".join(lines))


def project_profile(root: Path) -> ProjectProfile:
    return _scan_project(Path(root))


# --------------------------------------------------------------- поиск кода ---
@dataclass
class SearchHit:
    path: str
    line: int
    text: str
    score: float = 0.0
    ctx: List[str] = field(default_factory=list)


def _tokenize_query(q: str) -> List[str]:
    return [t for t in re.split(r"[^\w]+", (q or "").lower()) if len(t) >= 2]


def search_code(root: Path, query: str, include: str = "", limit: int = 40,
                context: int = 2) -> List[SearchHit]:
    """Умный поиск: точное совпадение + вхождения слов + близость слов в строке."""
    root = Path(root)
    q = (query or "").strip()
    if not q:
        return []
    tokens = _tokenize_query(q)
    rx: Optional[re.Pattern] = None
    try:
        rx = re.compile(q, re.I)
    except re.error:
        rx = None
    skip = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", "dist", "build",
            ".next", "target", ".mypy_cache", ".pytest_cache", ".tox"}
    hits: List[SearchHit] = []
    scanned = 0
    for cur, dnames, fnames in os.walk(root):
        dnames[:] = [d for d in dnames if d not in skip]
        for fn in fnames:
            f = Path(cur) / fn
            if include and not fnmatch.fnmatch(fn, include):
                continue
            scanned += 1
            if scanned > 6000:
                return sorted(hits, key=lambda h: -h.score)[:limit]
            try:
                if f.stat().st_size > 2_000_000:
                    continue
                with open(f, "r", encoding="utf-8", errors="strict") as fh:
                    lines = fh.read().splitlines()
            except (UnicodeDecodeError, OSError):
                continue
            for i, ln in enumerate(lines):
                low = ln.lower()
                score = 0.0
                if rx and rx.search(ln):
                    score += 100.0
                if q.lower() in low:
                    score += 50.0
                if tokens:
                    matched = sum(1 for t in tokens if t in low)
                    if matched:
                        score += 10.0 * matched / len(tokens)
                        if matched == len(tokens):
                            score += 15.0
                if score <= 0:
                    continue
                if re.search(r"\b(def|class|function|fn|func|impl|struct|interface)\b", ln):
                    score += 5.0
                hits.append(SearchHit(str(f), i + 1, ln.strip()[:400], score,
                                      [x.strip()[:200] for x in lines[max(0, i - context):i + context + 1]]))
                if len(hits) > 3000:
                    return sorted(hits, key=lambda h: -h.score)[:limit]
    hits.sort(key=lambda h: (-h.score, h.path, h.line))
    return hits[:limit]


def format_hits(hits: List[SearchHit], root: Path, limit: int = 40) -> str:
    if not hits:
        return "Ничего не найдено."
    out: List[str] = []
    for h in hits[:limit]:
        try:
            rel = str(Path(h.path).relative_to(root)).replace("\\", "/")
        except ValueError:
            rel = h.path
        out.append(f"{rel}:{h.line}: {h.text}")
    if len(hits) > limit:
        out.append(f"… ещё {len(hits) - limit} совпадений")
    return "\n".join(out)


# ------------------------------------------------------------ безопасность ---
@dataclass
class SecretFinding:
    pattern: str
    path: str
    line: int
    excerpt: str
    advice: str


def scan_secrets(root: Path, include: str = "", limit: int = 200) -> List[SecretFinding]:
    root = Path(root)
    skip = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next"}
    compiled = [(name, re.compile(rx), advice) for name, rx, advice in SECRET_PATTERNS]
    out: List[SecretFinding] = []
    scanned = 0
    for cur, dnames, fnames in os.walk(root):
        dnames[:] = [d for d in dnames if d not in skip]
        for fn in fnames:
            f = Path(cur) / fn
            if include and not fnmatch.fnmatch(fn, include):
                continue
            if fn.endswith((".lock", ".min.js", ".map", ".pyc")):
                continue
            scanned += 1
            if scanned > 8000 or len(out) >= limit:
                return out
            try:
                if f.stat().st_size > 1_500_000:
                    continue
                text = f.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for i, ln in enumerate(text.splitlines(), 1):
                if len(ln) > 2000:
                    continue
                for name, rx, advice in compiled:
                    m = rx.search(ln)
                    if not m:
                        continue
                    snippet = ln.strip()
                    # не палим сам секрет целиком
                    if len(snippet) > 120:
                        secret_start = m.start()
                        snippet = snippet[:secret_start] + "***" + snippet[secret_start + min(24, len(snippet) - secret_start):][:20]
                        snippet = snippet[:160]
                    out.append(SecretFinding(name, str(f), i, snippet, advice))
                    break
    return out


def check_dangerous(command: str) -> List[str]:
    found: List[str] = []
    cmd = command or ""
    for rx, why in DANGEROUS_SHELL:
        try:
            if re.search(rx, cmd, re.I):
                found.append(why)
        except re.error:
            continue
    return found


def validate_config(cfg: Dict[str, Any]) -> List[str]:
    """Приводит типы конфига к ожидаемым; возвращает список исправлений."""
    fixes: List[str] = []

    def as_int(key: str, lo: Optional[int] = None, hi: Optional[int] = None,
               default: int = 0) -> None:
        val = cfg.get(key)
        if isinstance(val, bool):
            val = int(val)
        try:
            n = int(val)
        except (TypeError, ValueError):
            fixes.append(f"{key}={val!r} → {default}")
            n = default
        if lo is not None and n < lo:
            fixes.append(f"{key}={n} → {max(lo, default)}")
            n = max(lo, default)
        if hi is not None and n > hi:
            fixes.append(f"{key}={n} → {hi}")
            n = hi
        cfg[key] = n

    def as_bool(key: str, default: bool) -> None:
        val = cfg.get(key)
        if isinstance(val, bool):
            return
        if isinstance(val, (int, float)):
            cfg[key] = bool(val)
            return
        s = str(val).strip().lower()
        if s in ("1", "true", "yes", "on", "да"):
            cfg[key] = True
        elif s in ("0", "false", "no", "off", "нет", ""):
            cfg[key] = False
        else:
            cfg[key] = default
            fixes.append(f"{key}={val!r} → {default}")

    if "ctx" in cfg:
        as_int("ctx", 0, 1_048_576, 0)
    if "threads" in cfg:
        as_int("threads", 0, 1024, 0)
    if "gpu_layers" in cfg:
        raw_gl = cfg.get("gpu_layers")
        if isinstance(raw_gl, str) and raw_gl.strip().lower() == "auto":
            cfg["gpu_layers"] = "auto"
        else:
            as_int("gpu_layers", -1, 1024, -1)
    if "port" in cfg:
        as_int("port", 0, 65535, 0)
    if "temperature" in cfg:
        try:
            t = float(cfg["temperature"])
        except (TypeError, ValueError):
            fixes.append(f"temperature={cfg['temperature']!r} → 0.2")
            t = 0.2
        if not (0.0 <= t <= 2.0):
            fixes.append(f"temperature={t} → 0.2")
            t = 0.2
        cfg["temperature"] = t
    if "approve" in cfg:
        as_bool("approve", True)
    if "no_mmap" in cfg:
        as_bool("no_mmap", False)
    if "readonly" in cfg:
        as_bool("readonly", False)
    if "auto_lint" in cfg:
        as_bool("auto_lint", False)
    if "auto_tests" in cfg:
        as_bool("auto_tests", False)
    if "review_diff" in cfg:
        as_bool("review_diff", False)
    if "max_steps" in cfg:
        as_int("max_steps", 0, 200, 0)
    if "no_mascot" in cfg:
        as_bool("no_mascot", False)
    fa = str(cfg.get("flash_attn") or "auto").lower()
    if fa not in ("auto", "on", "off"):
        fixes.append(f"flash_attn={fa!r} → auto")
        fa = "auto"
    cfg["flash_attn"] = fa
    extra = cfg.get("extra_args")
    if not isinstance(extra, list):
        if extra:
            fixes.append("extra_args → []")
        cfg["extra_args"] = []
    return fixes


# ------------------------------------------------------------- правила AI ---
def rules_paths(P: Dict[str, Path], workdir: Path) -> List[Path]:
    """Правила из папки программы и из проекта."""
    return [P["home"] / "AGENTS.md", Path(workdir) / "AGENTS.md",
            Path(workdir) / ".stai" / "RULES.md"]


def load_rules(P: Dict[str, Path], workdir: Path) -> str:
    parts: List[str] = []
    for path in rules_paths(P, workdir):
        try:
            if path.is_file():
                txt = path.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    parts.append(f"# Правила из {path.name}\n{txt[:8000]}")
        except OSError:
            continue
    return "\n\n".join(parts)


def init_rules_template(P: Dict[str, Path], workdir: Path) -> Path:
    path = Path(workdir) / "AGENTS.md"
    if path.is_file():
        return path
    path.write_text(
        "# Правила для stai\n\n"
        "Пишите здесь, что агент должен делать всегда — файл подмешивается в системный промпт.\n\n"
        "- Отвечай кратко, код — без лишних комментариев.\n"
        "- Перед правкой прочитай файл целиком.\n"
        "- Тесты запускай через `python -m pytest -q`.\n"
        "- Не трогай папку `vendor/`.\n",
        encoding="utf-8")
    return path


# -------------------------------------------------------------------- токены ---
def estimate_tokens(text: str) -> int:
    """Грубая оценка токенов без токенизатора: кириллица дороже латиницы."""
    if not text:
        return 0
    cyr = sum(1 for ch in text if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
    other = len(text) - cyr
    return int(cyr / 2.2 + other / 3.6) + 1


def messages_tokens(messages: List[Dict[str, Any]]) -> int:
    return sum(estimate_tokens(str(m.get("content") or "")) + 6 for m in messages)


def fit_messages(messages: List[Dict[str, Any]], budget_tokens: int) -> Tuple[List[Dict[str, Any]], int]:
    """Обрезает историю до бюджета токенов, не разрывая пары assistant→tool.

    Возвращает (новый список, сколько сообщений выкинуто).
    """
    if budget_tokens <= 0:
        return messages, 0
    total = messages_tokens(messages)
    if total <= budget_tokens:
        return messages, 0
    msgs = list(messages)
    dropped = 0
    while msgs and messages_tokens(msgs) > budget_tokens:
        # отрезаем самое старое сообщение, но не начинаем историю с «tool»
        # (он относится к предыдущему assistant) — снимаем не больше одного за шаг
        msgs.pop(0)
        dropped += 1
        while msgs and msgs[0].get("role") in ("tool",):
            msgs.pop(0)
            dropped += 1
    return msgs, dropped

def fmt_bytes(n: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if abs(n) < 1024 or unit == "ТБ":
            return f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} ТБ"


def fmt_duration(sec: Optional[float]) -> str:
    if sec is None or sec != sec or sec < 0 or sec == float("inf"):
        return "--:--"
    sec = int(sec)
    if sec >= 3600:
        return f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"
    return f"{sec // 60:02d}:{sec % 60:02d}"


def human_time(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "?"


class ProgressBar:
    """Живой прогресс-бар в одной строке терминала."""

    def __init__(self, label: str = "", width: int = 30) -> None:
        self.label = label
        self.width = width
        self.enabled = _live_terminal()
        self.start_ts = time.time()
        self._last = 0.0
        self._last_line_len = 0

    def update(self, done: int, total: int, speed: float = 0.0) -> None:
        if not self.enabled:
            now = time.time()
            if now - self._last < 1.0 and total and done < total:
                return
            self._last = now
            pct = f"{done / total * 100:5.1f}%" if total else "  ??? "
            print(f"  {self.label} {pct} {fmt_bytes(done)}" + (f"/{fmt_bytes(total)}" if total else ""), flush=True)
            return
        now = time.time()
        if total:
            frac = min(1.0, done / total)
            filled = int(self.width * frac)
            bar = "█" * filled + "░" * (self.width - filled)
            pct = f"{frac * 100:5.1f}%"
            speed_txt = f"{fmt_bytes(speed)}/с" if speed else "…"
            eta_txt = fmt_duration((total - done) / speed) if speed > 0 else "--:--"
            core = (f"{bar} {pct}  {fmt_bytes(done)}/{fmt_bytes(total)}"
                    f"  {speed_txt}  ETA {eta_txt}")
        else:
            frames = len(SPINNER_FRAMES)
            spin = SPINNER_FRAMES[int(now * 10) % frames]
            core = f"{spin} {fmt_bytes(done)}  {fmt_bytes(speed)}/с"
        if now - self._last < 0.05 and done != total:
            return
        self._last = now
        cols, _ = _win_size()
        line = f"  {self.label} {core}"
        line = _clip(line, cols - 1)
        pad = ""
        sys.stdout.write("\r" + line + pad)
        self._last_line_len = _disp_width(line)
        sys.stdout.flush()

    def finish(self, msg: str = "") -> None:
        if self.enabled:
            sys.stdout.write("\r" + " " * self._last_line_len + "\r")
            sys.stdout.flush()
        if msg:
            print(msg, flush=True)


def fmt_table(rows: List[Tuple[str, str, str]], headers: Tuple[str, str, str]) -> None:
    col2 = max([len(headers[1])] + [len(r[1]) for r in rows])
    print(C.BOLD + f" {headers[0]:<4} {headers[1]:<{col2}} {headers[2]}" + C.RESET)
    for a, b, c in rows:
        print(f" {C.CYAN}{a:<4}{C.RESET} {b:<{col2}} {C.GREY}{c}{C.RESET}")


def ask(prompt: str, default: str = "") -> str:
    try:
        suffix = f" [{default}]" if default else ""
        val = input(f"{C.BCYAN}{prompt}{suffix}›{C.RESET} ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        raise SystemExit(0)
    return val or default


def ask_yes_no(prompt: str, default: bool = True) -> bool:
    d = "Y/n" if default else "y/N"
    while True:
        v = ask(f"{prompt}", d).lower()
        if v in ("y", "yes", "д", "да", "1"):
            return True
        if v in ("n", "no", "н", "нет", "0"):
            return False


def choose(prompt: str, items: List[str], default: int = 1) -> int:
    """items — уже отформатированные строки; возвращает индекс 0..n-1."""
    for i, it in enumerate(items, 1):
        print(f"  {C.CYAN}{i:>2}{C.RESET}) {it}")
    while True:
        v = ask(prompt, str(default))
        try:
            n = int(v)
            if 1 <= n <= len(items):
                return n - 1
        except ValueError:
            pass
        err("Введите число из списка.")


class _Net:
    """Минимальный HTTP-хелпер на urllib (с ретраями на 5xx/502 от GitHub)."""

    @staticmethod
    def request(url: str, method: str = "GET", data: Optional[bytes] = None,
                headers: Optional[Dict[str, str]] = None, timeout: int = 60):
        h = {"User-Agent": USER_AGENT, "Accept": "*/*"}
        if headers:
            h.update(headers)
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        last_err: Optional[Exception] = None
        for attempt in range(4):
            try:
                return urllib.request.urlopen(req, timeout=timeout)
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last_err = e
                if attempt < 3:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise
        raise last_err if last_err else RuntimeError("HTTP error")

    @staticmethod
    def get_json(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 60) -> Any:
        with _Net.request(url, headers=headers, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    @staticmethod
    def get_text(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 60) -> str:
        with _Net.request(url, headers=headers, timeout=timeout) as r:
            raw = r.read()
            enc = r.headers.get_content_charset() or "utf-8"
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            return raw.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- #
#                            СКАЧИВАНИЕ С ПРОДОЛЖЕНИЕМ
# --------------------------------------------------------------------------- #


def download(
    url: str,
    dest: Path,
    label: str = "",
    headers: Optional[Dict[str, str]] = None,
    expected_sha256: Optional[str] = None,
) -> Path:
    """Скачивает url в dest c прогресс-баром, докачивает .part при обрыве.

    Атомарно переименовывает .part -> dest после успешной загрузки.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    label = label or dest.name
    headers = dict(headers or {})

    total = 0
    try:
        req_head = urllib.request.Request(url, method="HEAD",
                                          headers={"User-Agent": USER_AGENT, **headers})
        with urllib.request.urlopen(req_head, timeout=30) as r:
            total = int(r.headers.get("Content-Length") or 0)
            if r.headers.get("Accept-Ranges", "").lower() != "bytes":
                pass
    except urllib.error.HTTPError as e:
        if e.code in (403, 401):
            raise RuntimeError(
                f"HTTP {e.code}: доступ запрещён. Возможно, модель gated — "
                "примите лицензию на странице модели и задайте токен HF_TOKEN."
            ) from e
    except Exception:
        total = 0

    bar = ProgressBar(label)
    try:
        import hashlib
        sha = hashlib.sha256()
    except Exception:  # экзотика без hashlib — просто без проверки
        sha = None

    have = part.stat().st_size if part.exists() else 0
    if total and have > total:
        part.unlink(missing_ok=True)
        have = 0
    if total and have == total and total > 0:
        # файл уже докачан: контрольная сумма должна считаться по нему, иначе
        # проверка ниже сравнивала бы хеш пустой строки и удаляла готовый файл
        if sha is not None:
            with open(part, "rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    sha.update(chunk)
        bar.finish(f"  {label}: уже скачано ({fmt_bytes(total)})")
    else:
        if have and sha is not None:
            with open(part, "rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    sha.update(chunk)
        elif have:
            have = 0

        req_headers = {"User-Agent": USER_AGENT, **headers}
        if have:
            req_headers["Range"] = f"bytes={have}-"
        req = urllib.request.Request(url, headers=req_headers)
        try:
            resp = urllib.request.urlopen(req, timeout=60)
        except urllib.error.HTTPError as e:
            if e.code == 416 and have:
                ok(f"  {label}: файл уже полностью скачан")
                have = total or have
                resp = None
            elif e.code in (401, 403):
                raise RuntimeError(
                    f"HTTP {e.code}: доступ запрещён. Для gated-моделей примите лицензию "
                    "на странице модели и задайте токен (--token или env HF_TOKEN)."
                ) from e
            else:
                raise
        if resp is not None:
            with resp:
                status = getattr(resp, "status", 200)
                if status != 206:
                    # сервер не умеет Range — начинаем файл заново
                    have = 0
                    try:
                        import hashlib
                        sha = hashlib.sha256()
                    except Exception:
                        sha = None
                remain = 0
                try:
                    remain = int(resp.headers.get("Content-Length") or 0)
                except ValueError:
                    remain = 0
                if remain:
                    total = have + remain
                mode = "ab" if have else "wb"
                t0 = time.time()
                last_t = t0
                last_n = have
                speed = 0.0
                with open(part, mode) as fh:
                    while True:
                        chunk = resp.read(1024 * 512)
                        if not chunk:
                            break
                        fh.write(chunk)
                        have += len(chunk)
                        if sha is not None:
                            sha.update(chunk)
                        now = time.time()
                        if now - last_t >= 0.4:
                            speed = (have - last_n) / (now - last_t)
                            last_t, last_n = now, have
                        bar.update(have, total, speed)
                bar.update(have, total or have, speed)
        bar.finish(f"  {C.BGREEN}✔{C.RESET} {label}: скачано ({fmt_bytes(have)})")

    if expected_sha256 and sha is not None:
        digest = sha.hexdigest()
        if digest.lower() != expected_sha256.lower():
            part.unlink(missing_ok=True)
            raise RuntimeError(
                f"Контрольная сумма не совпала для {label}: {digest[:12]}… != "
                f"{expected_sha256[:12]}… — файл удалён, попробуйте снова."
            )

    os.replace(part, dest)
    if not total:
        total = dest.stat().st_size
    return dest


# --------------------------------------------------------------------------- #
#                      HUGGING FACE: ПАРСИНГ ССЫЛОК И ФАЙЛОВ
# --------------------------------------------------------------------------- #

HF_KINDS = {
    # type -> (keyword, message)
    "model": ("model", "Это НЕ файл модели (.gguf): квантованные файлы лежат в разделе "
                       "\"Files and versions\" (вкладка Files), а не в дереве репозитория."),
    "dataset": ("dataset", "Это датасет, а не модель: веса лежат в repo типа model."),
    "space": ("space", "Это Space, а не модель: веса лежат в repo типа model."),
}
HF_KINDS_KEYS = ("model", "dataset", "datasets", "space", "spaces")


@dataclass
class HfRef:
    kind: str                         # model | dataset | space | direct
    endpoint: str
    repo_id: str = ""
    revision: str = "main"
    file: str = ""                    # путь к файлу в репозитории (для kind != direct)
    url: str = ""                     # итоговый url (для direct)

    def describe(self) -> str:
        if self.kind == "direct":
            return self.url
        return f"{self.endpoint}/{self.repo_id}@{self.revision}/{self.file}"


def hf_headers(token: str = "") -> Dict[str, str]:
    token = token or os.environ.get("HF_TOKEN", "") or os.environ.get("HUGGING_FACE_HUB_TOKEN", "")
    h = {"Accept": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _parse_query(qs: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for k, v in urllib.parse.parse_qsl(qs):
        out[k] = v
    return out


def parse_hf_ref(raw: str) -> HfRef:
    """Разбирает что угодно из буфера обмена: прямая ссылка, страница HF, hf.co/.."""
    s = (raw or "").strip().strip("'\"")
    if not s:
        raise ValueError("Пустая ссылка.")
    if re.match(r"^[a-zA-Z]:[\\/]", s) or s.startswith(("/", "\\")):
        raise ValueError("Это локальный путь, а не ссылка.")
    short = _parse_short_repo(s)
    if short is not None and short.repo_id.split("/")[0].lower() not in HF_KINDS:
        return short
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s):
        s = "https://" + s
    u = urllib.parse.urlsplit(s)
    host = (u.hostname or "").lower()
    segs = [urllib.parse.unquote(x) for x in u.path.split("/") if x]
    query = _parse_query(u.query)
    fname = query.get("filename") or ""

    def file_from(filename: str) -> str:
        fn = filename.strip()
        if segs and (fn.startswith("/") or "/" in fn):
            return fn.lstrip("/")
        return fn

    if host in ("huggingface.co", "www.huggingface.co", "hf.co", "www.hf.co", "hf-mirror.com"):
        return _parse_hf_site(segs, query, fname, s)

    if host == "github.com":
        segs_gh = segs
        try:
            i = segs_gh.index("releases")
            if i + 3 < len(segs_gh) and segs_gh[i + 2] == "download":
                asset = "/".join(segs_gh[i + 3:])
                return HfRef("direct", "", "", "main", "",
                             f"https://github.com/{segs_gh[0]}/{segs_gh[1]}/releases/download/"
                             f"{segs_gh[i + 1]}/{urllib.parse.quote(asset)}")
        except ValueError:
            pass
        raise ValueError("Ссылки GitHub пока не поддерживаются напрямую. "
                         "Вставьте прямой URL на файл .gguf.")

    if not u.scheme.startswith("http"):
        raise ValueError(f"Неизвестная схема ссылки: {u.scheme}")
    last = (u.path.rsplit("/", 1)[-1] or "").lower()
    looks_gguf = last.endswith(".gguf") or fname.lower().endswith(".gguf") or ".gguf" in fname
    if looks_gguf and not query.get("page"):
        url = s
        if fname and host == "huggingface.co":
            url = s.split("?")[0]
        return HfRef("direct", "", "", "main", "", url)
    raise ValueError(
        "Не похоже на ссылку на файл модели. Нужна прямая ссылка на .gguf "
        "(или страница модели на huggingface.co)."
    )


def _parse_hf_site(segs: List[str], query: Dict[str, str], fname: str,
                   original: str) -> HfRef:
    """Страницы huggingface.co /*: repo, tree, blob, resolve, ?filename=."""
    ep = HF
    if not segs:
        raise ValueError("В ссылке не указан репозиторий.")
    kind = "model"
    if segs[0] in HF_KINDS_KEYS:
        kind = segs[0][:-1]           # datasets -> dataset, spaces -> space
        segs = segs[1:]
    if len(segs) < 2:
        raise ValueError("В ссылке не указан репозиторий вида owner/name.")
    org, name = segs[0], segs[1]
    if name.endswith(".git"):
        name = name[:-4]
    repo_id = f"{org}/{name}"
    rest = segs[2:]

    # hf.co/owner/repo?filename=path/model.gguf — сразу конкретный файл
    if fname:
        fpath = fname.strip().lstrip("/")
        if fpath.lower().endswith(".gguf"):
            return HfRef("direct", ep, repo_id, "main", fpath,
                         f"{ep}/{repo_id}/resolve/main/{urllib.parse.quote(fpath, safe='/')}")
        raise ValueError(f"В ?filename= указан не .gguf файл: {fpath}")

    if rest and rest[0] in ("resolve", "raw", "legacy", "blob"):
        after = rest[1:]
    elif rest and rest[0] == "tree":
        return HfRef(kind, ep, repo_id, rest[1] if len(rest) > 1 else "main")
    else:
        after = []
    if len(after) < 2:
        return HfRef(kind, ep, repo_id, "main")
    rev, fpath = after[0], "/".join(after[1:])
    return HfRef("direct", ep, repo_id, rev, fpath,
                 f"{ep}/{repo_id}/resolve/{rev}/{urllib.parse.quote(fpath, safe='/')}")


def _parse_short_repo(raw: str) -> Optional[HfRef]:
    """Короткая запись вида Qwen/Qwen2.5-Coder-7B-Instruct-GGUF."""
    m = re.fullmatch(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)/([A-Za-z0-9][A-Za-z0-9._-]*)\s*", raw or "")
    if not m:
        return None
    return HfRef("model", HF, f"{m.group(1)}/{m.group(2)}", "main")


@dataclass
class HfTreeEntry:
    path: str
    size: int

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def quant(self) -> str:
        n = self.name.upper()
        m = re.search(r"-(IQ\d+_[A-Z0-9]+|Q\d+_K_[A-Z0-9]+|Q\d+_\d+|Q\d+_\d+_[A-Z0-9]+|Q\d+_[A-Z]+|MXFP\d+_\d+|Q\d+K|BF16|F16|F32)(?:[-.]|$)", n)
        return m.group(1) if m else ""


def hf_tree(endpoint: str, repo_id: str, token: str = "") -> List[HfTreeEntry]:
    data = _Net.get_json(f"{endpoint}/api/models/{repo_id}/tree/main",
                         headers=hf_headers(token))
    out: List[HfTreeEntry] = []
    if isinstance(data, list):
        for e in data:
            if isinstance(e, dict) and e.get("type") == "file":
                out.append(HfTreeEntry(e.get("path", ""), int(e.get("size") or 0)))
    return out


def hf_resolve(ep: HfRef, token: str = "") -> HfRef:
    """Из ссылки на репозиторий выбирает .gguf (с уточнением у пользователя)."""
    if ep.kind != "model":
        kw, msg = HF_KINDS.get(ep.kind, ("model", "Неподдерживаемый тип репозитория."))
        raise RuntimeError(msg)
    if ep.file:
        return HfRef("direct", ep.endpoint, ep.repo_id, ep.revision, ep.file,
                     f"{ep.endpoint}/{ep.repo_id}/resolve/{ep.revision}/{urllib.parse.quote(ep.file)}")
    note(f"Смотрю файлы репозитория {C.BOLD}{ep.repo_id}{C.RESET}…")
    entries = [e for e in hf_tree(ep.endpoint, ep.repo_id, token) if e.path.lower().endswith(".gguf")]
    gguf = [e for e in entries if not e.name.startswith(".")]
    split = [e for e in gguf if re.search(r"-\d{5}-of-\d{5}\.gguf$", e.name)]
    unsplit = [e for e in gguf if e not in split]
    if not unsplit:
        if split:
            raise RuntimeError(
                "В репозитории только разбитые на части файлы (-00001-of-000NN.gguf). "
                "llama-server требует одиночный GGUF — выберите квант со слитым файлом."
            )
        raise RuntimeError(
            f"В {ep.repo_id} нет файлов .gguf. Это обычный формат transformers "
            "(safetensors). Нужна GGUF-версия модели — поищите репозиторий с суффиксом "
            "-GGUF у того же автора или через hf.co/models?search=<имя>+GGUF."
        )
    default = 0
    for i, e in enumerate(unsplit):
        if re.search(r"Q4_K_M", e.name, re.I):
            default = i
    print()
    print(f"  {C.BOLD}Найденные GGUF-файлы:{C.RESET}")
    rows = [(str(i + 1), e.path, f"{fmt_bytes(e.size)}  {e.quant}") for i, e in enumerate(unsplit)]
    fmt_table(rows, ("№", "файл", "размер / квант"))
    idx = choose("Какой файл скачать", [r[1] for r in rows], default + 1)
    e = unsplit[idx]
    return HfRef("direct", ep.endpoint, ep.repo_id, ep.revision, e.path,
                 f"{ep.endpoint}/{ep.repo_id}/resolve/{ep.revision}/{urllib.parse.quote(e.path)}")


def model_filename_for(ref: HfRef) -> str:
    if ref.file:
        return re.sub(r"[^A-Za-z0-9._-]+", "_", ref.file.rsplit("/", 1)[-1])
    name = urllib.parse.unquote(urllib.parse.urlsplit(ref.url).path.rsplit("/", 1)[-1]) or "model.gguf"
    if ref.repo_id and not name.startswith(ref.repo_id.split("/")[-1]):
        name = ref.repo_id.replace("/", "_") + "_" + name
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)


# --------------------------------------------------------------------------- #
#                               LLAMA.CPP: УСТАНОВКА
# --------------------------------------------------------------------------- #

_PRETTY_OS = {"Windows": "Windows", "Linux": "Linux", "Darwin": "macOS"}


@dataclass
class LlamaInstall:
    server: Path
    mode: str          # "release" | "path"
    info: str = ""


def find_llamacpp(P: Dict[str, Path]) -> Optional[LlamaInstall]:
    """Ищет llama-server: сначала в нашей папке (rc-сборки), затем в PATH."""
    exe = "llama-server.exe" if IS_WINDOWS else "llama-server"
    bin_dir = P["bin"]
    if bin_dir.is_dir():
        candidates = list(bin_dir.rglob(exe))
        if candidates:
            return LlamaInstall(sorted(candidates, key=lambda p: len(p.parts))[0], "release")
    found = shutil.which("llama-server")
    if found:
        return LlamaInstall(Path(found), "path", "найден в PATH")
    return None


def _libcpu_variant() -> str:
    """Нужен ли fallback на CPU-сборку по базовой архитектуре процессора."""
    if IS_WINDOWS:
        # modern prebuilt для Windows требуют AVX2 (Haswell 2013+)
        return "cpu"
    if IS_LINUX:
        return "cpu"
    if IS_MAC:
        return ""
    return ""


def _platform_candidates() -> List[Tuple[str, str]]:
    """Список (label, asset_name) по приоритету: сначала быстрый вариант, потом CPU."""
    if IS_WINDOWS:
        base = ["win-cpu-x64" if platform.machine().lower() not in ("arm64", "aarch64")
                else "win-cpu-arm64"]
        if platform.machine().lower() in ("arm64", "aarch64"):
            return ["win-cpu-arm64"]
        return ["win-vulkan-x64", "win-cpu-x64"]
    if IS_MAC:
        return ["macos-arm64" if platform.machine() == "arm64" else "macos-x64"]
    if IS_LINUX:
        m = platform.machine().lower()
        arch = "x64" if m in ("x86_64", "amd64") else ("arm64" if m in ("aarch64", "arm64") else "")
        if not arch:
            return []
        return [f"ubuntu-vulkan-{arch}", f"ubuntu-{arch}"]
    return []


def _asset_name_ok(name: str, cand: str) -> bool:
    n = name.lower()
    base = cand.replace("_", "-")
    if not n.startswith("llama-") or base not in n:
        return False
    # исключаем варианты для других архитектур/бэкендов
    if "-sycl" in n and "-sycl" not in base:
        return False
    if "-cuda" in n or "+cuda" in n:
        return False
    return n.endswith(".zip") or n.endswith(".tar.gz")


def _safe_extract(archive: Path, dest: Path) -> None:
    """Распаковка zip/tar с защитой от path traversal и опасных элементов.

    Встроенный filter="data" есть не во всех версиях Python (и не спасает zip),
    поэтому проверяем каждый элемент вручную до записи на диск.
    """
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    def _target(name: str) -> Path:
        t = (dest / name).resolve()
        if t != dest and dest not in t.parents:
            raise RuntimeError(f"Архив содержит небезопасный путь: {name}")
        return t

    if str(archive).lower().endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                _target(info.filename)
                mode = info.external_attr >> 16
                if mode and (mode & 0o170000) == 0o120000:  # symlink в zip
                    raise RuntimeError(f"Архив содержит символическую ссылку: {info.filename}")
            z.extractall(dest)
        return
    with tarfile.open(archive, "r:*") as t:
        members = []
        for m in t.getmembers():
            _target(m.name)
            if m.issym() or m.islnk():
                # ссылки внутри архива тоже могут вести наружу — просто пропускаем
                continue
            if not (m.isfile() or m.isdir()):
                continue
            members.append(m)
        t.extractall(dest, members=members)


def _release_assets(api_json: dict) -> List[dict]:
    assets = api_json.get("assets") or []
    return [a for a in assets if isinstance(a, dict) and a.get("browser_download_url")]


def _releases_list(limit: int = 30) -> List[dict]:
    """Список релизов llama.cpp: сначала стабильные (с бинарниками), потом nightly."""
    try:
        data = _Net.get_json(f"https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page={limit}",
                             headers={"Accept": "application/vnd.github+json"})
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict)]
    except Exception as e:
        warn(f"Список релизов GitHub недоступен ({e}), беру последний.")
    try:
        return [_Net.get_json(LLAMA_RELEASES_API, headers={"Accept": "application/vnd.github+json"})]
    except Exception:
        return []


def install_llamacpp_auto(P: Dict[str, Path], token: str = "") -> LlamaInstall:
    """Скачивает официальную сборку llama.cpp c GitHub Releases и распаковывает её.

    Берём свежий релиз, в котором есть бинарники для нашей платформы:
    стабильные релизы в приоритете, затем nightly (bXXXXX).
    """
    rule("Установка llama.cpp")
    osname = platform.system()
    cands = _platform_candidates()
    if not cands:
        raise RuntimeError(
            f"Для {osname}/{platform.machine()} нет готовой сборки llama.cpp. "
            f"Соберите вручную по инструкции: {LLAMA_BUILD_PAGE}"
        )
    note("Спрашиваю у GitHub свежие релизы llama.cpp…")
    releases = _releases_list(30)
    if not releases:
        warn("GitHub API недоступен — пробую прямые ссылки latest/download.")

    def pick(release: dict) -> Optional[Tuple[str, str, str]]:
        tag = str(release.get("tag_name") or "")
        assets = _release_assets(release)
        for cand in cands:
            for a in assets:
                if _asset_name_ok(a["name"], cand):
                    return tag, a["name"], a["browser_download_url"]
        if not assets and tag:
            for cand in cands:
                name = (f"llama-{tag}-bin-{cand}.zip" if IS_WINDOWS
                        else f"llama-{tag}-bin-{cand}.tar.gz")
                url = f"{LLAMA_RELEASES_PAGE}/{name}"
                try:
                    with _Net.request(url, method="HEAD", timeout=20) as r:
                        if r.status == 200:
                            return tag, name, url
                except Exception:
                    continue
        return None

    stable = [r for r in releases if not r.get("prerelease") and not r.get("draft")]
    nightly = [r for r in releases if r.get("prerelease") and not r.get("draft")]
    chosen: Optional[Tuple[str, str, str]] = None
    for rel in stable + nightly:
        chosen = pick(rel)
        if chosen:
            break
    if not chosen:
        raise RuntimeError(
            "Не нашёл подходящую сборку llama.cpp (" + ", ".join(cands) + "). "
            f"Скачайте вручную: {LLAMA_RELEASES_ALL} и положите llama-server в {P['bin']}"
        )
    tag, asset_name, asset_url = chosen
    if IS_WINDOWS and asset_name.endswith(".tar.gz"):
        raise RuntimeError(f"Неожиданный формат ассета: {asset_name}")
    ok(f"Сборка: {C.BOLD}{asset_name}{C.RESET} (релиз {tag or '?'})")

    archive = P["tmp"] / asset_name
    note(f"Скачиваю → {archive.parent}")
    # токен HF нужен только на huggingface.co; на GitHub-ассеты его не отправляем
    gh_headers = None
    if "huggingface.co" in asset_url:
        gh_headers = hf_headers(token)
    download(asset_url, archive, label=asset_name[-26:], headers=gh_headers)

    bin_dir = P["bin"]
    if bin_dir.exists():
        shutil.rmtree(bin_dir, ignore_errors=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    note("Распаковываю…")
    try:
        _safe_extract(archive, bin_dir)
    finally:
        archive.unlink(missing_ok=True)

    _fix_permissions(bin_dir)
    inst = find_llamacpp(P)
    if not inst:
        raise RuntimeError(
            f"Скачал и распаковал, но llama-server не найден в {bin_dir}. "
            f"Проверьте содержимое папки или скачайте сборку вручную: {LLAMA_RELEASES_ALL}"
        )
    try:
        ver = subprocess.run([str(inst.server), "--version"], capture_output=True,
                             text=True, timeout=20)
        lines = (ver.stdout or ver.stderr or "").strip().splitlines()
        ok(f"llama.cpp установлен: {inst.server}")
        if lines:
            print(f"  {C.GREY}{lines[0]}{C.RESET}")
    except Exception:
        ok(f"llama.cpp установлен: {inst.server}")
    return inst


def _fix_permissions(bin_dir: Path) -> None:
    if IS_WINDOWS:
        return
    for p in bin_dir.rglob("*"):
        if p.is_file():
            try:
                dylib = p.suffix in (".dylib", ".so") or ".so." in p.name
                if dylib or p.name.startswith(("llama-", "ggml-")):
                    p.chmod(p.stat().st_mode | 0o755)
            except OSError:
                pass


def manual_install(P: Dict[str, Path]) -> LlamaInstall:
    note("Открываю страницу релизов llama.cpp в браузере…")
    try:
        _open_browser(LLAMA_RELEASES_ALL)
    except Exception:
        pass
    print(f"  Скачайте архив {C.BOLD}bin-<платформа>{C.RESET} под вашу ОС")
    print(f"  (например для Windows x64: win-vulkan-x64.zip или win-cpu-x64.zip)")
    print(f"  и вставьте путь к архиву (.zip / .tar.gz) или к самому llama-server.")
    while True:
        p = ask("Путь к архиву/исполняемому файлу")
        path = Path(p).expanduser()
        try:
            if not path.exists():
                err(f"Не найдено: {path}")
                continue
            if path.is_dir():
                src = next((q for q in path.rglob("llama-server*")), None)
                if not src:
                    err("В папке нет llama-server.")
                    continue
                target = P["bin"] / src.parent.name
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True)
                shutil.copytree(src.parent, target)
            elif path.suffix in (".zip", ".tar.gz", ".tgz") or path.name.endswith(".tar.gz"):
                dest = P["bin"]
                shutil.rmtree(dest, ignore_errors=True)
                dest.mkdir(parents=True, exist_ok=True)
                _safe_extract(path, dest)
                _fix_permissions(dest)
            else:
                target_dir = P["bin"] / "manual"
                target_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target_dir / path.name)
                _fix_permissions(target_dir)
        except Exception as e:
            err(f"Не удалось: {e}")
            continue
        inst = find_llamacpp(P)
        if inst:
            ok(f"llama.cpp готов: {inst.server}")
            return inst
        err("llama-server всё ещё не найден. Попробуйте другой путь.")


def ensure_llamacpp(P: Dict[str, Path], cfg: Dict[str, Any], auto_yes: bool = False) -> LlamaInstall:
    inst = find_llamacpp(P)
    if inst:
        ok(f"llama.cpp найден: {inst.server}" + (f" ({inst.info})" if inst.info else ""))
        return inst

    rule("llama.cpp не найден")
    print("  Без llama-server локальная модель не запустится.")
    print("  Можно скачать официальную сборку автоматически (≈150–300 МБ)…")
    print(f"  {C.GREY}Версия: последний релиз с {LLAMA_RELEASES_ALL}{C.RESET}")
    print(f"  {C.GREY}Сборка будет установлена в: {P['bin']}{C.RESET}")
    if auto_yes or ask_yes_no("Скачать llama.cpp автоматически?", True):
        try:
            return install_llamacpp_auto(P, cfg.get("hf_token", ""))
        except Exception as e:
            err(f"Автоустановка не удалась: {e}")
            warn("Переходим к ручной установке.")
            return manual_install(P)
    return manual_install(P)


def _open_browser(url: str) -> bool:
    import webbrowser
    return webbrowser.open(url)


# --------------------------------------------------------------------------- #
#                         LLAMA-SERVER: ПРОЦЕСС И API
# --------------------------------------------------------------------------- #


def _run_quiet(cmd: List[str], timeout: float = 6.0) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        return out.strip()
    except Exception:
        return ""


def _parse_int_bytes(text: str) -> int:
    m = re.search(r"(\d[\d\s,._]*)", str(text))
    if not m:
        return 0
    try:
        return int(re.sub(r"[\s,._]", "", m.group(1)))
    except Exception:
        return 0


def detect_gpus() -> List[Dict[str, Any]]:
    """Best-effort GPU detection (no extra deps). Returns list of dicts with
    name, vram_mb, vendor, integrated, source."""
    gpus: List[Dict[str, Any]] = []
    seen: set = set()

    def add(name: str, vram_mb: int = 0, source: str = "") -> None:
        name = " ".join(str(name).split()).strip()
        if not name:
            return
        key = name.lower()
        if key in seen:
            # upgrade vram if we learned it
            for g in gpus:
                if g["name"].lower() == key and vram_mb > g.get("vram_mb", 0):
                    g["vram_mb"] = vram_mb
            return
        seen.add(key)
        low = name.lower()
        integrated = any(x in low for x in (
            "intel", "uhd", "iris", "hd graphics", "integrated",
            "microsoft basic display", "llvmpipe", "software", "swiftshader",
            "apple m",  # Apple Silicon is unified/integrated physically, but capable
        ))
        # Apple Silicon GPU is integrated but powerful; treat as discrete-capable.
        apple_silicon = ("apple" in low and ("m1" in low or "m2" in low or "m3" in low or "m4" in low))
        vendor = ""
        if "nvidia" in low or "geforce" in low or "quadro" in low or "rtx" in low or "gtx" in low:
            vendor = "nvidia"
            integrated = False
        elif "amd" in low or "radeon" in low:
            vendor = "amd"
            # Discrete AMD GPUs usually have RX/Pro/Instinct/Vega model numbers.
            if re.search(r"\brx\s*\d|\bvega\s*\d|\bpro\s*w|instinct|\br\d\s*series", low):
                integrated = False
            elif "radeon(tm) graphics" in low or "radeon graphics" in low or "apu" in low:
                integrated = True
        elif "intel" in low:
            vendor = "intel"
            integrated = True
        elif apple_silicon:
            vendor = "apple"
            integrated = False  # capable for offload
        # Common iGPU names
        if re.search(r"\b(uhd|iris|hd graphics|vega\s*\d+\s*graphics)\b", low) and not re.search(r"\brx\b", low):
            if not apple_silicon:
                integrated = True
        gpus.append({
            "name": name,
            "vram_mb": int(vram_mb or 0),
            "vendor": vendor,
            "integrated": bool(integrated and not apple_silicon),
            "apple_silicon": bool(apple_silicon),
            "source": source,
        })

    # NVIDIA (best source for VRAM)
    out = _run_quiet(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    for line in out.splitlines():
        line = line.strip()
        if not line or "NVIDIA-SMI" in line.upper():
            continue
        parts = [p.strip() for p in line.split(",")]
        if parts:
            name = parts[0]
            vram_mb = _parse_int_bytes(parts[1]) if len(parts) > 1 else 0
            if name:
                add(name, vram_mb, "nvidia-smi")

    # Windows
    if IS_WINDOWS:
        # CIM/WMIC gives AdapterRAM (bytes) but it is often capped at 4GB for 32-bit field
        ps = _run_quiet(["powershell", "-NoProfile", "-Command",
                         "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM | ConvertTo-Json -Compress"])
        if ps:
            try:
                data = json.loads(ps)
                items = data if isinstance(data, list) else [data]
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    name = str(it.get("Name") or "").strip()
                    ram = it.get("AdapterRAM")
                    vram_mb = 0
                    if isinstance(ram, (int, float)) and ram > 0:
                        vram_mb = int(ram / (1024 * 1024))
                        # AdapterRAM is uint32 and overflows for >4GB cards; treat 4GB as unknown/min
                        if vram_mb >= 4095:
                            vram_mb = 0
                    if name:
                        add(name, vram_mb, "win32")
            except Exception:
                pass
        if not gpus:
            out = _run_quiet(["wmic", "path", "win32_VideoController", "get", "Name,AdapterRAM", "/format:csv"])
            for line in out.splitlines():
                line = line.strip()
                if not line or line.lower().startswith("node,"):
                    continue
                parts = line.split(",")
                if len(parts) >= 3:
                    ram = _parse_int_bytes(parts[1])
                    name = ",".join(parts[2:]).strip()
                    vram_mb = int(ram / (1024 * 1024)) if ram > 0 else 0
                    if vram_mb >= 4095:
                        vram_mb = 0
                    add(name, vram_mb, "wmic")

    # macOS
    if IS_MAC and not gpus:
        out = _run_quiet(["system_profiler", "SPDisplaysDataType"])
        name = ""
        vram_mb = 0
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("Chipset Model:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("VRAM") and ":" in line:
                val = line.split(":", 1)[1].strip()
                m = re.search(r"(\d+)", val)
                if m:
                    n = int(m.group(1))
                    if "GB" in val.upper():
                        n *= 1024
                    vram_mb = n
            elif line.startswith("Total Number of Cores") and name:
                add(name, vram_mb, "system_profiler")
                name, vram_mb = "", 0
        if name:
            add(name, vram_mb, "system_profiler")

    # Linux
    if IS_LINUX and not gpus:
        out = _run_quiet(["lspci"])
        for line in out.splitlines():
            if "VGA compatible controller" in line or "3D controller" in line or "Display controller" in line:
                name = line.split(":", 2)[-1].strip()
                # strip vendor prefix noise
                name = re.sub(r"^(VGA compatible controller|3D controller|Display controller):\s*", "", name)
                add(name, 0, "lspci")
        # AMD ROCm
        out = _run_quiet(["rocm-smi", "--showproductname"])
        for line in out.splitlines():
            if "GPU" in line and ":" in line:
                add(line.split(":", 1)[1].strip(), 0, "rocm-smi")

    # Generic fallback: torch not available (no deps), skip.
    return gpus


def _system_ram_mb() -> int:
    # Best-effort total RAM for unified-memory heuristics.
    try:
        if IS_WINDOWS:
            out = _run_quiet(["powershell", "-NoProfile", "-Command",
                              "(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory"])
            n = _parse_int_bytes(out)
            if n > 1024 * 1024:
                return int(n / (1024 * 1024))
        elif IS_LINUX:
            txt = Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"MemTotal:\s+(\d+)\s+kB", txt)
            if m:
                return int(int(m.group(1)) / 1024)
        elif IS_MAC:
            out = _run_quiet(["sysctl", "-n", "hw.memsize"])
            n = _parse_int_bytes(out)
            if n > 1024 * 1024:
                return int(n / (1024 * 1024))
    except Exception:
        pass
    return 0


def recommend_gpu_layers(cfg: Dict[str, Any], model_path: Optional[Path] = None,
                         explicit: bool = False) -> Tuple[int, str]:
    """Return (gpu_layers, reason). Respects explicit user choice."""
    raw = cfg.get("gpu_layers", "auto")
    # explicit CLI/config numeric value (not auto sentinel)
    if explicit:
        try:
            v = int(raw)
            return v, f"задано пользователем (--gpu-layers {v})"
        except Exception:
            pass
    if isinstance(raw, str) and raw.strip().lower() not in ("auto", ""):
        try:
            v = int(raw.strip())
            if not explicit:
                # numeric string in config treated as explicit choice
                # but default migration uses "auto"; keep backward compat
                pass
        except Exception:
            pass
    if isinstance(raw, int) and not explicit and raw != -1:
        # A concrete numeric config value (0, 20, etc.) is respected.
        return raw, f"задано в config.json (gpu_layers={raw})"
    if isinstance(raw, str) and raw.strip().lower() not in ("auto", "-1", ""):
        try:
            v = int(raw.strip())
            return v, f"задано в config.json (gpu_layers={v})"
        except Exception:
            raw = "auto"

    # auto mode
    gpus = detect_gpus()
    if not gpus:
        return 0, "GPU не обнаружена — использую CPU (gpu_layers=0)"

    # Prefer discrete / apple silicon
    best = None
    for g in gpus:
        if g.get("apple_silicon"):
            best = g
            break
    if best is None:
        for g in gpus:
            if not g.get("integrated") and g.get("vendor") in ("nvidia", "amd"):
                best = g
                break
    if best is None:
        # only integrated
        names = ", ".join(g["name"] for g in gpus[:2])
        return 0, f"обнаружена только встроенная/базовая GPU ({names}) — использую CPU (gpu_layers=0)"

    name = best["name"]
    vram_mb = int(best.get("vram_mb") or 0)

    # Apple Silicon: unified memory, usually fine to offload
    if best.get("apple_silicon"):
        ram_mb = _system_ram_mb()
        if model_path and model_path.exists() and ram_mb:
            model_mb = model_path.stat().st_size / (1024 * 1024)
            budget = ram_mb * 0.55  # leave room for OS + context
            if budget >= model_mb * 1.2 + 1024:
                return -1, f"{name}: unified memory ~{ram_mb//1024} ГБ, модель помещается — gpu_layers=-1 (все слои на GPU)"
            ratio = max(0.0, budget / max(model_mb, 1.0))
            if ratio >= 0.75:
                return -1, f"{name}: unified memory ~{ram_mb//1024} ГБ, оффлоад максимально возможный (gpu_layers=-1)"
            if ratio >= 0.45:
                layers = 20
            elif ratio >= 0.25:
                layers = 10
            else:
                layers = 0
            return layers, f"{name}: unified memory ограничена (~{ram_mb//1024} ГБ), модель {model_mb/1024:.1f} ГБ — gpu_layers={layers}"
        return -1, f"{name}: Apple Silicon GPU обнаружен — gpu_layers=-1"

    # Discrete GPU with unknown VRAM
    if vram_mb <= 0:
        # If nvidia-smi not available but NVIDIA name present, be optimistic
        return -1, f"{name}: дискретная GPU обнаружена (VRAM точно не определена) — gpu_layers=-1; если будет ошибка памяти, запустите с --gpu-layers 0"

    # Discrete GPU with known VRAM
    model_mb = (model_path.stat().st_size / (1024 * 1024)) if (model_path and model_path.exists()) else 0
    if model_mb <= 0:
        # no model yet; choose conservatively based on VRAM alone
        if vram_mb >= 6144:
            return -1, f"{name} ({vram_mb//1024} ГБ VRAM): дискретная GPU — gpu_layers=-1"
        if vram_mb >= 4096:
            return 20, f"{name} ({vram_mb/1024:.1f} ГБ VRAM): умеренный оффлоад — gpu_layers=20 (модель ещё не выбрана)"
        return 0, f"{name} ({vram_mb} МБ VRAM): мало VRAM — gpu_layers=0"

    reserve_mb = 1024  # OS/display/context overhead
    budget_mb = max(0, vram_mb - reserve_mb)
    ratio = budget_mb / model_mb
    if ratio >= 1.15:
        return -1, f"{name} ({vram_mb/1024:.1f} ГБ VRAM), модель {model_mb/1024:.1f} ГБ — помещается, gpu_layers=-1"
    if ratio >= 0.80:
        return 24, f"{name} ({vram_mb/1024:.1f} ГБ VRAM), модель {model_mb/1024:.1f} ГБ — VRAM впритык, частичный оффлоад gpu_layers=24"
    if ratio >= 0.55:
        return 16, f"{name} ({vram_mb/1024:.1f} ГБ VRAM), модель {model_mb/1024:.1f} ГБ — частичный оффлоад gpu_layers=16"
    if ratio >= 0.35:
        return 8, f"{name} ({vram_mb/1024:.1f} ГБ VRAM), модель {model_mb/1024:.1f} ГБ — малый оффлоад gpu_layers=8"
    if ratio >= 0.18:
        return 4, f"{name} ({vram_mb/1024:.1f} ГБ VRAM), модель {model_mb/1024:.1f} ГБ — минимальный оффлоад gpu_layers=4"
    return 0, f"{name} ({vram_mb/1024:.1f} ГБ VRAM), модель {model_mb/1024:.1f} ГБ — VRAM недостаточно, gpu_layers=0 (CPU)"


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ServerProcess:
    def __init__(self, inst: LlamaInstall, model: Path, cfg: Dict[str, Any]) -> None:
        self.inst = inst
        self.model = model
        self.cfg = cfg
        self.port = int(cfg.get("port") or 0) or free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc: Optional[subprocess.Popen] = None
        self.log_path = home_paths(cfg["_home"])["home"] / "llama-server.log"
        self._logfh = None

    def _args(self) -> List[str]:
        c = self.cfg
        args = [
            str(self.inst.server),
            "-m", str(self.model),
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "-c", str(int(c.get("ctx") or 0)),
            "-ngl", str(int(c.get("gpu_layers", -1))),
            "--jinja",
        ]
        threads = int(c.get("threads") or 0)
        if threads > 0:
            args += ["-t", str(threads)]
        fa = str(c.get("flash_attn") or "auto")
        if fa == "on":
            args += ["-fa", "on"]
        elif fa == "off":
            args += ["-fa", "off"]
        if c.get("no_mmap"):
            args += ["--no-mmap"]
        if c.get("api_key"):
            args += ["--api-key", str(c["api_key"])]
        extra = c.get("extra_args") or []
        if isinstance(extra, list):
            args += [str(a) for a in extra]
        return args

    def start(self) -> None:
        args = self._args()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._logfh = open(self.log_path, "w", encoding="utf-8", errors="replace")
        note(f"Запуск: {C.GREY}{' '.join(args)}{C.RESET}")
        creationflags = 0
        if IS_WINDOWS:
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            # лог llama-server всегда пишется в файл (stdout+stderr),
            # иначе при падении пользователь не поймёт причину
            self.proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=self._logfh,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
        except OSError as e:
            raise RuntimeError(f"Не удалось запустить {args[0]}: {e}")

    def _models_ok(self) -> bool:
        try:
            data = _Net.get_json(self.base + "/v1/models", headers=self._auth(), timeout=3)
            return bool(data.get("data"))
        except Exception:
            return False

    def _auth(self) -> Dict[str, str]:
        key = self.cfg.get("api_key")
        return {"Authorization": f"Bearer {key}"} if key else {}

    def wait_ready(self, timeout: float = 900) -> bool:
        t0 = time.time()
        bar = ProgressBar("загрузка модели")
        if not _live_terminal():
            note("Загрузка модели в память…")
        while time.time() - t0 < timeout:
            if self.proc is not None and self.proc.poll() is not None:
                bar.finish()
                tail = self.log_tail(40)
                err(f"llama-server завершился с кодом {self.proc.returncode}.")
                if tail:
                    print(C.GREY + tail + C.RESET)
                return False
            if self._models_ok():
                bar.finish()
                return True
            if _live_terminal():
                sp = SPINNER_FRAMES[int(time.time() * 8) % len(SPINNER_FRAMES)]
                sys.stdout.write(f"\r  {C.BCYAN}{sp}{C.RESET} загрузка модели в память… "
                                 f"{int(time.time() - t0)} с ")
                sys.stdout.flush()
            elif not _live_terminal() and (int(time.time() - t0) + 1) % 10 == 0 and time.time() - t0 > 1:
                print(f"    … жду модель: {int(time.time() - t0)} с", flush=True)
            time.sleep(0.5)
        bar.finish()
        warn("Модель не стала доступна за отведённое время (смотрите лог).")
        return self._models_ok()

    def log_tail(self, n: int = 30) -> str:
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(lines[-n:])
        except Exception:
            return ""

    def stop(self) -> None:
        p = self.proc
        if not p or p.poll() is not None:
            return
        try:
            p.terminate()
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(5)
        except Exception:
            pass
        finally:
            if self._logfh:
                try:
                    self._logfh.close()
                except Exception:
                    pass


class ChatClient:
    """Небольшой клиент OpenAI-совместимого /v1/chat/completions llama.cpp."""

    def __init__(self, base: str, api_key: str = "", temperature: float = 0.2,
                 timeout: float = 600) -> None:
        self.base = base.rstrip("/")
        self.api_key = api_key
        self.temperature = temperature
        self.timeout = timeout
        self._lock = threading.Lock()
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def stream(self, messages: List[Dict[str, Any]],
               on_token: Callable[[str], None]) -> Tuple[str, Dict[str, Any], List[dict]]:
        payload = {
            "model": "local",
            "messages": messages,
            "stream": True,
            "temperature": self.temperature,
            "cache_prompt": True,
            "return_progress": True,
            "stream_options": {"include_usage": True},
        }
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.base + "/v1/chat/completions",
                                     data=json.dumps(payload).encode("utf-8"),
                                     headers=headers, method="POST")
        self._cancel.clear()
        parts: List[str] = []
        usage: Dict[str, Any] = {}
        timings: Dict[str, Any] = {}
        first_ts: Optional[float] = None
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            raise RuntimeError(_explain_http_error(e.code, body))
        except urllib.error.URLError as e:
            raise RuntimeError(f"Не удалось связаться с llama-server: {e.reason}")

        with resp:
            for raw in resp:
                if self._cancel.is_set():
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    ev = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                if ev.get("timings"):
                    timings = ev["timings"] or {}
                if ev.get("usage"):
                    usage = ev["usage"] or {}
                if ev.get("error"):
                    raise RuntimeError(str(ev["error"]))
                for ch in ev.get("choices") or []:
                    if not isinstance(ch, dict):
                        continue
                    delta = ch.get("delta") or {}
                    content = delta.get("content") or (ch.get("message") or {}).get("content")
                    if not content:
                        continue
                    if first_ts is None:
                        first_ts = time.time()
                    parts.append(content)
                    on_token(content)
        text = "".join(parts)
        extra = {
            "first_token_ts": first_ts,
            "usage": usage,
            "timings": timings,
            "prompt_tokens": usage.get("prompt_tokens") or timings.get("prompt_n"),
            "completion_tokens": usage.get("completion_tokens") or timings.get("predicted_n"),
            "tok_per_s": timings.get("predicted_per_second"),
        }
        return text, extra, payload["messages"]


def _explain_http_error(code: int, body: str) -> str:
    snippet = strip_ansi(body).strip()
    if len(snippet) > 600:
        snippet = snippet[:600] + "…"
    if code == 400:
        return (f"llama-server ответил 400 (неверный запрос). Чаще всего это значит, что "
                f"контекст модели переполнен.\n{_wrap(snippet)}")
    if code == 404:
        return f"llama-server ответил 404 — неверный адрес API.\n{_wrap(snippet)}"
    return f"llama-server вернул HTTP {code}.\n{_wrap(snippet)}"


def _wrap(text: str, width: int = 100) -> str:
    out = []
    for ln in text.splitlines()[:20]:
        while len(ln) > width:
            out.append(ln[:width])
            ln = ln[width:]
        out.append(ln)
    return "\n".join(out)


# --------------------------------------------------------------------------- #
#                             АГЕНТ: ЖУРНАЛ И ИНСТРУМЕНТЫ
# --------------------------------------------------------------------------- #


@dataclass
class Tool:
    name: str
    description: str
    parameters: Dict[str, Any]
    run: Callable[..., Tuple[bool, str]]
    write: bool = False


@dataclass
class JournalEntry:
    files: List[Dict[str, Any]] = field(default_factory=list)


class UndoJournal:
    """Хранит состояние файлов до изменения, чтобы откатывать правки агента."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.stash = self.root / "stash"
        self.stash.mkdir(exist_ok=True)
        self.log = self.root / "journal.jsonl"
        self._counter = 0
        self.group = "0"
        self._pending: List[Dict[str, Any]] = []
        self._lock = threading.Lock()

    def _stash(self, path: Path) -> Optional[str]:
        if not path.exists() or path.is_dir():
            return None
        self._counter += 1
        name = f"{int(time.time() * 1000)}_{self._counter}_{re.sub(r'[^A-Za-z0-9._-]+', '_', path.name)[:60]}"
        dest = self.stash / name
        try:
            shutil.copy2(path, dest)
            return str(dest)
        except Exception:
            return None

    def record(self, tool: str, path: Path, action: str) -> None:
        """Запоминает состояние файла ДО изменения; пишется на диск в flush()."""
        try:
            with self._lock:
                group = self.group or "0"
                self._counter += 1
                entry = {
                    "ts": datetime.now().isoformat(timespec="seconds"),
                    "group": group,
                    "seq": self._counter,
                    "tool": tool,
                    "path": str(path),
                    "action": action,
                    "stash": self._stash(path),
                    "existed": path.exists(),
                }
                self._pending.append(entry)
        except Exception as e:
            warn(f"Журнал правок: {e}")

    def flush(self) -> None:
        """Сохраняет накопленные записи; все правки одного хода = одна группа отката.

        Группа берётся из записи (ставится в record() из journal.group, который
        синхронизируется с AgentTools.new_turn), поэтому /undo откатывает только
        последний ход, а не все ходы подряд.
        """
        with self._lock:
            pending, self._pending = self._pending, []
        if not pending:
            return
        try:
            with open(self.log, "a", encoding="utf-8") as f:
                for e in pending:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
        except Exception as e:
            warn(f"Журнал правок: {e}")

    def _load(self) -> List[Dict[str, Any]]:
        if not self.log.exists():
            return []
        out: List[Dict[str, Any]] = []
        for ln in self.log.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(ln)
                if isinstance(e, dict):
                    out.append(e)
            except json.JSONDecodeError:
                continue
        return out

    def _save(self, entries: List[Dict[str, Any]]) -> None:
        tmp = self.log.with_suffix(".jsonl.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for e in entries[-2000:]:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        os.replace(tmp, self.log)

    def undo_last(self) -> int:
        """Откатывает всё, что агент сделал в последнем ходе (одна группа)."""
        entries = self._load()
        if not entries:
            return 0
        last_group = None
        for idx in range(len(entries) - 1, -1, -1):
            if not entries[idx].get("undone"):
                last_group = entries[idx].get("group")
                break
        if last_group is None:
            return 0
        group_set = [e for e in entries
                     if not e.get("undone") and e.get("group") == last_group]
        restored = 0
        for e in reversed(group_set):
            p = Path(e["path"])
            stash = e.get("stash")
            action = str(e.get("action") or "")
            try:
                if action == "delete":
                    # файл/папка была удалена — возвращаем из стэша
                    if stash and (Path(stash).exists() or Path(stash).is_dir()):
                        if p.exists():
                            if p.is_dir() and not p.is_symlink():
                                shutil.rmtree(p)
                            else:
                                p.unlink()
                        p.parent.mkdir(parents=True, exist_ok=True)
                        if Path(stash).is_dir():
                            shutil.copytree(stash, p)
                        else:
                            shutil.copy2(stash, p)
                        restored += 1
                elif e.get("existed") and stash and Path(stash).exists():
                    p.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(stash, p)
                    restored += 1
                elif not e.get("existed") and p.exists() and p.is_file():
                    p.unlink()
                    restored += 1
            except Exception as ex:
                warn(f"Не удалось откатить {p}: {ex}")
        ids = {id(e) for e in group_set}
        for e in entries:
            if id(e) in ids:
                e["undone"] = True
        self._save(entries)
        # чистим стэш этой группы
        try:
            for e in group_set:
                if e.get("stash"):
                    Path(e["stash"]).unlink(missing_ok=True)
        except Exception:
            pass
        return restored


class AgentTools:
    def __init__(self, workdir: Path, journal: UndoJournal, approve: bool = True,
                 on_approve: Optional[Callable[[str, str], bool]] = None,
                 on_event: Optional[Callable[[str], None]] = None,
                 home: Optional[Path] = None, sandbox: bool = False,
                 max_result: int = MAX_TOOL_RESULT,
                 auto_lint: bool = False, auto_tests: bool = False,
                 review_diff: bool = False) -> None:
        self.workdir = workdir.resolve()
        self.journal = journal
        self.approve = approve
        self.on_approve = on_approve or (lambda desc, body: True)
        self.on_event = on_event or (lambda msg: None)
        self.todos: List[Dict[str, str]] = []
        self.group = ""
        self.readonly = False
        self.sandbox = sandbox
        self.max_result = int(max_result)
        self.home = Path(home) if home else None
        self.notes = ProjectNotes(memory_paths({"home": Path(home)} if home else
                                              {"home": self.workdir / ".stai"})["notes"]) if True else None
        self.deleted: List[Path] = []
        # «умные режимы»: проверки сразу после правок
        self.auto_lint = bool(auto_lint)
        self.auto_tests = bool(auto_tests)
        self.review_diff = bool(review_diff)
        self.dirty_files: List[Path] = []      # файлы, изменённые в текущем ходе
        self.tools: Dict[str, Tool] = {}
        self._register()

    # ----- инфраструктура -------------------------------------------------- #
    def new_turn(self) -> None:
        self.group = datetime.now().strftime("%H%M%S") + f"_{random.randint(0, 999):03d}"
        # журнал пишет в ту же группу, иначе /undo не различает ходы
        try:
            self.journal.group = self.group
        except Exception:
            pass
        self.dirty_files = []

    def _resolve(self, p: str) -> Path:
        if not p or not str(p).strip():
            raise ValueError("Не указан путь.")
        raw = str(p).strip().strip('"').strip("'")
        cand = Path(os.path.expanduser(raw))
        if not cand.is_absolute():
            cand = self.workdir / cand
        resolved = cand.resolve()
        if self.sandbox and not _is_inside(resolved, self.workdir):
            raise PermissionError(
                f"Путь вне рабочей папки: {resolved}. Режим песочницы (--sandbox) "
                f"разрешает только {self.workdir}.")
        return resolved

    def _mark_dirty(self, p: Path) -> None:
        """Запоминает файл, изменённый в этом ходе, для авто-проверок."""
        try:
            rp = p.resolve()
        except OSError:
            return
        if rp.suffix.lower() in (".md", ".txt", ".json", ".toml", ".yml", ".yaml") and not self.auto_tests:
            # текстовые файлы не нагружаем лint'ом, но всё равно храним для отчёта
            pass
        if rp not in self.dirty_files:
            self.dirty_files.append(rp)

    def _rel(self, p: Path) -> str:
        try:
            return str(p.relative_to(self.workdir)).replace("\\", "/") or "."
        except ValueError:
            return str(p)

    def _gate(self, desc: str, body: str, write: bool) -> bool:
        # readonly важнее всего: ни одна пишущая операция не проходит
        if write and self.readonly:
            raise PermissionError(
                "Режим «только чтение» (--readonly): изменения файлов и команд запрещены. "
                "Снять ограничение: /ask (с подтверждениями) или /yes (без подтверждений).")
        if not (self.approve and write):
            return True
        return self.on_approve(desc, body)

    def _write_policy(self) -> str:
        return ("спрашивать" if self.approve else "не спрашивать")

    def describe(self) -> List[Dict[str, Any]]:
        return [{"name": t.name, "description": t.description, "parameters": t.parameters}
                for t in self.tools.values()]

    def _register(self) -> None:
        def add(t: Tool) -> None:
            self.tools[t.name] = t

        add(Tool("read_file", "Прочитать текстовый файл (если строк больше лимита — укажи offset/limit).",
                 {"type": "object", "properties": {
                     "path": {"type": "string", "description": "Путь к файлу"},
                     "offset": {"type": "integer", "description": "С какой строки начать (1)"},
                     "limit": {"type": "integer", "description": "Сколько строк прочитать"},
                 }, "required": ["path"]}, self.t_read))
        add(Tool("write_file", "Создать файл или полностью перезаписать его.",
                 {"type": "object", "properties": {
                     "path": {"type": "string"},
                     "content": {"type": "string", "description": "Полное новое содержимое"},
                 }, "required": ["path", "content"]}, self.t_write, write=True))
        add(Tool("edit_file", "Заменить точный фрагмент текста в файле (old_string → new_string). "
                              "old_string должен встречаться ровно один раз.",
                 {"type": "object", "properties": {
                     "path": {"type": "string"},
                     "old_string": {"type": "string"},
                     "new_string": {"type": "string"},
                     "replace_all": {"type": "boolean"},
                 }, "required": ["path", "old_string", "new_string"]}, self.t_edit, write=True))
        add(Tool("apply_patch", "Применить unified diff (можно несколько файлов за раз). "
                                "Пути без префикса a/ b/ считаются относительными.",
                 {"type": "object", "properties": {
                     "patch": {"type": "string", "description": "Текст ---/+++/@@ патча"},
                 }, "required": ["patch"]}, self.t_patch, write=True))
        add(Tool("list_dir", "Показать содержимое папки (с размерами).",
                 {"type": "object", "properties": {
                     "path": {"type": "string", "description": "По умолчанию корень проекта"},
                 }}, self.t_list))
        add(Tool("glob", "Найти файлы по шаблону, например '**/*.py'.",
                 {"type": "object", "properties": {
                     "pattern": {"type": "string"},
                     "path": {"type": "string"},
                 }, "required": ["pattern"]}, self.t_glob))
        add(Tool("grep", "Поиск регулярного выражения по содержимому файлов.",
                 {"type": "object", "properties": {
                     "pattern": {"type": "string"},
                     "path": {"type": "string"},
                     "include": {"type": "string", "description": "Маска файлов, например *.py"},
                 }, "required": ["pattern"]}, self.t_grep))
        add(Tool("run_shell", "Выполнить команду оболочки в рабочей папке и вернуть вывод.",
                 {"type": "object", "properties": {
                     "command": {"type": "string"},
                     "timeout": {"type": "integer", "description": "Секунды (по умолчанию 120)"},
                 }, "required": ["command"]}, self.t_shell, write=True))
        add(Tool("web_fetch", "Скачать страницу/файл по http(s) и вернуть текст (HTML → текст).",
                 {"type": "object", "properties": {
                     "url": {"type": "string"},
                 }, "required": ["url"]}, self.t_web))
        add(Tool("todo_write", "Записать список задач и статусов (pending/in_progress/completed).",
                 {"type": "object", "properties": {
                     "todos": {"type": "array", "items": {"type": "object"}},
                 }, "required": ["todos"]}, self.t_todo))
        add(Tool("file_info", "Информация о файле/папке: размер, строки, кодировка, хеш SHA-256, "
                              "время изменения.",
                 {"type": "object", "properties": {
                     "path": {"type": "string"},
                     "hash": {"type": "boolean", "description": "считать SHA-256"},
                 }, "required": ["path"]}, self.t_info))
        add(Tool("tree", "Дерево папок с фильтрами глубины и скрытых папок — быстрый обзор проекта.",
                 {"type": "object", "properties": {
                     "path": {"type": "string"},
                     "depth": {"type": "integer", "description": "глубина (1-6)"},
                     "show_hidden": {"type": "boolean"},
                 }}, self.t_tree))
        add(Tool("copy_path", "Скопировать файл или папку (с записью в журнал отката).",
                 {"type": "object", "properties": {
                     "source": {"type": "string"},
                     "destination": {"type": "string"},
                     "overwrite": {"type": "boolean"},
                 }, "required": ["source", "destination"]}, self.t_copy, write=True))
        add(Tool("move_path", "Переместить/переименовать файл или папку.",
                 {"type": "object", "properties": {
                     "source": {"type": "string"},
                     "destination": {"type": "string"},
                     "overwrite": {"type": "boolean"},
                 }, "required": ["source", "destination"]}, self.t_move, write=True))
        add(Tool("delete_path", "Удалить файл или папку (сначала делает копию для /undo).",
                 {"type": "object", "properties": {
                     "path": {"type": "string"},
                     "recursive": {"type": "boolean"},
                 }, "required": ["path"]}, self.t_delete, write=True))
        add(Tool("mkdir", "Создать папку (вместе с родителями).",
                 {"type": "object", "properties": {
                     "path": {"type": "string"},
                 }, "required": ["path"]}, self.t_mkdir, write=True))
        add(Tool("apply_edits", "Несколько точных замен в разных файлах за один вызов.",
                 {"type": "object", "properties": {
                     "edits": {"type": "array", "items": {"type": "object"},
                               "description": "[{path, old_string, new_string, replace_all}]"},
                 }, "required": ["edits"]}, self.t_multi_edit, write=True))
        add(Tool("git", "Git-операции: status, diff, log, branch, add, commit, stash, show, "
                        "blame, checkout, restore, pull, push (с подтверждением).",
                 {"type": "object", "properties": {
                     "action": {"type": "string",
                                "description": "status|diff|log|branch|add|commit|stash|show|"
                                               "blame|checkout|restore|pull|push|init|remote"},
                     "args": {"type": "string", "description": "доп. аргументы"},
                     "message": {"type": "string", "description": "для commit"},
                 }, "required": ["action"]}, self.t_git, write=True))
        add(Tool("search_code", "Умный поиск по коду: ранжирует совпадения, ищет по словам и "
                                "регулярке, возвращает контекст.",
                 {"type": "object", "properties": {
                     "query": {"type": "string"},
                     "include": {"type": "string", "description": "маска, напр. *.py"},
                     "limit": {"type": "integer"},
                 }, "required": ["query"]}, self.t_search))
        add(Tool("project_scan", "Проанализировать проект: тип, размер, языки, тесты, CI, "
                                 "точки входа, как собирать.",
                 {"type": "object", "properties": {
                     "path": {"type": "string"},
                 }}, self.t_scan))
        add(Tool("remember", "Дописать факт в память проекта (MEMORY.md); агент видит её "
                             "в каждом следующем запросе.",
                 {"type": "object", "properties": {
                     "text": {"type": "string"},
                 }, "required": ["text"]}, self.t_remember))
        add(Tool("lint", "Проверить синтаксис Python/JSON/TOML-файлов или всех файлов проекта.",
                 {"type": "object", "properties": {
                     "path": {"type": "string", "description": "файл или папка"},
                 }}, self.t_lint))
        add(Tool("run_tests", "Запустить тесты проекта (pytest/npm/cargo/go/make — автоопределение).",
                 {"type": "object", "properties": {
                     "runner": {"type": "string", "description": "pytest|npm|cargo|go|make"},
                     "timeout": {"type": "integer"},
                 }}, self.t_run_tests, write=True))
        add(Tool("deps", "Список зависимостей проекта и проверка, что они установлены; "
                         "action=install поставит недостающие.",
                 {"type": "object", "properties": {
                     "action": {"type": "string", "description": "check|install"},
                 }}, self.t_deps))
        add(Tool("stats", "Статистика проекта: файлы, строки, комментарии, крупнейшие файлы.",
                 {"type": "object", "properties": {}}, self.t_stats))
        add(Tool("scaffold", "Развернуть шаблон проекта: " + ", ".join(TEMPLATES) + ".",
                 {"type": "object", "properties": {
                     "template": {"type": "string"},
                     "name": {"type": "string"},
                     "path": {"type": "string"},
                 }, "required": ["template"]}, self.t_scaffold, write=True))
        add(Tool("auto_fix", "Умное улучшение файлов: убрать хвостовые пробелы, нормализовать "
                             "переводы строк, финальный перевод строки, табы→пробелы (Python). "
                             "action=check — только отчёт.", 
                 {"type": "object", "properties": {
                     "path": {"type": "string", "description": "файл или папка"},
                     "action": {"type": "string", "description": "check|fix"},
                 }}, self.t_auto_fix, write=True))
        add(Tool("review", "Ревью diff: ищет отладочные print, TODO, длинные строки, "
                           "секреты, конфликтные маркеры, опасные except. action=staged — по staged.",
                 {"type": "object", "properties": {
                     "target": {"type": "string", "description": "путь, каталог или 'staged'/'all'"},
                     "limit": {"type": "integer"},
                 }}, self.t_review))
        add(Tool("secrets_scan", "Найти потенциальные секреты (ключи, токены, пароли) в проекте.",
                 {"type": "object", "properties": {
                     "path": {"type": "string"},
                     "include": {"type": "string"},
                 }}, self.t_secrets))

    def _write_text_preserve(self, p: Path, content: str) -> str:
        """Пишет файл, сохраняя исходный стиль переводов строк; возвращает итоговые данные."""
        existed = p.exists()
        old_nl = IS_WINDOWS
        if existed and p.stat().st_size < 5_000_000:
            try:
                old_nl = b"\r\n" in p.read_bytes()[:200_000]
            except OSError:
                old_nl = IS_WINDOWS
        data = content.replace("\r\n", "\n")
        if old_nl and not content.startswith("\ufeff"):
            data = data.replace("\n", "\r\n")
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(data)
        return data

    def _clip_result(self, text: str) -> str:
        lim = self.max_result or MAX_TOOL_RESULT
        if len(text) <= lim:
            return text
        half = max(1000, lim // 2)
        return text[:half] + f"\n… [обрезано: показано {half} из {len(text)} символов] …\n" + text[-half:]

    # ----- реализация ------------------------------------------------------ #
    # ----- расширенные инструменты ----------------------------------------- #
    def t_run_tests(self, runner: str = "", timeout: int = 300, **_: Any) -> Tuple[bool, str]:
        try:
            to = max(10, min(int(timeout or 300), 1800))
        except (TypeError, ValueError):
            to = 300
        res = run_tests(self.workdir, runner, to)
        if not res.runner:
            return False, res.output
        head = f"{res.runner}: exit {res.code} за {res.duration:.1f} с"
        body = res.output or "(нет вывода)"
        return res.ok, f"{head}\n{self._clip_result(body)}"

    def t_deps(self, action: str = "", **_: Any) -> Tuple[bool, str]:
        deps = dependencies_report(self.workdir)
        if not deps:
            return True, ("Зависимости не объявлены (requirements.txt / pyproject.toml) — "
                          "проверять нечего.")
        missing = [d for d in deps if not d.ok]
        act = (action or "").strip().lower()
        if act == "install" and missing:
            if not self._gate("установить зависимости", ", ".join(d.name for d in missing), True):
                return False, "Пользователь отклонил установку."
            code, out = pip_install(Path(sys.executable), [d.name for d in missing])
            return code, self._clip_result(out or "Готово.")
        lines = [f"Всего зависимостей: {len(deps)}, не установлено: {len(missing)}"]
        for d in deps:
            mark = "✔" if d.ok else "✖"
            lines.append(f"  {mark} {d.name}{d.spec}  →  {d.installed or 'не установлен'}")
        return not missing, "\n".join(lines)

    def t_stats(self, **_: Any) -> Tuple[bool, str]:
        return True, stats_as_text(project_stats(self.workdir), self.workdir)

    def t_scaffold(self, template: str = "", name: str = "", path: str = "",
                   **_: Any) -> Tuple[bool, str]:
        if self.readonly:
            raise PermissionError("Режим «только чтение»: разворачивание шаблона запрещено.")
        if not template:
            return False, "Укажи template: " + ", ".join(TEMPLATES)
        dest = self._resolve(path or ".")
        try:
            if not self._gate(f"развернуть шаблон {template}", str(dest), True):
                return False, "Пользователь отклонил создание шаблона."
            n = scaffold_template(template, name or dest.name, dest)
        except (ValueError, OSError) as e:
            return False, str(e)
        return True, f"Создано файлов: {n} в {self._rel(dest)} (шаблон {template})."

    def t_auto_fix(self, path: str = "", action: str = "fix", **_: Any) -> Tuple[bool, str]:
        if self.readonly and (action or "").strip().lower() not in ("check", "dry", "dry-run", "проверка"):
            raise PermissionError("Режим «только чтение»: исправления запрещены (action=check — отчёт).")
        try:
            base = self._resolve(path or ".")
        except (PermissionError, ValueError) as e:
            return False, str(e)
        dry = (action or "fix").strip().lower() in ("check", "dry", "dry-run", "проверка")
        plan = auto_fix_plan(base, self._walk_files(base), dry_run=dry)
        if not plan:
            return True, "Файлов с проблемами не найдено — код уже аккуратный."
        lines = [f"{'Проверено' if dry else 'Исправлено'} файлов: {len(plan)}"]
        for rel, fixes in plan[:60]:
            try:
                shown = str(rel.relative_to(self.workdir)).replace("\\", "/")
            except ValueError:
                shown = str(rel)
            lines.append(f"  {shown}: {', '.join(fixes)}")
        if len(plan) > 60:
            lines.append(f"  … и ещё {len(plan) - 60} файлов")
        if not dry:
            for rel, _fixes in plan:
                self._mark_dirty(rel)
        return True, "\n".join(lines)

    def t_review(self, target: str = "", limit: int = 40, **_: Any) -> Tuple[bool, str]:
        """Ревью изменений: git-diff (staged/unstaged) или статический обзор файлов."""
        try:
            lim = max(1, min(int(limit or 40), 200))
        except (TypeError, ValueError):
            lim = 40
        raw = (target or "").strip()
        mode = raw.lower()
        if mode in ("staged", "cached", "index", "--cached"):
            return self._review_from_diff(git_diff(self.workdir, staged=True), lim)
        if not raw or mode in ("all", "unstaged"):
            if git_available(self.workdir):
                return self._review_from_diff(git_diff(self.workdir, staged=False), lim)
            raw = "."
        elif mode == ".":
            raw = "."
        try:
            base = self._resolve(raw)
        except (PermissionError, ValueError) as e:
            return False, str(e)
        findings = review_files(base, self._walk_files(base), lim)
        return self._review_text(findings, lim)

    def _review_from_diff(self, diff: str, lim: int) -> Tuple[bool, str]:
        if not (diff or "").strip():
            return True, "Изменений нет — ревью нечего проверять."
        return self._review_text(review_diff(diff, lim), lim)

    @staticmethod
    def _review_text(findings: List[str], lim: int) -> Tuple[bool, str]:
        if not findings:
            return True, "Замечаний нет — изменения выглядят аккуратно."
        out = [f"Замечаний: {len(findings)}"]
        out.extend(findings[:lim])
        if len(findings) > lim:
            out.append(f"… ещё {len(findings) - lim}")
        return False, "\n".join(out)

    def t_info(self, path: str = "", hash: bool = False, **_: Any) -> Tuple[bool, str]:
        try:
            p = self._resolve(path)
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if not p.exists():
            return False, f"Не найдено: {self._rel(p)}"
        try:
            st = p.stat()
        except OSError as e:
            return False, f"Нет доступа: {e}"
        lines = [f"Путь: {self._rel(p)}", f"Тип: {'папка' if p.is_dir() else 'файл'}",
                 f"Размер: {fmt_bytes(st.st_size)} ({st.st_size} Б)",
                 f"Изменён: {human_time(st.st_mtime)}"]
        if p.is_file():
            try:
                raw = p.read_bytes()[:200_000]
                is_bin = b"\x00" in raw[:8000]
                if not is_bin:
                    txt = p.read_text(encoding="utf-8", errors="replace")
                    lines.append(f"Строк: {txt.count(chr(10)) + 1}, символов: {len(txt)}")
                    lines.append(f"Переводы строк: {'CRLF' if chr(13) in txt[:200000] else 'LF'}")
                else:
                    lines.append("Бинарный файл")
            except OSError:
                pass
            if hash:
                try:
                    h = hashlib.sha256()
                    with open(p, "rb") as fh:
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            h.update(chunk)
                    lines.append("SHA-256: " + h.hexdigest())
                except OSError as e:
                    lines.append(f"SHA-256: ошибка {e}")
        else:
            try:
                children = list(p.iterdir())
                lines.append(f"Содержимое: {len(children)} элементов")
            except OSError as e:
                lines.append(f"Содержимое: ошибка {e}")
        return True, "\n".join(lines)

    def t_tree(self, path: str = "", depth: int = 3, show_hidden: bool = False,
               **_: Any) -> Tuple[bool, str]:
        try:
            base = self._resolve(path or ".")
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if not base.is_dir():
            return False, f"Не папка: {self._rel(base)}"
        try:
            depth = max(1, min(int(depth or 3), 6))
        except (TypeError, ValueError):
            depth = 3
        skip = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".mypy_cache",
                ".pytest_cache", "dist", "build", ".next", "target", ".gradle"}
        out: List[str] = [f"{self._rel(base)}/"]
        count = 0

        def walk(d: Path, prefix: str, level: int) -> None:
            nonlocal count
            if level > depth or count > 900:
                return
            try:
                items = sorted(d.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
            except OSError:
                return
            items = [x for x in items if show_hidden or not x.name.startswith(".")]
            for i, it in enumerate(items):
                if count > 900:
                    out.append(prefix + "… (обрезано)")
                    return
                last = i == len(items) - 1
                branch = "└── " if last else "├── "
                if it.is_dir():
                    if it.name in skip:
                        out.append(prefix + branch + it.name + "/  (скрыто)")
                        continue
                    out.append(prefix + branch + it.name + "/")
                    count += 1
                    walk(it, prefix + ("    " if last else "│   "), level + 1)
                else:
                    try:
                        sz = fmt_bytes(it.stat().st_size)
                    except OSError:
                        sz = "?"
                    out.append(prefix + branch + it.name + f"  ({sz})")
                    count += 1

        walk(base, "", 1)
        return True, self._clip_result("\n".join(out))

    def t_copy(self, source: str = "", destination: str = "", overwrite: bool = False,
               **_: Any) -> Tuple[bool, str]:
        if self.readonly:
            raise PermissionError("Режим «только чтение»: копирование запрещено.")
        try:
            src = self._resolve(source)
            dst = self._resolve(destination)
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if not src.exists():
            return False, f"Источник не найден: {self._rel(src)}"
        if src.resolve() == dst.resolve():
            return False, "Источник и назначение совпадают."
        if dst.exists() and not overwrite:
            return False, f"{self._rel(dst)} уже существует (overwrite=true, чтобы заменить)."
        if not self._gate(f"скопировать {self._rel(src)} → {self._rel(dst)}",
                          f"{src}\n→ {dst}", True):
            return False, "Пользователь отклонил копирование."
        try:
            if dst.exists():
                if dst.is_dir() and not dst.is_symlink():
                    self.journal.record("copy_path", dst / "_", "edit")
                else:
                    self.journal.record("copy_path", dst, "edit")
            else:
                self.journal.record("copy_path", dst, "create")
            self._mark_dirty(dst)
            if src.is_dir():
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(src, dst)
                n = sum(1 for _ in dst.rglob("*") if _.is_file())
                return True, f"Скопирована папка {self._rel(src)} → {self._rel(dst)} ({n} файлов)."
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        except OSError as e:
            return False, f"Не удалось скопировать: {e}"
        return True, f"Скопировано: {self._rel(src)} → {self._rel(dst)} ({fmt_bytes(dst.stat().st_size)})."

    def t_move(self, source: str = "", destination: str = "", overwrite: bool = False,
               **_: Any) -> Tuple[bool, str]:
        if self.readonly:
            raise PermissionError("Режим «только чтение»: перемещение запрещено.")
        try:
            src = self._resolve(source)
            dst = self._resolve(destination)
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if not src.exists():
            return False, f"Источник не найден: {self._rel(src)}"
        if src.resolve() == dst.resolve():
            return False, "Источник и назначение совпадают."
        if dst.exists() and not overwrite:
            return False, f"{self._rel(dst)} уже существует (overwrite=true, чтобы заменить)."
        if not self._gate(f"переместить {self._rel(src)} → {self._rel(dst)}",
                          f"{src}\n→ {dst}", True):
            return False, "Пользователь отклонил перемещение."
        try:
            self.journal.record("move_path", src, "edit")
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                if dst.is_dir() and not dst.is_symlink():
                    shutil.rmtree(dst)
                else:
                    dst.unlink()
            shutil.move(str(src), str(dst))
            self._mark_dirty(dst)
        except OSError as e:
            return False, f"Не удалось переместить: {e}"
        return True, f"Перемещено: {self._rel(src)} → {self._rel(dst)}."

    def t_delete(self, path: str = "", recursive: bool = False, **_: Any) -> Tuple[bool, str]:
        try:
            p = self._resolve(path)
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if not p.exists() and not p.is_symlink():
            return False, f"Не найдено: {self._rel(p)}"
        if p.is_dir() and not recursive:
            return False, (f"{self._rel(p)} — папка. Укажи recursive=true, если действительно "
                           "хочешь удалить её со всем содержимым.")
        if p.parent == p:
            return False, "Отказ: корень файловой системы не удаляется."
        if p.resolve() == self.workdir.resolve():
            return False, ("Отказ: это корень рабочей папки — удалять её целиком нельзя. "
                           "Удаляй конкретные файлы/подпапки.")
        if self.readonly:
            raise PermissionError("Режим «только чтение»: удаление запрещено.")
        body = f"{p}\n" + ("(рекурсивно)" if p.is_dir() else "")
        if not self._gate(f"УДАЛИТЬ {self._rel(p)}", body, True):
            return False, "Пользователь отклонил удаление."
        try:
            if p.is_dir() and not p.is_symlink():
                # сначала полная копия в стэш, запись журнала — со ссылкой на копию
                root = self.journal.stash / f"deleted_{int(time.time() * 1000)}_{p.name}"
                shutil.copytree(p, root)
                entry_path = p
                self.journal.record("delete_path", entry_path, "delete")
                with self.journal._lock:
                    for ent in self.journal._pending:
                        if ent.get("path") == str(entry_path) and ent.get("action") == "delete":
                            ent["stash"] = str(root)
                            ent["existed"] = True
                n = sum(1 for _ in p.rglob("*") if _.is_file())
                shutil.rmtree(p)
                return True, f"Удалена папка {self._rel(p)} ({n} файлов). Для отката: /undo."
            self.journal.record("delete_path", p, "delete")
            p.unlink()
        except OSError as e:
            return False, f"Не удалось удалить: {e}"
        return True, f"Удалён {self._rel(p)}. Для отката: /undo."

    def t_mkdir(self, path: str = "", **_: Any) -> Tuple[bool, str]:
        if self.readonly:
            raise PermissionError("Режим «только чтение»: создание папок запрещено.")
        try:
            p = self._resolve(path)
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if p.is_dir():
            return True, f"Папка уже есть: {self._rel(p)}"
        if not self._gate(f"создать папку {self._rel(p)}", str(p), True):
            return False, "Пользователь отклонил создание папки."
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return False, f"Не удалось создать папку: {e}"
        return True, f"Создана папка {self._rel(p)}."

    def t_multi_edit(self, edits: Any = None, **_: Any) -> Tuple[bool, str]:
        """Несколько точных замен за один вызов.

        Патч атомарный: сначала проверяются все правки, и только если каждая
        применима — выполняется запись. Иначе ничего не меняется.
        """
        if not isinstance(edits, list) or not edits:
            return False, "edits должен быть непустым массивом {path, old_string, new_string}."
        checks: List[str] = []
        for i, e in enumerate(edits, 1):
            if not isinstance(e, dict):
                return False, f"Правка {i}: ожидался объект {{path, old_string, new_string}}."
            path = str(e.get("path") or "")
            old = str(e.get("old_string") or "")
            new = str(e.get("new_string") or "")
            all_ = bool(e.get("replace_all"))
            if not path.strip():
                return False, f"Правка {i}: не указан path."
            if not old:
                return False, f"Правка {i}: пустой old_string."
            if old.replace("\r\n", "\n") == new.replace("\r\n", "\n"):
                return False, f"Правка {i}: old_string и new_string совпадают."
            try:
                p = self._resolve(path)
            except (PermissionError, ValueError) as ex:
                return False, f"Правка {i}: {ex}"
            if not p.is_file():
                return False, f"Правка {i}: файл не найден — {self._rel(p)}"
            try:
                text = p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            except OSError as ex:
                return False, f"Правка {i}: не читается {self._rel(p)}: {ex}"
            cnt = text.count(old.replace("\r\n", "\n"))
            if cnt == 0:
                return False, f"Правка {i}: фрагмент не найден в {self._rel(p)}"
            if cnt > 1 and not all_:
                return False, (f"Правка {i}: фрагмент встречается {cnt} раз в {self._rel(p)} — "
                               "уточните old_string или replace_all=true")
            checks.append(f"  {i}. {self._rel(p)}: ок ({cnt if all_ else 1} замена)")
        ok_count = 0
        results: List[str] = []
        for i, e in enumerate(edits, 1):
            ok_, msg = self.t_edit(path=str(e.get("path") or ""),
                                   old_string=str(e.get("old_string") or ""),
                                   new_string=str(e.get("new_string") or ""),
                                   replace_all=bool(e.get("replace_all")))
            results.append(f"{i}. {'OK' if ok_ else 'ОШИБКА'}: {msg}")
            ok_count += 1 if ok_ else 0
        return ok_count == len(edits), "\n".join(results)

    def t_git(self, action: str = "", args: str = "", message: str = "",
              **_: Any) -> Tuple[bool, str]:
        act = (action or "").strip().lower()
        wd = self.workdir
        if not act:
            return False, "Укажи action (status/diff/log/…)."
        read_only_actions = {"status", "diff", "log", "show", "branch", "remote", "blame"}
        if self.readonly and act not in read_only_actions:
            raise PermissionError(f"Режим «только чтение»: git {act} запрещён.")
        if act == "init":
            code, out = run_git(["init"], wd)
            return code == 0, out or "git init выполнен."
        if not git_available(wd):
            return False, ("В рабочей папке нет git-репозитория. Можно выполнить "
                           "git(action=\"init\"), но только если это действительно нужно.")
        arg_list = args.split() if args else []
        allow_no_confirm = {"status", "diff", "log", "show", "branch"}
        if act not in allow_no_confirm:
            body = f"git {act} {' '.join(arg_list)}"
            if message:
                body += f"\nmessage: {message}"
            if not self._gate(f"git {act}", body, True):
                return False, "Пользователь отклонил git-операцию."
        if act == "status":
            code, out = run_git(["status", "--short", "--branch"], wd)
            return code == 0, out or "Рабочее дерево чисто."
        if act == "diff":
            return True, git_diff(wd, staged="--cached" in arg_list or "staged" in arg_list)
        if act == "log":
            n = "10"
            for a in arg_list:
                if a.isdigit():
                    n = a
            code, out = run_git(["log", f"-{n}", "--pretty=%h %ad %an  %s",
                                 "--date=short"], wd)
            return code == 0, out or "Коммитов нет."
        if act == "branch":
            code, out = run_git(["branch", "-vv"], wd)
            return code == 0, out
        if act == "show":
            code, out = run_git(["show", "--stat"] + (arg_list or ["HEAD"]), wd)
            return code == 0, self._clip_result(out)
        if act == "blame":
            if not arg_list:
                return False, "Для blame нужен путь к файлу в args."
            code, out = run_git(["blame", "-L", "1,80", arg_list[0]], wd)
            return code == 0, self._clip_result(out)
        if act == "add":
            code, out = run_git(["add"] + (arg_list or ["-A"]), wd)
            return code == 0, out or "Изменения проиндексированы."
        if act == "commit":
            if not message:
                return False, "Для commit нужен message."
            code, out = run_git(["commit", "-m", message] + arg_list, wd)
            return code == 0, out
        if act == "stash":
            code, out = run_git(["stash"] + (arg_list or ["push"]), wd)
            return code == 0, out or "Сохранено в stash."
        if act == "checkout":
            code, out = run_git(["checkout"] + arg_list, wd)
            return code == 0, out
        if act == "restore":
            code, out = run_git(["restore"] + (arg_list or ["."]), wd)
            return code == 0, out or "Файлы восстановлены."
        if act == "pull":
            code, out = run_git(["pull"], wd, timeout=180)
            return code == 0, out
        if act == "push":
            code, out = run_git(["push"] + arg_list, wd, timeout=180)
            return code == 0, out
        if act == "remote":
            code, out = run_git(["remote", "-v"], wd)
            return code == 0, out or "Remote не настроен."
        return False, f"Неизвестное действие git: {act}."

    def t_search(self, query: str = "", include: str = "", limit: int = 40,
                 **_: Any) -> Tuple[bool, str]:
        if not (query or "").strip():
            return False, "Пустой запрос."
        try:
            lim = max(1, min(int(limit or 40), 200))
        except (TypeError, ValueError):
            lim = 40
        hits = search_code(self.workdir, query, include, lim)
        return True, format_hits(hits, self.workdir, lim)

    def t_scan(self, path: str = "", **_: Any) -> Tuple[bool, str]:
        try:
            base = self._resolve(path or ".")
        except (PermissionError, ValueError) as e:
            return False, str(e)
        prof = project_profile(base)
        extra: List[str] = []
        if prof.has_git:
            info = git_info(base)
            if info.get("branch"):
                extra.append(f"Ветка: {info['branch']}, изменённых файлов: {info['dirty']}"
                             + (f", коммит: {info['last']}" if info.get("last") else ""))
        return True, prof.as_text() + ("\n" + "\n".join(extra) if extra else "")

    def t_remember(self, text: str = "", **_: Any) -> Tuple[bool, str]:
        if not (text or "").strip():
            return False, "Пустой текст."
        target_home = self.home or (self.workdir / ".stai")
        if not append_memory({"home": Path(target_home)}, text):
            return False, "Не удалось записать память."
        self.notes.add("remember", text)
        return True, f"Запомнил: «{_clip(text, 200)}» (файл {Path(target_home) / MEMORY_FILE})."

    def t_lint(self, path: str = "", **_: Any) -> Tuple[bool, str]:
        try:
            base = self._resolve(path or ".")
        except (PermissionError, ValueError) as e:
            return False, str(e)
        files: List[Path] = []
        if base.is_file():
            files = [base]
        else:
            files = [f for f in self._walk_files(base)
                     if f.suffix.lower() in (".py", ".json")][:400]
        problems: List[str] = []
        checked = 0
        for f in files:
            checked += 1
            rel = self._rel(f)
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                problems.append(f"{rel}: не читается ({e})")
                continue
            if f.suffix.lower() == ".py":
                try:
                    compile(text, str(f), "exec")
                except SyntaxError as e:
                    problems.append(f"{rel}:{e.lineno}: {e.msg}")
            elif f.suffix.lower() == ".json":
                try:
                    json.loads(text)
                except json.JSONDecodeError as e:
                    problems.append(f"{rel}:{e.lineno}: {e.msg}")
        if not problems:
            return True, f"Проверено файлов: {checked}. Синтаксических ошибок нет."
        return False, f"Проверено {checked}, проблем: {len(problems)}\n" + "\n".join(problems[:60])

    def t_secrets(self, path: str = "", include: str = "", **_: Any) -> Tuple[bool, str]:
        try:
            base = self._resolve(path or ".")
        except (PermissionError, ValueError) as e:
            return False, str(e)
        found = scan_secrets(base, include)
        if not found:
            return True, "Подозрительных секретов не найдено."
        out = [f"Найдено подозрительных мест: {len(found)}"]
        for f in found[:120]:
            try:
                rel = str(Path(f.path).relative_to(self.workdir)).replace("\\", "/")
            except ValueError:
                rel = f.path
            out.append(f"{rel}:{f.line}: [{f.pattern}] {f.excerpt}")
            out.append(f"    совет: {f.advice}")
        return False, "\n".join(out)

    def t_read(self, path: str = "", offset: int = 0, limit: int = 0, **_: Any) -> Tuple[bool, str]:
        try:
            p = self._resolve(path)
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if not p.is_file():
            if p.is_dir():
                return False, f"{self._rel(p)} — это папка, используй list_dir."
            return False, f"Файл не найден: {self._rel(p)}"
        raw = p.read_bytes()
        if b"\x00" in raw[:8000]:
            return False, f"{self._rel(p)} — бинарный файл ({fmt_bytes(len(raw))})."
        text = raw.decode("utf-8", errors="replace")
        lines = text.splitlines()
        start = max(0, (int(offset) - 1) if offset else 0)
        end = start + int(limit) if limit else len(lines)
        chunk = lines[start:end]
        out = "\n".join(f"{start + i + 1:6d}| {ln}" for i, ln in enumerate(chunk))
        truncated = False
        if len(out) > MAX_READ_CHARS:
            out = out[:MAX_READ_CHARS]
            truncated = True
        footer = f"\n\n[{self._rel(p)}: строки {start + 1}-{start + len(chunk)} из {len(lines)}"
        if truncated or end < len(lines):
            footer += f"; прочитай дальше с offset={start + len(chunk) + 1}"
        footer += "]"
        return True, out + footer

    def t_write(self, path: str = "", content: str = "", **_: Any) -> Tuple[bool, str]:
        try:
            p = self._resolve(path)
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if p.is_dir():
            return False, f"{self._rel(p)} — это папка, а не файл."
        existed = p.exists()
        if existed and not p.is_file():
            return False, f"{self._rel(p)} — не обычный файл."
        preview = content if len(content) < 1500 else content[:1500] + "\n… (обрезано)"
        if not self._gate(f"{'перезаписать' if existed else 'создать'} {self._rel(p)}",
                          preview, True):
            return False, "Пользователь отклонил запись файла."
        try:
            if existed:
                old = p.read_text(encoding="utf-8", errors="replace")
                if old == content:
                    return True, f"{self._rel(p)} уже содержит эти данные — ничего не менял."
                self.journal.record("write_file", p, "edit")
            else:
                self.journal.record("write_file", p, "create")
            data = self._write_text_preserve(p, content)
        except OSError as e:
            return False, f"Не удалось записать {self._rel(p)}: {e}"
        self._mark_dirty(p)
        nlines = data.count("\n") + (0 if data.endswith("\n") else 1)
        return True, (f"{'Перезаписан' if existed else 'Создан'} {self._rel(p)} "
                      f"({nlines} строк, {fmt_bytes(len(data.encode()))}).")

    def t_edit(self, path: str = "", old_string: str = "", new_string: str = "",
               replace_all: bool = False, **_: Any) -> Tuple[bool, str]:
        try:
            p = self._resolve(path)
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if not p.is_file():
            return False, f"Файл не найден: {self._rel(p)}"
        if not old_string:
            return False, ("old_string пуст — для перезаписи всего файла используй write_file, "
                           "а old_string должен быть непустым фрагментом.")
        old_string = old_string.replace("\r\n", "\n")
        new_string = new_string.replace("\r\n", "\n")
        text = p.read_text(encoding="utf-8", errors="replace")
        crlf = "\r\n" in text
        if crlf:
            text = text.replace("\r\n", "\n")
        if old_string == new_string:
            return False, "old_string и new_string совпадают."
        cnt = text.count(old_string)
        if cnt == 0:
            hint = ""
            if old_string.strip() and text.count(old_string.strip()):
                hint = " (без отступов фрагмент есть — проверь пробелы/отступы)"
            elif old_string.replace("\r\n", "\n") in text.replace("\r\n", "\n"):
                hint = " (нашёл без учёта CRLF — попробуй применить патч через apply_patch)"
            return False, f"Фрагмент не найден в {self._rel(p)}.{hint}"
        if cnt > 1 and not replace_all:
            return False, (f"Фрагмент встречается {cnt} раз. Сделай old_string уникальнее "
                           "или поставь replace_all=true.")
        new_text = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
        if not self._gate(f"изменить {self._rel(p)}",
                          diff_preview(text, new_text, 60), True):
            return False, "Пользователь отклонил изменение."
        self.journal.record("edit_file", p, "edit")
        try:
            if crlf:
                # файл был в CRLF: вернуть переводы строк, иначе они смешаются с LF
                new_text = new_text.replace("\n", "\r\n")
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(new_text)
        except OSError as e:
            return False, f"Не удалось записать {self._rel(p)}: {e}"
        self._mark_dirty(p)
        added, removed = diff_stats(text, new_text.replace("\r\n", "\n"))
        self.notes.add("edit", f"{self._rel(p)}: +{added}/-{removed}", self._rel(p))
        return True, (f"Изменён {self._rel(p)} (замен: {cnt if replace_all else 1}, "
                      f"+{added}/-{removed} строк).")

    def t_patch(self, patch: str = "", **_: Any) -> Tuple[bool, str]:
        if self.readonly:
            raise PermissionError(
                "Режим «только чтение»: применение патча запрещено. "
                "Снять ограничение: /readonly off, /ask или /yes.")
        hunks = parse_patch(patch)
        if not hunks:
            return False, "Не удалось разобрать патч. Нужны строки --- a/file, +++ b/file и @@."
        # Сначала всё проверяем в памяти — патч атомарный: либо все файлы, либо ни один.
        prepared: List[Tuple[_FilePatch, Path, str, str]] = []
        results: List[str] = []
        for h in hunks:
            fpath = h.path
            try:
                p = self._resolve(fpath)
            except (PermissionError, ValueError) as e:
                return False, f"Патч не применён (ничего не изменено): {fpath}: {e}"
            if p.is_dir():
                return False, f"Патч не применён: {self._rel(p)} — папка."
            if h.is_new:
                old = ""
            else:
                if not p.is_file():
                    return False, f"Патч не применён: файл не найден — {self._rel(p)}"
                old = p.read_text(encoding="utf-8", errors="replace")
            new, msg = _apply_hunks(old, h.hunks, h.is_new)
            if new is None:
                return False, (f"Патч не применён (ничего не изменено): {self._rel(p)}: {msg}\n"
                               "Разбей патч на части или уточни контекст ханков.")
            prepared.append((h, p, old, new))
        if not prepared:
            return False, "В патче нет изменений."
        preview = "\n".join(f"  {self._rel(p)}: +{diff_stats(o, n)[0]}/-{diff_stats(o, n)[1]}"
                            for _, p, o, n in prepared)
        if not self._gate(f"применить патч ({len(prepared)} файл(ов))", preview, True):
            return False, "Пользователь отклонил применение патча."
        for h, p, old, new in prepared:
            existed = p.exists()
            try:
                self.journal.record("apply_patch", p, "edit" if existed else "create")
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "w", encoding="utf-8", newline="") as f:
                    f.write(new)
            except OSError as e:
                results.append(f"{self._rel(p)}: ОШИБКА записи: {e}")
                continue
            self._mark_dirty(p)
            added, removed = diff_stats(old, new)
            results.append(f"{self._rel(p)}: применено ({len(h.hunks)} ханков, +{added}/-{removed})")
            self.notes.add("patch", f"{self._rel(p)}: +{added}/-{removed}", self._rel(p))
        success = all("применено" in r for r in results)
        return success, "\n".join(results)

    def t_list(self, path: str = "", **_: Any) -> Tuple[bool, str]:
        try:
            p = self._resolve(path or ".")
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if not p.is_dir():
            return False, f"Не папка: {self._rel(p)}"
        items = []
        try:
            for e in sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
                if e.name in (".git", "node_modules", "__pycache__", ".venv", "venv", ".idea"):
                    items.append(f"  {e.name}/  (скрыто)")
                    continue
                if e.is_dir():
                    try:
                        n = len(list(e.iterdir()))
                    except Exception:
                        n = -1
                    items.append(f"  {e.name}/  ({n} файлов)" if n >= 0 else f"  {e.name}/")
                else:
                    items.append(f"  {e.name}  ({fmt_bytes(e.stat().st_size)})")
                if len(items) > 400:
                    items.append("  … (список обрезан)")
                    break
        except PermissionError as e:
            return False, f"Нет доступа: {e}"
        head = f"{self._rel(p)}:\n" if items else f"{self._rel(p)}: пусто"
        return True, head + "\n".join(items)

    def _walk_files(self, base: Path) -> List[Path]:
        skip = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".mypy_cache",
                ".pytest_cache", "dist", "build", ".next", "target", ".gradle"}
        files: List[Path] = []
        for root, dirs, fnames in os.walk(base):
            dirs[:] = [d for d in dirs if d not in skip]
            for fn in fnames:
                files.append(Path(root) / fn)
                if len(files) > 20000:
                    return files
        return files

    def t_glob(self, pattern: str = "**/*", path: str = "", **_: Any) -> Tuple[bool, str]:
        try:
            base = self._resolve(path or ".")
        except (PermissionError, ValueError) as e:
            return False, str(e)
        if not (pattern or "").strip():
            return False, "Пустой шаблон."
        if pattern.count("[") != pattern.count("]"):
            return False, f"Некорректный шаблон {pattern!r}: непарные скобки [ ]."
        if not base.is_dir():
            return False, f"Не папка: {self._rel(base)}"
        matches = sorted(base.glob(pattern), key=lambda p: str(p))[:500]
        files = [f"  {self._rel(m)}" for m in matches if m.is_file()]
        if not files:
            return True, f"По шаблону {pattern} ничего не найдено."
        return True, "\n".join(files) + (f"\n… всего найдено {len(matches)}" if len(matches) >= 500 else "")

    def t_grep(self, pattern: str = "", path: str = "", include: str = "", **_: Any) -> Tuple[bool, str]:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            return False, f"Некорректное регулярное выражение: {e}"
        if include:
            # fnmatch молча не матчит битые маски — предупреждаем явно
            if any(ch in include for ch in "[]") and not re.match(
                    r"^[\w.*?/-]*(\[[!^]?[^\]]*\][\w.*?/-]*)*$", include):
                return False, f"Некорректная маска include {include!r}."
        try:
            base = self._resolve(path or ".")
        except (PermissionError, ValueError) as e:
            return False, str(e)
        files = [base] if base.is_file() else self._walk_files(base)
        out: List[str] = []
        scanned = 0
        for f in files:
            if include and not _match_mask(f, include, base):
                continue
            scanned += 1
            if scanned > 5000:
                out.append("… (слишком много файлов, обрезано)")
                break
            try:
                if f.stat().st_size > 4_000_000:
                    continue
                with open(f, "r", encoding="utf-8", errors="strict") as fh:
                    for i, line in enumerate(fh, 1):
                        if rx.search(line):
                            out.append(f"{self._rel(f)}:{i}: {_clip(line.rstrip()[:300], 300)}")
                            if len(out) >= 400:
                                out.append("… (обрезка после 400 совпадений)")
                                return True, "\n".join(out)
            except (UnicodeDecodeError, OSError):
                continue
        return True, ("\n".join(out) if out else "Совпадений не найдено.")

    def t_shell(self, command: str = "", timeout: int = 0, **_: Any) -> Tuple[bool, str]:
        if not command.strip():
            return False, "Пустая команда."
        try:
            to = int(timeout) if timeout else SHELL_TIMEOUT
        except (TypeError, ValueError):
            to = SHELL_TIMEOUT
        to = max(5, min(to, 1800))
        if self.readonly:
            raise PermissionError(
                "Режим «только чтение» (--readonly): выполнение команд запрещено. "
                "Снять ограничение: /readonly off, /ask или /yes.")
        risks = check_dangerous(command)
        if risks:
            warn(f"Опасная команда: {'; '.join(risks)}")
            if not ask_yes_no("Всё равно выполнить?", False):
                return False, ("Команда отклонена как опасная: " + "; ".join(risks)
                               + ". Если это действительно нужно — выполните вручную.")
        if not self._gate("выполнить команду", command +
                          (f"\n\n⚠ риски: {'; '.join(risks)}" if risks else ""), True):
            return False, "Пользователь отклонил выполнение команды."
        self.on_event(f"shell: {command}")
        try:
            res = run_shell_command(command, self.workdir, to)
        except Exception as e:
            return False, f"Ошибка запуска: {e}"
        code, out = res
        if len(out) > MAX_TOOL_RESULT:
            half = MAX_TOOL_RESULT // 2
            out = out[:half] + "\n… [вывод обрезан] …\n" + out[-half:]
        return code == 0, f"exit code: {code}\n{out.strip() if out.strip() else '(пустой вывод)'}"

    def t_web(self, url: str = "", **_: Any) -> Tuple[bool, str]:
        if not re.match(r"^https?://", url or ""):
            return False, "Нужен http(s) URL."
        try:
            raw = _Net.request(url, headers={"User-Agent": USER_AGENT, **hf_headers()}, timeout=60)
            with raw as r:
                ctype = r.headers.get("Content-Type", "")
                enc = r.headers.get_content_charset() or "utf-8"
                data = r.read(3_000_000)
        except Exception as e:
            return False, f"Не удалось скачать {url}: {e}"
        try:
            text = data.decode(enc, errors="replace")
        except LookupError:
            # неизвестное имя кодировки в заголовке — пробуем cp1251, затем utf-8
            try:
                text = data.decode("cp1251")
            except Exception:
                text = data.decode("utf-8", errors="replace")
        if "html" in ctype.lower() or text.lstrip().startswith("<"):
            text = html_to_text(text)
        if len(text) > 60_000:
            text = text[:60_000] + "\n… [обрезано]"
        return True, text

    def t_todo(self, todos: Any = None, **_: Any) -> Tuple[bool, str]:
        if not isinstance(todos, list):
            return False, "todos должен быть массивом объектов {content, status}."
        clean = []
        for t in todos:
            if isinstance(t, dict):
                content = str(t.get("content") or t.get("task") or "").strip()
                status = str(t.get("status") or "pending").strip()
                if content:
                    clean.append({"content": content, "status": status})
            elif isinstance(t, str):
                clean.append({"content": t, "status": "pending"})
        self.todos = clean
        self.on_event("__todos__")
        return True, "Список задач обновлён."


# --------------------------------------------------------------------------- #
#                              РАЗБОР ПАТЧА (unified diff)
# --------------------------------------------------------------------------- #


@dataclass
class _Hunk:
    old_start: int
    old_len: int
    new_start: int
    new_len: int
    lines: List[Tuple[str, str]]


@dataclass
class _FilePatch:
    path: str
    is_new: bool
    hunks: List[_Hunk]
    old_lines: str = ""
    new_lines: str = ""


def _strip_diff_prefix(p: str) -> Tuple[str, bool]:
    p = p.strip().split("\t")[0]
    is_new = p.startswith("/dev/null")
    if p in ("/dev/null", ""):
        return "", is_new
    if p.startswith("a/") or p.startswith("b/"):
        p = p[2:]
    return p.strip(), is_new


def parse_patch(patch: str) -> List[_FilePatch]:
    lines = patch.replace("\r\n", "\n").split("\n")
    files: List[_FilePatch] = []
    cur: Optional[_FilePatch] = None
    cur_h: Optional[_Hunk] = None
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            old_p, _ = _strip_diff_prefix(ln[4:])
            new_p, _ = _strip_diff_prefix(lines[i + 1][4:])
            path = new_p or old_p
            cur = _FilePatch(path=path, is_new=(not old_p), hunks=[])
            files.append(cur)
            cur_h = None
            i += 2
            continue
        m = re.match(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@", ln)
        if m and cur is not None:
            os_, ol, ns, nl = (int(m.group(1)), int(m.group(2) or 1),
                               int(m.group(3)), int(m.group(4) or 1))
            cur_h = _Hunk(os_, ol, ns, nl, [])
            cur.hunks.append(cur_h)
            i += 1
            continue
        if cur_h is not None:
            if ln.startswith("\\\\"):
                i += 1
                continue
            if ln.startswith("+"):
                cur_h.lines.append(("+", ln[1:]))
            elif ln.startswith("-"):
                cur_h.lines.append(("-", ln[1:]))
            elif ln.startswith(" ") or ln == "":
                cur_h.lines.append((" ", ln[1:] if ln else ""))
            elif not ln.startswith(("diff ", "index ")):
                cur_h = None
        i += 1
    return [f for f in files if f.path and f.hunks]


def _apply_hunks(text: str, hunks: List[_Hunk], is_new: bool = False) -> Tuple[Optional[str], str]:
    if is_new and text == "":
        out_lines: List[str] = []
        for h in hunks:
            out_lines.extend(t for op, t in h.lines if op in (" ", "+"))
        return "\n".join(out_lines), "ok"
    src = text.split("\n") if text != "" else []
    out: List[str] = []
    cursor = 0
    for h in hunks:
        old = [t for op, t in h.lines if op in (" ", "-")]
        new = [t for op, t in h.lines if op in (" ", "+")]
        guess = max(0, h.old_start - 1)
        idx = _find_seq(src, old, guess, cursor)
        if idx < 0:
            # допускаем неверный номер строки — ищем по всему файлу
            idx = _find_seq(src, old, cursor, cursor)
        if idx < 0:
            return None, f"контекст не найден (около строки {h.old_start})"
        if idx < cursor:
            idx = cursor
        out.extend(src[cursor:idx])
        out.extend(new)
        cursor = idx + len(old)
    out.extend(src[cursor:])
    return "\n".join(out), "ok"


def _find_seq(src: List[str], seq: List[str], guess: int, lo: int) -> int:
    if not seq:
        return max(lo, min(guess, len(src)))
    def norm(s: str) -> str:
        return s.rstrip()
    want = [norm(s) for s in seq]
    n = len(seq)
    order = [guess]
    for d in range(1, len(src) + 1):
        if guess - d >= lo:
            order.append(guess - d)
        if guess + d + n <= len(src):
            order.append(guess + d)
        if d > 2000:
            break
    for start in order:
        if start < lo or start + n > len(src):
            continue
        if all(norm(src[start + k]) == want[k] for k in range(n)):
            return start
    return -1


def _match_mask(f: Path, include: str, base: Path) -> bool:
    """Маска файлов для grep: «*.py», «**/*.py», «src/**/*.py» — по полному и по локальному пути."""
    pat = include.replace("\\", "/").strip()
    if not pat:
        return True
    name = f.name
    candidates = [str(f).replace("\\", "/"), name]
    try:
        candidates.append(str(f.relative_to(base)).replace("\\", "/"))
    except ValueError:
        pass
    if "/" not in pat:
        return fnmatch.fnmatch(name.lower(), pat.lower())
    fpat = fnmatch.translate(pat.lower())
    rx = re.compile(fpat)
    for cand in candidates:
        c = cand.lower()
        if rx.match(c) or rx.match("./" + c) or any(
                rx.match(part) for part in (c, c.split("/", 1)[-1])):
            return True
    # последний шанс: совпадение по суффиксу пути
    suffix = pat.split("/", 1)[-1] if "**" not in pat else pat
    return fnmatch.fnmatch(name.lower(), suffix.lower())


def html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>", "\n", html)
    html = re.sub(r"(?i)</(p|div|li|tr|h[1-6]|section|article|pre)>", "\n", html)
    html = re.sub(r"<[^>]+>", " ", html)
    import html as _html
    text = _html.unescape(html)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


# --------------------------------------------------------------------------- #
#                                  ОБОЛОЧКА
# --------------------------------------------------------------------------- #


def shell_argv(cmd: str) -> List[str]:
    if IS_WINDOWS:
        for cand in ("pwsh", "powershell", "cmd"):
            if shutil.which(cand):
                if cand == "cmd":
                    return ["cmd", "/c", cmd]
                return [cand, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", cmd]
        return ["cmd", "/c", cmd]
    return [os.environ.get("SHELL") or "/bin/sh", "-lc", cmd]


def run_shell_command(cmd: str, cwd: Path, timeout: int = SHELL_TIMEOUT) -> Tuple[int, str]:
    p = subprocess.Popen(shell_argv(cmd), cwd=str(cwd), stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        out, _ = p.communicate(timeout=timeout)
        code = p.returncode
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
        code = -9
        out = (out or b"") + f"\n[таймаут {timeout} с — процесс убит]".encode()
    return code, (out or b"").decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- #
#                          РАЗБОР ВЫЗОВОВ ИНСТРУМЕНТОВ
# --------------------------------------------------------------------------- #

TOOL_CALL_RE = re.compile(r"<tool_call>(.*?)</tool_call>", re.S | re.I)
TOOL_CALL_OPEN_RE = re.compile(r"<tool_call>(.*)$", re.S | re.I)


@dataclass
class ParsedCall:
    name: str
    args: Dict[str, Any]
    error: str = ""


def _parse_tool_args(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return {}
        try:
            v = json.loads(s)
            if isinstance(v, dict):
                return v
        except json.JSONDecodeError:
            pass
        # пытаемся вытащить JSON-объект из текста
        m = re.search(r"\{.*\}", s, re.S)
        if m:
            try:
                v = json.loads(m.group(0))
                if isinstance(v, dict):
                    return v
            except json.JSONDecodeError:
                pass
        raise ValueError("аргументы не являются JSON-объектом")
    raise ValueError(f"неподдерживаемый тип аргументов {type(raw).__name__}")


def _lenient_json(text: str) -> Any:
    """JSON, как его пишут локальные модели: одинарные кавычки, висячие запятые, мусор.

    Возвращает dict/list или None. Никогда не бросает исключений.
    """
    s = (text or "").strip()
    if not s:
        return None
    # срезаем возможные ```json … ``` обёртки
    if s.startswith("```"):
        s = re.sub(r"^```(?:json|tool_call|xml)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s).strip()
    candidates: List[str] = [s]
    m = re.search(r"[\{\[].*[\}\]]", s, re.S)
    if m:
        candidates.append(m.group(0))
    for cand in candidates:
        for attempt in (cand,
                        re.sub(r",\s*([}\]])", r"\1", cand),      # висячие запятые
                        cand.replace("'", '"'),                       # одинарные кавычки
                        re.sub(r",\s*([}\]])", r"\1", cand.replace("'", '"'))):
            try:
                val = json.loads(attempt)
                if isinstance(val, (dict, list)):
                    return val
            except json.JSONDecodeError:
                continue
    # крайний случай: питоновский литерал (None/True/False → null/true/false)
    for cand in candidates:
        py = re.sub(r"\bnull\b", "None", cand)
        py = re.sub(r"\btrue\b", "True", py, flags=re.I)
        py = re.sub(r"\bfalse\b", "False", py, flags=re.I)
        try:
            val = ast.literal_eval(py)
            if isinstance(val, (dict, list)):
                return val
        except (ValueError, SyntaxError):
            continue
    return None


def parse_tool_calls(text: str, valid_names: Sequence[str]) -> Tuple[str, List[ParsedCall]]:
    calls: List[ParsedCall] = []
    valid = set(valid_names)

    for m in TOOL_CALL_RE.finditer(text):
        body = m.group(1).strip()
        if not body:
            continue
        obj: Any = None
        try:
            obj = json.loads(body)
        except json.JSONDecodeError:
            obj = _lenient_json(body)
        if obj is None:
            calls.append(ParsedCall("", {}, f"Не разобрал JSON: {_clip(body, 300)}"))
            continue
        items = obj if isinstance(obj, list) else [obj]
        for it in items:
            if not isinstance(it, dict):
                calls.append(ParsedCall("", {}, "Элемент вызова не объект."))
                continue
            name = str(it.get("name") or it.get("tool") or it.get("tool_name") or "").strip()
            raw_args = (it.get("arguments") if "arguments" in it
                        else it.get("parameters", it.get("args", it.get("input", {}))))
            try:
                args = _parse_tool_args(raw_args)
            except ValueError as e:
                calls.append(ParsedCall(name, {}, f"Аргументы: {e}"))
                continue
            calls.append(ParsedCall(name, args))
    clean = TOOL_CALL_RE.sub("", text).strip()

    # вызов без закрывающего тега <tool_call> (частая проблема локальных моделей)
    if not calls:
        m = TOOL_CALL_OPEN_RE.search(text)
        if m:
            body = m.group(1)
            calls, end_rel = _recover_open_call(body, valid)
            if end_rel >= 0:
                clean = (text[:m.start()] + body[end_rel:]).strip()
        if not calls:
            m = re.search(r"```(?:json|tool_call|xml)?\s*(\{\s*[\"']?(?:name|tool)[\"']?\s*:.*?)\s*```",
                          text, re.S)
            if m:
                obj = _lenient_json(m.group(1).strip())
                if isinstance(obj, dict) and (obj.get("name") or obj.get("tool")):
                    name = str(obj.get("name") or obj.get("tool"))
                    args_raw = (obj.get("arguments") if "arguments" in obj
                                else obj.get("parameters", obj.get("args", {})))
                    try:
                        calls.append(ParsedCall(name, _parse_tool_args(args_raw)))
                        clean = (text[:m.start()] + text[m.end():]).strip()
                    except ValueError as e:
                        calls.append(ParsedCall(name, {}, f"Аргументы: {e}"))
    for c in calls:
        if not c.error and c.name not in valid:
            c.error = (f"Неизвестный инструмент '{c.name}'. Доступны: {', '.join(sorted(valid))}.")
    return clean, calls


def _recover_open_call(body: str, valid: Sequence[str]) -> Tuple[List[ParsedCall], int]:
    """Ищет в тексте после <tool_call> JSON-объекты и возвращает (вызовы, смещение конца)."""
    calls: List[ParsedCall] = []
    dec = json.JSONDecoder()
    pos = body.find("{")
    if pos < 0:
        return calls, -1
    first_start = pos
    while pos < len(body):
        while pos < len(body) and body[pos] not in "{[":
            pos += 1
        if pos >= len(body):
            break
        try:
            obj, end = dec.raw_decode(body, pos)
        except json.JSONDecodeError:
            break
        if isinstance(obj, dict) and (obj.get("name") or obj.get("tool")):
            name = str(obj.get("name") or obj.get("tool"))
            raw_args = (obj.get("arguments") if "arguments" in obj
                        else obj.get("parameters", obj.get("args", {})))
            try:
                calls.append(ParsedCall(name, _parse_tool_args(raw_args)))
            except ValueError as e:
                calls.append(ParsedCall(name, {}, f"Аргументы: {e}"))
        else:
            break
        pos = end
        nxt = body.find("{", pos)
        if nxt < 0:
            break
        if body[pos:nxt].strip() not in ("", ","):
            break
        pos = nxt
    if not calls:
        return calls, -1
    # конец JSON-объектов относительно НАЧАЛА body (а не first_start) — иначе
    # текст после вызова терялся бы при вырезании
    return calls, pos


# --------------------------------------------------------------------------- #
#                                 ЧАТ / UI
# --------------------------------------------------------------------------- #


class StreamPrinter:
    """Печатает поток токенов; блоки <tool_call> показываются цветом вживую."""

    OPEN = "<tool_call>"
    CLOSE = "</tool_call>"

    def __init__(self) -> None:
        self.buf = ""
        self.capturing = False
        self.raw: List[str] = []
        self.tty = _live_terminal()
        self.started = False

    def feed(self, token: str) -> None:
        self.raw.append(token)
        self.buf += token
        while True:
            low = self.buf.lower()
            if not self.capturing:
                pos = low.find(self.OPEN)
                if pos >= 0:
                    self._emit(self.buf[:pos])
                    self.buf = self.buf[pos + len(self.OPEN):]
                    self.capturing = True
                    self._newline()
                    sys.stdout.write(f"{C.MAGENTA}⏵ ")
                    sys.stdout.flush()
                    continue
                # придерживаем хвост, который может оказаться началом тега
                hold = 0
                for k in range(min(len(self.buf), len(self.OPEN) - 1), 0, -1):
                    if self.OPEN[:k] == low[-k:]:
                        hold = k
                        break
                if hold:
                    if len(self.buf) > hold:
                        self._emit(self.buf[:-hold])
                        self.buf = self.buf[-hold:]
                else:
                    self._emit(self.buf)
                    self.buf = ""
                return
            pos = low.find(self.CLOSE)
            if pos >= 0:
                self._emit_body(self.buf[:pos])
                self.buf = self.buf[pos + len(self.CLOSE):]
                self.capturing = False
                self._newline()
                continue
            safe = max(0, len(self.buf) - (len(self.CLOSE) - 2))
            if safe:
                self._emit_body(self.buf[:safe])
                self.buf = self.buf[safe:]
            return

    def _newline(self) -> None:
        sys.stdout.write(C.RESET + "\n" if self.tty else "\n")
        sys.stdout.flush()

    def _emit(self, s: str) -> None:
        if s:
            self.started = True
            sys.stdout.write(s)
            sys.stdout.flush()

    def _emit_body(self, s: str) -> None:
        if not s:
            return
        s = s.replace("\n", " ")
        if self.tty:
            sys.stdout.write(f"{C.MAGENTA}{s}{C.RESET}")
        else:
            sys.stdout.write(_clip(s, 200))
        sys.stdout.flush()

    def finish(self) -> str:
        if self.buf:
            if self.capturing:
                self._emit_body(self.buf)
            else:
                self._emit(self.buf)
        self.buf = ""
        if self.capturing:
            self._newline()
        elif self.started:
            sys.stdout.write(C.RESET + "\n" if self.tty else "\n")
            sys.stdout.flush()
        else:
            if self.tty:
                sys.stdout.write(C.RESET)
        return "".join(self.raw)


HELP_TEXT = f"""
{C.BOLD}Команды:{C.RESET}
  {C.CYAN}/help{C.RESET}             эта справка
  {C.CYAN}/tools{C.RESET}            список инструментов агента
  {C.CYAN}/undo{C.RESET}             откатить последнюю группу правок файлов
  {C.CYAN}/diff [файл]{C.RESET}      показать изменения (git или относительно /undo)
  {C.CYAN}/history{C.RESET}          сообщения и токены в контексте
  {C.CYAN}/files{C.RESET}            файлы в рабочей папке
  {C.CYAN}/scan{C.RESET}             анализ проекта: тип, размер, тесты, CI
  {C.CYAN}/search <запрос>{C.RESET}  умный поиск по коду с рейтингом
  {C.CYAN}/secrets{C.RESET}          поиск утечек ключей и паролей
  {C.CYAN}/git [аргументы]{C.RESET}  состояние репозитория / git-команда
  {C.CYAN}/test{C.RESET}             запустить тесты проекта
  {C.CYAN}/deps [install]{C.RESET}   зависимости: проверка / установка недостающих
  {C.CYAN}/stat{C.RESET}             статистика кода: строки, файлы, расширения
  {C.CYAN}/health{C.RESET}           полный отчёт: профиль, git, тесты, секреты
  {C.CYAN}/improve [фокус]{C.RESET}  режим улучшения: агент сам анализирует и улучшает проект
  {C.CYAN}/export [файл]{C.RESET}    выгрузить диалог в Markdown
  {C.CYAN}/template <имя> [папка]{C.RESET}  шаблон проекта (python-cli, web-static, …)
  {C.CYAN}/cwd <путь>{C.RESET}       сменить рабочую папку агента
  {C.CYAN}/fix [путь|--check]{C.RESET}  авто-исправление оформления (хвостовые пробелы, CRLF, табы)
  {C.CYAN}/review [staged|путь]{C.RESET}  статическое ревью изменений (print, TODO, секреты, eval…)
  {C.CYAN}/modes [lint|tests|review on|off]{C.RESET}  умные режимы после правок
  {C.CYAN}/yes{C.RESET} | {C.CYAN}/ask{C.RESET}    разрешать правки/команды без вопросов / с вопросами
  {C.CYAN}/readonly [off]{C.RESET}  режим «только чтение»: запрет любых правок
{C.BOLD}Память и сессии:{C.RESET}
  {C.CYAN}/memory [факт]{C.RESET}    показать память или запомнить факт
  {C.CYAN}/notes [фильтр]{C.RESET}   журнал находок агента по проекту
  {C.CYAN}/rules [init]{C.RESET}     правила проекта (AGENTS.md) — агент их соблюдает
  {C.CYAN}/save [имя]{C.RESET}       сохранить сессию
  {C.CYAN}/sessions{C.RESET}         список сохранённых сессий
  {C.CYAN}/resume <id>{C.RESET}      продолжить сессию
{C.BOLD}Настройки:{C.RESET}
  {C.CYAN}/profile save|load|delete <имя>{C.RESET}   профили параметров модели
  {C.CYAN}/profiles{C.RESET}         список профилей
  {C.CYAN}/server{C.RESET}           адрес API llama-server, лог
  {C.CYAN}/stats{C.RESET}            статистика последнего ответа
  {C.CYAN}/new{C.RESET}              начать новый диалог (контекст очищается)
  {C.CYAN}/clear{C.RESET}            очистить экран
  {C.CYAN}/mascot{C.RESET}           показать {MASCOT_NAME} и его анимации
  {C.CYAN}/exit{C.RESET} | {C.CYAN}/quit{C.RESET}    выход
Multi-line ввод: заканчивайте строку символом {C.BOLD}\\{C.RESET} или пишите в тройных кавычках.
Приглашение: {C.BOLD}>{C.RESET} обычный ввод, {C.BOLD}!{C.RESET} — выполнить shell-команду вручную.
"""


class ChatSession:
    def __init__(self, client: ChatClient, tools: AgentTools, cfg: Dict[str, Any],
                 server: ServerProcess, model_path: Path) -> None:
        self.client = client
        self.tools = tools
        self.cfg = cfg
        self.server = server
        self.model_path = model_path
        self.messages: List[Dict[str, Any]] = []
        self.last_stats: Dict[str, Any] = {}
        self._trimmed_notice = False
        self._session_id = new_session_id()
        self._sys_prompt = self._build_system_prompt()
        self.tools.new_turn()

    # ------------------------------------------------------------- промпт -- #
    def _home(self) -> Path:
        return Path(self.cfg.get("_home") or self.tools.home or self.tools.workdir)

    def _build_system_prompt(self) -> str:
        names = ", ".join(t.name for t in self.tools.tools.values())
        env = (f"\nТекущая рабочая папка: {self.tools.workdir}\n"
               f"Платформа: {platform.system()} {platform.machine()}, оболочка: "
               f"{'PowerShell' if IS_WINDOWS else os.environ.get('SHELL', '/bin/sh')}\n"
               f"Режим разрешений: {self.tools._write_policy()} (правки файлов и команды "
               f"оболочки {'подтверждаются пользователем' if self.tools.approve else 'выполняются сразу'}).")
        if self.tools.sandbox:
            env += "\nПесочница: разрешены только пути внутри рабочей папки."
        if self.tools.readonly:
            env += ("\nРежим только-чтения: правки и команды запрещены — предлагай изменения "
                    "текстом, а не инструментами записи.")
        smart = [n for n, on in (("авто-lint", self.tools.auto_lint),
                                 ("авто-тесты", self.tools.auto_tests),
                                 ("ревью diff", self.tools.review_diff)) if on]
        if smart:
            env += ("\nУмные режимы после правок: " + ", ".join(smart)
                    + ". Не удивляйся автоматическим отчётам в истории.")
        base = SYSTEM_PROMPT.replace("{tools}", names) + env
        # память проекта — то, что пользователь просил помнить всегда
        mem = parse_memory_bullets(read_memory({"home": self._home()}))
        if mem:
            base += ("\n\n# Память проекта (факты от пользователя, учитывай их)\n"
                     + "\n".join(f"- {m}" for m in mem[-40:]))
        # правила проекта/пользователя
        rules = load_rules({"home": self._home()}, self.tools.workdir)
        if rules:
            base += "\n\n# Правила, которым нужно следовать\n" + rules
        # свежие заметки агента о проекте
        if self.tools.notes:
            recent = self.tools.notes.recent(8)
            if recent:
                base += ("\n\n# Недавние находки (журнал этого проекта)\n"
                         + "\n".join(f"- [{n.kind}] {n.text}" for n in recent))
        return base

    def refresh_prompt(self) -> None:
        try:
            self._sys_prompt = self._build_system_prompt()
        except Exception:
            pass

    # ------------------------------------------------------------------ UI #
    def _ask_approval(self, desc: str, body: str) -> bool:
        """Спрашивает разрешение: y — да, a — да и больше не спрашивать, n — нет."""
        lines = (body or "").splitlines()
        print()
        print(f"{C.BYELLOW}┌─ требуется разрешение ─────────────────────────────{C.RESET}")
        print(f"{C.BYELLOW}│{C.RESET} {C.BOLD}{desc}{C.RESET}")
        for ln in lines[:30]:
            color = C.BGREEN if ln.startswith("+") else (C.BRED if ln.startswith("-") else "")
            print(f"{C.BYELLOW}│{C.RESET} {color}{_clip(ln, 160)}{C.RESET}")
        if len(lines) > 30:
            print(f"{C.BYELLOW}│{C.RESET} {C.GREY}… ещё {len(lines) - 30} строк{C.RESET}")
        print(f"{C.BYELLOW}└────────────────────────────────────────────────────{C.RESET}")
        while True:
            try:
                ans = input(f"{C.BGREEN}y{C.RESET}es / {C.BOLD}a{C.RESET}ll / "
                            f"{C.BRED}n{C.RESET}o  [y]› ").strip().lower()
            except EOFError:
                return False
            except KeyboardInterrupt:
                print()
                return False
            if ans in ("a", "all", "always", "в", "всё", "все"):
                self.tools.approve = False
                note("Дальше правки и команды выполняются без подтверждений.")
                self.refresh_prompt()
                return True
            if ans in ("", "y", "yes", "д", "да", "1"):
                return True
            if ans in ("n", "no", "н", "нет", "0"):
                return False

    def _todos_event(self) -> None:
        if not self.tools.todos:
            return
        icons = {"completed": f"{C.BGREEN}✔{C.RESET}", "in_progress": f"{C.BYELLOW}▶{C.RESET}",
                 "pending": f"{C.GREY}○{C.RESET}"}
        print(f"{C.BOLD}  задачи:{C.RESET}")
        for t in self.tools.todos:
            st = t.get("status", "pending")
            print(f"    {icons.get(st, '•')} {t['content']}")

    def _run_call(self, call: ParsedCall) -> Tuple[bool, str]:
        if call.error:
            return False, "Ошибка вызова: " + call.error
        tool = self.tools.tools.get(call.name)
        if not tool:
            return False, (f"Неизвестный инструмент: {call.name}. "
                           f"Доступны: {', '.join(sorted(self.tools.tools))}.")
        try:
            return tool.run(**call.args)
        except TypeError as e:
            return False, f"Неверные аргументы для {call.name}: {e}"
        except (PermissionError, ValueError) as e:
            return False, str(e)
        except Exception as e:  # noqa: BLE001 — инструмент не должен ронять агент
            return False, f"{type(e).__name__}: {e}"

    # --------------------------------------------------------------- ходы #
    def send(self, user_text: str) -> None:
        try:
            self._send_loop(user_text)
        finally:
            self.tools.journal.flush()
            self._autosave("после хода")

    def _stream_once(self, payload: List[Dict[str, Any]]) -> Tuple[str, Dict[str, Any]]:
        printer = StreamPrinter()
        extra: Dict[str, Any] = {}
        with MascotAnim("модель думает") as spin:
            first = {"done": False}

            def on_token(tok: str) -> None:
                if not first["done"]:
                    first["done"] = True
                    spin.stop()
                    if _live_terminal():
                        sys.stdout.write(f"{C.BMAGENTA}{Mascot.line('think')}{C.RESET} ")
                        sys.stdout.flush()
                printer.feed(tok)

            try:
                text, extra, _ = self.client.stream(payload, on_token)
            except KeyboardInterrupt:
                self.client.cancel()
                raise
            except RuntimeError as e:
                printer.finish()
                raise
        text = printer.finish()
        return text, extra

    def _send_loop(self, user_text: str) -> None:
        self.tools.new_turn()
        self.messages.append({"role": "user", "content": user_text})
        self._trim_history()
        step = 0
        retries = 0
        max_steps = int(self.cfg.get("max_steps") or 0) or MAX_AGENT_STEPS
        while True:
            step += 1
            if step > max_steps:
                warn(f"Достигнут лимит {max_steps} шагов агента. /new — начать заново "
                     f"или увеличьте max_steps в config.json.")
                return
            payload = [{"role": "system", "content": self._sys_prompt}] + self.messages
            try:
                text, extra = self._stream_once(payload)
            except KeyboardInterrupt:
                print()
                warn("Прервано пользователем.")
                self.messages.append({"role": "assistant", "content": "(ответ прерван)"})
                return
            except RuntimeError as e:
                # авто-повтор при переполнении контекста: обрезаем и пробуем ещё раз
                if ("контекст" in str(e).lower() or "context" in str(e).lower()
                        or " 400" in str(e)) and retries < 2 and len(self.messages) > 4:
                    retries += 1
                    self.messages = self.messages[-(len(self.messages) // 2):]
                    while self.messages and self.messages[0].get("role") in ("tool", "assistant"):
                        self.messages.pop(0)
                    warn(f"Контекст переполнен — сокращаю историю до {len(self.messages)} "
                         f"сообщений и повторяю ({retries}/2).")
                    continue
                err(str(e))
                self._maybe_recover(e)
                return
            retries = 0
            try:
                self.last_stats = {
                    "prompt_tokens": extra.get("prompt_tokens"),
                    "completion_tokens": extra.get("completion_tokens"),
                    "tok_per_s": extra.get("tok_per_s"),
                    "first_token_ts": extra.get("first_token_ts"),
                    "steps": step,
                }
            except Exception:
                self.last_stats = {"steps": step}
            clean, calls = parse_tool_calls(text, list(self.tools.tools.keys()))
            if not calls:
                self.messages.append({"role": "assistant", "content": clean if clean else text})
                self._trim_history()
                Mascot.say("готово", "happy")
                return
            # историю пополняем «как есть»: модель должна видеть свои вызовы
            self.messages.append({"role": "assistant",
                                  "content": text if text.strip() else "(вызов инструментов)"})
            tools_before = list(self.tools.dirty_files)
            for call in calls:
                label = call.name or "?"
                args_brief = self._brief_args(call)
                face = "error" if call.error else "works"
                print(f"{C.MAGENTA}{Mascot.line(face)} ⏺ {label}{C.RESET} "
                      f"{C.GREY}{args_brief}{C.RESET}" if _live_terminal()
                      else f"{C.MAGENTA}⏺ {label}{C.RESET} {C.GREY}{args_brief}{C.RESET}")
                t0 = time.time()
                self.tools.on_event = (lambda m: self._todos_event()
                                       if m == "__todos__" else None)
                try:
                    with MascotAnim(f"лапы делают {label}", working=True):
                        success, result = self._run_call(call)
                except KeyboardInterrupt:
                    print()
                    warn("Прервано во время выполнения инструмента.")
                    return
                dt = time.time() - t0
                self._print_result(success, result, dt)
                self.messages.append({
                    "role": "tool",
                    "name": label,
                    "content": f"[{label}: {'OK' if success else 'ОШИБКА'}, {dt:.2f}с]\n{result}",
                })
            # умные режимы: проверяем только файлы, изменённые в этом ответе
            changed = [f for f in self.tools.dirty_files if f not in tools_before]
            report = self._auto_checks(changed)
            if report:
                self.messages.append({"role": "tool", "name": "auto_check", "content": report})
            self._trim_history()


    @staticmethod
    def _brief_args(call: ParsedCall) -> str:
        a = call.args or {}
        for k in ("command", "path", "url", "pattern"):
            if k in a:
                v = str(a[k])
                extra = f" «{a.get('old_string', '')[:60]}…»" if k == "path" and "old_string" in a else ""
                return _clip(v, 120) + extra
        return _clip(json.dumps(a, ensure_ascii=False), 100) if a else ""

    @staticmethod
    def _print_result(success: bool, result: str, dt: float) -> None:
        lines = (result or "").splitlines()
        max_lines = 12 if _live_terminal() else 60
        if success:
            face = "happy"
            tag = f"{C.BGREEN}✔{C.RESET}"
        else:
            face = "error"
            tag = f"{C.BRED}✖{C.RESET}"
        mascot = f"{C.BMAGENTA}{Mascot.line(face)}{C.RESET} " if _live_terminal() else ""
        print(f"  {mascot}{tag} {C.GREY}{dt:.2f}s{C.RESET}")
        for ln in lines[:max_lines]:
            print(f"  {C.GREY}│ {_clip(ln, 160)}{C.RESET}")
        if len(lines) > max_lines:
            print(f"  {C.GREY}│ … ещё {len(lines) - max_lines} строк{C.RESET}")

    def _auto_checks(self, changed: List[Path]) -> str:
        """Авто-lint / авто-тесты / ревью изменений после правок агента."""
        parts: List[str] = []
        if changed:
            rels = ", ".join(self.tools._rel(p) for p in changed[:12])
            if self.tools.auto_lint:
                bad: List[str] = []
                for p in changed[:40]:
                    if p.suffix.lower() == ".py":
                        try:
                            compile(p.read_text(encoding="utf-8", errors="replace"), str(p), "exec")
                        except SyntaxError as e:
                            bad.append(f"{self.tools._rel(p)}:{e.lineno}: {e.msg}")
                    elif p.suffix.lower() == ".json":
                        try:
                            json.loads(p.read_text(encoding="utf-8", errors="replace"))
                        except json.JSONDecodeError as e:
                            bad.append(f"{self.tools._rel(p)}:{e.lineno}: {e.msg}")
                head = f"[auto-lint: {'проблемы' if bad else 'OK'}] изменено: {rels}"
                parts.append(head + ("\n" + "\n".join(bad[:20]) if bad else ""))
                print(f"  {C.GREY}auto-lint: {'✖ ' + str(len(bad)) + ' проблем' if bad else '✔ чисто'}{C.RESET}")
            if self.tools.auto_tests:
                res = run_tests(self.tools.workdir, "", 300)
                if res.runner:
                    state = "OK" if res.ok else f"ПРОВАЛ (exit {res.code})"
                    parts.append(f"[auto-tests: {res.runner} {state}, {res.duration:.1f} с]\n"
                                 + _clip(res.output or "", 4000))
                    print(f"  {C.GREY}auto-tests: {res.runner} {'✔' if res.ok else '✖'} "
                          f"({res.duration:.1f} с){C.RESET}")
            if self.tools.review_diff:
                try:
                    diff_text = git_diff(self.tools.workdir) if git_available(self.tools.workdir) else ""
                except Exception:
                    diff_text = ""
                findings = review_diff(diff_text, 30) if diff_text else []
                if findings:
                    parts.append("[review: замечания]\n" + "\n".join(findings[:30]))
                    print(f"  {C.GREY}ревью: {len(findings)} замечаний{C.RESET}")
                elif diff_text:
                    print(f"  {C.GREY}ревью: замечаний нет{C.RESET}")
        return "\n\n".join(parts)

    def _maybe_recover(self, e: Exception) -> None:
        msg = str(e).lower()
        if "контекст" in msg or "context" in msg or " 400" in msg or "http 400" in msg:
            warn("Похоже, контекст модели переполнен: /new — новый диалог, "
                 "или запустите с большим --ctx.")

    def _trim_history(self) -> None:
        changed = False
        if len(self.messages) > MAX_HISTORY_MESSAGES:
            cut = len(self.messages) - MAX_HISTORY_MESSAGES
            # не начинаем историю с tool — он относится к предыдущему assistant
            while cut < len(self.messages) and self.messages[cut].get("role") in ("tool", "assistant"):
                cut += 1
            self.messages = self.messages[cut:]
            changed = True
        # второй ограничитель — бюджет токенов (если контекст задан)
        budget = int(self.cfg.get("ctx") or 0)
        if budget > 0:
            reserve = 512 + estimate_tokens(self._sys_prompt)
            fit, dropped = fit_messages(self.messages, max(256, budget - reserve))
            if dropped:
                self.messages = fit
                changed = True
        if changed and not self._trimmed_notice:
            self._trimmed_notice = True
            note(f"Контекст сокращён до последних {len(self.messages)} сообщений "
                 f"(/new — начать новый диалог).")

    # --------------------------------------------------------- slash-команды #
    def _cmd_help(self) -> None:
        Mascot.draw_help()
        print(HELP_TEXT)

    def _cmd_tools(self) -> None:
        print(f"{C.BOLD}Инструменты агента ({len(self.tools.tools)}):{C.RESET}")
        for t in self.tools.tools.values():
            mark = f"{C.BYELLOW}(пишет){C.RESET}" if t.write else ""
            print(f"  {C.MAGENTA}{t.name:<13}{C.RESET} {mark} {t.description}")

    def _cmd_undo(self) -> None:
        self.tools.journal.flush()
        n = self.tools.journal.undo_last()
        if n:
            ok(f"Откачено изменений: {n}")
        else:
            note("Нечего откатывать.")

    def _cmd_history(self) -> None:
        roles: Dict[str, int] = {}
        for m in self.messages:
            roles[m["role"]] = roles.get(m["role"], 0) + 1
        toks = messages_tokens(self.messages)
        print("  " + (", ".join(f"{k}: {v}" for k, v in roles.items()) or "пусто"))
        print(f"  ≈{toks} токенов в контексте")

    def _cmd_files(self) -> None:
        success, res = self.tools.t_list(".")
        print(res)

    def _cmd_cwd(self, arg: str) -> None:
        if not arg:
            print(f"  {self.tools.workdir}")
            return
        p = Path(arg).expanduser().resolve()
        if p.is_dir():
            self.tools.workdir = p
            self._sys_prompt = self._build_system_prompt()
            ok(f"Рабочая папка: {p}")
        else:
            err("Папка не найдена.")

    def _cmd_yes(self) -> None:
        was_ro = self.tools.readonly
        self.tools.approve = False
        self.tools.readonly = False
        self.cfg["approve"] = False
        self.cfg["readonly"] = False
        self._sys_prompt = self._build_system_prompt()
        ok("Правки и команды выполняются без подтверждений (в этой сессии).")
        if was_ro:
            note("Режим «только чтение» снят — теперь правки разрешены без вопросов.")

    def _cmd_ask(self) -> None:
        was_ro = self.tools.readonly
        self.tools.approve = True
        self.tools.readonly = False
        self.cfg["approve"] = True
        self.cfg["readonly"] = False
        self._sys_prompt = self._build_system_prompt()
        ok("Правки и команды будут подтверждаться.")
        if was_ro:
            note("Режим «только чтение» снят — правки разрешены, но с подтверждением.")

    def _cmd_readonly(self, arg: str = "") -> None:
        """Включает/выключает режим «только чтение» прямо в чате."""
        want = (arg or "").strip().lower()
        turn_on = want not in ("off", "выкл", "0", "no", "нет", "false")
        self.tools.readonly = turn_on
        self.cfg["readonly"] = turn_on
        if turn_on:
            self.tools.approve = True
            self.cfg["approve"] = True
            self._sys_prompt = self._build_system_prompt()
            ok("Режим «только чтение» включён: правки и команды запрещены (/readonly off — снять).")
        else:
            self._sys_prompt = self._build_system_prompt()
            ok("Режим «только чтение» выключен.")

    def _cmd_new(self) -> None:
        if self.messages:
            self._autosave("перед /new")
        self.messages.clear()
        self.tools.todos = []
        self._trimmed_notice = False
        self.tools.new_turn()
        ok("Новый диалог.")

    def _cmd_stats(self) -> None:
        s = self.last_stats or {}
        print(f"  токенов промпта: {s.get('prompt_tokens')}, "
              f"сгенерировано: {s.get('completion_tokens')}, "
              f"скорость: {s.get('tok_per_s') and round(s['tok_per_s'], 1)} т/с, "
              f"шагов агента: {s.get('steps')}")
        print(f"  контекст: ≈{messages_tokens(self.messages)} токенов, "
              f"сообщений: {len(self.messages)}, лимит ctx: {self.cfg.get('ctx') or 'из модели'}")

    def _cmd_server(self) -> None:
        print(f"  API: {self.server.base}")
        print(f"  модель: {self.model_path}")
        print(f"  лог: {self.server.log_path}")

    def _cmd_memory(self, arg: str) -> None:
        home = Path(self.cfg.get("_home") or self.tools.home or self.tools.workdir)
        if not arg:
            mem = read_memory({"home": home})
            if not mem.strip():
                note("Память пуста. Добавить: /memory <факт>")
                return
            print(mem)
            return
        if append_memory({"home": home}, arg):
            ok(f"Запомнил: «{_clip(arg, 160)}»")
        else:
            err("Пустой факт.")

    def _cmd_notes(self, arg: str) -> None:
        if not self.tools.notes:
            note("Заметки недоступны (нет папки программы).")
            return
        items = self.tools.notes.search(arg) if arg else self.tools.notes.recent(15)
        if not items:
            note("Заметок нет.")
            return
        for n in items:
            print(f"  {C.GREY}{n.ts}{C.RESET} [{C.CYAN}{n.kind}{C.RESET}] {n.text}")

    def _cmd_save(self, arg: str) -> None:
        sid = safe_session_id(arg or self._session_id)
        self._session_id = sid
        home = Path(self.cfg.get("_home") or self.tools.home or self.tools.workdir)
        save_session({"home": home}, sid, self.messages,
                     {"workdir": str(self.tools.workdir), "model": str(self.model_path)})
        ok(f"Сессия сохранена: {sid}")

    def _cmd_sessions(self) -> None:
        home = Path(self.cfg.get("_home") or self.tools.home or self.tools.workdir)
        items = list_sessions({"home": home})
        if not items:
            note("Сохранённых сессий нет. /save сохранит текущую.")
            return
        for it in items:
            print(f"  {C.CYAN}{it['id']}{C.RESET}  {it['saved'][:16]}  "
                  f"{it['count']} сообщ.  {C.GREY}{_clip(it['first'], 60)}{C.RESET}")

    def _cmd_resume(self, arg: str) -> None:
        home = Path(self.cfg.get("_home") or self.tools.home or self.tools.workdir)
        if not arg:
            self._cmd_sessions()
            return
        msgs = load_session({"home": home}, arg)
        if msgs is None:
            err(f"Сессия не найдена: {arg}")
            return
        self.messages = msgs
        self._session_id = arg
        self._trimmed_notice = False
        self.tools.new_turn()
        ok(f"Загружена сессия {arg}: {len(msgs)} сообщений.")

    def _cmd_profiles(self) -> None:
        home = Path(self.cfg.get("_home") or self.tools.home or self.tools.workdir)
        prof = load_profiles({"home": home})
        if not prof:
            note("Профилей нет. Сохранить текущие настройки: /profile save <имя>")
            return
        for name, data in prof.items():
            keys = ", ".join(f"{k}={v}" for k, v in data.items() if k != "saved")
            print(f"  {C.CYAN}{name}{C.RESET}: {keys}")

    def _cmd_profile(self, arg: str) -> None:
        home = Path(self.cfg.get("_home") or self.tools.home or self.tools.workdir)
        parts = arg.split()
        if not parts:
            self._cmd_profiles()
            return
        sub = parts[0].lower()
        name = parts[1] if len(parts) > 1 else DEFAULT_PROFILE
        if sub in ("save", "с"):
            save_profile({"home": home}, name, self.cfg)
            ok(f"Профиль «{name}» сохранён.")
        elif sub in ("load", "use", "прим"):
            data = apply_profile({"home": home}, name)
            if data is None:
                err(f"Профиль не найден: {name}")
                return
            self.cfg.update(data)
            ok(f"Профиль «{name}» применён (перезапустите сервер для новых параметров: /restart).")
        elif sub in ("delete", "del", "rm"):
            prof = load_profiles({"home": home})
            if name in prof:
                prof.pop(name)
                profiles_path({"home": home}).write_text(
                    json.dumps({"profiles": prof}, ensure_ascii=False, indent=2), encoding="utf-8")
                ok(f"Профиль «{name}» удалён.")
            else:
                err(f"Профиль не найден: {name}")
        else:
            note("Использование: /profile save|load|delete <имя>")

    def _cmd_git(self, arg: str) -> None:
        info = git_info(self.tools.workdir)
        if not info["ok"]:
            warn("Рабочая папка не git-репозиторий.")
            return
        print(f"  ветка: {info['branch'] or '?'}, изменённых файлов: {info['dirty']}"
              + (f", ↑{info['ahead']} ↓{info['behind']}" if info['ahead'] or info['behind'] else ""))
        if info["last"]:
            print(f"  последний коммит: {info['last']}")
        if not arg:
            print(git_diff_summary(self.tools.workdir))
        else:
            print(run_git(arg.split(), self.tools.workdir)[1])

    def _cmd_scan(self) -> None:
        prof = project_profile(self.tools.workdir)
        print(prof.as_text())

    def _cmd_diff(self, arg: str) -> None:
        if arg:
            try:
                p = self.tools._resolve(arg)
            except (PermissionError, ValueError) as e:
                err(str(e))
                return
            if p.is_file():
                try:
                    cur = p.read_text(encoding="utf-8", errors="replace")
                except OSError as e:
                    err(str(e))
                    return
                stash = None
                for e in reversed(self.tools.journal._load()):
                    if e.get("path") == str(p) and e.get("stash"):
                        stash = e["stash"]
                        break
                if not stash or not Path(stash).exists():
                    note("Нет сохранённой исходной версии этого файла (правок не было).")
                    return
                old = Path(stash).read_text(encoding="utf-8", errors="replace")
                print(diff_preview(old, cur, 200) or "(изменений нет)")
                return
        print(git_diff(self.tools.workdir) if git_available(self.tools.workdir)
              else "Не git-репозиторий — укажите файл: /diff путь")

    def _cmd_rules(self, arg: str) -> None:
        home = Path(self.cfg.get("_home") or self.tools.home or self.tools.workdir)
        rules = load_rules({"home": home}, self.tools.workdir)
        if arg == "init":
            path = init_rules_template({"home": home}, self.tools.workdir)
            ok(f"Создан {path} — отредактируйте его, и агент будет следовать правилам.")
            return
        if not rules.strip():
            note("Правил нет. /rules init — создать AGENTS.md")
            return
        print(rules)

    def _cmd_search(self, arg: str) -> None:
        if not arg:
            note("Использование: /search <запрос>")
            return
        hits = search_code(self.tools.workdir, arg, limit=25)
        print(format_hits(hits, self.tools.workdir, 25))

    def _cmd_secrets(self) -> None:
        found = scan_secrets(self.tools.workdir)
        if not found:
            ok("Секретов не найдено.")
            return
        warn(f"Найдено подозрительных мест: {len(found)}")
        for f in found[:40]:
            print(f"  {f.path}:{f.line}: [{f.pattern}]")

    def _cmd_test(self) -> None:
        runner = detect_test_runner(self.tools.workdir)
        if not runner:
            warn("Тестов не видно. Ожидаются tests/, pytest.ini, npm test, Cargo.toml, go.mod.")
            return
        note(f"Запускаю тесты ({runner})…")
        res = run_tests(self.tools.workdir)
        if res.ok:
            ok(f"Тесты прошли: exit {res.code} за {res.duration:.1f} с")
        else:
            err(f"Тесты упали: exit {res.code} за {res.duration:.1f} с")
        print(_clip(res.output or "(нет вывода)", 6000))

    def _cmd_deps(self, arg: str) -> None:
        ok_, out = self.tools.t_deps(action=arg)
        print(out) if ok_ else warn(out)

    def _cmd_stats_cmd(self) -> None:
        ok_, out = self.tools.t_stats()
        print(out)

    def _cmd_health(self) -> None:
        print(health_report(self.tools.workdir))

    def _cmd_export(self, arg: str) -> None:
        name = arg or f"stai-chat-{datetime.now():%Y%m%d-%H%M}.md"
        path = Path(name)
        if not path.is_absolute():
            path = self.tools.workdir / path
        try:
            save_export(path, export_markdown(self.messages, title=f"Диалог stai — {self._session_id}"))
        except OSError as e:
            err(f"Не удалось сохранить: {e}")
            return
        ok(f"Экспорт: {path}")

    def _cmd_template(self, arg: str) -> None:
        parts = arg.split()
        if not parts:
            print("Шаблоны: " + ", ".join(TEMPLATES))
            print("Использование: /template <имя> [папка] [название]")
            return
        tpl = parts[0]
        dest = Path(parts[1]) if len(parts) > 1 else self.tools.workdir
        name = parts[2] if len(parts) > 2 else dest.name
        if not dest.is_absolute():
            dest = self.tools.workdir / dest
        try:
            n = scaffold_template(tpl, name, dest)
        except (ValueError, OSError) as e:
            err(str(e))
            return
        ok(f"Шаблон {tpl}: создано файлов {n} в {dest}")

    def _cmd_improve(self, arg: str = "") -> None:
        """Интеллектуальное улучшение: анализирует проект и ставит задачу агенту."""
        focus = (arg or "").strip()
        rule("Режим улучшения")
        prof = project_profile(self.tools.workdir)
        stats = project_stats(self.tools.workdir)
        health_lines: List[str] = []
        lint = self.tools.t_lint()
        if not lint[0]:
            health_lines.append("lint: есть синтаксические проблемы (см. ниже)")
        deps = dependencies_report(self.tools.workdir)
        missing = [d.name for d in deps if not d.ok]
        secrets_found = scan_secrets(self.tools.workdir, limit=20)
        print(prof.as_text())
        print(stats_as_text(stats, self.tools.workdir))
        if missing:
            print(f"  не установлены зависимости: {', '.join(missing[:12])}")
        if secrets_found:
            warn(f"потенциальных секретов: {len(secrets_found)} — вынесите их в .env")
        task = ("Проведи улучшение проекта по лучшим практикам. Работай по шагам: "
                "1) изучи структуру и ключевые файлы; 2) составь список конкретных улучшений "
                "(читаемость, обработка ошибок, тесты, документация, безопасность); "
                "3) исправь самые важные проблемы, не меняя поведения без необходимости; "
                "4) запусти тесты/линт и отчитайся. ")
        if focus:
            task += f"Основной фокус: {focus}. "
        if secrets_found:
            task += ("Особое внимание: найдены потенциальные секреты — замени их чтением из "
                     "переменных окружения и добавь .env.example. ")
        if not focus:
            task += ("Предложи и выполни 3-7 улучшений, начиная с самых полезных. "
                     "Не трогай сгенерированные и чужие файлы (node_modules, venv, dist).")
        note("Ставлю задачу агенту — он будет править файлы с учётом ваших подтверждений.")
        self.send(task)

    def _cmd_review(self, arg: str = "") -> None:
        target = (arg or "").strip() or "all"
        ok_, out = self.tools.t_review(target=target, limit=60)
        print(out) if ok_ else warn(out)

    def _cmd_fix(self, arg: str = "") -> None:
        target = (arg or "").strip() or "."
        dry = target.endswith(" --check")
        target = target.replace("--check", "").strip() or "."
        ok_, out = self.tools.t_auto_fix(path=target, action="check" if dry else "fix")
        print(out) if ok_ else warn(out)
        if dry:
            note("Это только проверка. Применить: /fix (без --check).")
        else:
            note("Исправления записаны через инструмент с журналом: /undo вернёт как было.")

    def _cmd_modes(self, arg: str = "") -> None:
        """Показ и переключение «умных режимов»."""
        parts = (arg or "").split()
        if parts:
            name = parts[0].lower()
            turn_on = len(parts) < 2 or parts[1].lower() in ("on", "вкл", "1", "true", "да")
            mapping = {
                "lint": ("auto_lint", "авто-lint после правок"),
                "tests": ("auto_tests", "авто-тесты после правок"),
                "review": ("review_diff", "ревью изменений после хода"),
            }
            aliases = {"автолинт": "lint", "тесты": "tests", "ревью": "review",
                       "auto-lint": "lint", "auto-tests": "tests"}
            name = aliases.get(name, name)
            if name not in mapping:
                err(f"Неизвестный режим {name}. Доступны: lint, tests, review")
                return
            attr, human = mapping[name]
            setattr(self.tools, attr, turn_on)
            self.cfg[attr] = turn_on
            ok(f"{human}: {'включён' if turn_on else 'выключен'} (сохраняется в config.json после /save).")
            return
        state = {
            "авто-lint": self.tools.auto_lint,
            "авто-тесты": self.tools.auto_tests,
            "ревью изменений": self.tools.review_diff,
        }
        print(f"  {C.BOLD}Умные режимы:{C.RESET}")
        for human, on in state.items():
            print(f"  {human:<18} {'включён' if on else 'выключен'}")
        print(f"  {C.GREY}переключение: /modes lint|tests|review [on|off]{C.RESET}")

    def _cmd_mascot(self) -> None:
        Mascot.draw_help()
        Mascot.wave()
        Mascot.run()
        Mascot.jump()
        note(f"{MASCOT_NAME}: мигаю и барабаню лапами, когда модель думает, "
             f"радуюсь успешным правкам и грущу, если что-то сломалось.")

    def _autosave(self, why: str = "") -> None:
        home = Path(self.cfg.get("_home") or self.tools.home or self.tools.workdir)
        try:
            save_session({"home": home}, self._session_id, self.messages,
                         {"workdir": str(self.tools.workdir), "model": str(self.model_path),
                          "why": why})
        except Exception:
            pass
        # режимы (умные проверки, readonly) переживают перезапуск
        try:
            self.cfg["auto_lint"] = self.tools.auto_lint
            self.cfg["auto_tests"] = self.tools.auto_tests
            self.cfg["review_diff"] = self.tools.review_diff
            self.cfg["readonly"] = self.tools.readonly
            save_config(home_paths(home), self.cfg)
        except Exception:
            pass

    def handle_slash(self, line: str) -> None:
        parts = line.strip().split()
        cmd = parts[0].lower()
        arg = line.strip()[len(parts[0]):].strip()
        if cmd in ("/exit", "/quit", "/q"):
            if self.messages:
                self._autosave("выход")
            raise SystemExit(0)
        handlers: Dict[str, Callable[[], None]] = {
            "/help": self._cmd_help, "/h": self._cmd_help, "/?": self._cmd_help,
            "/tools": self._cmd_tools, "/undo": self._cmd_undo, "/history": self._cmd_history,
            "/files": self._cmd_files, "/yes": self._cmd_yes, "/ask": self._cmd_ask,
            "/new": self._cmd_new, "/stats": self._cmd_stats, "/server": self._cmd_server,
            "/stat": self._cmd_stats_cmd,
            "/notes": lambda: self._cmd_notes(arg), "/save": lambda: self._cmd_save(arg),
            "/sessions": self._cmd_sessions, "/profiles": self._cmd_profiles,
            "/scan": self._cmd_scan, "/secrets": self._cmd_secrets, "/mascot": self._cmd_mascot,
            "/test": self._cmd_test, "/health": self._cmd_health,
            "/improve": lambda: self._cmd_improve(arg),
            "/review": lambda: self._cmd_review(arg),
            "/fix": lambda: self._cmd_fix(arg),
            "/modes": lambda: self._cmd_modes(arg),
        }
        if cmd in ("/clear",):
            if _live_terminal():
                sys.stdout.write("\x1b[2J\x1b[H")
                sys.stdout.flush()
            return
        if cmd in handlers:
            handlers[cmd]()
            return
        if cmd == "/cwd":
            self._cmd_cwd(arg)
        elif cmd == "/memory":
            self._cmd_memory(arg)
        elif cmd == "/resume":
            self._cmd_resume(arg)
        elif cmd == "/profile":
            self._cmd_profile(arg)
        elif cmd == "/git":
            self._cmd_git(arg)
        elif cmd == "/diff":
            self._cmd_diff(arg)
        elif cmd == "/rules":
            self._cmd_rules(arg)
        elif cmd == "/search":
            self._cmd_search(arg)
        elif cmd == "/deps":
            self._cmd_deps(arg)
        elif cmd == "/export":
            self._cmd_export(arg)
        elif cmd == "/template":
            self._cmd_template(arg)
        elif cmd == "/readonly":
            self._cmd_readonly(arg)
        elif cmd == "/restart":
            note("Перезапуск сервера: закройте и запустите stai заново (параметры модели "
                 "меняются только при старте).")
        else:
            warn(f"Неизвестная команда {cmd}. /help")



# --------------------------------------------------------------------------- #
#             ЭКСПОРТ, ШАБЛОНЫ, ЗАПУСК ТЕСТОВ, ЗАВИСИМОСТИ, СТАТИСТИКА
# --------------------------------------------------------------------------- #

def export_markdown(messages: List[Dict[str, Any]], title: str = "Диалог stai") -> str:
    """Диалог → читаемый Markdown (для issue/README/заметок)."""
    out = [f"# {title}", "", f"_Выгружено: {datetime.now():%Y-%m-%d %H:%M}_", ""]
    for m in messages:
        role = str(m.get("role") or "")
        content = str(m.get("content") or "")
        if role == "system":
            continue
        if role == "user":
            out += ["## 👤 Пользователь", "", content, ""]
        elif role == "assistant":
            out += ["## 🤖 Агент", "", content, ""]
        elif role == "tool":
            name = m.get("name") or "tool"
            snippet = content if len(content) < 3000 else content[:1500] + "\n…\n" + content[-1000:]
            out += [f"<details><summary>🔧 {name}</summary>", "", "```", snippet, "```", "",
                    "</details>", ""]
    return "\n".join(out)


def save_export(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


TEMPLATES: Dict[str, Dict[str, str]] = {
    "python-cli": {
        "README.md": "# {name}\n\nCLI на Python.\n\n```\npython -m {module} --help\n```\n",
        "pyproject.toml": '[project]\nname = "{name}"\nversion = "0.1.0"\n'
                          'requires-python = ">=3.8"\n'
                          'dependencies = []\n\n[project.scripts]\n{name} = "{module}.cli:main"\n',
        "src/{module}/__init__.py": '__version__ = "0.1.0"\n',
        "src/{module}/cli.py": '"""Точка входа {name}."""\n\nimport argparse\n\n\n'
                               'def main(argv=None) -> int:\n'
                               '    ap = argparse.ArgumentParser(prog="{name}")\n'
                               '    ap.add_argument("--version", action="version", version="0.1.0")\n'
                               '    ap.parse_args(argv)\n    print("Привет из {name}!")\n    return 0\n\n\n'
                               'if __name__ == "__main__":\n    raise SystemExit(main())\n',
        "tests/test_smoke.py": "from {module}.cli import main\n\n\n"
                               "def test_main():\n    assert main([]) == 0\n",
    },
    "python-lib": {
        "README.md": "# {name}\n\nБиблиотека на Python.\n",
        "pyproject.toml": '[project]\nname = "{name}"\nversion = "0.1.0"\n'
                          'requires-python = ">=3.8"\n',
        "src/{module}/__init__.py": '"""Пакет {name}."""\n\n__version__ = "0.1.0"\n',
        "src/{module}/core.py": '"""Основная логика."""\n\n\ndef hello(name: str = "мир") -> str:\n'
                                '    return f"Привет, {name}!"\n',
        "tests/test_core.py": "from {module}.core import hello\n\n\n"
                              "def test_hello():\n    assert hello() == \"Привет, мир!\"\n",
    },
    "cli-tool": {
        "README.md": "# {name}\n\nИнструмент командной строки.\n",
        "main.py": '#!/usr/bin/env python3\n"""CLI {name}."""\n\nimport sys\n\n\n'
                   'def main(argv=None) -> int:\n'
                   '    argv = list(sys.argv[1:] if argv is None else argv)\n'
                   '    if not argv or argv[0] in ("-h", "--help"):\n'
                   '        print(__doc__)\n        return 0\n'
                   '    print("аргументы:", argv)\n    return 0\n\n\n'
                   'if __name__ == "__main__":\n    raise SystemExit(main())\n',
    },
    "web-static": {
        "index.html": '<!doctype html>\n<html lang="ru">\n<head>\n'
                      '<meta charset="utf-8">\n<meta name="viewport" content="width=device-width">\n'
                      '<title>{name}</title>\n<link rel="stylesheet" href="style.css">\n</head>\n'
                      '<body>\n<h1>{name}</h1>\n<p>Готово к работе.</p>\n'
                      '<script src="app.js"></script>\n</body>\n</html>\n',
        "style.css": ":root { color-scheme: light dark; }\n"
                     "body { font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 52rem; }\n",
        "app.js": 'console.log("{name} загружен");\n',
    },
}


def scaffold_template(template: str, name: str, dest: Path) -> int:
    """Разворачивает шаблон в dest. Возвращает число созданных файлов."""
    tpl = TEMPLATES.get(template)
    if tpl is None:
        raise ValueError(f"Неизвестный шаблон '{template}'. Есть: {', '.join(TEMPLATES)}")
    safe_name = re.sub(r"[^\w.-]+", "_", name).strip("_") or "project"
    module = re.sub(r"[^\w]+", "_", safe_name).lower()
    count = 0
    for rel, content in tpl.items():
        target = dest / rel.replace("{module}", module)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            continue
        target.write_text(content.replace("{name}", safe_name).replace("{module}", module),
                          encoding="utf-8")
        count += 1
    return count


@dataclass
class TestRun:
    ok: bool
    runner: str
    code: int
    output: str
    duration: float


def detect_test_runner(root: Path) -> Optional[str]:
    root = Path(root)
    if (root / "pytest.ini").is_file() or (root / "pyproject.toml").is_file() or \
       (root / "tests").is_dir() or (root / "conftest.py").is_file():
        if any(root.rglob("test_*.py")) or any(root.rglob("*_test.py")):
            return "pytest"
    if (root / "package.json").is_file():
        try:
            data = json.loads((root / "package.json").read_text(encoding="utf-8", errors="replace"))
            scripts = data.get("scripts") or {}
            if "test" in scripts:
                return "npm"
        except Exception:
            pass
    if (root / "Cargo.toml").is_file():
        return "cargo"
    if (root / "go.mod").is_file():
        return "go"
    if (root / "Makefile").is_file():
        try:
            if "test:" in (root / "Makefile").read_text(encoding="utf-8", errors="replace"):
                return "make"
        except OSError:
            pass
    return None


def run_tests(root: Path, runner: str = "", timeout: int = 300) -> TestRun:
    root = Path(root)
    kind = runner or detect_test_runner(root) or ""
    t0 = time.time()
    if not kind:
        return TestRun(False, "", -1, ("Не нашёл тестовый раннер. Ищи pytest/npm/cargo/go/make "
                                       "или создай tests/."), 0.0)
    cmds = {
        "pytest": [sys.executable, "-m", "pytest", "-q", "--maxfail=5"],
        "npm": ["npm", "test", "--silent"],
        "cargo": ["cargo", "test", "--quiet"],
        "go": ["go", "test", "./..."],
        "make": ["make", "test"],
    }
    cmd = cmds.get(kind)
    if not cmd:
        return TestRun(False, kind, -1, f"Неизвестный раннер {kind}", 0.0)
    try:
        res = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
                             timeout=timeout, stdin=subprocess.DEVNULL,
                             encoding="utf-8", errors="replace")
        out = ((res.stdout or "") + (res.stderr or "")).strip()
        out = out if len(out) < 20_000 else out[:10_000] + "\n… [обрезано] …\n" + out[-9_000:]
        return TestRun(res.returncode == 0, kind, res.returncode, out, time.time() - t0)
    except FileNotFoundError:
        return TestRun(False, kind, 127, f"{cmd[0]} не найден в PATH.", time.time() - t0)
    except subprocess.TimeoutExpired:
        return TestRun(False, kind, 124, f"Тесты превысили таймаут {timeout} с.", time.time() - t0)
    except Exception as e:  # noqa: BLE001
        return TestRun(False, kind, 1, str(e), time.time() - t0)


# ---------------------------------------------------------------- зависимости --
@dataclass
class DepInfo:
    name: str
    spec: str
    installed: Optional[str]
    ok: bool


def requirement_names(text: str) -> List[Tuple[str, str]]:
    """Парсит requirements.txt / pyproject deps в список (имя, спецификация)."""
    out: List[Tuple[str, str]] = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s or s.startswith(("#", "-", "git+", "http")):
            continue
        s = s.split(";")[0].split("#")[0].strip()
        m = re.match(r"^([A-Za-z0-9_.\-]+)\s*(.*)$", s)
        if m:
            out.append((m.group(1), m.group(2).strip()))
    return out


def parse_project_requirements(root: Path) -> List[Tuple[str, str]]:
    root = Path(root)
    req = root / "requirements.txt"
    if req.is_file():
        try:
            return requirement_names(req.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            text = pyproject.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"dependencies\s*=\s*\[(.*?)\]", text, re.S)
            if m:
                items = re.findall(r"[\"']([^\"']+)[\"']", m.group(1))
                return requirement_names("\n".join(items))
        except OSError:
            pass
    return []


def installed_version(name: str) -> Optional[str]:
    try:
        import importlib.metadata as md
        return md.version(name)
    except Exception:
        return None


def dependencies_report(root: Path) -> List[DepInfo]:
    out: List[DepInfo] = []
    for name, spec in parse_project_requirements(root):
        ver = installed_version(name)
        out.append(DepInfo(name, spec, ver, ver is not None))
    return out


# --------------------------------------------------- умные режимы и ревью ---
FIXABLE_EXT = {".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs",
               ".java", ".kt", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php",
               ".md", ".txt", ".json", ".toml", ".yml", ".yaml", ".ini", ".cfg", ".sh",
               ".css", ".scss", ".html", ".htm", ".sql", ".lua", ".swift"}


def auto_fix_plan(base: Path, files: Optional[List[Path]] = None, dry_run: bool = False,
                  max_files: int = 2000) -> List[Tuple[Path, List[str]]]:
    """Ищет (и при dry_run=False исправляет) простые дефекты оформления.

    Возвращает [(файл, [что исправлено])]. Исправления безопасные и идемпотентные:
    хвостовые пробелы, пробелы в табах (Python), финальный перевод строки, CRLF→LF
    только для явно смешанных файлов.
    """
    base = Path(base)
    pool = files if files is not None else [
        f for f in base.rglob("*") if f.is_file()]
    changed: List[Tuple[Path, List[str]]] = []
    checked = 0
    for f in pool:
        if f.suffix.lower() not in FIXABLE_EXT:
            continue
        try:
            if f.stat().st_size > 2_000_000 or f.is_symlink():
                continue
        except OSError:
            continue
        if any(part in (".git", "node_modules", "__pycache__", ".venv", "venv", "dist",
                        "build", ".next", "target") for part in f.parts):
            continue
        checked += 1
        if checked > max_files:
            break
        try:
            raw = f.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        fixes: List[str] = []
        new = text
        if "\r\n" in new:
            new2 = new.replace("\r\n", "\n")
            if new2 != new:
                fixes.append("CRLF→LF")
                new = new2
        lines = new.split("\n")
        stripped = [ln.rstrip() for ln in lines]
        if stripped != lines:
            fixes.append("хвостовые пробелы")
            lines = stripped
        if f.suffix.lower() in (".py", ".pyw"):
            detabbed = [ln.replace("\t", "    ") if ln.startswith(("\t", " ")) else ln for ln in lines]
            if detabbed != lines:
                fixes.append("табы→пробелы")
                lines = detabbed
        new = "\n".join(lines)
        if text.endswith("\n") and new.endswith("\n"):
            pass
        if new and not new.endswith("\n"):
            fixes.append("финальный перевод строки")
            new += "\n"
        if not fixes or new == text:
            continue
        if not dry_run:
            try:
                with open(f, "w", encoding="utf-8", newline="") as fh:
                    fh.write(new)
            except OSError:
                continue
        changed.append((f, fixes))
    return changed


REVIEW_LIMIT_LINE = 160
REVIEW_RULES: List[Tuple[str, str]] = [
    (r"^\+.*\bprint\(", "отладочный print в добавленном коде"),
    (r"^\+.*\bbreakpoint\(\)|^\+.*\bdebugger\b", "точка останова в коде"),
    (r"^\+.*\bpdb\.set_trace\(", "pdb.set_trace в коде"),
    (r"^\+.*\bconsole\.log\(", "отладочный console.log"),
    (r"^\+.*\bTODO\b|^\+.*\bFIXME\b|^\+.*\bXXX\b", "TODO/FIXME в изменениях"),
    (r"^\+.*except\s*:\s*$|^\+.*except\s+Exception\s*:\s*$", "глушение всех исключений"),
    (r"^\+.*\bpass\s*$", "пустой pass (заглушка?)"),
    (r"^\+(?:<<<<<<<|=======|>>>>>>>)", "маркеры конфликта git"),
    (r"^\+.*(?:api[_-]?key|secret|password|token)\s*=\s*['\"][^'\"]{8,}", "секрет прямо в коде"),
    (r"^\+.*shell=True", "subprocess с shell=True — риск инъекции"),
    (r"^\+.*\beval\(|^\+.*\bexec\(", "eval/exec — потенциально опасно"),
    (r"^\+.*\bos\.system\(", "os.system — используйте subprocess"),
    (r"^\+.*\bpickle\.loads?\(", "pickle на недоверенных данных"),
]


def review_diff(diff: str, limit: int = 40) -> List[str]:
    """Статический обзор unified diff: возвращает список замечаний."""
    out: List[str] = []
    cur_file = "?"
    seen: Dict[str, int] = {}
    long_line_reported = 0
    for ln in (diff or "").splitlines():
        if ln.startswith("+++ "):
            cur_file = ln[4:].strip()
            if cur_file.startswith("b/"):
                cur_file = cur_file[2:]
            continue
        if ln.startswith("+") and not ln.startswith("+++"):
            for rx, why in REVIEW_RULES:
                if re.search(rx, ln, re.I):
                    key = f"{cur_file}:{why}"
                    if seen.get(key, 0) >= 2:
                        break
                    seen[key] = seen.get(key, 0) + 1
                    snippet = _clip(ln[1:].strip(), 110)
                    out.append(f"{cur_file}: [{why}] {snippet}")
                    break
            if long_line_reported < 5 and len(ln) > REVIEW_LIMIT_LINE:
                long_line_reported += 1
                out.append(f"{cur_file}: [очень длинная строка {len(ln)} симв.]")
        if len(out) >= limit * 3:
            break
    return out


def review_files(base: Path, files: Optional[List[Path]] = None,
                 limit: int = 40) -> List[str]:
    """Быстрый статический обзор файлов без git (README/структура/размеры)."""
    base = Path(base)
    pool = files if files is not None else [f for f in base.rglob("*") if f.is_file()]
    out: List[str] = []
    for f in pool:
        if len(out) >= limit * 2:
            break
        try:
            if f.stat().st_size > 1_500_000 or f.is_symlink():
                continue
        except OSError:
            continue
        if f.suffix.lower() not in (".py", ".js", ".ts", ".go", ".rs", ".java", ".md"):
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = f
        try:
            rel = f.relative_to(base)
        except ValueError:
            pass
        lines = text.splitlines()
        for i, ln in enumerate(lines[:4000], 1):
            if len(ln) > 400:
                out.append(f"{rel}:{i}: [очень длинная строка {len(ln)}]")
                continue
            if re.search(r"\b(TODO|FIXME|XXX)\b", ln):
                out.append(f"{rel}:{i}: [TODO] {_clip(ln.strip(), 100)}")
            elif f.suffix == ".py" and re.match(r"^\s*except\s*:\s*$|^\s*except\s+Exception\s*:\s*$", ln):
                out.append(f"{rel}:{i}: [глушение исключений]")
            if len(out) >= limit * 2:
                break
    return out


# ------------------------------------------------------------------ статистика --
@dataclass
class ProjectStats:
    files: int
    lines: int
    code_lines: int
    comment_lines: int
    blank_lines: int
    by_ext: List[Tuple[str, int, int]]
    largest: List[Tuple[str, int]]


def _count_lines(path: Path) -> Tuple[int, int, int]:
    """(всего строк, непустых строк, комментариев) для текстового файла."""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            total = code = comments = 0
            for ln in fh:
                total += 1
                s = ln.strip()
                if not s:
                    continue
                code += 1
                if s.startswith(("#", "//", "/*", "*", "--", ";")):
                    comments += 1
        return total, code, comments
    except OSError:
        return 0, 0, 0


def project_stats(root: Path, max_files: int = 5000) -> ProjectStats:
    skip = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next",
            "target", ".mypy_cache", ".pytest_cache", ".tox", ".idea", "coverage"}
    ext_stat: Dict[str, List[int]] = {}
    largest: List[Tuple[str, int]] = []
    files = total_lines = code_lines = comment_lines = 0
    for cur, dnames, fnames in os.walk(root):
        dnames[:] = [d for d in dnames if d not in skip]
        for fn in fnames:
            f = Path(cur) / fn
            try:
                size = f.stat().st_size
            except OSError:
                continue
            largest.append((str(f), size))
            if size > 2_000_000:
                continue
            total, code, comments = _count_lines(f)
            if not total:
                continue
            files += 1
            total_lines += total
            code_lines += code
            comment_lines += comments
            e = f.suffix.lower() or "(без расширения)"
            bucket = ext_stat.setdefault(e, [0, 0])
            bucket[0] += 1
            bucket[1] += total
            if files >= max_files:
                break
        if files >= max_files:
            break
    largest.sort(key=lambda x: -x[1])
    by_ext = sorted([(e, v[0], v[1]) for e, v in ext_stat.items()], key=lambda x: -x[2])[:12]
    return ProjectStats(files, total_lines, code_lines, comment_lines,
                        total_lines - code_lines, by_ext, largest[:8])


def stats_as_text(s: ProjectStats, workspace: Path) -> str:
    out = [f"Файлов с кодом: {s.files}",
           f"Всего строк: {s.lines} (код/непустые: {s.code_lines}, комментарии: {s.comment_lines})",
           "По расширениям:"]
    for ext, n, lines in s.by_ext:
        out.append(f"  {ext:<14} {n:>5} файлов  {lines:>8} строк")
    if s.largest:
        out.append("Самые большие файлы:")
        for p, size in s.largest[:5]:
            try:
                rel = str(Path(p).relative_to(workspace)).replace("\\", "/")
            except ValueError:
                rel = p
            out.append(f"  {rel}: {fmt_bytes(size)}")
    return "\n".join(out)


# ------------------------------------------------------------------ отчёты ---
def health_report(root: Path) -> str:
    """Комплексный отчёт: проект, git, тесты, зависимости, секреты, статистика."""
    root = Path(root)
    parts: List[str] = [f"# Отчёт о проекте\n\nПапка: {root}"]
    prof = project_profile(root)
    parts.append("## Профиль\n" + prof.as_text())
    if git_available(root):
        info = git_info(root)
        parts.append(f"## Git\nВетка: {info['branch'] or '?'}, изменённых файлов: {info['dirty']}"
                     + (f"\nПоследний коммит: {info['last']}" if info["last"] else ""))
    runner = detect_test_runner(root)
    parts.append("## Тесты\n" + (f"Раннер: {runner} (запуск /test или run_tests)" if runner
                                  else "Тесты не обнаружены."))
    deps = dependencies_report(root)
    if deps:
        missing = [d.name for d in deps if not d.ok]
        parts.append(f"## Зависимости\nВсего: {len(deps)}, не установлено: "
                     + (", ".join(missing) if missing else "нет"))
    secrets = scan_secrets(root, limit=30)
    parts.append(f"## Секреты\nНайдено подозрительных мест: {len(secrets)}")
    st = project_stats(root)
    parts.append("## Статистика\n" + stats_as_text(st, root))
    return "\n\n".join(parts)


# --------------------------------------------------------------------------- #
#                                   ГЛАВНОЕ
# --------------------------------------------------------------------------- #


def _read_multiline(first: str) -> str:
    """Собирает многострочный ввод: строка с «\\» в конце или тройные кавычки."""
    lines: List[str] = []
    line = first
    triple_sq = chr(39) * 3
    triple_dq = chr(34) * 3
    in_fence = first.startswith(triple_dq) or first.startswith(triple_sq)
    fence = first[:3] if in_fence else ""
    if in_fence:
        rest = first[3:]
        if rest.endswith(fence) and len(rest) >= 3:
            return rest[:-3]
        lines.append(rest)
    else:
        # «строка\» на первом вводе — тоже приглашение продолжить ввод
        lines.append(first[:-1] if first.endswith("\\") else first)
    while True:
        try:
            nxt = input("%s… %s" % (C.GREY, C.RESET))
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if in_fence:
            if nxt.strip().endswith(fence):
                lines.append(nxt.strip()[: -len(fence)])
                break
            lines.append(nxt)
        else:
            if line.endswith("\\"):
                lines.append(nxt)
                line = nxt
                continue
            lines.append(nxt)
            break
    if not in_fence:
        # последняя строка тоже могла закончиться «\» — убираем хвост
        while lines and lines[-1].endswith("\\"):
            lines[-1] = lines[-1][:-1]
    return "\n".join(lines)


def repl(session: ChatSession) -> None:
    print()
    print(f"{C.BOLD}Готов к работе.{C.RESET} Напишите задачу — агент сам прочитает файлы, "
          f"создаст и изменит их.")
    print(f"{C.GREY}/help — команды, /undo — откат правок, /mascot — {MASCOT_NAME}, "
          f"/exit — выход. Enter на пустой строке — многострочный ввод.{C.RESET}")
    w = session.tools.workdir
    greetings = re.compile(r"^(привет|прив|здаров|здравствуй|хай|hi|hello|hey|yo)\b", re.I)
    while True:
        try:
            prompt = f"{C.BGREEN}{C.BOLD}{w.name if w.name else w}{C.RESET} {C.BCYAN}›{C.RESET} "
            line = input(prompt)
        except (EOFError, KeyboardInterrupt):
            print()
            Mascot.sleep(1.0)
            print(f"  {C.BMAGENTA}{Mascot.line('sleep')}{C.RESET} Пока-пока!")
            return
        if not line.strip():
            continue
        if line.startswith("/"):
            try:
                session.handle_slash(line)
            except SystemExit:
                raise
            continue
        if line.startswith("!"):
            cmd = line[1:].strip()
            if cmd:
                code, out = run_shell_command(cmd, session.tools.workdir)
                print(out.rstrip())
                if code:
                    warn(f"exit code {code}")
            continue
        if greetings.match(line.strip()):
            Mascot.wave()
        text = _read_multiline(line)
        if not text.strip():
            continue
        print()
        try:
            session.send(text)
        except SystemExit:
            raise
        except KeyboardInterrupt:
            print()
            warn("Прервано.")
        print()


def pick_model_flow(P: Dict[str, Path], cfg: Dict[str, Any], auto_yes: bool,
                    model_arg: str = "") -> Path:
    ensure_dirs(P)
    existing = sorted([p for p in P["models"].glob("*.gguf") if not p.name.endswith(".part")],
                      key=lambda p: -p.stat().st_size)
    if model_arg:
        local = Path(model_arg).expanduser()
        if local.is_file():
            return local.resolve()
        candidate = P["models"] / local.name
        if candidate.is_file():
            return candidate
        return download_model(P, cfg, model_arg)

    if auto_yes:
        if existing:
            return existing[0]
        raise SystemExit("Укажите --model <url|path>. Список уже скачанных: (пусто)")

    rule("Выбор модели")
    if existing:
        rows = [(str(i + 1), p.name, fmt_bytes(p.stat().st_size)) for i, p in enumerate(existing)]
        fmt_table(rows, ("№", "файл", "размер"))
        print(f"  {C.CYAN} d{C.RESET}) скачать ещё одну модель с Hugging Face")
        while True:
            v = ask("Номер или d", "1").lower()
            if v in ("d", "dlin", "download", "с"):
                break
            try:
                return existing[int(v) - 1]
            except (ValueError, IndexError):
                err("Нет такого номера.")
    print(f"  Вставьте ссылку на модель с Hugging Face.")
    print(f"  Подходит {C.BOLD}прямая ссылка на .gguf{C.RESET} или {C.BOLD}страница репозитория{C.RESET} "
          f"(тогда я покажу GGUF-файлы на выбор).")
    print(f"  {C.GREY}Пример: https://huggingface.co/bartowski/Qwen2.5-Coder-7B-Instruct-GGUF{C.RESET}")
    while True:
        raw = ask("Ссылка на модель")
        if not raw:
            err("Пустая ссылка.")
            continue
        try:
            return download_model(P, cfg, raw)
        except (KeyboardInterrupt, EOFError):
            raise
        except Exception as e:
            err(str(e))
            if not ask_yes_no("Попробовать другую ссылку?", True):
                raise SystemExit(1)


def download_model(P: Dict[str, Path], cfg: Dict[str, Any], raw: str) -> Path:
    ref = parse_hf_ref(raw)
    token = cfg.get("hf_token", "")
    ref = hf_resolve(ref, token)
    fname = model_filename_for(ref)
    dest = P["models"] / fname
    if dest.exists() and dest.stat().st_size > 0:
        ok(f"Модель уже скачана: {dest}")
        return dest
    print()
    note(f"Скачиваю {C.BOLD}{ref.repo_id or ref.url}{C.RESET}")
    if ref.file:
        print(f"  файл: {ref.file}")
    note(f"В папку: {dest.parent}")
    download(ref.url, dest, label=fname[:22], headers=hf_headers(token))
    try:
        P["last_model"].write_text(str(dest), encoding="utf-8")
    except Exception:
        pass
    return dest


def check_disk_space(P: Dict[str, Path], need_bytes: int) -> None:
    try:
        free = shutil.disk_usage(P["home"]).free
        if free < need_bytes * 1.1:
            warn(f"Мало места на диске: свободно {fmt_bytes(free)}, нужно ≈{fmt_bytes(need_bytes)}.")
    except Exception:
        pass


def setup_stdio() -> None:
    """UTF-8 на стандартных потоках — до argparse и любого вывода.

    На Windows консоль/пайп по умолчанию cp1251/cp1252, и `--help` с русским
    текстом падал с UnicodeEncodeError ещё до того, как main() успевал
    перенастроить потоки.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def main(argv: Optional[Sequence[str]] = None) -> int:
    setup_stdio()
    ap = argparse.ArgumentParser(
        prog="local_agent.py",
        description="Локальный движок LLM (llama.cpp) + ИИ-агент в стиле Claude Code. "
                    "После первого запуска программа доступна командой stai.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Примеры:\n"
               "  stai\n"
               "  stai --model https://huggingface.co/bartowski/Qwen2.5-Coder-7B-Instruct-GGUF\n"
               "  stai --cwd C:/projects/app --yes --gpu-layers 99\n"
               "  stai --gpu-layers auto                  # автоопределить GPU/VRAM\n"
               "  stai --gpu-layers 0                     # принудительно CPU\n"
               "  stai --home D:/ai-check            # сменить общую папку программы\n"
               "  stai --set-home                    # заново выбрать папку и пересоздать настройку\n")
    ap.add_argument("--model", default="", help="URL Hugging Face или путь к .gguf")
    ap.add_argument("--cwd", default="", help="рабочая папка агента (по умолчанию текущая)")
    ap.add_argument("--yes", action="store_true", help="не спрашивать разрешений/подтверждений")
    ap.add_argument("--ctx", type=int, default=None, help="размер контекста")

    def _gpu_layers_arg(v: str):
        s = str(v).strip().lower()
        if s == "auto":
            return "auto"
        try:
            n = int(s)
        except ValueError as e:
            raise argparse.ArgumentTypeError("ожидается целое число или 'auto'") from e
        return n

    ap.add_argument("--gpu-layers", type=_gpu_layers_arg, default=None,
                    help="слои на GPU: число, -1=все, 0=CPU, auto=автоопределение (по умолчанию)")
    ap.add_argument("--threads", type=int, default=None, help="потоков CPU")
    ap.add_argument("--port", type=int, default=None, help="порт llama-server")
    ap.add_argument("--token", default="", help="HF-токен для gated-моделей")
    ap.add_argument("--temperature", type=float, default=0.2)
    ap.add_argument("--server-only", action="store_true", help="только поднять API, без чата")
    ap.add_argument("--no-color", action="store_true")
    ap.add_argument("--no-mascot", action="store_true", help="отключить маскота и анимации")
    ap.add_argument("--home", default="", metavar="ПАПКА",
                    help="единая папка программы (запоминается)")
    ap.add_argument("--set-home", action="store_true",
                    help="заново выбрать папку программы и выполнить настройку")
    ap.add_argument("--no-bootstrap", action="store_true",
                    help="не ставить зависимости и не прописывать команду stai")
    ap.add_argument("--sandbox", action="store_true",
                    help="запретить агенту трогать файлы вне рабочей папки")
    ap.add_argument("--readonly", action="store_true",
                    help="только чтение: запретить любые правки и команды")
    ap.add_argument("--auto-lint", action="store_true",
                    help="умный режим: проверять синтаксис изменённых файлов после правок")
    ap.add_argument("--auto-tests", action="store_true",
                    help="умный режим: запускать тесты проекта после правок")
    ap.add_argument("--review-diff", action="store_true",
                    help="умный режим: делать статическое ревью diff после хода")
    ap.add_argument("--no-lint", action="store_true",
                    help="не включать авто-lint из конфига")
    ap.add_argument("--no-tests", action="store_true",
                    help="не включать авто-тесты из конфига")
    ap.add_argument("--improve", nargs="?", const="", default=None, metavar="ФОКУС",
                    help="задача-улучшение без чата: проанализировать проект и применить улучшения")
    ap.add_argument("--review", action="store_true",
                    help="как --improve, но только статическое ревью (без правок)")
    ap.add_argument("--max-result", type=int, default=MAX_TOOL_RESULT,
                    help="предел символов в результате инструмента (по умолчанию 200000)")
    ap.add_argument("--profile", default="", metavar="ИМЯ",
                    help="применить сохранённый профиль параметров")
    ap.add_argument("--init", default="", metavar="ШАБЛОН",
                    help="scaffold проекта (" + ", ".join(TEMPLATES) + ") и выход; "
                         "необязательно --name")
    ap.add_argument("--name", default="", help="имя проекта для --init")
    ap.add_argument("--dry-run", action="store_true",
                    help="выполнить задачу один раз без интерактивного чата")
    ap.add_argument("--prompt", default="", metavar="ТЕКСТ",
                    help="задача для --dry-run (иначе берётся из stdin)")
    ap.add_argument("--version", action="version", version=f"{APP_NAME} {VERSION}")
    args = ap.parse_args(argv)

    # цвета и маскот включаем ДО первого вывода, иначе --no-color не действует
    enable_vt_mode()
    if args.no_color or not _live_terminal() or os.environ.get("NO_COLOR"):
        C.enabled = False
        _colors()
    _early_cfg: Dict[str, Any] = {}
    try:
        _hp = resolve_home()
        if _hp is not None:
            _early_cfg = json.loads(home_paths(_hp)["config"].read_text(encoding="utf-8"))
            if not isinstance(_early_cfg, dict):
                _early_cfg = {}
    except Exception:
        _early_cfg = {}
    Mascot.enabled = not (args.no_mascot or _early_cfg.get("no_mascot"))
    Mascot.tty = bool(_live_terminal()) and Mascot.enabled

    banner()

    # --- scaffold без модели и без настройки папки программы ---------------
    if args.init:
        target_dir = Path(args.cwd or ".").expanduser().resolve()
        try:
            n = scaffold_template(args.init, args.name or target_dir.name, target_dir)
        except (ValueError, OSError) as e:
            err(str(e))
            return 2
        ok(f"Шаблон {args.init}: создано файлов {n} в {target_dir}")
        return 0

    if Mascot.enabled:
        Mascot.intro()

    # 0) единая папка программы --------------------------------------------
    home = resolve_home()
    if args.home or args.set_home or home is None:
        try:
            home = setup_home_interactive(args.home)
        except (KeyboardInterrupt, EOFError):
            raise SystemExit(130)
        except SystemExit:
            raise
        except Exception as e:
            err(f"Папка программы: {e}")
            return 1
    P = home_paths(home)
    try:
        ensure_dirs(P)
    except RuntimeError as e:
        err(str(e))
        return 1

    # 0.5) зависимости + команда stai (один раз; возможен перезапуск в venv)
    if not args.no_bootstrap and os.environ.get(SKIP_BOOTSTRAP_ENV) != "1":
        try:
            bootstrap(P, auto=not args.no_bootstrap)
        except (KeyboardInterrupt, EOFError):
            raise SystemExit(130)
        except SystemExit:
            raise
        except Exception as e:
            warn(f"Настройка окружения прервалась ({e}) — продолжаю запуск.")

    cfg = load_config(P)
    cfg["_home"] = str(P["home"])
    if args.ctx is not None:
        cfg["ctx"] = args.ctx
    if args.gpu_layers is not None:
        cfg["gpu_layers"] = args.gpu_layers
    if args.threads is not None:
        cfg["threads"] = args.threads
    if args.port is not None:
        cfg["port"] = args.port
    if args.token:
        cfg["hf_token"] = args.token
    if args.yes:
        cfg["approve"] = False
    if args.no_lint:
        cfg["auto_lint"] = False
    if args.no_tests:
        cfg["auto_tests"] = False
    if args.auto_lint:
        cfg["auto_lint"] = True
    if args.auto_tests:
        cfg["auto_tests"] = True
    if args.review_diff:
        cfg["review_diff"] = True

    if args.profile:
        prof = apply_profile(P, args.profile)
        if prof is None:
            warn(f"Профиль «{args.profile}» не найден — использую текущие настройки.")
        else:
            cfg.update(prof)
            ok(f"Применён профиль «{args.profile}».")

    note(f"Папка программы: {P['home']}")
    if args.model and not re.match(r"^(https?://|[\w.-]+/[\w.-]+$)", args.model, re.I):
        warn(f"--model {args.model!r} не похоже на URL Hugging Face — если это локальный путь, "
             "используйте полный путь к файлу .gguf.")

    # 1) llama.cpp ----------------------------------------------------------
    try:
        inst = ensure_llamacpp(P, cfg, auto_yes=args.yes)
    except (KeyboardInterrupt, EOFError):
        raise SystemExit(130)
    except Exception as e:
        err(f"llama.cpp: {e}")
        return 1

    # 2) модель -------------------------------------------------------------
    try:
        model_path = pick_model_flow(P, cfg, args.yes, args.model)
    except (KeyboardInterrupt, EOFError):
        raise SystemExit(130)
    except SystemExit:
        raise
    except Exception as e:
        err(f"Модель: {e}")
        return 1
    try:
        size = model_path.stat().st_size
        ok(f"Модель: {model_path.name} ({fmt_bytes(size)})")
    except OSError:
        err(f"Файл модели недоступен: {model_path}")
        return 1

    # 3) рабочая папка ------------------------------------------------------
    workdir = Path(args.cwd).expanduser() if args.cwd else Path.cwd()
    if not workdir.is_dir():
        err(f"Рабочая папка не найдена: {workdir}")
        return 1
    workdir = workdir.resolve()

    # 3.5) Автовыбор GPU / VRAM ---------------------------------------------
    cli_gpu = args.gpu_layers
    explicit_gpu = cli_gpu is not None and str(cli_gpu).strip().lower() != "auto"
    cfg_gl = cfg.get("gpu_layers", "auto")
    cfg_is_auto = isinstance(cfg_gl, str) and str(cfg_gl).strip().lower() == "auto"
    # --gpu-layers auto => force auto-detection even if config had a number
    force_auto = isinstance(cli_gpu, str) and str(cli_gpu).strip().lower() == "auto"
    gl, gl_reason = recommend_gpu_layers(
        cfg,
        model_path=model_path,
        explicit=(explicit_gpu or (not cfg_is_auto and not force_auto)),
    )
    cfg["gpu_layers"] = int(gl)
    if explicit_gpu:
        note(f"GPU: задано вручную --gpu-layers {gl}")
    elif cfg_is_auto or force_auto:
        if int(gl) == 0:
            warn(f"GPU/VRAM авто: {gl_reason}")
        else:
            ok(f"GPU/VRAM авто: {gl_reason}")
    else:
        note(f"GPU: {gl_reason}")

    # 4) Запуск llama-server ------------------------------------------------
    rule("Запуск llama-server")
    srv = ServerProcess(inst, model_path, cfg)
    try:
        srv.start()
    except RuntimeError as e:
        err(str(e))
        return 1
    ok(f"Процесс запущен (PID {srv.proc.pid if srv.proc else '?'}), порт {srv.port}")
    Mascot.run()          # маскот пробегает, пока грузится модель
    ok_ready = srv.wait_ready()
    retried_cpu = False
    if not ok_ready:
        tail = srv.log_tail(120)
        err("Модель не загрузилась. Последние строки лога:")
        print(tail)
        srv.stop()
        oom_hint = bool(re.search(
            r"(out of memory|cudaMalloc|cuda error|cuda out of memory|vram|hip error|"
            r"vk::DeviceLostError|vulkan.*memory|ggml_backend_cuda_buffer_type_alloc_buffer|"
            r"failed to alloc|insufficient memory|killed process|\\boom\\b|metal.*alloc)",
            tail, re.I))
        should_fallback = (not explicit_gpu) and cfg_is_auto and int(cfg.get("gpu_layers", 0)) != 0
        if should_fallback:
            reason = "нехватка VRAM/памяти GPU" if oom_hint else "автоподбор GPU не подошёл этой системе"
            warn(f"Похоже, {reason}. Пробую перезапуск на CPU (gpu_layers=0)...")
            cfg["gpu_layers"] = 0
            srv = ServerProcess(inst, model_path, cfg)
            try:
                srv.start()
                ok(f"Процесс llama-server (PID {srv.proc.pid if srv.proc else '?'}), порт {srv.port}, режим CPU")
                Mascot.run()
                ok_ready = srv.wait_ready()
            except Exception as e:
                err(f"Повторный запуск на CPU не удался: {e}")
                ok_ready = False
            if ok_ready:
                retried_cpu = True
                ok(f"Модель запущена на CPU (fallback). API: {srv.base}/v1  (совместимо с OpenAI)")
                Mascot.jump("proud")
            else:
                err("Модель не загрузилась даже в CPU-режиме. Смотри лог:")
                print(srv.log_tail(80))
                srv.stop()
                return 1
        if not ok_ready and not retried_cpu:
            if args.gpu_layers is None and int(cfg.get("gpu_layers", 0)) != 0:
                warn("Если это нехватка VRAM: запусти с --gpu-layers 0 (только CPU) или выбери меньшую модель.")
            elif oom_hint:
                warn("Похоже на нехватку VRAM. Попробуй --gpu-layers 0 или меньшую модель.")
            return 1
    if ok_ready and not retried_cpu:
        ok(f"Модель загружена. API: {srv.base}/v1  (совместимо с OpenAI)")
        Mascot.jump("proud")

    if args.server_only:
        note("Режим --server-only: Ctrl+C — остановить сервер.")
        try:
            while True:
                time.sleep(1)
                if srv.proc and srv.proc.poll() is not None:
                    err("llama-server завершился.")
                    return 1
        except KeyboardInterrupt:
            print()
            return 0
        finally:
            srv.stop()

    # 5) чат ----------------------------------------------------------------
    journal = UndoJournal(P["undo"])
    tools = AgentTools(workdir, journal, approve=bool(cfg.get("approve", True)),
                       home=P["home"], sandbox=bool(args.sandbox),
                       max_result=max(1000, int(args.max_result or MAX_TOOL_RESULT)),
                       auto_lint=bool(cfg.get("auto_lint")),
                       auto_tests=bool(cfg.get("auto_tests")),
                       review_diff=bool(cfg.get("review_diff")))
    if args.readonly or cfg.get("readonly"):
        tools.readonly = True
        tools.approve = True
        cfg["readonly"] = True
    if args.yes and tools.readonly:
        warn("--yes и режим «только чтение» противоречат друг другу: побеждает readonly. "
             "Снять ограничение в чате: /readonly off")
    client = ChatClient(srv.base, cfg.get("api_key", ""),
                        temperature=float(cfg.get("temperature") or args.temperature))
    session = ChatSession(client, tools, cfg, srv, model_path)
    tools.on_approve = session._ask_approval

    # 5.4) бесчатовые режимы улучшения: --review и --improve
    if args.review and not (args.dry_run or args.prompt):
        rule("Статическое ревью проекта")
        report = health_report(workdir)
        print(report)
        print()
        ok_, out = tools.t_review(target=".", limit=80)
        print(out) if ok_ else warn(out)
        srv.stop()
        return 0
    if args.improve is not None and not (args.dry_run or args.prompt):
        rule("Режим улучшения (--improve)")
        session._cmd_improve(args.improve or "")
        srv.stop()
        return 0

    # 5.5) режим «одна задача и выход» (--dry-run / --prompt)
    if args.dry_run or args.prompt:
        task = args.prompt
        if not task and not sys.stdin.isatty():
            task = sys.stdin.read().strip()
        if not task:
            err("Для --dry-run нужна задача: --prompt \"текст\" или текст в stdin.")
            srv.stop()
            return 2
        rule("Запуск задачи без чата")
        note(f"Задача: {_clip(task, 300)}")
        try:
            session.send(task)
        except KeyboardInterrupt:
            print()
            warn("Прервано.")
        finally:
            srv.stop()
        return 0

    rule("Чат с агентом")
    note(f"Рабочая папка: {C.BOLD}{workdir}{C.RESET}")
    extra = []
    if tools.sandbox:
        extra.append("песочница")
    if tools.readonly:
        extra.append("только чтение")
    note(f"Подтверждения правок: {'ДА' if tools.approve else 'нет (--yes)'} — меняется /yes, /ask"
         + (f"; режим: {', '.join(extra)}" if extra else ""))
    modes = [n for n, on in (("авто-lint", tools.auto_lint), ("авто-тесты", tools.auto_tests),
                             ("ревью изменений", tools.review_diff)) if on]
    if modes:
        note("Умные режимы: " + ", ".join(modes))
    try:
        repl(session)
    finally:
        print()
        note("Останавливаю llama-server…")
        srv.stop()
        session._autosave("закрытие")
        ok("Готово. До встречи!")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print()
        raise SystemExit(130)
