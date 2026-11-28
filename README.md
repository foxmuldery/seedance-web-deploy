# 兔狲视频生成器

火山方舟 Seedance 2.0 的内部测试网页，支持文生视频、图生视频、视频生视频、真人肖像 Asset 授权、TOS 外链上传、任务轮询、下载、费用估算和详细日志。

## 本地运行

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-seedance-web.txt
SEEDANCE_WEB_PORT=8767 .venv/bin/python volcengine_seedance_web.py
```

打开：

```text
http://127.0.0.1:8767/
```

## Docker 部署

```bash
cp .env.seedance-web.example .env.seedance-web
# 编辑 .env.seedance-web，填入方舟和 TOS 密钥
docker compose -f docker-compose.seedance-web.yml up -d --build
```

默认访问：

```text
http://服务器IP:8080/
```

## Cloudflare 建议

当前版本是带后端的 Python 工具，推荐先部署到服务器，再用 Cloudflare Tunnel / Access 暴露域名和权限控制。

不建议把密钥写入前端，也不要把 `.env.seedance-web`、`.seedance_web_config.json`、输出视频、日志文件提交到 GitHub。

## 访问密码

在 `.env.seedance-web` 中设置：

```bash
SEEDANCE_WEB_USERNAME=tusun
SEEDANCE_WEB_ALLOW_ANY_USERNAME=1
SEEDANCE_WEB_PASSWORD=你的访问密码
```

设置后，网页和所有 API 都会要求浏览器输入用户名和密码。`SEEDANCE_WEB_ALLOW_ANY_USERNAME=1` 表示用户名可以让同事自己填写，后端只校验共享密码，并把用户名写入日志用于统计。

如果需要恢复固定用户名校验，设置：

```bash
SEEDANCE_WEB_ALLOW_ANY_USERNAME=0
```

不要把 `.env.seedance-web` 提交到 GitHub。

## 统一用量上报

视频生成器会把 Seedance 任务提交、状态查询和下载写入兔狲后期助手统一账本：

```bash
TSUN_USAGE_ENDPOINT=https://voice.bianjuziyuan.com/api/usage/events
TSUN_USAGE_INGEST_TOKEN=统一上报Token
TSUN_APP_ID=video_generator
TSUN_USAGE_PROVIDER=seedance
TSUN_STATUS_REPORT_MIN_SECONDS=60
```

`TSUN_USAGE_INGEST_TOKEN` 未配置时不会阻断生成流程；本地调试可把 `TSUN_USAGE_ENDPOINT` 指到 `http://127.0.0.1:5183/api/usage/events`。

生产环境安全要求：

- `ARK_API_KEY` 只放服务端环境变量。
- 线上页面隐藏 API Key 输入框，后端拒绝带 `apiKey` 字段的请求体。
- `SEEDANCE_ALLOW_BROWSER_API_KEY` 生产环境保持 `0` 或不设置；只有 localhost 本地调试才允许浏览器临时 Key。
- Cloudflare Access 模式从已验签的用户声明中取身份；Basic 模式将共享口令的成员视作同一工作区。
- `video_status` 入账按状态变化或 `TSUN_STATUS_REPORT_MIN_SECONDS` 间隔节流，避免状态轮询刷爆主账本。

## 部署与产物访问

升级时部署脚本会保留服务器上的旧 `.env.seedance-web`。如果以前照抄过示例口令，请先在该文件或实际密钥管理器中轮换 `SEEDANCE_WEB_PASSWORD`，随后重新创建容器以加载新值。Basic 模式会在监听端口前拒绝旧示例口令。如果使用 Cloudflare Access，可以从运行环境移除旧 Basic 口令。其他复用了该值的服务也应独立轮换。

- 本机回环直连可免登录。Compose 默认仅发布至宿主机回环地址，并要求设置 `SEEDANCE_WEB_PASSWORD` 或启用 Cloudflare Access。宿主机上的 Tunnel 可以直接访问该回环端口。确需从其他机器接入时，在运行 Compose 的环境中设置 `SEEDANCE_PUBLISH_IP` 并使用 TLS 反向代理。
- 保留同事各自的任务权限时，同时配置 `SEEDANCE_ACCESS_TEAM`（团队短名）和 `SEEDANCE_ACCESS_AUDIENCE`（该 Access 应用的 AUD）。服务端从指定团队的公钥验证签名、颁发者、受众和时效；任何一项失败都会拒绝请求。旧的仅转发邮箱头部署需要完成此配置。Basic 共享口令模式保留工作区级账户访问，自填用户名仅用于统计。
- API 上游固定为火山方舟北京 HTTPS 接口。共享 TOS 使用服务端设置的桶、区域及端点。输出位置由启动环境的 `SEEDANCE_OUTPUT_ROOT` 指定。
- 新下载的视频附有任务归属及已导出文件记录，服务重启后仍可下载。旧任务的所有权无法从旧日志可靠还原。原文件仍在磁盘，单工作区可按供应商任务 ID 重新查询和下载。多用户 Access 模式只向创建者提供升级后的任务。
