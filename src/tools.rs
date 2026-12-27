use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::io::Read;
use crate::{util, safety, config::{Paths, Config}};

#[derive(Clone)]
pub struct ToolCtx {
    pub workspace: PathBuf,
    pub paths: Paths,
    pub cfg: Config,
    pub approve_all: bool,
}

pub struct ToolResult {
    pub ok: bool,
    pub text: String,
}

impl ToolResult { pub fn ok(t: impl Into<String>) -> Self { Self{ok:true, text:t.into()} } pub fn err(t: impl Into<String>) -> Self { Self{ok:false, text:t.into()} } }

fn resolve(ctx: &ToolCtx, p: &str) -> Result<PathBuf, String> {
    if p.trim().is_empty() { return Err("путь пустой".into()); }
    let raw = PathBuf::from(p);
    let full = if raw.is_absolute() { raw } else { ctx.workspace.join(raw) };
    let norm = full.components().collect::<PathBuf>();
    // sandbox: when readonly or always? follow python: sandbox flag not in our cfg but readonly implies caution; we enforce workspace for safety by default
    if !util::is_inside(&norm, &ctx.workspace) {
        // allow if explicitly absolute and exists? be safe: block outside workspace
        return Err(format!("путь вне рабочей папки: {}", norm.display()));
    }
    Ok(norm)
}

fn read_file_text(p: &Path, offset: usize, limit: usize) -> Result<String, String> {
    let bytes = std::fs::read(p).map_err(|e| format!("не удалось прочитать {}: {}", p.display(), e))?;
    if util::is_binary(&bytes) { return Err("файл выглядит бинарным".into()); }
    let s = String::from_utf8_lossy(&bytes).to_string();
    let lines: Vec<&str> = s.lines().collect();
    let start = offset.saturating_sub(1).min(lines.len());
    let end = (start + limit).min(lines.len());
    let mut out = String::new();
    for (i, line) in lines[start..end].iter().enumerate() {
        out.push_str(&format!("{:>6} | {}\n", start + i + 1, line));
    }
    if end < lines.len() { out.push_str(&format!("... (показано {}-{} из {} строк)\n", start+1, end, lines.len())); }
    Ok(out)
}

pub fn tool_specs() -> Vec<Value> {
    let mut v = Vec::new();
    let mut add = |name:&str, desc:&str, params:Value| {
        v.push(json!({"type":"function","function":{"name":name,"description":desc,"parameters":params}}));
    };
    add("read_file","Прочитать текстовый файл (offset/limit по строкам).", json!({"type":"object","properties":{"path":{"type":"string"},"offset":{"type":"integer"},"limit":{"type":"integer"}},"required":["path"]}));
    add("write_file","Создать/перезаписать файл.", json!({"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"}},"required":["path","content"]}));
    add("edit_file","Точная замена old_string->new_string (должна быть уникальной).", json!({"type":"object","properties":{"path":{"type":"string"},"old_string":{"type":"string"},"new_string":{"type":"string"}},"required":["path","old_string","new_string"]}));
    add("apply_patch","Применить unified diff (несколько файлов).", json!({"type":"object","properties":{"patch":{"type":"string"}},"required":["patch"]}));
    add("list_dir","Список файлов/папок.", json!({"type":"object","properties":{"path":{"type":"string"}},"required":[]}));
    add("glob","Найти файлы по glob-шаблону.", json!({"type":"object","properties":{"pattern":{"type":"string"},"path":{"type":"string"}},"required":["pattern"]}));
    add("grep","Поиск regex по файлам.", json!({"type":"object","properties":{"pattern":{"type":"string"},"path":{"type":"string"},"include":{"type":"string"},"limit":{"type":"integer"}},"required":["pattern"]}));
    add("run_shell","Выполнить shell-команду в рабочей папке.", json!({"type":"object","properties":{"command":{"type":"string"},"timeout":{"type":"integer"}},"required":["command"]}));
    add("web_fetch","Скачать URL и вернуть текст.", json!({"type":"object","properties":{"url":{"type":"string"},"limit":{"type":"integer"}},"required":["url"]}));
    add("todo_write","Записать список задач.", json!({"type":"object","properties":{"todos":{"type":"array","items":{"type":"object","properties":{"content":{"type":"string"},"status":{"type":"string"}},"required":["content","status"]}}},"required":["todos"]}));
    add("file_info","Информация о файле/папке.", json!({"type":"object","properties":{"path":{"type":"string"}},"required":["path"]}));
    add("tree","Дерево папок.", json!({"type":"object","properties":{"path":{"type":"string"},"depth":{"type":"integer"}},"required":[]}));
    add("copy_path","Скопировать файл/папку.", json!({"type":"object","properties":{"src":{"type":"string"},"dst":{"type":"string"}},"required":["src","dst"]}));
    add("move_path","Переместить/переименовать.", json!({"type":"object","properties":{"src":{"type":"string"},"dst":{"type":"string"}},"required":["src","dst"]}));
    add("delete_path","Удалить файл/папку.", json!({"type":"object","properties":{"path":{"type":"string"}},"required":["path"]}));
    add("mkdir","Создать папку.", json!({"type":"object","properties":{"path":{"type":"string"}},"required":["path"]}));
    add("apply_edits","Несколько замен за раз (атомарно).", json!({"type":"object","properties":{"edits":{"type":"array","items":{"type":"object","properties":{"path":{"type":"string"},"old_string":{"type":"string"},"new_string":{"type":"string"}},"required":["path","old_string","new_string"]}}},"required":["edits"]}));
    add("git","Git-операции (status/diff/log/add/commit/...).", json!({"type":"object","properties":{"op":{"type":"string"},"args":{"type":"array","items":{"type":"string"}},"message":{"type":"string"}},"required":["op"]}));
    add("search_code","Ранжированный поиск по коду.", json!({"type":"object","properties":{"query":{"type":"string"},"path":{"type":"string"},"limit":{"type":"integer"}},"required":["query"]}));
    add("project_scan","Профиль проекта.", json!({"type":"object","properties":{"path":{"type":"string"}},"required":[]}));
    add("remember","Запомнить факт в память проекта.", json!({"type":"object","properties":{"fact":{"type":"string"}},"required":["fact"]}));
    add("lint","Проверка синтаксиса (python/json).", json!({"type":"object","properties":{"path":{"type":"string"}},"required":[]}));
    add("run_tests","Запустить тесты проекта.", json!({"type":"object","properties":{"runner":{"type":"string"}},"required":[]}));
    add("deps","Показать зависимости проекта.", json!({"type":"object","properties":{"action":{"type":"string"}},"required":[]}));
    add("stats","Статистика проекта.", json!({"type":"object","properties":{"path":{"type":"string"}},"required":[]}));
    add("scaffold","Создать шаблон проекта.", json!({"type":"object","properties":{"template":{"type":"string"},"name":{"type":"string"},"path":{"type":"string"}},"required":["template","name"]}));
    add("auto_fix","Авто-исправление оформления (trailing spaces, EOF, CRLF).", json!({"type":"object","properties":{"path":{"type":"string"},"check":{"type":"boolean"}},"required":[]}));
    add("review","Статическое ревью diff или файла.", json!({"type":"object","properties":{"target":{"type":"string"}},"required":[]}));
    add("secrets_scan","Поиск секретов в проекте.", json!({"type":"object","properties":{"path":{"type":"string"}},"required":[]}));
    v
}

fn confirm_write(ctx: &mut ToolCtx, action: &str, detail: &str) -> Result<bool, String> {
    if ctx.approve_all || !ctx.cfg.approve { return Ok(true); }
    eprintln!("\n\x1b[33m[подтверждение]\x1b[0m {}" , action);
    if !detail.is_empty() { eprintln!("{}", util::truncate(detail, 4000)); }
    match util::confirm_ynan("Разрешить?") {
        'a' => { ctx.approve_all = true; Ok(true) }
        'y' => Ok(true),
        _ => Ok(false),
    }
}

fn ensure_not_readonly(ctx: &ToolCtx, name: &str) -> Result<(), String> {
    if ctx.cfg.readonly { return Err(format!("режим readonly: инструмент '{}' запрещён", name)); }
    Ok(())
}

pub fn run_tool(ctx: &mut ToolCtx, name: &str, args: &Value) -> ToolResult {
    let r = dispatch(ctx, name, args);
    match r {
        Ok(s) => ToolResult::ok(util::truncate(&s, 200_000)),
        Err(e) => ToolResult::err(e),
    }
}

fn arg_str<'a>(args: &'a Value, k: &str) -> &'a str { args.get(k).and_then(|v| v.as_str()).unwrap_or("") }
fn arg_u64(args: &Value, k: &str, d: u64) -> u64 { args.get(k).and_then(|v| v.as_u64()).unwrap_or(d) }

fn dispatch(ctx: &mut ToolCtx, name: &str, args: &Value) -> Result<String, String> {
    match name {
        "read_file" => {
            let p = resolve(ctx, arg_str(args, "path"))?;
            let offset = arg_u64(args, "offset", 1) as usize;
            let limit = arg_u64(args, "limit", 2000) as usize;
            read_file_text(&p, offset, limit)
        }
        "write_file" => {
            ensure_not_readonly(ctx, name)?;
            let p = resolve(ctx, arg_str(args, "path"))?;
            let content = arg_str(args, "content").to_string();
            let detail = format!("write {} ({} байт)", util::rel(&p,&ctx.workspace), content.len());
            if !confirm_write(ctx, &detail, "")? { return Err("отменено пользователем".into()); }
            if let Some(parent) = p.parent() { std::fs::create_dir_all(parent).map_err(|e| e.to_string())?; }
            let content = if p.exists() {
                let old = std::fs::read_to_string(&p).unwrap_or_default();
                let eol = util::detect_eol(&old);
                util::apply_eol(&util::normalize_newlines(&content), eol)
            } else { content };
            util::write_string(&p, &content).map_err(|e| e.to_string())?;
            Ok(format!("ok: записано {} ({} байт)", util::rel(&p,&ctx.workspace), content.len()))
        }
        "edit_file" => {
            ensure_not_readonly(ctx, name)?;
            let p = resolve(ctx, arg_str(args, "path"))?;
            let old = arg_str(args, "old_string");
            let new = arg_str(args, "new_string");
            let src = std::fs::read_to_string(&p).map_err(|e| format!("не удалось прочитать: {}", e))?;
            let count = src.matches(old).count();
            if count == 0 { return Err("old_string не найден".into()); }
            if count > 1 { return Err(format!("old_string найден {} раз, нужен уникальный фрагмент", count)); }
            let eol = util::detect_eol(&src);
            let new_src = src.replacen(old, new, 1);
            let new_src = util::apply_eol(&util::normalize_newlines(&new_src), eol);
            let detail = format!("edit {}", util::rel(&p,&ctx.workspace));
            if !confirm_write(ctx, &detail, &preview_diff(old, new))? { return Err("отменено пользователем".into()); }
            util::write_string(&p, &new_src).map_err(|e| e.to_string())?;
            Ok(format!("ok: обновлён {}", util::rel(&p,&ctx.workspace)))
        }
        "apply_edits" => {
            ensure_not_readonly(ctx, name)?;
            let edits = args.get("edits").and_then(|v| v.as_array()).ok_or("edits должен быть массивом")?;
            // validate all first
            struct E { path: PathBuf, old: String, new: String, src: String, out: String }
            let mut plan: Vec<E> = Vec::new();
            for e in edits {
                let p = resolve(ctx, e.get("path").and_then(|v| v.as_str()).unwrap_or(""))?;
                let old = e.get("old_string").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let new = e.get("new_string").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let src = std::fs::read_to_string(&p).map_err(|er| format!("{}: {}", p.display(), er))?;
                let count = src.matches(&old).count();
                if count != 1 { return Err(format!("{}: old_string найден {} раз (нужен 1)", util::rel(&p,&ctx.workspace), count)); }
                let eol = util::detect_eol(&src);
                let out = util::apply_eol(&util::normalize_newlines(&src.replacen(&old, &new, 1)), eol);
                plan.push(E{path:p, old, new, src, out});
            }
            let detail = format!("apply_edits: {} файлов", plan.len());
            if !confirm_write(ctx, &detail, "")? { return Err("отменено пользователем".into()); }
            for e in &plan { util::write_string(&e.path, &e.out).map_err(|er| er.to_string())?; }
            Ok(format!("ok: применено {} правок", plan.len()))
        }
        "list_dir" => {
            let p = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            let mut items: Vec<_> = std::fs::read_dir(&p).map_err(|e| e.to_string())?.filter_map(|e| e.ok()).collect();
            items.sort_by_key(|e| e.file_name());
            let mut out = String::new();
            for e in items.iter().take(500) {
                let md = e.metadata().ok();
                let is_dir = md.as_ref().map(|m| m.is_dir()).unwrap_or(false);
                let size = md.as_ref().map(|m| m.len()).unwrap_or(0);
                let name = e.file_name().to_string_lossy().to_string();
                if is_dir { out.push_str(&format!("[dir]  {}\n", name)); }
                else { out.push_str(&format!("[file] {:>8}  {}\n", util::fmt_bytes(size), name)); }
            }
            if out.is_empty() { out = "(пусто)".into(); }
            Ok(out)
        }
        "glob" => {
            let pattern = arg_str(args, "pattern");
            let base = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            let pat = globset::Glob::new(pattern).map_err(|e| e.to_string())?.compile_matcher();
            let mut out = Vec::new();
            for entry in walkdir::WalkDir::new(&base).into_iter().filter_map(|e| e.ok()) {
                if entry.file_type().is_file() {
                    let rel = entry.path().strip_prefix(&base).unwrap_or(entry.path());
                    if pat.is_match(rel) || pat.is_match(entry.path()) {
                        out.push(util::rel(entry.path(), &ctx.workspace));
                        if out.len() >= 500 { break; }
                    }
                }
            }
            out.sort();
            Ok(if out.is_empty() { "ничего не найдено".into() } else { out.join("\n") })
        }
        "grep" => {
            let pattern = arg_str(args, "pattern");
            let base = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            let include = arg_str(args, "include");
            let limit = arg_u64(args, "limit", 200) as usize;
            let re = regex::Regex::new(pattern).map_err(|e| format!("bad regex: {}", e))?;
            let include_glob = if include.is_empty() { None } else { Some(globset::Glob::new(include).map_err(|e| e.to_string())?.compile_matcher()) };
            let mut out = String::new();
            let mut n = 0usize;
            'outer: for entry in walkdir::WalkDir::new(&base).into_iter().filter_map(|e| e.ok()) {
                if !entry.file_type().is_file() { continue; }
                let rel = entry.path().strip_prefix(&base).unwrap_or(entry.path());
                if let Some(g) = &include_glob { if !g.is_match(rel) && !g.is_match(entry.file_name()) { continue; } }
                if let Ok(bytes) = std::fs::read(entry.path()) {
                    if util::is_binary(&bytes) { continue; }
                    let s = String::from_utf8_lossy(&bytes);
                    for (i, line) in s.lines().enumerate() {
                        if re.is_match(line) {
                            out.push_str(&format!("{}:{}: {}\n", util::rel(entry.path(), &ctx.workspace), i+1, line));
                            n += 1;
                            if n >= limit { break 'outer; }
                        }
                    }
                }
            }
            if out.is_empty() { Ok("совпадений не найдено".into()) } else { Ok(out) }
        }
        "mkdir" => {
            ensure_not_readonly(ctx, name)?;
            let p = resolve(ctx, arg_str(args,"path"))?;
            if !confirm_write(ctx, &format!("mkdir {}", util::rel(&p,&ctx.workspace)), "")? { return Err("отменено".into()); }
            std::fs::create_dir_all(&p).map_err(|e| e.to_string())?;
            Ok(format!("ok: {}", util::rel(&p,&ctx.workspace)))
        }
        "delete_path" => {
            ensure_not_readonly(ctx, name)?;
            let p = resolve(ctx, arg_str(args,"path"))?;
            if !confirm_write(ctx, &format!("delete {}", util::rel(&p,&ctx.workspace)), "Удаление необратимо (кроме /undo в сессии).")? { return Err("отменено".into()); }
            if p.is_dir() { std::fs::remove_dir_all(&p).map_err(|e| e.to_string())?; }
            else { std::fs::remove_file(&p).map_err(|e| e.to_string())?; }
            Ok(format!("ok: удалён {}", util::rel(&p,&ctx.workspace)))
        }
        "move_path" => {
            ensure_not_readonly(ctx, name)?;
            let src = resolve(ctx, arg_str(args,"src"))?;
            let dst = resolve(ctx, arg_str(args,"dst"))?;
            if !confirm_write(ctx, &format!("move {} -> {}", util::rel(&src,&ctx.workspace), util::rel(&dst,&ctx.workspace)), "")? { return Err("отменено".into()); }
            if let Some(parent) = dst.parent() { std::fs::create_dir_all(parent).map_err(|e| e.to_string())?; }
            std::fs::rename(&src, &dst).map_err(|e| e.to_string())?;
            Ok("ok".into())
        }
        "copy_path" => {
            ensure_not_readonly(ctx, name)?;
            let src = resolve(ctx, arg_str(args,"src"))?;
            let dst = resolve(ctx, arg_str(args,"dst"))?;
            if !confirm_write(ctx, &format!("copy {} -> {}", util::rel(&src,&ctx.workspace), util::rel(&dst,&ctx.workspace)), "")? { return Err("отменено".into()); }
            if src.is_dir() { copy_dir_recursive(&src, &dst).map_err(|e| e.to_string())?; }
            else { if let Some(parent) = dst.parent() { std::fs::create_dir_all(parent).map_err(|e| e.to_string())?; } std::fs::copy(&src, &dst).map_err(|e| e.to_string())?; }
            Ok("ok".into())
        }
        "file_info" => {
            let p = resolve(ctx, arg_str(args,"path"))?;
            let md = std::fs::metadata(&p).map_err(|e| e.to_string())?;
            let mut out = format!("path: {}\nsize: {} ({})\nis_dir: {}\n", util::rel(&p,&ctx.workspace), md.len(), util::fmt_bytes(md.len()), md.is_dir());
            if md.is_file() {
                if let Ok(bytes) = std::fs::read(&p) {
                    let bin = util::is_binary(&bytes);
                    out.push_str(&format!("binary: {}\n", bin));
                    if !bin {
                        let s = String::from_utf8_lossy(&bytes);
                        out.push_str(&format!("lines: {}\n", s.lines().count()));
                        out.push_str(&format!("sha256: {}\n", util::sha256_bytes(&bytes)));
                    }
                }
            }
            Ok(out)
        }
        "tree" => {
            let base = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            let depth = arg_u64(args,"depth", 4) as usize;
            let mut out = String::new();
            for entry in walkdir::WalkDir::new(&base).max_depth(depth).into_iter().filter_map(|e| e.ok()) {
                let rel = entry.path().strip_prefix(&base).unwrap_or(entry.path());
                let n = rel.components().count();
                if n == 0 { continue; }
                let indent = "  ".repeat(n.saturating_sub(1));
                let name = entry.file_name().to_string_lossy();
                if entry.file_type().is_dir() { out.push_str(&format!("{}{}/\n", indent, name)); }
                else { out.push_str(&format!("{}{}\n", indent, name)); }
                if out.len() > 60_000 { out.push_str("... (обрезано)\n"); break; }
            }
            Ok(if out.is_empty() { "(пусто)".into() } else { out })
        }
        "run_shell" => {
            ensure_not_readonly(ctx, name)?;
            let cmd = arg_str(args, "command");
            if cmd.trim().is_empty() { return Err("command пустой".into()); }
            let dangers = safety::dangerous_patterns(cmd);
            let mut detail = format!("shell: {}", cmd);
            if !dangers.is_empty() { detail.push_str(&format!("\n⚠ опасные паттерны: {}", dangers.join(", "))); }
            if !confirm_write(ctx, &detail, "")? { return Err("отменено".into()); }
            let timeout = arg_u64(args, "timeout", 180) as u64;
            run_shell(cmd, &ctx.workspace, timeout)
        }
        "git" => {
            let op = arg_str(args, "op");
            let extra: Vec<String> = args.get("args").and_then(|v| v.as_array()).map(|a| a.iter().filter_map(|x| x.as_str().map(|s| s.to_string())).collect()).unwrap_or_default();
            let mut argv: Vec<String> = vec![op.to_string()];
            argv.extend(extra);
            let mutating = safety::is_git_mutating(args) || matches!(op, "add"|"commit"|"push"|"pull"|"checkout"|"switch"|"restore"|"reset"|"clean"|"stash"|"merge"|"rebase"|"cherry-pick"|"apply"|"rm"|"mv");
            if mutating {
                ensure_not_readonly(ctx, name)?;
                let detail = format!("git {}", argv.join(" "));
                if !confirm_write(ctx, &detail, "")? { return Err("отменено".into()); }
            }
            let mut cmd = Command::new("git");
            cmd.current_dir(&ctx.workspace);
            // handle commit message specially
            if op == "commit" {
                let msg = arg_str(args, "message");
                cmd.arg("commit");
                if !msg.is_empty() { cmd.arg("-m").arg(msg); }
                for a in args.get("args").and_then(|v| v.as_array()).into_iter().flatten().filter_map(|x| x.as_str()) { cmd.arg(a); }
            } else {
                for a in &argv { cmd.arg(a); }
            }
            let out = cmd.output().map_err(|e| format!("git не запустился: {}", e))?;
            let mut s = String::new();
            s.push_str(&String::from_utf8_lossy(&out.stdout));
            s.push_str(&String::from_utf8_lossy(&out.stderr));
            if out.status.success() { Ok(if s.trim().is_empty() { "ok".into() } else { s }) }
            else { Err(format!("git exit {}:\n{}", out.status.code().unwrap_or(-1), s)) }
        }
        "web_fetch" => {
            let url = arg_str(args, "url");
            if !(url.starts_with("http://") || url.starts_with("https://")) { return Err("только http/https".into()); }
            let limit = arg_u64(args,"limit", 120_000) as usize;
            let resp = ureq::get(url).set("User-Agent", "stai/2.3").timeout(std::time::Duration::from_secs(20)).call().map_err(|e| e.to_string())?;
            let mut body = String::new();
            resp.into_reader().take((limit as u64) + 1).read_to_string(&mut body).map_err(|e| e.to_string())?;
            let text = html_to_text(&body);
            Ok(util::truncate(&text, limit))
        }
        "todo_write" => {
            let todos = args.get("todos").and_then(|v| v.as_array()).ok_or("todos должен быть массивом")?;
            let mut out = String::new();
            for t in todos {
                let content = t.get("content").and_then(|v| v.as_str()).unwrap_or("");
                let status = t.get("status").and_then(|v| v.as_str()).unwrap_or("pending");
                let mark = match status { "completed"|"done" => "[x]", "in_progress" => "[~]", "cancelled" => "[-]", _ => "[ ]" };
                out.push_str(&format!("{} {}\n", mark, content));
            }
            Ok(out)
        }
        "remember" => {
            let fact = arg_str(args, "fact");
            let ok = crate::session::append_memory(&ctx.paths, fact).map_err(|e| e.to_string())?;
            Ok(if ok { "запомнил".into() } else { "уже было / пусто".into() })
        }
        "search_code" => {
            let query = arg_str(args, "query").to_lowercase();
            let base = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            let limit = arg_u64(args,"limit", 40) as usize;
            let mut hits: Vec<(i64, String)> = Vec::new();
            for entry in walkdir::WalkDir::new(&base).into_iter().filter_map(|e| e.ok()) {
                if !entry.file_type().is_file() { continue; }
                let p = entry.path();
                if let Ok(bytes) = std::fs::read(p) {
                    if util::is_binary(&bytes) { continue; }
                    let s = String::from_utf8_lossy(&bytes).to_lowercase();
                    let mut score = 0i64;
                    for tok in query.split_whitespace() { let c = s.matches(tok).count() as i64; if c>0 { score += 10 + c.min(20); } }
                    if score > 0 {
                        // find a sample line
                        let orig = String::from_utf8_lossy(&bytes);
                        let mut sample = String::new();
                        for (i,line) in orig.lines().enumerate() {
                            let ll = line.to_lowercase();
                            if query.split_whitespace().any(|t| ll.contains(t)) { sample = format!("{}:{}: {}", util::rel(p,&ctx.workspace), i+1, util::clip(line.trim(), 160)); break; }
                        }
                        if sample.is_empty() { sample = util::rel(p,&ctx.workspace); }
                        hits.push((score, sample));
                    }
                }
            }
            hits.sort_by(|a,b| b.0.cmp(&a.0));
            let out: Vec<String> = hits.into_iter().take(limit).map(|(s,t)| format!("[{}] {}", s, t)).collect();
            Ok(if out.is_empty() { "ничего не найдено".into() } else { out.join("\n") })
        }
        "project_scan" => {
            let base = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            Ok(project_scan(&base))
        }
        "stats" => {
            let base = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            Ok(project_stats(&base))
        }
        "lint" => {
            let base = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            lint_project(&base)
        }
        "run_tests" => {
            ensure_not_readonly(ctx, name)?; // running may mutate? safer to gate; but user expects it. We'll allow but confirm.
            // Actually tests are execution; better treat as shell-like but separate. Keep simple: confirm.
            let runner = arg_str(args, "runner");
            let cmd = if !runner.is_empty() { runner.to_string() } else { detect_test_runner(&ctx.workspace).unwrap_or_else(|| "echo no test runner detected".into()) };
            if !confirm_write(ctx, &format!("run_tests: {}", cmd), "")? { return Err("отменено".into()); }
            run_shell(&cmd, &ctx.workspace, 300)
        }
        "deps" => {
            Ok(deps_report(&ctx.workspace))
        }
        "auto_fix" => {
            ensure_not_readonly(ctx, name)?;
            let base = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            let check = args.get("check").and_then(|v| v.as_bool()).unwrap_or(false);
            let detail = format!("auto_fix {}{}", util::rel(&base,&ctx.workspace), if check {" (check)"} else {""});
            if !check && !confirm_write(ctx, &detail, "")? { return Err("отменено".into()); }
            auto_fix(&base, check)
        }
        "review" => {
            let target = arg_str(args, "target");
            if target == "staged" || target == "diff" || target.is_empty() {
                // git diff
                let mut cmd = Command::new("git");
                cmd.current_dir(&ctx.workspace).arg("diff");
                if target == "staged" { cmd.arg("--staged"); }
                let out = cmd.output().map_err(|e| e.to_string())?;
                let diff = String::from_utf8_lossy(&out.stdout).to_string();
                Ok(review_diff_text(&diff))
            } else {
                let p = resolve(ctx, target)?;
                let s = std::fs::read_to_string(&p).map_err(|e| e.to_string())?;
                let mut findings = Vec::new();
                review_source(&util::rel(&p,&ctx.workspace), &s, &mut findings);
                Ok(if findings.is_empty() { "замечаний не найдено".into() } else { findings.join("\n") })
            }
        }
        "secrets_scan" => {
            let base = if arg_str(args,"path").is_empty() { ctx.workspace.clone() } else { resolve(ctx, arg_str(args,"path"))? };
            Ok(scan_secrets(&base))
        }
        "scaffold" => {
            ensure_not_readonly(ctx, name)?;
            let template = arg_str(args, "template");
            let name = arg_str(args, "name");
            let dest = if arg_str(args,"path").is_empty() { ctx.workspace.join(name) } else { resolve(ctx, arg_str(args,"path"))? };
            if !confirm_write(ctx, &format!("scaffold {} -> {}", template, util::rel(&dest,&ctx.workspace)), "")? { return Err("отменено".into()); }
            scaffold(&dest, template, name)
        }
        "apply_patch" => {
            ensure_not_readonly(ctx, name)?;
            let patch = arg_str(args, "patch");
            if patch.trim().is_empty() { return Err("patch пустой".into()); }
            if !confirm_write(ctx, "apply_patch", &util::truncate(patch, 2000))? { return Err("отменено".into()); }
            apply_unified_patch(&ctx.workspace, patch)
        }
        _ => Err(format!("неизвестный инструмент: {}", name)),
    }
}

fn preview_diff(old: &str, new: &str) -> String {
    let mut out = String::new();
    for line in old.lines().take(20) { out.push_str(&format!("-{}\n", line)); }
    for line in new.lines().take(20) { out.push_str(&format!("+{}\n", line)); }
    out
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(dst)?;
    for e in std::fs::read_dir(src)? {
        let e = e?;
        let sp = e.path();
        let dp = dst.join(e.file_name());
        if sp.is_dir() { copy_dir_recursive(&sp, &dp)?; } else { std::fs::copy(&sp, &dp)?; }
    }
    Ok(())
}

fn run_shell(cmd: &str, cwd: &Path, timeout: u64) -> Result<String, String> {
    let mut c = if cfg!(windows) {
        let mut c = Command::new("cmd");
        c.arg("/C").arg(cmd);
        c
    } else {
        let mut c = Command::new("bash");
        c.arg("-lc").arg(cmd);
        c
    };
    c.current_dir(cwd);
    c.stdout(std::process::Stdio::piped());
    c.stderr(std::process::Stdio::piped());
    let mut child = c.spawn().map_err(|e| format!("не удалось запустить: {}", e))?;
    let start = std::time::Instant::now();
    loop {
        if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
            let mut out = String::new();
            if let Some(mut so) = child.stdout.take() { let mut s=String::new(); let _=so.read_to_string(&mut s); out.push_str(&s); }
            if let Some(mut se) = child.stderr.take() { let mut s=String::new(); let _=se.read_to_string(&mut s); out.push_str(&s); }
            let code = status.code().unwrap_or(-1);
            out.push_str(&format!("\n[exit {}]", code));
            return Ok(out);
        }
        if start.elapsed().as_secs() > timeout {
            let _ = child.kill();
            return Err(format!("таймаут {}с, команда остановлена", timeout));
        }
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
}

fn html_to_text(html: &str) -> String {
    let re_br = regex::Regex::new(r"(?is)<br\s*/?>").unwrap();
    let re_p = regex::Regex::new(r"(?is)</p>|</div>|</li>|</h[1-6]>|</tr>").unwrap();
    let re_tags = regex::Regex::new(r"(?is)<[^>]+>").unwrap();
    let s = re_br.replace_all(html, "\n");
    let s = re_p.replace_all(&s, "\n");
    let s = re_tags.replace_all(&s, "");
    let s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"").replace("&#39;", "'");
    let mut out = Vec::new();
    for line in s.lines() {
        let t = line.trim();
        if !t.is_empty() { out.push(t.to_string()); }
    }
    out.join("\n")
}

fn project_scan(base: &Path) -> String {
    let mut files = 0u64; let mut dirs = 0u64; let mut total = 0u64;
    let mut by_ext: std::collections::BTreeMap<String, (u64,u64)> = std::collections::BTreeMap::new();
    let mut has = |name:&str| base.join(name).exists();
    for entry in walkdir::WalkDir::new(base).into_iter().filter_map(|e| e.ok()) {
        if entry.file_type().is_dir() { dirs+=1; continue; }
        files+=1;
        let size = entry.metadata().map(|m| m.len()).unwrap_or(0);
        total += size;
        let ext = entry.path().extension().and_then(|s| s.to_str()).unwrap_or("").to_lowercase();
        let e = by_ext.entry(if ext.is_empty(){"(noext)".into()} else {ext}).or_insert((0,0));
        e.0+=1; e.1+=size;
    }
    let mut kinds = Vec::new();
    if has("Cargo.toml") { kinds.push("Rust"); }
    if has("pyproject.toml") || has("requirements.txt") || has("setup.py") { kinds.push("Python"); }
    if has("package.json") { kinds.push("Node.js"); }
    if has("go.mod") { kinds.push("Go"); }
    if has("pom.xml") || has("build.gradle") { kinds.push("Java"); }
    let mut out = format!("Папка: {}\nФайлов: {}, папок: {}, размер: {}\nТип: {}\n", base.display(), files, dirs, util::fmt_bytes(total), if kinds.is_empty(){"не определён".into()} else {kinds.join(", ")});
    let mut exts: Vec<_> = by_ext.into_iter().collect();
    exts.sort_by(|a,b| b.1.0.cmp(&a.1.0));
    out.push_str("Расширения (топ):\n");
    for (ext,(n,sz)) in exts.into_iter().take(10) { out.push_str(&format!("  .{} — {} файлов, {}\n", ext, n, util::fmt_bytes(sz))); }
    out.push_str(&format!("README: {}\nТесты: {}\nCI: {}\n", has("README.md"), has("tests")||has("test"), has(".github/workflows")));
    out
}

fn project_stats(base: &Path) -> String {
    let mut total_files=0u64; let mut total_lines=0u64; let mut total_bytes=0u64;
    for entry in walkdir::WalkDir::new(base).into_iter().filter_map(|e| e.ok()) {
        if !entry.file_type().is_file() { continue; }
        if let Ok(bytes) = std::fs::read(entry.path()) {
            if util::is_binary(&bytes) { continue; }
            total_files+=1; total_bytes+=bytes.len() as u64;
            total_lines += String::from_utf8_lossy(&bytes).lines().count() as u64;
        }
    }
    format!("Файлов (текст): {}\nСтрок: {}\nРазмер: {}", total_files, total_lines, util::fmt_bytes(total_bytes))
}

fn lint_project(base: &Path) -> Result<String, String> {
    let mut ok=0u64; let mut bad: Vec<String> = Vec::new();
    for entry in walkdir::WalkDir::new(base).into_iter().filter_map(|e| e.ok()) {
        if !entry.file_type().is_file() { continue; }
        let p = entry.path();
        let ext = p.extension().and_then(|s| s.to_str()).unwrap_or("").to_lowercase();
        if ext == "json" {
            match std::fs::read_to_string(p) {
                Ok(s) => if let Err(e) = serde_json::from_str::<serde_json::Value>(&s) { bad.push(format!("{}: {}", util::rel(p,base), e)); } else { ok+=1; },
                Err(e) => bad.push(format!("{}: {}", util::rel(p,base), e)),
            }
        } else if ext == "py" {
            // basic syntax check via python if available
            let out = Command::new("python3").arg("-m").arg("py_compile").arg(p).output();
            if let Ok(o) = out { if o.status.success() { ok+=1; } else { bad.push(format!("{}: {}", util::rel(p,base), String::from_utf8_lossy(&o.stderr).trim())); } }
        } else if ext == "rs" {
            // skip heavy compile; just note
        }
    }
    let mut out = format!("Проверено: {} файлов\n", ok);
    if bad.is_empty() { out.push_str("Ошибок синтаксиса не найдено."); }
    else { out.push_str(&format!("Ошибки ({}):\n{}", bad.len(), bad.join("\n"))); }
    Ok(out)
}

fn detect_test_runner(base: &Path) -> Option<String> {
    if base.join("Cargo.toml").exists() { return Some("cargo test".into()); }
    if base.join("package.json").exists() { return Some("npm test --silent".into()); }
    if base.join("pytest.ini").exists() || base.join("tests").exists() || base.join("pyproject.toml").exists() { return Some("python3 -m pytest -q".into()); }
    if base.join("go.mod").exists() { return Some("go test ./...".into()); }
    None
}

fn deps_report(base: &Path) -> String {
    let mut out = String::new();
    if base.join("Cargo.toml").exists() {
        out.push_str("Cargo.toml найден. Зависимости управляются cargo.\n");
        if let Ok(s) = std::fs::read_to_string(base.join("Cargo.toml")) {
            let deps = s.lines().filter(|l| !l.trim().is_empty()).take(60).collect::<Vec<_>>().join("\n");
            out.push_str(&deps);
        }
    } else if base.join("requirements.txt").exists() {
        out.push_str("requirements.txt:\n");
        out.push_str(&std::fs::read_to_string(base.join("requirements.txt")).unwrap_or_default());
    } else if base.join("package.json").exists() {
        out.push_str("package.json найден (npm).\n");
    } else {
        out.push_str("Файл зависимостей не найден.");
    }
    out
}

fn auto_fix(base: &Path, check: bool) -> Result<String, String> {
    let mut changed: Vec<String> = Vec::new();
    for entry in walkdir::WalkDir::new(base).into_iter().filter_map(|e| e.ok()) {
        if !entry.file_type().is_file() { continue; }
        let p = entry.path();
        let ext = p.extension().and_then(|s| s.to_str()).unwrap_or("").to_lowercase();
        if !matches!(ext.as_str(), "rs"|"py"|"js"|"ts"|"tsx"|"md"|"toml"|"json"|"yaml"|"yml"|"sh"|"css"|"html") { continue; }
        if let Ok(bytes) = std::fs::read(p) {
            if util::is_binary(&bytes) { continue; }
            let s = String::from_utf8_lossy(&bytes).to_string();
            let norm = util::normalize_newlines(&s);
            let mut fixed: String = norm.lines().map(|l| l.trim_end_matches([' ','\t']).to_string()).collect::<Vec<_>>().join("\n");
            if !fixed.is_empty() && !fixed.ends_with('\n') { fixed.push('\n'); }
            // keep original eol? normalize to \n as fix
            if fixed != s {
                changed.push(util::rel(p, base));
                if !check { util::write_string(p, &fixed).map_err(|e| e.to_string())?; }
            }
        }
    }
    if changed.is_empty() { Ok("ничего менять не нужно".into()) }
    else { Ok(format!("{}: {} файлов\n{}", if check {"нужно поправить"} else {"исправлено"}, changed.len(), changed.join("\n"))) }
}

fn review_diff_text(diff: &str) -> String {
    if diff.trim().is_empty() { return "diff пустой".into(); }
    let mut findings: Vec<String> = Vec::new();
    let mut file = String::new();
    let mut added = 0usize;
    for line in diff.lines() {
        if line.starts_with("+++ b/") { file = line.trim_start_matches("+++ b/").to_string(); continue; }
        if !line.starts_with('+') || line.starts_with("+++") { continue; }
        added += 1;
        let l = &line[1..];
        let lower = l.to_lowercase();
        let f = if file.is_empty() { "diff".to_string() } else { file.clone() };
        if lower.contains("todo") || lower.contains("fixme") || lower.contains("xxx") { findings.push(format!("{}: TODO/FIXME: {}", f, util::clip(l.trim(), 140))); }
        if lower.contains("console.log(") || (lower.contains("print(") && f.ends_with(".py")) || lower.contains("dbg!(") { findings.push(format!("{}: отладочный вывод: {}", f, util::clip(l.trim(), 140))); }
        if lower.contains("pdb.set_trace") || lower.contains("breakpoint(") { findings.push(format!("{}: breakpoint: {}", f, util::clip(l.trim(), 140))); }
        if lower.contains("api_key") || lower.contains("secret") || lower.contains("password") { if lower.contains('=') { findings.push(format!("{}: возможно секрет: {}", f, util::clip(l.trim(), 140))); } }
        if lower.contains("unwrap()") && f.ends_with(".rs") { findings.push(format!("{}: unwrap() в добавленном коде: {}", f, util::clip(l.trim(), 140))); }
        if l.len() > 180 { findings.push(format!("{}: очень длинная строка ({} симв.)", f, l.len())); }
    }
    if findings.is_empty() { format!("замечаний не найдено (добавлено строк: {}).", added) }
    else { format!("Найдено {} замечаний:\n{}", findings.len(), findings.into_iter().take(60).collect::<Vec<_>>().join("\n")) }
}

fn review_source(name: &str, s: &str, findings: &mut Vec<String>) {
    for (i,line) in s.lines().enumerate() {
        let lower = line.to_lowercase();
        if lower.contains("todo") || lower.contains("fixme") { findings.push(format!("{}:{}: TODO/FIXME: {}", name, i+1, util::clip(line.trim(), 140))); }
        if lower.contains("pdb.set_trace") || lower.contains("breakpoint(") { findings.push(format!("{}:{}: breakpoint", name, i+1)); }
        if line.len() > 200 { findings.push(format!("{}:{}: длинная строка ({} симв.)", name, i+1, line.len())); }
    }
}

fn scan_secrets(base: &Path) -> String {
    let mut findings: Vec<String> = Vec::new();
    for entry in walkdir::WalkDir::new(base).into_iter().filter_map(|e| e.ok()) {
        if !entry.file_type().is_file() { continue; }
        let p = entry.path();
        if let Ok(bytes) = std::fs::read(p) {
            if util::is_binary(&bytes) { continue; }
            let s = String::from_utf8_lossy(&bytes);
            for (line_no, label) in safety::scan_secrets_text(&s) {
                findings.push(format!("{}:{}: {}", util::rel(p, base), line_no, label));
                if findings.len() >= 200 { break; }
            }
        }
        if findings.len() >= 200 { break; }
    }
    if findings.is_empty() { "секреты не найдены".into() } else { format!("Найдено {} подозрений:\n{}", findings.len(), findings.join("\n")) }
}

fn scaffold(dest: &Path, template: &str, name: &str) -> Result<String, String> {
    if dest.exists() { return Err("папка уже существует".into()); }
    std::fs::create_dir_all(dest).map_err(|e| e.to_string())?;
    match template {
        "python-cli" => {
            util::write_string(&dest.join("main.py"), &format!("# {}\n\ndef main():\n    print('Hello from {}')\n\nif __name__ == '__main__':\n    main()\n", name, name)).map_err(|e| e.to_string())?;
            util::write_string(&dest.join("README.md"), &format!("# {}\n\nPython CLI scaffold.\n", name)).map_err(|e| e.to_string())?;
        }
        "rust-cli" => {
            std::fs::create_dir_all(dest.join("src")).map_err(|e| e.to_string())?;
            util::write_string(&dest.join("Cargo.toml"), &format!("[package]\nname = \"{}\"\nversion = \"0.1.0\"\nedition = \"2021\"\n", name)).map_err(|e| e.to_string())?;
            util::write_string(&dest.join("src/main.rs"), "fn main() {\n    println!(\"Hello\");\n}\n").map_err(|e| e.to_string())?;
        }
        "web-static" => {
            util::write_string(&dest.join("index.html"), &format!("<!doctype html><html><head><meta charset='utf-8'><title>{}</title><link rel='stylesheet' href='styles.css'></head><body><h1>{}</h1><script src='script.js'></script></body></html>", name, name)).map_err(|e| e.to_string())?;
            util::write_string(&dest.join("styles.css"), "body{font-family:sans-serif;margin:2rem;}\n").map_err(|e| e.to_string())?;
            util::write_string(&dest.join("script.js"), "console.log('ok');\n").map_err(|e| e.to_string())?;
        }
        _ => return Err(format!("неизвестный шаблон: {}", template)),
    }
    Ok(format!("создан шаблон {} в {}", template, dest.display()))
}

// Very small unified-diff applier (single/ multiple files, @@ hunks, no fuzz)
fn apply_unified_patch(workspace: &Path, patch: &str) -> Result<String, String> {
    let lines: Vec<&str> = patch.lines().collect();
    let mut i = 0usize;
    let mut changed: Vec<String> = Vec::new();
    while i < lines.len() {
        if !lines[i].starts_with("--- ") { i+=1; continue; }
        let old_name = lines[i][4..].trim().trim_start_matches("a/");
        i+=1;
        if i >= lines.len() || !lines[i].starts_with("+++ ") { return Err("patch: ожидался +++".into()); }
        let new_name = lines[i][4..].trim().trim_start_matches("b/");
        i+=1;
        let path = if new_name != "/dev/null" { new_name } else { old_name };
        let path = path.trim();
        let full = workspace.join(path);
        let orig = if full.exists() { std::fs::read_to_string(&full).unwrap_or_default() } else { String::new() };
        let mut out_lines: Vec<String> = Vec::new();
        let mut src_lines: Vec<String> = orig.lines().map(|s| s.to_string()).collect();
        let had_trailing_nl = orig.ends_with('\n');
        let mut src_idx: usize = 0;
        // collect hunks for this file
        while i < lines.len() && lines[i].starts_with("@@ ") {
            // parse @@ -a,b +c,d @@
            let header = lines[i];
            let (old_start, _old_cnt, _new_start, _new_cnt) = parse_hunk_header(header).ok_or("patch: плохой заголовок @@")?;
            i+=1;
            let target = if old_start == 0 { 0 } else { old_start - 1 };
            while src_idx < target && src_idx < src_lines.len() { out_lines.push(src_lines[src_idx].clone()); src_idx+=1; }
            while i < lines.len() && !lines[i].starts_with("@@ ") && !lines[i].starts_with("--- ") {
                let l = lines[i];
                if let Some(rest) = l.strip_prefix(' ') {
                    if src_idx >= src_lines.len() || src_lines[src_idx] != rest { return Err(format!("patch: контекст не совпал в {}", path)); }
                    out_lines.push(src_lines[src_idx].clone()); src_idx+=1;
                } else if let Some(rest) = l.strip_prefix('-') {
                    if src_idx >= src_lines.len() || src_lines[src_idx] != rest { return Err(format!("patch: удаляемая строка не совпала в {}", path)); }
                    src_idx+=1; // drop
                } else if let Some(rest) = l.strip_prefix('+') {
                    out_lines.push(rest.to_string());
                } else if l == "\\ No newline at end of file" {
                    // ignore
                } else {
                    // treat as context (tolerant)
                    let rest = l;
                    if src_idx < src_lines.len() && src_lines[src_idx] == rest { out_lines.push(src_lines[src_idx].clone()); src_idx+=1; }
                    else { out_lines.push(rest.to_string()); }
                }
                i+=1;
            }
        }
        while src_idx < src_lines.len() { out_lines.push(src_lines[src_idx].clone()); src_idx+=1; }
        let mut new_content = out_lines.join("\n");
        if had_trailing_nl || orig.is_empty() || patch.contains("\n+") { new_content.push('\n'); }
        if new_name == "/dev/null" {
            if full.exists() { std::fs::remove_file(&full).map_err(|e| e.to_string())?; }
        } else {
            if let Some(parent) = full.parent() { std::fs::create_dir_all(parent).map_err(|e| e.to_string())?; }
            util::write_string(&full, &new_content).map_err(|e| e.to_string())?;
        }
        changed.push(path.to_string());
        if i < lines.len() && !lines[i].starts_with("--- ") { /* continue scanning */ }
    }
    if changed.is_empty() { return Err("не найдено ни одного файла в patch".into()); }
    Ok(format!("ok: применён patch к {} файлам: {}", changed.len(), changed.join(", ")))
}

fn parse_hunk_header(h: &str) -> Option<(usize,usize,usize,usize)> {
    // @@ -l,s +l,s @@
    let re = regex::Regex::new(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@").ok()?;
    let c = re.captures(h)?;
    let a: usize = c.get(1)?.as_str().parse().ok()?;
    let b: usize = c.get(2).and_then(|m| m.as_str().parse().ok()).unwrap_or(1);
    let d: usize = c.get(3)?.as_str().parse().ok()?;
    let e: usize = c.get(4).and_then(|m| m.as_str().parse().ok()).unwrap_or(1);
    Some((a,b,d,e))
}
