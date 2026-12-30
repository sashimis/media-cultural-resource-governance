mod dedup;
mod fs_ops;
mod llm_proxy;
mod pii;
mod stream_io;

use axum::extract::{DefaultBodyLimit, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post, put};
use axum::{Json, Router};
use fs_ops::{FsScanRequest, RootGuard, Sha256Request};
use llm_proxy::{read_proc_rss_mb, LlmConfig, LlmState};
use pii::{PiiBatchRequest, PiiScanRequest};
use serde_json::{json, Value};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

struct CoreState {
    started: Instant,
    guard: Arc<RootGuard>,
    pii_calls: AtomicU64,
    dedup_calls: AtomicU64,
    fs_calls: AtomicU64,
}

async fn core_health(State(st): State<Arc<CoreState>>) -> Json<Value> {
    Json(json!({
        "ok": true,
        "engine": "sacm-core-rs",
        "version": env!("CARGO_PKG_VERSION"),
        "uptime_sec": st.started.elapsed().as_secs(),
        "rss_mb": read_proc_rss_mb(None),
        "stats": {
            "pii_calls": st.pii_calls.load(Ordering::Relaxed),
            "dedup_calls": st.dedup_calls.load(Ordering::Relaxed),
            "fs_calls": st.fs_calls.load(Ordering::Relaxed),
        }
    }))
}

async fn api_pii_scan(
    State(st): State<Arc<CoreState>>,
    Json(req): Json<PiiScanRequest>,
) -> Json<Value> {
    st.pii_calls.fetch_add(1, Ordering::Relaxed);
    let res = pii::scan_text_for_pii(&req.text, &req.filename, &req.title, &req.summary_note);
    Json(serde_json::to_value(res).unwrap_or_else(|_| json!({"has_pii": false})))
}

async fn api_pii_scan_batch(
    State(st): State<Arc<CoreState>>,
    Json(req): Json<PiiBatchRequest>,
) -> Json<Value> {
    st.pii_calls.fetch_add(1, Ordering::Relaxed);
    let res = tokio::task::spawn_blocking(move || pii::scan_batch(&req))
        .await
        .expect("pii batch task");
    Json(serde_json::to_value(res).unwrap_or_else(|_| json!({"scanned": 0, "hit_total": 0, "results": []})))
}

async fn api_dedup_clusters(
    State(st): State<Arc<CoreState>>,
    Json(req): Json<dedup::DedupRequest>,
) -> Json<Value> {
    st.dedup_calls.fetch_add(1, Ordering::Relaxed);
    let res = tokio::task::spawn_blocking(move || dedup::find_near_duplicate_clusters(&req))
        .await
        .expect("dedup task");
    Json(serde_json::to_value(res).unwrap_or_else(|_| json!({"summary": {}, "clusters": []})))
}

async fn api_fs_sha256(
    State(st): State<Arc<CoreState>>,
    Json(req): Json<Sha256Request>,
) -> Response {
    st.fs_calls.fetch_add(1, Ordering::Relaxed);
    let guard = st.guard.clone();
    match tokio::task::spawn_blocking(move || fs_ops::handle_sha256(&guard, &req)).await {
        Ok(Ok(res)) => Json(res).into_response(),
        Ok(Err("forbidden")) => (StatusCode::FORBIDDEN, Json(json!({"ok": false, "error": "forbidden"}))).into_response(),
        Ok(Err("not_found")) => (StatusCode::NOT_FOUND, Json(json!({"ok": false, "error": "not_found"}))).into_response(),
        Ok(Err(code)) => (StatusCode::BAD_REQUEST, Json(json!({"ok": false, "error": code}))).into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

async fn api_fs_scan(
    State(st): State<Arc<CoreState>>,
    Json(req): Json<FsScanRequest>,
) -> Response {
    st.fs_calls.fetch_add(1, Ordering::Relaxed);
    let guard = st.guard.clone();
    match tokio::task::spawn_blocking(move || fs_ops::handle_fs_scan(&guard, &req)).await {
        Ok(Ok(res)) => Json(res).into_response(),
        Ok(Err("forbidden")) => (StatusCode::FORBIDDEN, Json(json!({"ok": false, "error": "forbidden"}))).into_response(),
        Ok(Err("not_found")) => (StatusCode::NOT_FOUND, Json(json!({"ok": false, "error": "not_found"}))).into_response(),
        Ok(Err(code)) => (StatusCode::BAD_REQUEST, Json(json!({"ok": false, "error": code}))).into_response(),
        Err(_) => StatusCode::INTERNAL_SERVER_ERROR.into_response(),
    }
}

fn build_core_router(core_state: Arc<CoreState>) -> Router {
    let guard = core_state.guard.clone();
    let stream_routes = Router::new()
        .route("/core/upload/chunk", put(stream_io::handle_upload_chunk))
        .route("/core/media/stream", get(stream_io::handle_media_stream))
        .with_state(guard);

    Router::new()
        .route("/core/health", get(core_health))
        .route("/core/pii/scan", post(api_pii_scan))
        .route("/core/pii/scan_batch", post(api_pii_scan_batch))
        .route("/core/dedup/clusters", post(api_dedup_clusters))
        .route("/core/fs/sha256", post(api_fs_sha256))
        .route("/core/fs/scan", post(api_fs_scan))
        .with_state(core_state)
        .merge(stream_routes)
        .layer(DefaultBodyLimit::max(64 * 1024 * 1024))
}

fn build_llm_router(llm_state: Arc<LlmState>) -> Router {
    Router::new()
        .route("/health", get(llm_proxy::handle_health))
        .route("/api/tags", get(llm_proxy::handle_tags))
        .route("/unload", post(llm_proxy::handle_unload))
        .route("/api/chat", post(llm_proxy::handle_ollama_chat))
        .route("/v1/chat/completions", post(llm_proxy::handle_openai_chat))
        .with_state(llm_state)
        .layer(DefaultBodyLimit::max(16 * 1024 * 1024))
}

fn main() {
    let workers = std::env::var("SACM_WORKERS")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(2)
        .clamp(1, 4);

    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(workers)
        .enable_all()
        .build()
        .expect("tokio runtime");

    rt.block_on(async move {
        let core_bind =
            std::env::var("CORE_BIND").unwrap_or_else(|_| "0.0.0.0:8093".to_string());
        let llm_port = std::env::var("LLM_PROXY_PORT").unwrap_or_else(|_| "11434".to_string());
        let llm_bind = std::env::var("LLM_PROXY_BIND")
            .unwrap_or_else(|_| format!("0.0.0.0:{}", llm_port));
        let disable_llm = std::env::var("DISABLE_LLM_PROXY").unwrap_or_default() == "1";

        let guard = Arc::new(RootGuard::from_env());
        let core_state = Arc::new(CoreState {
            started: Instant::now(),
            guard,
            pii_calls: AtomicU64::new(0),
            dedup_calls: AtomicU64::new(0),
            fs_calls: AtomicU64::new(0),
        });
        let llm_state = Arc::new(LlmState::new(LlmConfig::from_env()));

        let core_listener = tokio::net::TcpListener::bind(&core_bind)
            .await
            .expect("bind core listener");
        eprintln!("[sacm-core-rs] governance & stream core listening on {}", core_bind);

        let core_app = build_core_router(core_state);
        let core_task = tokio::spawn(async move {
            let _ = axum::serve(core_listener, core_app).await;
        });

        let llm_state_watchdog = llm_state.clone();
        let llm_task = if !disable_llm {
            tokio::spawn(async move {
                let mut interval = tokio::time::interval(Duration::from_secs(15));
                loop {
                    interval.tick().await;
                    llm_state_watchdog.reap_if_idle();
                }
            });
            let llm_listener = tokio::net::TcpListener::bind(&llm_bind)
                .await
                .expect("bind llm proxy listener");
            eprintln!("[sacm-core-rs] on-demand LLM proxy listening on {}", llm_bind);
            let llm_app = build_llm_router(llm_state.clone());
            Some(tokio::spawn(async move {
                let _ = axum::serve(llm_listener, llm_app).await;
            }))
        } else {
            None
        };

        // Wait for SIGTERM or SIGINT
        let ctrl_c = async {
            let _ = tokio::signal::ctrl_c().await;
        };
        #[cfg(unix)]
        let terminate = async {
            if let Ok(mut sig) =
                tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
            {
                sig.recv().await;
            }
        };
        #[cfg(not(unix))]
        let terminate = std::future::pending::<()>();

        tokio::select! {
            _ = ctrl_c => {},
            _ = terminate => {},
        }

        eprintln!("[sacm-core-rs] shutting down, unloading llama-server if active...");
        llm_state.unload();
        core_task.abort();
        if let Some(t) = llm_task {
            t.abort();
        }
    });
}
