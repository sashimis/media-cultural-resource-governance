# Cultural Asset Core (`sacm-core-rs`)

A single-binary, zero-C-dependency Rust microservice (`x86_64-unknown-linux-musl` static ELF, ~3.6 MB) providing high-throughput governance computation, streaming I/O, and on-demand `llama-server` lifecycle management for NAS-hosted cultural asset repositories.

## Capabilities

| Port | Endpoints | Responsibility |
| :---: | :--- | :--- |
| `8093` | `GET /core/health` | Runtime telemetry (`rss_mb`, uptime, call counters) |
| `8093` | `POST /core/pii/scan`, `/core/pii/scan_batch` | Linear-time DFA PII firewall (GB 11643-1999 18-digit ID checksum, ±40-char CJK phone context, dense student-ID roster detection) via `rayon` |
| `8093` | `POST /core/dedup/clusters` | Compact sorted `Vec<u64>` 3-gram shingle Jaccard + LSH + Union-Find near-duplicate clustering |
| `8093` | `POST /core/fs/sha256`, `/core/fs/scan` | Root-confined (`RootGuard`) 64 KiB stack-buffer streaming SHA-256 & parallel directory traversal |
| `8093` | `PUT /core/upload/chunk`, `GET /core/media/stream` | Constant-memory positioned `pwrite` chunk writer and async `HTTP Range 206` media streamer |
| `11434` | `/health`, `/api/tags`, `/unload`, `/api/chat`, `/v1/chat/completions` | Drop-in on-demand `llama-server` proxy (`nice 19`, idle auto-unload, `0 MB` idle weight memory) |

## Build & Test

```bash
# Run unit & adversarial boundary tests
cargo test

# Native release build
cargo build --release

# Static x86_64 Linux musl cross-compile (from macOS arm64 using zig cc)
CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER=x86_64-linux-musl-zig-cc \
RUSTFLAGS="-C target-feature=+crt-static -C link-self-contained=no" \
cargo build --release --target x86_64-unknown-linux-musl
```

## License

Apache License 2.0
