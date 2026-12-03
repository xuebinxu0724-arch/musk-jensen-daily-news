# 马斯克 & 黄仁勋 每日动态追踪（GitHub Actions）

每天 **北京时间 21:38（UTC 13:38）** 自动通过 GitHub Actions 抓取 **埃隆·马斯克（Elon Musk）** 与 **黄仁勋（Jensen Huang）** 及其关联公司（Tesla、SpaceX/Starlink、xAI/Grok、X、Neuralink、NVIDIA）的最新中英文新闻 RSS，调用 AI 生成结构化中文简报与 **9:16 竖屏配音短视频**，并自动完成多路输出：

1. **归档到本仓库**：自动保存文字日报为 `reports/YYYY-MM-DD.md`，并更新下方「最新日报」索引。
2. **生成 9:16 竖屏配音短视频**：自动生成含微软神经网络中文主播语音（`zh-CN-YunxiNeural`）、毫秒同步字幕、Studio 真实电钢/钢琴伴奏（自动闪避人声）的 `1080×1920` 高清 MP4，并发布至仓库 [daily-videos Release](https://github.com/xuebinxu0724-arch/musk-jensen-daily-news/releases/tag/daily-videos)（不膨胀 Git 体积）。
3. **邮件推送**：通过 SMTP 发送 HTML + Markdown 邮件（内含当日短视频直链）。
4. **同步到 Google Drive**：配合 [`docs/google_apps_script_pull.gs`](docs/google_apps_script_pull.gs) 定时拉取当日文字简报与 MP4 视频至 Google Drive。

---

## 最新日报

<!-- LATEST_REPORTS_START -->
- [2026-12-04 每日简报](reports/2026-12-04.md)
- [2026-12-03 每日简报](reports/2026-12-03.md)
- [2026-12-02 每日简报](reports/2026-12-02.md)
- [2026-12-01 每日简报](reports/2026-12-01.md)
<!-- LATEST_REPORTS_END -->

---

## 快速配置指南（GitHub Secrets）

打开仓库页面：**Settings → Secrets and variables → Actions → New repository secret**，按需添加以下 Secret：

### 1. AI 中文摘要（二选一）

未配置 API Key 时，工作流会自动降级为「去重后的原始 RSS 新闻速览」，不会报错中断。

| Secret 名称 | 必填 | 说明 |
| --- | --- | --- |
| `GEMINI_API_KEY` | 推荐 | Google AI Studio 申请的 Gemini API Key（默认模型 `gemini-3.8-flash`） |
| `OPENAI_API_KEY` | 可选 | OpenAI 或兼容 OpenAI 格式的 API Key（默认模型 `gpt-4o-mini`） |
| `OPENAI_BASE_URL` | 可选 | 兼容接口地址，例如 DeepSeek / OpenRouter（默认 `https://api.openai.com/v1`） |
| `AI_PROVIDER` | 可选 | 手动指定 `gemini` 或 `openai`（默认自动检测，优先 Gemini） |
| `AI_MODEL` | 可选 | 自定义模型名（覆盖默认模型） |

### 2. 邮件推送（SMTP）

未配置时自动跳过发信。

| Secret 名称 | 必填 | 说明 |
| --- | --- | --- |
| `SMTP_HOST` | 是 | 例如 Gmail: `smtp.gmail.com`、QQ 邮箱: `smtp.qq.com`、163 邮箱: `smtp.163.com` |
| `SMTP_PORT` | 可选 | 默认 `465`（SSL）；若用 STARTTLS 可填 `587` |
| `SMTP_USER` | 是 | 发件邮箱账号（如 `yourname@gmail.com`） |
| `SMTP_PASS` | 是 | 邮箱**应用专用密码 / SMTP 授权码**（不要填登录密码） |
| `EMAIL_TO` | 可选 | 收件人邮箱，多个地址用英文逗号 `,` 分隔（默认发给 `SMTP_USER`） |
| `EMAIL_FROM` | 可选 | 自定义发件人显示（默认同 `SMTP_USER`） |

### 3. 同步到 Google Drive（`反重力测试` 目录）

> **说明**：`GDRIVE_FOLDER_ID` 可填写目标文件夹 ID（URL 中 `/folders/` 后面的字符串）。

支持两种个人网盘认证方式（**强烈推荐方式 A，2 分钟即可完成，无需 GCP 控制台和 OAuth 审核**）：

#### 方式 A：Google Apps Script Webhook（推荐）
1. 打开 [script.google.com](https://script.google.com) 新建项目，将仓库中 [`docs/google_apps_script.gs`](docs/google_apps_script.gs) 的全部代码粘贴进去。
2. 在左侧 **项目设置 → 脚本属性** 中新增 `WEBHOOK_SECRET`，填入一串自定义随机字符串。
3. 点击右上角 **部署 → 新建部署 → 类型选「Web 应用」**：
   - **执行身份**：我
   - **谁可以访问**：任何人（接口通过 `WEBHOOK_SECRET` 校验身份）
4. 将生成的 Web 应用 URL 填入 GitHub Secret：

| Secret 名称 | 必填 | 说明 |
| --- | --- | --- |
| `GDRIVE_FOLDER_ID` | 是 | 目标文件夹 ID |
| `GDRIVE_WEBHOOK_URL` | 是 | 上一步部署生成的 `https://script.google.com/macros/s/.../exec` |
| `GDRIVE_WEBHOOK_SECRET` | 推荐 | 与 Apps Script 中 `WEBHOOK_SECRET` 一致的密钥 |
| `GDRIVE_UPLOAD_AS_DOC` | 可选 | 填 `true` 则保存为 Google Doc；不填或 `false` 则保存为 `.md` 文件 |

#### 方式 B：Google Drive API OAuth2 Refresh Token（进阶）
如果你已有 GCP OAuth2 凭据，也可配置以下三个 Secret（与方式 A 二选一，同时配置时优先方式 A）：
- `GDRIVE_CLIENT_ID`
- `GDRIVE_CLIENT_SECRET`
- `GDRIVE_REFRESH_TOKEN`
- `GDRIVE_FOLDER_ID`

---

## 手动触发与本地调试

- **在 GitHub 手动测试**：进入仓库 **Actions → Daily Musk & Jensen News → Run workflow**，可一键触发运行（支持勾选跳过邮件或跳过 Google Drive）。
- **自定义关注源**：直接编辑 [`config/sources.json`](config/sources.json) 增减 RSS 源、关键词或抓取条数。
- **本地运行测试**：
  ```bash
  # 仅抓取并输出预览（不写文件、不发邮件、不上传网盘）
  python3 -m src.main --dry-run

  # 运行单元测试
  python3 -m unittest discover -s tests -v
  ```
