# stai (Rust)

Это ветка `rust` — полный переписанный на Rust вариант проекта `stai` (локальный терминальный ИИ-агент для llama.cpp).

## Что сохранено

- CLI и REPL: `/help`, `/scan`, `/stats`, `/health`, `/lint`, `/secrets`, `/review`, `/fix`, `/modes`, `/memory`, `/sessions`, `/resume`, `/profile`, `/export`, `/server`, `/cwd`, `/model`, `/readonly`, `/yes`/`/ask`.
- Инструменты агента (29): `read_file`, `write_file`, `edit_file`, `apply_patch`, `apply_edits`, `list_dir`, `glob`, `grep`, `run_shell`, `web_fetch`, `todo_write`, `file_info`, `tree`, `copy_path`, `move_path`, `delete_path`, `mkdir`, `git`, `search_code`, `project_scan`, `remember`, `lint`, `run_tests`, `deps`, `stats`, `scaffold`, `auto_fix`, `review`, `secrets_scan`.
- Подтверждения опасных действий, режим `readonly`, блокировка опасных shell/git-команд, поиск секретов, авто-исправление оформления, ревью diff, память проекта, сессии, профили.
- Запуск локального `llama-server` (OpenAI-compatible `/v1/chat/completions`) и работа с локальными GGUF-моделями / HF URL.

## Сборка

```bash
cargo build --release
./target/release/stai --help
```

## Запуск

```bash
./target/release/stai --model /path/to/model.gguf --cwd /path/to/project
# или
./target/release/stai --model https://huggingface.co/.../resolve/main/model.gguf
```

Опции: `--model`, `--cwd`, `--yes`, `--readonly`, `--ctx`, `--threads`, `--gpu-layers`, `--port`, `--temperature`, `--home`, `--prompt`, `--server-only`, `--profile`, `--init`, `--name`.

## Примечание

Это Rust-порт оригинального Python-проекта `local_agent.py`. Оригинальный файл сохранён в репозитории для истории.
