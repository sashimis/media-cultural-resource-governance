# Media & Cultural Resource Governance Suite

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

> **English Summary**: An open-source, self-hosted, dual-system suite for **campus audiovisual media archiving, offline CPU opening/closing credits OCR governance, four-right supply evaluation (S1)** and **decoupled regional public cultural venue multi-constraint matching, counterfactual What-If gap simulation, and four-stage delivery retest tracking (S2)**. Designed to run smoothly on low-power x86 NAS devices (e.g., QNAP/Docker) with zero-reboot deployment and optional zero-domain HTTPS remote access via Tailscale Funnel.

---

## 一、项目定位与双系统解耦架构

本开源套件由两个**源码零重叠、数据库独立、可单独部署**的轻量级 Web 系统组成，两者之间仅通过标准化的脱敏受控供给目录协议（`schemas/cultural_supply_exchange_v1.schema.json`）衔接：

| 子系统 | 目录 | 核心定位 | 默认端口 |
| :--- | :--- | :--- | :--- |
| **S1：高校文化资源分析系统** (`campus-cultural-resource-system`) | [`packages/campus-cultural-resource-system/`](packages/campus-cultural-resource-system/) | 面向高校影视/艺术教学单位：40 类影音图文格式上传、双速 H.264/AAC 兼容流与 WebVTT 字幕拉片、片头 5 秒/片尾字幕纯 CPU 离线 OCR 演职预填与保守静默治理、六维检索、四维权利判定（可供/限用/待核/不可供）与受控对外供给导出 | `8090` |
| **S2：区域文化资源供给分析系统** (`regional-cultural-supply-system`) | [`packages/regional-cultural-supply-system/`](packages/regional-cultural-supply-system/) | 面向社区文化中心、农家书屋与基层公共文化场馆：接收上游脱敏供给目录与撤回清单、六道硬约束逐项筛除与零匹配缺口归因（不强推不合规资源）、反事实改进情景测算（补配无障碍字幕 vs 终端/兼容流升级）、四态投放漏斗与去重问题复测闭环 | `18770` |

### 系统架构图

- **S1 总体功能与数据治理架构**：[`docs/S1_architecture.png`](docs/S1_architecture.png)（原生可编辑源图：[`docs/S1_architecture.drawio`](docs/S1_architecture.drawio)）
- **S2 多约束配对、情景测算与投放复测架构**：[`docs/S2_architecture.png`](docs/S2_architecture.png)（原生可编辑源图：[`docs/S2_architecture.drawio`](docs/S2_architecture.drawio)）

![S1 Architecture](docs/S1_architecture.png)

![S2 Architecture](docs/S2_architecture.png)

---

## 二、核心特性

### 1. S1（高校文化资源分析与影像作品媒体库）
- **40 种影音图文格式与双速流媒体兼容引擎**：支持 `.mp4/.mov/.mkv/.avi/.mpg/.flv/.wmv/.rmvb` 等历史归档格式；标准 H.264/AAC 快启直拷，不兼容编码后台低优先级生成 `play_proxy.mp4`（H.264/AAC）并将外挂 `.srt/.ass/.ssa` 自动转为 WebVTT，保留原始母带。
- **片头 5 秒 / 片尾字幕纯 CPU 离线识读与保守静默治理**：内置 `PyAV + RapidOCR (PP-OCRv4 ONNX)` 三源合一提取引擎，自动识别片名、导演、编剧、指导教师并正则剥离学号/手机号等敏感信息；后台静默治理严守**仅补空白、绝不覆盖人工已填**原则，识别冲突自动送入管理员审核池。
- **四维权利判定与版本谱系**：围绕浏览、复制、展映、改编四项权利及授权凭证/有效期，支持 CSV 批量导入（1-based 精确行号报错、同号异版谱系留痕、按批次一键回滚），确定性判定 `可供 / 限用 / 待核 / 不可供`，导出受控目录时物理剥离校内账号、内部路径与商业教学参考片并防御 CSV 公式注入。
- **双轨外网隔离与运维加固**：支持可信反向代理真实 IP 识别、Tailscale 专网 + Tailscale Funnel 免域名自动 HTTPS 接入；外网隧道模式自动启用 `Secure` Cookie 并自动隐藏/阻断经典教学参考片；内置工作级排队锁、全量配额核算、孤儿暂存清理与 SQLite 每日热备份。

### 2. S2（区域文化资源供给分析系统）
- **完全解耦独立运行**：独立 SQLite 数据库与 Web 工作台，仅消费上游脱敏 JSON/CSV 交换包，不访问上游内部账号或源库。
- **六道硬约束可解释筛除与零匹配保护**：依次校验撤回拦截、用途授权、跨日活动有效期、无障碍中文字幕、场馆终端解码能力与时长窗口；无合规候选时如实输出零匹配缺口与逐条排除理由，绝不强行推荐。
- **反事实情景测算器（What-If）**：在不修改真实台账的前提下量化对比“情景 A：补配无障碍字幕”“情景 B：升级场馆终端/生成通用 H.264 兼容流”与“情景 C：双措施并行”的覆盖率增量，并显式标注测算值边界。
- **四态投放漏斗与复测闭环**：严格区分“推荐→接收→投放→完成”四态与人数/人次/点位口径（缺测严标 `NA`），问题台账按编号去重且 `已修改未复测` 绝不计入已解决。

---

## 三、快速本地试运行

### 启动 S1（高校文化资源分析系统）
```bash
cd packages/campus-cultural-resource-system
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
INTAKE_MODE=demo PORT=18765 python3 app/siteapp.py
# 浏览器访问 http://127.0.0.1:18765
```

### 启动 S2（区域文化资源供给分析系统）
```bash
cd packages/regional-cultural-supply-system
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
PORT=18770 python3 app/regional_app.py
# 浏览器访问 http://127.0.0.1:18770
```

### 运行自动化测试
```bash
cd packages/regional-cultural-supply-system
python3 test_regional_s2.py
```

---

## 四、文档索引

- [`docs/metadata-and-rights-standard.md`](docs/metadata-and-rights-standard.md)：六维正交元数据分类标准、四维权利状态判定规则与 S1↔S2 受控交换协议说明
- [`docs/nas-docker-and-tailscale-guide.md`](docs/nas-docker-and-tailscale-guide.md)：NAS Docker 免重启部署、资源配额建议与 Tailscale / Funnel 零域名校外 HTTPS 接入指南
- [`schemas/cultural_supply_exchange_v1.schema.json`](schemas/cultural_supply_exchange_v1.schema.json)：S1→S2 受控对外供给目录 JSON Schema
- [`schemas/sample_controlled_supply_catalog.json`](schemas/sample_controlled_supply_catalog.json)：合成脱敏示例供给交换包

---

## 五、开源协议

本项目采用 [Apache License 2.0](LICENSE) 开源许可协议。仓库内全部示例配置、课程字典与样例目录均为脱敏合成数据，不含任何真实机构内网地址、个人凭据或受版权保护的商业影音文件。
