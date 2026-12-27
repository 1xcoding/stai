use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub const VERSION: &str = "2.3.0";
pub const APP_NAME: &str = "local-agent";

pub fn now_ts() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs()
}

pub fn now_iso() -> String {
    let t = chrono::Local::now();
    t.format("%Y-%m-%dT%H:%M:%S").to_string()
}

pub fn home_default() -> PathBuf {
    if let Ok(p) = std::env::var("LOCAL_AGENT_HOME") { return PathBuf::from(p); }
    if let Some(d) = dirs_next::data_dir() {
        if cfg!(target_os = "macos") {
            return d.join("local-agent");
        }
        return d.join("local-agent");
    }
    dirs_next::home_dir().unwrap_or_else(|| PathBuf::from(".")).join(".local-agent")
}

pub fn ensure_dir(p: &Path) -> io::Result<()> { std::fs::create_dir_all(p) }

pub fn read_to_string(p: &Path) -> io::Result<String> { std::fs::read_to_string(p) }

pub fn write_string(p: &Path, s: &str) -> io::Result<()> {
    if let Some(parent) = p.parent() { ensure_dir(parent)?; }
    let tmp = p.with_extension("tmp");
    std::fs::write(&tmp, s)?;
    std::fs::rename(&tmp, p).or_else(|_| { std::fs::write(p, s) })
}

pub fn is_binary(bytes: &[u8]) -> bool {
    let n = bytes.len().min(8192);
    bytes[..n].contains(&0)
}

pub fn fmt_bytes(n: u64) -> String {
    const U: [&str;5] = ["Б","КБ","МБ","ГБ","ТБ"];
    let mut v = n as f64;
    let mut i = 0usize;
    while v >= 1024.0 && i < U.len()-1 { v /= 1024.0; i+=1; }
    if i==0 { format!("{} {}", n, U[0]) } else { format!("{:.1} {}", v, U[i]) }
}

pub fn truncate(s: &str, max: usize) -> String {
    if s.chars().count() <= max { return s.to_string(); }
    let mut out: String = s.chars().take(max).collect();
    out.push_str("\n... (обрезано)");
    out
}

pub fn clip(s: &str, max: usize) -> String {
    if s.chars().count() <= max { s.to_string() } else { s.chars().take(max.saturating_sub(1)).collect::<String>() + "…" }
}

pub fn prompt_line(prompt: &str) -> Option<String> {
    print!("{}", prompt);
    io::stdout().flush().ok()?;
    let mut buf = String::new();
    let n = io::stdin().read_line(&mut buf).ok()?;
    if n == 0 { return None; }
    Some(buf.trim_end_matches(&['\n','\r'][..]).to_string())
}

pub fn confirm(prompt: &str, default_yes: bool) -> bool {
    let suf = if default_yes { " [Y/n]: " } else { " [y/N]: " };
    match prompt_line(&format!("{}{}", prompt, suf)) {
        Some(s) => {
            let t = s.trim().to_lowercase();
            if t.is_empty() { default_yes } else { matches!(t.as_str(), "y"|"yes"|"д"|"да") }
        }
        None => false,
    }
}

pub fn confirm_ynan(prompt: &str) -> char {
    // returns 'y','a','n'
    match prompt_line(&format!("{} [y/a(ll)/n]: ", prompt)) {
        Some(s) => {
            let t = s.trim().to_lowercase();
            if t=="a" || t=="all" || t=="в" || t=="все" { 'a' }
            else if t=="y"||t=="yes"||t=="д"||t=="да" { 'y' }
            else { 'n' }
        }
        None => 'n'
    }
}

pub fn normalize_newlines(s: &str) -> String { s.replace("\r\n", "\n").replace('\r', "\n") }

pub fn detect_eol(s: &str) -> &'static str { if s.contains("\r\n") { "\r\n" } else { "\n" } }

pub fn apply_eol(s: &str, eol: &str) -> String {
    let norm = normalize_newlines(s);
    if eol == "\r\n" { norm.replace('\n', "\r\n") } else { norm }
}

pub fn sha256_bytes(b: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    let mut h = Sha256::new();
    h.update(b);
    hex::encode(h.finalize())
}

pub fn sha256_file(p: &Path) -> io::Result<String> {
    use sha2::{Digest, Sha256};
    let mut f = std::fs::File::open(p)?;
    let mut h = Sha256::new();
    let mut buf = [0u8; 64*1024];
    loop {
        let n = std::io::Read::read(&mut f, &mut buf)?;
        if n==0 { break; }
        h.update(&buf[..n]);
    }
    Ok(hex::encode(h.finalize()))
}

pub fn is_text_path(p: &Path) -> bool {
    match p.extension().and_then(|s| s.to_str()).map(|s| s.to_lowercase()) {
        None => true,
        Some(ext) => matches!(ext.as_str(),
            "txt"|"md"|"rs"|"py"|"js"|"ts"|"tsx"|"jsx"|"json"|"toml"|"yaml"|"yml"|"xml"|"html"|"css"|"scss"|"sh"|"bat"|"ps1"|"c"|"h"|"cpp"|"hpp"|"go"|"java"|"kt"|"swift"|"rb"|"php"|"sql"|"ini"|"cfg"|"conf"|"env"|"gitignore"|"gitattributes"|"lock"|"csv"|"svg")
    }
}

pub fn canonical_or(p: &Path) -> PathBuf { std::fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf()) }

pub fn is_inside(child: &Path, base: &Path) -> bool {
    let c = canonical_or(child);
    let b = canonical_or(base);
    c.starts_with(&b)
}

pub fn rel(p: &Path, base: &Path) -> String {
    p.strip_prefix(base).unwrap_or(p).to_string_lossy().to_string()
}

pub fn eprint_err(msg: &str) { eprintln!("\x1b[31m[err]\x1b[0m {}", msg); }
pub fn eprint_ok(msg: &str) { eprintln!("\x1b[32m[ok]\x1b[0m {}", msg); }
pub fn eprint_warn(msg: &str) { eprintln!("\x1b[33m[warn]\x1b[0m {}", msg); }
pub fn eprint_note(msg: &str) { eprintln!("\x1b[36m[·]\x1b[0m {}", msg); }
