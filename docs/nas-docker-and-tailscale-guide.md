# NAS Docker 免重启部署与 Tailscale / Funnel 零域名远程接入指南

## 1. 标准 Docker Compose 启动（适用于 QNAP Container Station / Linux 主机）

1. 复制 `.env.example` 为 `.env`，修改管理员演示账号密码及端口参数。
2. 在 `packages/campus-cultural-resource-system/` 目录下准备配置并启动容器：
   ```bash
   python3 prepare.py --help
   docker compose up -d
   ```
3. 推荐容器资源配额：`4.0 CPUs` / `4096 MiB RAM`（满足后台 H.264 兼容流转码与纯 CPU RapidOCR 识读并发需求）。

## 2. 零域名校外安全访问（双轨方案）

在校园网动态 DHCP 或无公网固定 IP 环境下，无需重启 NAS 或修改路由器端口映射，可任选以下两种安全接入方式：

- **轨道 A（Tailscale 专网，推荐管理员/核心教师）**：使用 `compose.tailscale.template.yaml` 启动独立 Tailscale Sidecar 容器，通过 `tailscale serve` 将内网 `8090` 服务映射至私密 `https://<node>.<tailnet>.ts.net`。
- **轨道 B（Tailscale Funnel 免客户端 HTTPS，推荐全体教师浏览器直连）**：在完成 Tailscale 节点认证后，执行 `enable_remote_access.sh`（或 `tailscale funnel --bg 8090`），即可获得免费自动续期的公网 HTTPS 入口。

## 3. 外网版权与安全门禁

当配置 `ALLOW_EXTERNAL_TUNNEL=1`、`COOKIE_SECURE=1` 且请求经由 `TRUSTED_PROXIES` 转发时：
1. 系统依据可信代理头识别客户端来源，直接暴露公网端口的未代理请求仍被拦截（`403`）。
2. 所有外网会话强制启用 `Secure` Cookie 与同源校验。
3. 商业教学用“经典影视参考片”在外网模式下**自动隐藏检索并拦截流媒体与下载接口**，确保外网仅可访问合规原创教学资源。
