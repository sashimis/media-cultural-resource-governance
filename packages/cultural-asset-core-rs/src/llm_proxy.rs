use axum::extract::State;
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::Json;
use serde_json::{json, Value};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

#[derive(Clone)]
pub struct LlmConfig {
    pub llama_bin: String,
    pub llama_lib_dir: String,
    pub model_path: String,
    pub model_name: String,
    pub inner_port: u16,
    pub cpu_threads: u32,
    pub ctx_size: u32,
    pub keep_alive_sec: u64,
}

impl LlmConfig {
    pub fn from_env() -> Self {
        Self {
            llama_bin: std::env::var("LLAMA_SERVER_BIN")
                .unwrap_or_else(|_| "/state/llama_bin/llama-server".to_string()),
            llama_lib_dir: std::env::var("LLAMA_LIB_DIR")
                .unwrap_or_else(|_| "/state/llama_bin".to_string()),
            model_path: std::env::var("LLM_MODEL_PATH")
                .unwrap_or_else(|_| "/state/models/qwen2.5-3b-instruct-q4_k_m.gguf".to_string()),
            model_name: std::env::var("LLM_MODEL_NAME")
                .unwrap_or_else(|_| "qwen2.5-3b-instruct".to_string()),
            inner_port: std::env::var("LLAMA_INNER_PORT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(18080),
            cpu_threads: std::env::var("LLM_THREADS")
                .ok()
                .and_then(|v| v.parse::<u32>().ok())
                .unwrap_or(2)
                .clamp(1, 4),
            ctx_size: std::env::var("LLM_CTX_SIZE")
                .ok()
                .and_then(|v| v.parse::<u32>().ok())
                .unwrap_or(4096)
                .clamp(1024, 8192),
            keep_alive_sec: std::env::var("KEEP_ALIVE_SEC")
                .ok()
                .and_then(|v| v.parse::<u64>().ok())
                .unwrap_or(300)
                .max(30),
        }
    }
}

struct ProcHolder {
    child: Option<Child>,
    loaded_at: Option<Instant>,
    last_used: Option<Instant>,
    requests: u64,
    last_error: String,
}

pub struct LlmState {
    pub cfg: LlmConfig,
    holder: Mutex<ProcHolder>,
    start_gate: tokio::sync::Mutex<()>,
    http: reqwest::Client,
}

impl LlmState {
    pub fn new(cfg: LlmConfig) -> Self {
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(95))
            .build()
            .expect("reqwest client");
        Self {
            cfg,
            holder: Mutex::new(ProcHolder {
                child: None,
                loaded_at: None,
                last_used: None,
                requests: 0,
                last_error: String::new(),
            }),
            start_gate: tokio::sync::Mutex::new(()),
            http,
        }
    }

    pub fn is_running(&self) -> bool {
        let mut h = self.holder.lock().unwrap();
        if let Some(ch) = h.child.as_mut() {
            match ch.try_wait() {
                Ok(None) => true,
                _ => {
                    h.child = None;
                    h.loaded_at = None;
                    false
                }
            }
        } else {
            false
        }
    }

    pub fn child_rss_mb(&self) -> f64 {
        let mut h = self.holder.lock().unwrap();
        let pid = match h.child.as_mut() {
            Some(ch) => {
                if matches!(ch.try_wait(), Ok(None)) {
                    ch.id()
                } else {
                    return 0.0;
                }
            }
            None => return 0.0,
        };
        read_proc_rss_mb(Some(pid))
    }

    pub fn unload(&self) -> bool {
        let mut h = self.holder.lock().unwrap();
        let mut child = match h.child.take() {
            Some(c) => c,
            None => return false,
        };
        h.loaded_at = None;
        if matches!(child.try_wait(), Ok(None)) {
            unsafe {
                libc::kill(child.id() as libc::pid_t, libc::SIGTERM);
            }
            let deadline = Instant::now() + Duration::from_secs(8);
            while Instant::now() < deadline {
                if !matches!(child.try_wait(), Ok(None)) {
                    return true;
                }
                std::thread::sleep(Duration::from_millis(120));
            }
            let _ = child.kill();
            let _ = child.wait();
        }
        true
    }

    pub fn reap_if_idle(&self) {
        let should_unload = {
            let mut h = self.holder.lock().unwrap();
            let running = matches!(
                h.child.as_mut().map(|c| c.try_wait()),
                Some(Ok(None))
            );
            if running {
                h.last_used
                    .map(|t| t.elapsed().as_secs() >= self.cfg.keep_alive_sec)
                    .unwrap_or(false)
            } else {
                false
            }
        };
        if should_unload {
            self.unload();
        }
    }

    pub async fn ensure_started(&self) -> Result<(), String> {
        let _gate = self.start_gate.lock().await;
        if self.is_running() {
            if let Ok(mut h) = self.holder.lock() {
                h.last_used = Some(Instant::now());
            }
            return Ok(());
        }
        if !Path::new(&self.cfg.llama_bin).is_file() {
            let msg = format!("llama-server 二进制缺失: {}", self.cfg.llama_bin);
            self.holder.lock().unwrap().last_error = msg.clone();
            return Err(msg);
        }
        if !Path::new(&self.cfg.model_path).is_file() {
            let msg = format!("模型权重缺失: {}", self.cfg.model_path);
            self.holder.lock().unwrap().last_error = msg.clone();
            return Err(msg);
        }

        let mut cmd = Command::new(&self.cfg.llama_bin);
        cmd.args([
            "-m",
            &self.cfg.model_path,
            "--host",
            "127.0.0.1",
            "--port",
            &self.cfg.inner_port.to_string(),
            "-t",
            &self.cfg.cpu_threads.to_string(),
            "-tb",
            &self.cfg.cpu_threads.to_string(),
            "-c",
            &self.cfg.ctx_size.to_string(),
            "-ngl",
            "0",
            "--no-webui",
        ])
        .stdout(Stdio::null())
        .stderr(Stdio::null());

        let old_ld = std::env::var("LD_LIBRARY_PATH").unwrap_or_default();
        let new_ld = if old_ld.is_empty() {
            self.cfg.llama_lib_dir.clone()
        } else {
            format!("{}:{}", self.cfg.llama_lib_dir, old_ld)
        };
        cmd.env("LD_LIBRARY_PATH", new_ld);

        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            unsafe {
                cmd.pre_exec(|| {
                    let _ = libc::setpriority(libc::PRIO_PROCESS, 0, 19);
                    Ok(())
                });
            }
        }

        let child = cmd.spawn().map_err(|e| {
            let msg = format!("llama-server 启动失败: {}", e);
            self.holder.lock().unwrap().last_error = msg.clone();
            msg
        })?;
        {
            let mut h = self.holder.lock().unwrap();
            h.child = Some(child);
            h.last_error.clear();
        }

        let health_url = format!("http://127.0.0.1:{}/health", self.cfg.inner_port);
        let deadline = Instant::now() + Duration::from_secs(45);
        while Instant::now() < deadline {
            if !self.is_running() {
                let msg = "llama-server 启动后提前退出".to_string();
                self.holder.lock().unwrap().last_error = msg.clone();
                return Err(msg);
            }
            if let Ok(resp) = self
                .http
                .get(&health_url)
                .timeout(Duration::from_millis(1500))
                .send()
                .await
            {
                if resp.status().is_success() {
                    if let Ok(v) = resp.json::<Value>().await {
                        let st = v.get("status").and_then(|x| x.as_str());
                        if matches!(st, Some("ok") | Some("ready") | None) {
                            let now = Instant::now();
                            let mut h = self.holder.lock().unwrap();
                            h.loaded_at = Some(now);
                            h.last_used = Some(now);
                            return Ok(());
                        }
                    }
                }
            }
            tokio::time::sleep(Duration::from_millis(350)).await;
        }
        self.unload();
        let msg = "llama-server 启动就绪超时".to_string();
        self.holder.lock().unwrap().last_error = msg.clone();
        Err(msg)
    }

    async fn forward_chat(
        &self,
        messages: Value,
        temperature: f64,
        max_tokens: u64,
        json_mode: bool,
    ) -> Result<Value, String> {
        self.ensure_started().await?;
        let mut payload = json!({
            "model": self.cfg.model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": false
        });
        if json_mode {
            payload["response_format"] = json!({"type": "json_object"});
        }
        let url = format!("http://127.0.0.1:{}/v1/chat/completions", self.cfg.inner_port);
        let resp = self
            .http
            .post(url)
            .json(&payload)
            .send()
            .await
            .map_err(|e| e.to_string())?;
        if !resp.status().is_success() {
            return Err(format!("llama-server HTTP {}", resp.status()));
        }
        let data = resp.json::<Value>().await.map_err(|e| e.to_string())?;
        if let Ok(mut h) = self.holder.lock() {
            h.last_used = Some(Instant::now());
            h.requests += 1;
        }
        Ok(data)
    }
}

pub fn read_proc_rss_mb(pid: Option<u32>) -> f64 {
    let path = match pid {
        Some(p) => format!("/proc/{}/status", p),
        None => "/proc/self/status".to_string(),
    };
    if let Ok(txt) = std::fs::read_to_string(&path) {
        for ln in txt.lines() {
            if let Some(rest) = ln.strip_prefix("VmRSS:") {
                if let Some(kb_s) = rest.split_whitespace().next() {
                    if let Ok(kb) = kb_s.parse::<f64>() {
                        return (kb / 1024.0 * 10.0).round() / 10.0;
                    }
                }
            }
        }
    }
    0.0
}

pub async fn handle_health(State(st): State<Arc<LlmState>>) -> Json<Value> {
    let loaded = st.is_running();
    let (idle_sec, requests, last_error) = {
        let h = st.holder.lock().unwrap();
        let idle = if loaded {
            h.last_used
                .map(|t| (t.elapsed().as_secs_f64() * 10.0).round() / 10.0)
                .unwrap_or(0.0)
        } else {
            0.0
        };
        (idle, h.requests, h.last_error.clone())
    };
    let model_ok = std::fs::metadata(&st.cfg.model_path)
        .map(|m| m.is_file() && m.len() > 500_000_000)
        .unwrap_or(false);
    let bin_ok = Path::new(&st.cfg.llama_bin).is_file();

    Json(json!({
        "ok": model_ok && bin_ok,
        "engine": "sacm-core-rs-ondemand",
        "model": st.cfg.model_name,
        "model_ready": model_ok,
        "bin_ready": bin_ok,
        "loaded": loaded,
        "threads": st.cfg.cpu_threads,
        "keep_alive_sec": st.cfg.keep_alive_sec,
        "idle_sec": idle_sec,
        "requests": requests,
        "proxy_rss_mb": read_proc_rss_mb(None),
        "model_rss_mb": if loaded { st.child_rss_mb() } else { 0.0 },
        "last_error": last_error
    }))
}

pub async fn handle_tags(State(st): State<Arc<LlmState>>) -> Json<Value> {
    let sz = std::fs::metadata(&st.cfg.model_path)
        .map(|m| m.len())
        .unwrap_or(0);
    Json(json!({
        "models": [{
            "name": st.cfg.model_name,
            "size": sz,
            "details": {
                "parameter_size": "3B",
                "quantization_level": "Q4_K_M"
            }
        }]
    }))
}

pub async fn handle_unload(State(st): State<Arc<LlmState>>) -> Json<Value> {
    let unloaded = st.unload();
    Json(json!({
        "ok": true,
        "unloaded": unloaded,
        "loaded": st.is_running(),
        "model_rss_mb": 0.0
    }))
}

pub async fn handle_ollama_chat(
    State(st): State<Arc<LlmState>>,
    Json(p): Json<Value>,
) -> Response {
    let messages = p.get("messages").cloned().unwrap_or_else(|| json!([]));
    let opts = p.get("options").and_then(|v| v.as_object());
    let temp = opts
        .and_then(|o| o.get("temperature").and_then(|v| v.as_f64()))
        .or_else(|| p.get("temperature").and_then(|v| v.as_f64()))
        .unwrap_or(0.1);
    let max_tok = opts
        .and_then(|o| o.get("num_predict").and_then(|v| v.as_u64()))
        .or_else(|| p.get("max_tokens").and_then(|v| v.as_u64()))
        .unwrap_or(1024);
    let json_mode = p.get("format").and_then(|v| v.as_str()) == Some("json");

    match st.forward_chat(messages, temp, max_tok, json_mode).await {
        Ok(data) => {
            let content = data
                .get("choices")
                .and_then(|c| c.as_array())
                .and_then(|a| a.first())
                .and_then(|x| x.get("message"))
                .and_then(|m| m.get("content"))
                .and_then(|c| c.as_str())
                .unwrap_or("");
            let usage = data.get("usage").cloned().unwrap_or_else(|| json!({}));
            Json(json!({
                "model": st.cfg.model_name,
                "message": {"role": "assistant", "content": content},
                "done": true,
                "usage": usage
            }))
            .into_response()
        }
        Err(e) => (StatusCode::BAD_GATEWAY, Json(json!({"error": e}))).into_response(),
    }
}

pub async fn handle_openai_chat(
    State(st): State<Arc<LlmState>>,
    Json(p): Json<Value>,
) -> Response {
    let messages = p.get("messages").cloned().unwrap_or_else(|| json!([]));
    let temp = p.get("temperature").and_then(|v| v.as_f64()).unwrap_or(0.1);
    let max_tok = p.get("max_tokens").and_then(|v| v.as_u64()).unwrap_or(1024);
    let json_mode = p
        .get("response_format")
        .and_then(|rf| rf.get("type"))
        .and_then(|t| t.as_str())
        == Some("json_object");

    match st.forward_chat(messages, temp, max_tok, json_mode).await {
        Ok(data) => Json(data).into_response(),
        Err(e) => (StatusCode::BAD_GATEWAY, Json(json!({"error": e}))).into_response(),
    }
}
