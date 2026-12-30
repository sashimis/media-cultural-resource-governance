use crate::fs_ops::RootGuard;
use axum::body::Body;
use axum::extract::{Query, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::Json;
use futures_util::StreamExt;
use serde::{Deserialize, Serialize};
use std::fs::OpenOptions;
use std::io::SeekFrom;
use std::os::unix::fs::FileExt;
use std::sync::Arc;
use tokio::io::{AsyncReadExt, AsyncSeekExt};
use tokio_util::io::ReaderStream;

#[derive(Debug, Clone, Deserialize)]
pub struct ChunkWriteQuery {
    pub path: String,
    pub offset: u64,
    #[serde(default)]
    pub total: u64,
    #[serde(default)]
    pub truncate_end: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct ChunkWriteResponse {
    pub ok: bool,
    pub written: u64,
    pub end_offset: u64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct StreamQuery {
    pub path: String,
    #[serde(default)]
    pub mime: String,
}

/// Parse single HTTP Range header (`bytes=start-end`, `bytes=start-`, `bytes=-suffix`).
pub fn parse_byte_range(range_hdr: &str, total: u64) -> Result<(u64, u64), ()> {
    let s = range_hdr.trim();
    let rest = s.strip_prefix("bytes=").ok_or(())?;
    if rest.contains(',') {
        return Err(());
    }
    let (a, b) = rest.split_once('-').ok_or(())?;
    if total == 0 {
        return Err(());
    }
    if a.is_empty() && b.is_empty() {
        return Err(());
    }
    let (start, end) = if !a.is_empty() {
        let st: u64 = a.parse().map_err(|_| ())?;
        let en: u64 = if b.is_empty() {
            total - 1
        } else {
            b.parse().map_err(|_| ())?
        };
        (st, en)
    } else {
        let suffix: u64 = b.parse().map_err(|_| ())?;
        if suffix == 0 {
            return Err(());
        }
        let st = total.saturating_sub(suffix);
        (st, total - 1)
    };
    if start >= total || end < start || end >= total {
        return Err(());
    }
    Ok((start, end))
}

/// Constant-memory positioned chunk writer using streaming body + pwrite (`write_all_at`).
pub async fn handle_upload_chunk(
    State(guard): State<Arc<RootGuard>>,
    Query(q): Query<ChunkWriteQuery>,
    body: Body,
) -> Response {
    let target = match guard.resolve_writable(&q.path) {
        Ok(p) => p,
        Err("forbidden") => {
            return (StatusCode::FORBIDDEN, Json(serde_json::json!({"ok": false, "error": "forbidden"}))).into_response();
        }
        Err(_) => {
            return (StatusCode::BAD_REQUEST, Json(serde_json::json!({"ok": false, "error": "invalid_path"}))).into_response();
        }
    };

    let file = match OpenOptions::new().create(true).write(true).read(true).open(&target) {
        Ok(f) => f,
        Err(e) => {
            return (StatusCode::INTERNAL_SERVER_ERROR, Json(serde_json::json!({"ok": false, "error": e.to_string()}))).into_response();
        }
    };

    let mut cur_offset = q.offset;
    let mut written: u64 = 0;
    let mut stream = body.into_data_stream();
    while let Some(next_chunk) = stream.next().await {
        let bytes = match next_chunk {
            Ok(b) => b,
            Err(e) => {
                return (StatusCode::BAD_REQUEST, Json(serde_json::json!({"ok": false, "error": e.to_string()}))).into_response();
            }
        };
        if bytes.is_empty() {
            continue;
        }
        if q.total > 0 && cur_offset + (bytes.len() as u64) > q.total {
            return (StatusCode::CONFLICT, Json(serde_json::json!({"ok": false, "error": "exceeds_total"}))).into_response();
        }
        if let Err(e) = file.write_all_at(&bytes, cur_offset) {
            return (StatusCode::INTERNAL_SERVER_ERROR, Json(serde_json::json!({"ok": false, "error": e.to_string()}))).into_response();
        }
        let n = bytes.len() as u64;
        cur_offset += n;
        written += n;
    }

    if q.truncate_end {
        let _ = file.set_len(cur_offset);
    }
    if q.total > 0 && cur_offset == q.total {
        let _ = file.sync_data();
    }

    (
        StatusCode::OK,
        Json(ChunkWriteResponse {
            ok: true,
            written,
            end_offset: cur_offset,
        }),
    )
        .into_response()
}

/// Zero-heap-copy async HTTP Range 206 media streamer.
pub async fn handle_media_stream(
    State(guard): State<Arc<RootGuard>>,
    Query(q): Query<StreamQuery>,
    headers: HeaderMap,
) -> Response {
    let target = match guard.resolve_existing(&q.path) {
        Ok(p) => p,
        Err("forbidden") => return StatusCode::FORBIDDEN.into_response(),
        Err(_) => return StatusCode::NOT_FOUND.into_response(),
    };

    let mut file = match tokio::fs::File::open(&target).await {
        Ok(f) => f,
        Err(_) => return StatusCode::NOT_FOUND.into_response(),
    };
    let total = match file.metadata().await {
        Ok(m) if m.is_file() => m.len(),
        _ => return StatusCode::NOT_FOUND.into_response(),
    };

    let mime = if !q.mime.trim().is_empty() {
        q.mime.trim().to_string()
    } else {
        match target
            .extension()
            .and_then(|e| e.to_str())
            .map(|e| e.to_ascii_lowercase())
            .as_deref()
        {
            Some("mp4") | Some("m4v") => "video/mp4",
            Some("webm") => "video/webm",
            Some("mov") => "video/quicktime",
            Some("m4a") => "audio/mp4",
            Some("mp3") => "audio/mpeg",
            Some("jpg") | Some("jpeg") => "image/jpeg",
            Some("png") => "image/png",
            Some("vtt") => "text/vtt; charset=utf-8",
            _ => "application/octet-stream",
        }
        .to_string()
    };

    let range_hdr = headers
        .get(header::RANGE)
        .and_then(|v| v.to_str().ok())
        .map(|s| s.trim())
        .unwrap_or("");

    if range_hdr.is_empty() {
        let stream = ReaderStream::with_capacity(file, 65536);
        return Response::builder()
            .status(StatusCode::OK)
            .header(header::CONTENT_TYPE, mime)
            .header(header::ACCEPT_RANGES, "bytes")
            .header(header::CONTENT_LENGTH, total.to_string())
            .header(header::CACHE_CONTROL, "private, max-age=600")
            .body(Body::from_stream(stream))
            .unwrap_or_else(|_| StatusCode::INTERNAL_SERVER_ERROR.into_response());
    }

    let (start, end) = match parse_byte_range(range_hdr, total) {
        Ok(pair) => pair,
        Err(()) => {
            return Response::builder()
                .status(StatusCode::RANGE_NOT_SATISFIABLE)
                .header(header::CONTENT_RANGE, format!("bytes */{}", total))
                .body(Body::empty())
                .unwrap_or_else(|_| StatusCode::RANGE_NOT_SATISFIABLE.into_response());
        }
    };

    let length = end - start + 1;
    if file.seek(SeekFrom::Start(start)).await.is_err() {
        return StatusCode::INTERNAL_SERVER_ERROR.into_response();
    }
    let stream = ReaderStream::with_capacity(file.take(length), 65536);
    Response::builder()
        .status(StatusCode::PARTIAL_CONTENT)
        .header(header::CONTENT_TYPE, mime)
        .header(header::ACCEPT_RANGES, "bytes")
        .header(
            header::CONTENT_RANGE,
            format!("bytes {}-{}/{}", start, end, total),
        )
        .header(header::CONTENT_LENGTH, length.to_string())
        .header(header::CACHE_CONTROL, "private, max-age=600")
        .body(Body::from_stream(stream))
        .unwrap_or_else(|_| StatusCode::INTERNAL_SERVER_ERROR.into_response())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_range_parser_normal_and_adversarial() {
        assert_eq!(parse_byte_range("bytes=0-99", 1000), Ok((0, 99)));
        assert_eq!(parse_byte_range("bytes=500-", 1000), Ok((500, 999)));
        assert_eq!(parse_byte_range("bytes=-100", 1000), Ok((900, 999)));
        assert_eq!(parse_byte_range("bytes=-5000", 1000), Ok((0, 999)));
        // Adversarial / malformed ranges
        assert!(parse_byte_range("bytes=abc-def", 1000).is_err());
        assert!(parse_byte_range("bytes=900-100", 1000).is_err());
        assert!(parse_byte_range("bytes=1000-1005", 1000).is_err());
        assert!(parse_byte_range("bytes=0-1000", 1000).is_err());
        assert!(parse_byte_range("bytes=-0", 1000).is_err());
        assert!(parse_byte_range("bytes=0-0", 0).is_err());
        assert!(parse_byte_range("items=0-10", 1000).is_err());
    }
}
