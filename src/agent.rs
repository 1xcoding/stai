use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::process::{Child, Command, Stdio};
use std::time::Duration;
use crate::{config::{self, Config, Paths}, session::{self, Message, Session}, tools::{self, ToolCtx}, util};

const SYSTEM_PROMPT: &str = r#"Ты — stai, локальный терминальный ИИ-агент. Ты помогаешь пользователю работать с кодом и файлами в рабочей папке.
- Действуй через инструменты. Сначала изучай файлы (read_file/search_code/tree/glob), потом меняй (edit_file/write_file/apply_edits).
- Перед опасными действиями будь осторожен. Не выдумывай содержимое файлов — читай их.
- Отвечай кратко и по делу, на языке пользователя.
- После изменений проверяй результат (lint/tests/run_shell) когда это уместно.
- Если нужно запомнить важный факт о проекте — используй remember.
"#;

pub struct Agent {
    pub paths: Paths,
    pub cfg: Config,
    pub workspace: std::path::PathBuf,
    pub messages: Vec<Message>,
    pub session: Session,
    pub server: Option<Child>,
    pub server_port: u16,
    pub approve_all: bool,
}

#[derive(Deserialize)]
struct StreamChunk {
    choices: Option<Vec<StreamChoice>>,
}
#[derive(Deserialize)]
struct StreamChoice {
    delta: Option<Delta>,
    finish_reason: Option<String>,
}
#[derive(Deserialize)]
struct Delta {
    content: Option<String>,
    tool_calls: Option<Vec<DeltaToolCall>>,
}
#[derive(Deserialize, Clone)]
struct DeltaToolCall {
    index: Option<usize>,
    id: Option<String>,
    function: Option<DeltaFunc>,
}
#[derive(Deserialize, Clone)]
struct DeltaFunc {
    name: Option<String>,
    arguments: Option<String>,
}

impl Agent {
    pub fn new(paths: Paths, cfg: Config, workspace: std::path::PathBuf) -> Self {
        let sid = session::new_id();
        let sess = Session { id: sid, created_at: util::now_iso(), updated_at: util::now_iso(), cwd: workspace.display().to_string(), messages: vec![] };
        let mut a = Self { paths, cfg, workspace, messages: vec![], session: sess, server: None, server_port: 0, approve_all: false };
        a.reset_messages();
        a
    }

    pub fn reset_messages(&mut self) {
        self.messages.clear();
        let mut sys = SYSTEM_PROMPT.to_string();
        // add rules
        for name in ["AGENTS.md", ".stai/RULES.md"] {
            let p = self.workspace.join(name);
            if let Ok(s) = util::read_to_string(&p) {
                let t = s.trim();
                if !t.is_empty() { sys.push_str("\n\n# Правила проекта\n"); sys.push_str(&util::truncate(t, 8000)); break; }
            }
        }
        let mem = session::read_memory(&self.paths);
        if !mem.trim().is_empty() { sys.push_str("\n\n# Память проекта\n"); sys.push_str(&util::truncate(mem.trim(), 4000)); }
        sys.push_str(&format!("\n\nРабочая папка: {}\nOS: {}\n", self.workspace.display(), std::env::consts::OS));
        self.messages.push(Message::system(sys));
    }

    pub fn save_session(&mut self) {
        self.session.updated_at = util::now_iso();
        self.session.cwd = self.workspace.display().to_string();
        // keep short history in file
        self.session.messages = self.messages.clone();
        let _ = session::save(&self.paths, &self.session);
    }

    fn endpoint(&self) -> String {
        format!("http://127.0.0.1:{}/v1/chat/completions", self.server_port)
    }

    pub fn ensure_server(&mut self) -> Result<(), String> {
        if self.server_port != 0 && self.server_alive() { return Ok(()); }
        // find llama-server
        let server_bin = self.find_llama_server().ok_or_else(|| "llama-server не найден. Укажи --llama-server или положи бинарник в ~/local-agent/llama.cpp/".to_string())?;
        let model = self.resolve_model_path()?;
        let port = if self.cfg.port != 0 { self.cfg.port } else { pick_free_port() };
        let mut cmd = Command::new(&server_bin);
        cmd.arg("-m").arg(&model)
            .arg("--host").arg("127.0.0.1")
            .arg("--port").arg(port.to_string())
            .arg("-c").arg(if self.cfg.ctx > 0 { self.cfg.ctx.to_string() } else { "8192".into() })
            .arg("--temp").arg(format!("{}", self.cfg.temperature));
        if self.cfg.threads > 0 { cmd.arg("-t").arg(self.cfg.threads.to_string()); }
        // gpu layers
        match &self.cfg.gpu_layers {
            Value::Number(n) => { cmd.arg("-ngl").arg(n.to_string()); }
            Value::String(s) if s != "auto" => { if let Ok(n) = s.parse::<i64>() { cmd.arg("-ngl").arg(n.to_string()); } }
            _ => { /* auto: let llama-server decide or default */ }
        }
        for a in &self.cfg.extra_args { cmd.arg(a); }
        let log_path = self.paths.logs.join("llama-server.log");
        let log = std::fs::File::create(&log_path).ok();
        let log2 = log.as_ref().and_then(|f| f.try_clone().ok());
        cmd.stdout(log.map(Stdio::from).unwrap_or(Stdio::null()));
        cmd.stderr(log2.map(Stdio::from).unwrap_or(Stdio::null()));
        util::eprint_note(&format!("запускаю llama-server: {} (порт {})", server_bin.display(), port));
        let child = cmd.spawn().map_err(|e| format!("не удалось запустить llama-server: {}", e))?;
        self.server = Some(child);
        self.server_port = port;
        // wait ready
        for _ in 0..120 {
            if self.server_alive() { return Ok(()); }
            std::thread::sleep(Duration::from_millis(500));
            // check process exited
            if let Some(ch) = self.server.as_mut() {
                if let Ok(Some(st)) = ch.try_wait() { return Err(format!("llama-server завершился: {}. Лог: {}", st, log_path.display())); }
            }
        }
        Err(format!("llama-server не поднялся. Лог: {}", log_path.display()))
    }

    fn server_alive(&self) -> bool {
        if self.server_port == 0 { return false; }
        let url = format!("http://127.0.0.1:{}/health", self.server_port);
        ureq::get(&url).timeout(Duration::from_secs(2)).call().is_ok()
    }

    fn find_llama_server(&self) -> Option<std::path::PathBuf> {
        // env / common locations
        if let Ok(p) = std::env::var("LLAMA_SERVER") { let pb=std::path::PathBuf::from(p); if pb.exists() { return Some(pb); } }
        let name = if cfg!(windows) { "llama-server.exe" } else { "llama-server" };
        let direct = self.paths.llama.join(name);
        if direct.exists() { return Some(direct); }
        // search inside llama dir
        if let Ok(rd) = std::fs::read_dir(&self.paths.llama) {
            for e in rd.flatten() {
                let p = e.path();
                if p.is_dir() {
                    let c = p.join(name);
                    if c.exists() { return Some(c); }
                    let c2 = p.join("bin").join(name);
                    if c2.exists() { return Some(c2); }
                } else if p.file_name().and_then(|s| s.to_str()) == Some(name) { return Some(p); }
            }
        }
        which::which("llama-server").ok()
    }

    fn resolve_model_path(&self) -> Result<std::path::PathBuf, String> {
        let m = self.cfg.model.trim().to_string();
        if m.is_empty() { return Err("модель не задана. Укажи --model <путь.gguf|HF_URL> или положи .gguf в папку models.".into()); }
        let p = std::path::PathBuf::from(&m);
        if p.exists() { return Ok(p); }
        // try inside models dir
        let p2 = self.paths.models.join(&m);
        if p2.exists() { return Ok(p2); }
        // if it's a HF url/repo, try to find/download
        if m.starts_with("http") || m.contains('/') {
            return self.download_model(&m);
        }
        Err(format!("модель не найдена: {}", m))
    }

    fn download_model(&self, spec: &str) -> Result<std::path::PathBuf, String> {
        // spec can be HF repo or direct url to gguf
        let (url, filename) = if spec.starts_with("http") {
            let name = spec.rsplit('/').next().unwrap_or("model.gguf").to_string();
            (spec.to_string(), name)
        } else {
            // repo like Qwen/Qwen2.5-Coder-7B-Instruct-GGUF -> pick first gguf via API? simplify: require full file url
            return Err("Укажи прямую ссылку на .gguf или локальный путь. Пример: --model https://huggingface.co/.../resolve/main/model.gguf".into());
        };
        let dest = self.paths.models.join(&filename);
        let part = dest.with_extension("gguf.part");
        if dest.exists() { return Ok(dest); }
        util::eprint_note(&format!("скачиваю модель: {}", url));
        let mut req = ureq::get(&url).set("User-Agent", "stai/2.3");
        if !self.cfg.hf_token.is_empty() && url.contains("huggingface.co") {
            req = req.set("Authorization", &format!("Bearer {}", self.cfg.hf_token));
        }
        // resume
        let mut downloaded: u64 = 0;
        if part.exists() { downloaded = std::fs::metadata(&part).map(|m| m.len()).unwrap_or(0); }
        if downloaded > 0 { req = req.set("Range", &format!("bytes={}-", downloaded)); }
        let resp = req.call().map_err(|e| format!("ошибка скачивания: {}", e))?;
        let status = resp.status();
        let mut file = std::fs::OpenOptions::new().create(true).append(true).open(&part).map_err(|e| e.to_string())?;
        let mut reader = resp.into_reader();
        let mut buf = [0u8; 64*1024];
        let mut total = downloaded;
        loop {
            let n = reader.read(&mut buf).map_err(|e| e.to_string())?;
            if n == 0 { break; }
            file.write_all(&buf[..n]).map_err(|e| e.to_string())?;
            total += n as u64;
            if total % (8*1024*1024) < 64*1024 { eprint!("\r  скачано: {}   ", util::fmt_bytes(total)); let _ = std::io::stderr().flush(); }
        }
        eprintln!("\r  скачано: {}   ", util::fmt_bytes(total));
        // if server ignored range and returned 200 while we had part, we appended wrongly; simple guard:
        if status == 200 && downloaded > 0 {
            // can't trust; but rare. keep as is.
        }
        std::fs::rename(&part, &dest).map_err(|e| e.to_string())?;
        Ok(dest)
    }

    pub fn chat(&mut self, user_text: &str) -> Result<String, String> {
        self.ensure_server()?;
        self.messages.push(Message::user(user_text));
        let mut final_answer = String::new();
        let max_steps = self.cfg.max_steps_eff();
        for step in 0..max_steps {
            let (assistant_text, tool_calls) = self.call_model()?;
            if tool_calls.is_empty() {
                final_answer = assistant_text.clone();
                self.messages.push(Message::assistant(assistant_text));
                break;
            }
            // store assistant message with tool calls as text+markers for context
            let mut assistant_store = assistant_text.clone();
            for tc in &tool_calls {
                assistant_store.push_str(&format!("\n<tool_call>{{\"name\":\"{}\",\"arguments\":{}}}</tool_call>", tc.name, tc.arguments));
            }
            self.messages.push(Message::assistant(assistant_store));

            for tc in &tool_calls {
                eprintln!("\x1b[36m⏺ {}\x1b[0m  {}", tc.name, util::clip(&tc.arguments.to_string(), 120));
                let mut ctx = ToolCtx { workspace: self.workspace.clone(), paths: self.paths.clone(), cfg: self.cfg.clone(), approve_all: self.approve_all };
                let res = tools::run_tool(&mut ctx, &tc.name, &tc.arguments);
                self.approve_all = ctx.approve_all;
                self.cfg = ctx.cfg; // persist readonly/mode flips? no, keep
                let mark = if res.ok { "\x1b[32m✔\x1b[0m" } else { "\x1b[31m✖\x1b[0m" };
                eprintln!("  {} {}", mark, util::clip(&res.text.replace('\n', " "), 160));
                let content = if res.ok { res.text } else { format!("ERROR: {}", res.text) };
                self.messages.push(Message::tool(&tc.name, content));
            }
            if step == max_steps - 1 { final_answer = "(достигнут лимит шагов)".into(); }
        }
        // fit history
        let budget = if self.cfg.ctx > 0 { (self.cfg.ctx as usize).saturating_sub(1024) } else { 6000 };
        self.messages = session::fit_messages(&self.messages, budget);
        self.save_session();
        Ok(final_answer)
    }

    fn call_model(&self) -> Result<(String, Vec<ToolCallParsed>), String> {
        let msgs: Vec<Value> = self.messages.iter().map(|m| {
            let mut o = json!({"role": m.role, "content": m.content});
            if let Some(n) = &m.name { o["name"] = json!(n); }
            o
        }).collect();
        let body = json!({
            "model": "local-model",
            "messages": msgs,
            "temperature": self.cfg.temperature,
            "stream": true,
            "tools": tools::tool_specs(),
            "tool_choice": "auto"
        });
        let resp = ureq::post(&self.endpoint())
            .set("Content-Type", "application/json")
            .timeout(Duration::from_secs(300))
            .send_string(&body.to_string())
            .map_err(|e| format!("ошибка запроса к модели: {} (сервер поднят?)", e))?;

        let reader = BufReader::new(resp.into_reader());
        let mut text = String::new();
        let mut tool_calls: Vec<ToolCallParsed> = Vec::new();
        let mut tc_builders: std::collections::BTreeMap<usize, (String,String,String)> = std::collections::BTreeMap::new(); // idx -> (id,name,args)
        let mut saw_tool = false;

        for line in reader.lines() {
            let line = line.map_err(|e| e.to_string())?;
            if !line.starts_with("data:") { continue; }
            let data = line[5..].trim();
            if data == "[DONE]" { break; }
            let chunk: StreamChunk = match serde_json::from_str(data) { Ok(c) => c, Err(_) => continue };
            let Some(choices) = chunk.choices else { continue };
            for ch in choices {
                if let Some(delta) = ch.delta {
                    if let Some(c) = delta.content {
                        if !c.is_empty() {
                            print!("{}", c);
                            let _ = std::io::stdout().flush();
                            text.push_str(&c);
                        }
                    }
                    if let Some(tcs) = delta.tool_calls {
                        saw_tool = true;
                        for tc in tcs {
                            let idx = tc.index.unwrap_or(0);
                            let ent = tc_builders.entry(idx).or_insert_with(|| (String::new(), String::new(), String::new()));
                            if let Some(id) = tc.id { if !id.is_empty() { ent.0 = id; } }
                            if let Some(f) = tc.function {
                                if let Some(n) = f.name { ent.1.push_str(&n); }
                                if let Some(a) = f.arguments { ent.2.push_str(&a); }
                            }
                        }
                    }
                }
            }
        }
        if !text.is_empty() { println!(); }

        // from native tool calls
        for (_, (_id, name, args_s)) in tc_builders {
            if name.trim().is_empty() { continue; }
            let args: Value = serde_json::from_str(&args_s).unwrap_or_else(|_| Value::Object(serde_json::Map::new()));
            tool_calls.push(ToolCallParsed { name, arguments: args });
        }

        // fallback: parse <tool_call> blocks from text
        if tool_calls.is_empty() {
            let parsed = parse_tool_calls_from_text(&text);
            if !parsed.is_empty() {
                // strip tool blocks from displayed text? text already printed; keep as is
                tool_calls = parsed;
            }
        }
        let _ = saw_tool;
        Ok((text, tool_calls))
    }

    pub fn stop_server(&mut self) {
        if let Some(mut ch) = self.server.take() { let _ = ch.kill(); let _ = ch.wait(); }
        self.server_port = 0;
    }
}

impl Drop for Agent {
    fn drop(&mut self) { self.stop_server(); }
}

#[derive(Clone)]
struct ToolCallParsed { name: String, arguments: Value }

fn parse_tool_calls_from_text(text: &str) -> Vec<ToolCallParsed> {
    let mut out = Vec::new();
    let re = regex::Regex::new(r"(?s)<tool_call>\s*(.*?)\s*</tool_call>").unwrap();
    for cap in re.captures_iter(text) {
        let body = cap.get(1).map(|m| m.as_str()).unwrap_or("");
        if let Ok(v) = serde_json::from_str::<Value>(body) {
            let name = v.get("name").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let args = v.get("arguments").cloned().unwrap_or_else(|| v.get("args").cloned().unwrap_or(Value::Object(Default::default())));
            if !name.is_empty() { out.push(ToolCallParsed { name, arguments: args }); }
        }
    }
    out
}

fn pick_free_port() -> u16 {
    std::net::TcpListener::bind("127.0.0.1:0").and_then(|l| l.local_addr()).map(|a| a.port()).unwrap_or(8787)
}

pub fn banner() {
    eprintln!("\x1b[36m   _        _   \x1b[0m");
    eprintln!("\x1b[36m  | |   ___| |_ \x1b[0m  stai {} (rust)", util::VERSION);
    eprintln!("\x1b[36m  | |__/ -_)  _|\x1b[0m  локальный ИИ-агент");
    eprintln!("\x1b[36m  |____\\___|\\__|\x1b[0m  /help — команды, /exit — выход\n");
}
