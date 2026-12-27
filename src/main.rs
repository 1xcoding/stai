mod util;
mod config;
mod session;
mod safety;
mod tools;
mod agent;

use std::path::PathBuf;
use config::{Paths, load_config, save_config, load_profiles, save_profiles};
use agent::Agent;
use util::{prompt_line, eprint_note, eprint_err, eprint_ok};

fn print_help() {
    println!(r#"Команды:
  /help                 справка
  /tools                список инструментов
  /exit, /quit          выход
  /new                  новый диалог
  /history              количество сообщений
  /cwd <путь>           сменить рабочую папку
  /model <путь|url>     задать модель
  /config               показать конфиг
  /yes                  не спрашивать подтверждения
  /ask                  спрашивать подтверждения
  /readonly [off]       режим только чтение
  /memory [факт]        память проекта
  /sessions             список сессий
  /resume <id>          продолжить сессию
  /save [имя]           сохранить сессию
  /scan                 профиль проекта
  /stats                статистика проекта
  /health               health-report
  /lint                 проверка синтаксиса
  /secrets              поиск секретов
  /review [staged|путь] ревью diff/файла
  /fix [путь|--check]   авто-исправление оформления
  /modes [lint|tests|review on|off]  переключить режимы
  /profile save|load|list <имя>      профили
  /server               статус сервера/порт
  /undo                 (в этой сборке: откат через git; журнал как в python-версии не перенесён 1:1)
  /export [файл]        экспорт диалога в markdown
"#);
}

fn parse_args() -> (Vec<String>, std::collections::BTreeMap<String,String>, std::collections::BTreeSet<String>) {
    let mut pos = Vec::new();
    let mut kv = std::collections::BTreeMap::new();
    let mut flags = std::collections::BTreeSet::new();
    let mut it = std::env::args().skip(1).peekable();
    while let Some(a) = it.next() {
        if a == "--" { pos.extend(it); break; }
        if let Some(rest) = a.strip_prefix("--") {
            if let Some((k,v)) = rest.split_once('=') { kv.insert(k.to_string(), v.to_string()); }
            else {
                // known value flags
                let takes = matches!(rest, "model"|"cwd"|"ctx"|"gpu-layers"|"threads"|"temperature"|"port"|"token"|"home"|"profile"|"prompt"|"init"|"name"|"llama-server"|"max-steps");
                if takes { if let Some(v) = it.next() { kv.insert(rest.to_string(), v); } else { flags.insert(rest.to_string()); } }
                else { flags.insert(rest.to_string()); }
            }
        } else {
            pos.push(a);
        }
    }
    (pos, kv, flags)
}

fn main() {
    let (pos, kv, flags) = parse_args();
    if flags.contains("version") || flags.contains("v") {
        println!("stai {}", util::VERSION);
        return;
    }
    if flags.contains("help") || flags.contains("h") {
        println!("stai {} — локальный ИИ-агент (Rust)\n", util::VERSION);
        println!("Использование: stai [--model PATH|URL] [--cwd DIR] [--yes] [--readonly] [--ctx N] [--threads N] [--gpu-layers N|auto] [--port N] [--temperature T] [--home DIR] [--prompt TEXT] [--server-only]");
        println!("Команды в чате: /help");
        return;
    }

    let home = kv.get("home").map(PathBuf::from).unwrap_or_else(util::home_default);
    let paths = Paths::new(home);
    if let Err(e) = paths.ensure() { eprint_err(&format!("не удалось создать папку {}: {}", paths.home.display(), e)); std::process::exit(1); }
    let mut cfg = load_config(&paths);

    // apply flags
    if let Some(m) = kv.get("model") { cfg.model = m.clone(); }
    if let Some(v) = kv.get("ctx") { if let Ok(n) = v.parse() { cfg.ctx = n; } }
    if let Some(v) = kv.get("threads") { if let Ok(n) = v.parse() { cfg.threads = n; } }
    if let Some(v) = kv.get("port") { if let Ok(n) = v.parse() { cfg.port = n; } }
    if let Some(v) = kv.get("temperature") { if let Ok(n) = v.parse() { cfg.temperature = n; } }
    if let Some(v) = kv.get("max-steps") { if let Ok(n) = v.parse() { cfg.max_steps = n; } }
    if let Some(v) = kv.get("gpu-layers") { cfg.gpu_layers = if v=="auto" { serde_json::Value::String("auto".into()) } else { v.parse::<i64>().map(serde_json::Value::from).unwrap_or(serde_json::Value::String(v.clone())) }; }
    if let Some(v) = kv.get("token") { cfg.hf_token = v.clone(); }
    if flags.contains("yes") || flags.contains("y") { cfg.approve = false; }
    if flags.contains("readonly") { cfg.readonly = true; }
    if flags.contains("no-mascot") { cfg.no_mascot = true; }
    if flags.contains("auto-lint") { cfg.auto_lint = true; }
    if flags.contains("auto-tests") { cfg.auto_tests = true; }
    if flags.contains("review-diff") { cfg.review_diff = true; }
    if flags.contains("no-lint") { cfg.auto_lint = false; }
    if flags.contains("no-tests") { cfg.auto_tests = false; }
    if let Some(p) = kv.get("profile") {
        let profs = load_profiles(&paths);
        if let Some(pc) = profs.get(p) { cfg = pc.clone(); eprint_note(&format!("профиль загружен: {}", p)); }
        else { eprint_err(&format!("профиль не найден: {}", p)); }
    }

    let workspace = kv.get("cwd").map(PathBuf::from).unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")));
    let workspace = std::fs::canonicalize(&workspace).unwrap_or(workspace);

    if flags.contains("server-only") {
        let mut ag = Agent::new(paths.clone(), cfg.clone(), workspace.clone());
        match ag.ensure_server() { Ok(_) => { eprintln!("Сервер запущен: http://127.0.0.1:{}/v1  (Ctrl+C для остановки)", ag.server_port); loop { std::thread::sleep(std::time::Duration::from_secs(3600)); } } Err(e) => { eprint_err(&e); std::process::exit(1); } }
    }

    // one-shot modes
    if flags.contains("review") {
        let mut cmd = std::process::Command::new("git"); cmd.current_dir(&workspace).arg("diff");
        let out = cmd.output().map(|o| String::from_utf8_lossy(&o.stdout).to_string()).unwrap_or_default();
        println!("{}", out); // raw diff for context
        // simple review: reuse tool logic by printing hint
        eprintln!("(для полного ревью запусти stai и /review)");
        return;
    }

    agent::banner();
    eprintln!("Папка: {}", workspace.display());
    eprintln!("Дом:   {}", paths.home.display());
    if !cfg.model.is_empty() { eprintln!("Модель: {}", cfg.model); } else { eprintln!("Модель не задана — укажи --model <путь.gguf|url>"); }

    let mut ag = Agent::new(paths.clone(), cfg.clone(), workspace.clone());
    // set approve_all from --yes
    if !cfg.approve { ag.approve_all = true; }

    // dry-run / single prompt
    if let Some(prompt) = kv.get("prompt") {
        match ag.chat(prompt) { Ok(ans) => { println!("{}", ans); } Err(e) => { eprint_err(&e); std::process::exit(1); } }
        ag.save_session(); ag.stop_server(); return;
    }

    // init template quick
    if let Some(tpl) = kv.get("init") {
        let name = kv.get("name").cloned().unwrap_or_else(|| "myapp".into());
        let dest = workspace.join(&name);
        let mut ctx = tools::ToolCtx { workspace: workspace.clone(), paths: paths.clone(), cfg: cfg.clone(), approve_all: true };
        let res = tools::run_tool(&mut ctx, "scaffold", &serde_json::json!({"template":tpl, "name":name, "path": dest.to_string_lossy()}));
        if res.ok { eprint_ok(&res.text); } else { eprint_err(&res.text); }
        return;
    }

    // REPL
    loop {
        let line = match prompt_line("\x1b[1m> \x1b[0m") { Some(s) => s, None => break };
        let line = line.trim().to_string();
        if line.is_empty() { continue; }
        if line.starts_with('/') {
            let mut parts = line.splitn(2, ' ');
            let cmd = parts.next().unwrap_or("");
            let arg = parts.next().unwrap_or("").trim();
            match cmd {
                "/exit" | "/quit" | "/q" => { break; }
                "/help" => print_help(),
                "/new" => { ag.reset_messages(); ag.session.id = session::new_id(); eprint_ok("новый диалог"); }
                "/history" => { println!("сообщений: {}, токенов~: {}", ag.messages.len(), session::messages_tokens(&ag.messages)); }
                "/tools" => { for t in tools::tool_specs() { if let Some(n)=t["function"]["name"].as_str() { println!("- {}", n); } } }
                "/cwd" => {
                    if arg.is_empty() { println!("{}", ag.workspace.display()); }
                    else { let p = PathBuf::from(arg); let p = std::fs::canonicalize(&p).unwrap_or(p); if p.is_dir() { ag.workspace = p; eprint_ok(&format!("cwd: {}", ag.workspace.display())); } else { eprint_err("папка не найдена"); } }
                }
                "/model" => { if arg.is_empty() { println!("{}", ag.cfg.model); } else { ag.cfg.model = arg.to_string(); save_config(&paths, &ag.cfg); eprint_ok("модель сохранена"); } }
                "/config" => { println!("{}", serde_json::to_string_pretty(&ag.cfg).unwrap_or_default()); }
                "/yes" => { ag.approve_all = true; ag.cfg.approve = false; eprint_ok("подтверждения отключены"); }
                "/ask" => { ag.approve_all = false; ag.cfg.approve = true; eprint_ok("подтверждения включены"); }
                "/readonly" => { if arg=="off" { ag.cfg.readonly = false; eprint_ok("readonly выкл"); } else { ag.cfg.readonly = true; eprint_ok("readonly вкл"); } save_config(&paths, &ag.cfg); }
                "/memory" => { if arg.is_empty() { let m=session::read_memory(&paths); if m.trim().is_empty(){ println!("(пусто)"); } else { println!("{}", m); } } else { let _ = session::append_memory(&paths, arg); eprint_ok("запомнил"); } }
                "/sessions" => { for s in session::list(&paths, 20) { println!("{}  {}  {}", s.id, s.updated_at, s.cwd); } }
                "/resume" => { if let Some(s)=session::load(&paths, arg) { ag.session=s.clone(); ag.messages=s.messages; if !s.cwd.is_empty(){ ag.workspace=PathBuf::from(s.cwd); } eprint_ok("сессия загружена"); } else { eprint_err("не найдена"); } }
                "/save" => { let name = if arg.is_empty() { ag.session.id.clone() } else { session::safe_id(arg) }; ag.session.id = name; ag.save_session(); eprint_ok(&format!("сохранено: {}", ag.session.id)); }
                "/scan" => { println!("{}", { let mut ctx = tools::ToolCtx{workspace:ag.workspace.clone(), paths:paths.clone(), cfg:ag.cfg.clone(), approve_all:true}; tools::run_tool(&mut ctx, "project_scan", &serde_json::json!({})).text }); }
                "/stats" => { let mut ctx = tools::ToolCtx{workspace:ag.workspace.clone(), paths:paths.clone(), cfg:ag.cfg.clone(), approve_all:true}; println!("{}", tools::run_tool(&mut ctx, "stats", &serde_json::json!({})).text); }
                "/health" => { let mut ctx = tools::ToolCtx{workspace:ag.workspace.clone(), paths:paths.clone(), cfg:ag.cfg.clone(), approve_all:true}; let scan=tools::run_tool(&mut ctx,"project_scan",&serde_json::json!({})).text; let stats=tools::run_tool(&mut ctx,"stats",&serde_json::json!({})).text; let sec=tools::run_tool(&mut ctx,"secrets_scan",&serde_json::json!({})).text; println!("=== scan ===\n{}\n=== stats ===\n{}\n=== secrets ===\n{}", scan, stats, sec); }
                "/lint" => { let mut ctx = tools::ToolCtx{workspace:ag.workspace.clone(), paths:paths.clone(), cfg:ag.cfg.clone(), approve_all:true}; println!("{}", tools::run_tool(&mut ctx, "lint", &serde_json::json!({"path":arg})).text); }
                "/secrets" => { let mut ctx = tools::ToolCtx{workspace:ag.workspace.clone(), paths:paths.clone(), cfg:ag.cfg.clone(), approve_all:true}; println!("{}", tools::run_tool(&mut ctx, "secrets_scan", &serde_json::json!({})).text); }
                "/review" => { let mut ctx = tools::ToolCtx{workspace:ag.workspace.clone(), paths:paths.clone(), cfg:ag.cfg.clone(), approve_all:true}; let t = if arg.is_empty() { "diff" } else { arg }; println!("{}", tools::run_tool(&mut ctx, "review", &serde_json::json!({"target":t})).text); }
                "/fix" => { let check = arg.contains("--check"); let path = arg.replace("--check","").trim().to_string(); let mut ctx = tools::ToolCtx{workspace:ag.workspace.clone(), paths:paths.clone(), cfg:ag.cfg.clone(), approve_all:ag.approve_all}; let mut argsj = serde_json::json!({"check":check}); if !path.is_empty() { argsj["path"]=serde_json::json!(path); } let r=tools::run_tool(&mut ctx, "auto_fix", &argsj); ag.approve_all=ctx.approve_all; println!("{}", r.text); }
                "/modes" => {
                    if arg.is_empty() { println!("auto_lint={}\nauto_tests={}\nreview_diff={}\nreadonly={}", ag.cfg.auto_lint, ag.cfg.auto_tests, ag.cfg.review_diff, ag.cfg.readonly); }
                    else {
                        let parts: Vec<&str> = arg.split_whitespace().collect();
                        if parts.len()==2 { let on = matches!(parts[1], "on"|"1"|"true"|"yes"); match parts[0] { "lint"=>ag.cfg.auto_lint=on, "tests"=>ag.cfg.auto_tests=on, "review"=>ag.cfg.review_diff=on, _=>eprint_err("неизвестный режим"), } save_config(&paths,&ag.cfg); println!("ok"); } else { eprint_err("пример: /modes lint on"); }
                    }
                }
                "/profile" => {
                    let parts: Vec<&str> = arg.split_whitespace().collect();
                    let mut profs = load_profiles(&paths);
                    if parts.is_empty() || parts[0]=="list" { for k in profs.keys() { println!("- {}", k); } }
                    else if parts.len()>=2 && parts[0]=="save" { profs.insert(parts[1].to_string(), ag.cfg.clone()); save_profiles(&paths, &profs); eprint_ok("профиль сохранён"); }
                    else if parts.len()>=2 && parts[0]=="load" { if let Some(p)=profs.get(parts[1]) { ag.cfg=p.clone(); eprint_ok("профиль загружен"); } else { eprint_err("не найден"); } }
                    else if parts.len()>=2 && parts[0]=="delete" { profs.remove(parts[1]); save_profiles(&paths,&profs); eprint_ok("удалён"); }
                    else { eprint_err("profile save|load|delete|list <name>"); }
                }
                "/server" => { println!("port: {}\nmodel: {}\nhome: {}", ag.server_port, ag.cfg.model, paths.home.display()); }
                "/export" => {
                    let name = if arg.is_empty() { format!("stai-export-{}.md", session::new_id()) } else { arg.to_string() };
                    let mut out = String::new();
                    out.push_str("# stai export\n\n");
                    for m in &ag.messages { out.push_str(&format!("## {}\n\n{}\n\n", m.role, m.content)); }
                    let pth = ag.workspace.join(&name);
                    if util::write_string(&pth, &out).is_ok() { eprint_ok(&format!("экспорт: {}", pth.display())); } else { eprint_err("не удалось записать"); }
                }
                "/undo" => { eprintln!("В этой Rust-сборке полный журнал /undo как в Python-версии не реализован. Используй git для отката."); }
                _ => eprint_err(&format!("неизвестная команда: {} (см. /help)", cmd)),
            }
            continue;
        }

        // normal chat
        match ag.chat(&line) {
            Ok(_ans) => { /* already streamed */ }
            Err(e) => { eprint_err(&e); }
        }
    }

    ag.save_session();
    ag.stop_server();
    eprintln!("Пока!");
}
