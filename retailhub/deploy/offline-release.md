# Retail Hub：Ubuntu 离线发布（同机 MySQL）

这是离线包的操作说明。与仓库原 `compose.prod.yaml` 的 PaaS 方案是两条独立部署路径；本次只用 `compose.offline.yaml`。包里不含生产密钥、证书、开发库、开发媒体文件或测试 Offer。应用版本以随包 `RELEASE.txt` 为准。

没有域名或证书时，受控内网初始化可按[第 6 节](#6-临时-http-测试与恢复-https)临时使用 IP + HTTP，之后恢复正式域名 + HTTPS。

## 1. 上传并加载

把 `retailhub-offline-*.tar.gz` 通过公司允许的 SSH / 堡垒机上传，指定实际文件名，不直接用通配符覆盖已有版本。在 Ubuntu 执行（将 `<版本>` 换成包名的版本部分）：

```bash
cd ~
mkdir "retailhub-offline-<版本>"
tar -xzf "retailhub-offline-<版本>.tar.gz" -C "retailhub-offline-<版本>"
cd "retailhub-offline-<版本>"
cat RELEASE.txt
sha256sum -c SHA256SUMS
sudo docker image load -i images.tar
sudo docker image ls
```

校验失败则先不要加载；重新传输并校验。服务器不用 `docker pull`、`docker build`、Git 或安装应用依赖。后续命令在当前解包目录执行，每次开启新 Shell 重新定义：

```bash
rh() { sudo docker compose -f compose.offline.yaml "$@"; }
```

## 2. 持久化目录、证书、配置（首次）

```bash
sudo mkdir -p /data/retailhub/{mysql,media,inbox,certs,nginx-logs} \
  /data/retailhub-backup/{mysql,audit}
sudo chown 1000:1000 /data/retailhub/media /data/retailhub-backup/audit
sudo chmod 700 /data/retailhub/certs /data/retailhub-backup/mysql
sudo ls -la /data/retailhub/mysql
df -hT /data
```

Compose 将 `/data/retailhub/mysql` 直接绑定到容器 `/var/lib/mysql`（不是 Docker 命名卷）。首次部署目录应为空；如发现已有数据文件，先确认其用途，不要清空或覆盖。MySQL 镜像会初始化和处理数据目录权限，不要将其 `chown` 成应用的 UID 1000。同一地址下重建容器时继续使用原目录；重新改目录会指向另一套数据。当前 `/data` 和 `/` 同盘，备份目录落地后仍需按 Infra 现有方式复制到异机。

通过公司授权渠道准备与实际域名匹配、用户电脑信任的证书，将 `fullchain.pem`、`privkey.pem` 放到 `/data/retailhub/certs/`，执行 `sudo chmod 600 /data/retailhub/certs/privkey.pem`。默认网站使用 80/443，不向宿主机发布 MySQL 的 3306 和应用的 8000。若先做第 6 节的临时 HTTP 测试，可等切回 HTTPS 时再放置证书。

**首次**生成两个配置文件，不覆盖既有文件：

```bash
if [ -e .env ] || [ -e mysql.env ]; then
  echo '已有配置，请保留，勿重新生成密码。'
else
  (
    set -e
    umask 077
    django_key=$(openssl rand -hex 32)
    mysql_password=$(openssl rand -hex 32)
    mysql_root_password=$(openssl rand -hex 32)
    sed -e "s/__GENERATE_DJANGO_KEY__/$django_key/" \
      -e "s/__GENERATE_MYSQL_PASSWORD__/$mysql_password/" .env.example > .env
    printf 'MYSQL_ROOT_PASSWORD=%s\n' "$mysql_root_password" > mysql.env
  )
fi
nano .env
rh config --quiet
```

在 `.env` 填写 `RETAILHUB_DOMAIN` 和 `DJANGO_ALLOWED_HOSTS`（均使用实际域名，不含 `https://`）；镜像标签、`MYSQL_DATABASE` 和 `MYSQL_USER` 建议保持包内默认值。需要 AD、DWH、供应商或 AI 时，填对应正式配置，不要复制开发 `.env`。如 LDAPS 使用企业 CA，可将 **CA 公共证书**放到 inbox，`LDAP_CA_FILE=/data/inbox/公司CA文件名.pem`。`.env` 记录应用账号；`mysql.env` 只交给 `db`，记录独立 root 密码。环境变量只用于首次初始化 MySQL 的账号和密码；修改文本不会给已有数据库改密码。

## 3. 初始化生产空库，然后启动网站

按顺序执行，前一条成功再继续：

```bash
rh up -d --no-build --wait --wait-timeout 180 db
rh run --rm --no-deps web python manage.py check_mysql
(
  set -o pipefail
  rh exec -T db sh -c 'printf "%s" "$MYSQL_ROOT_PASSWORD"' |
    rh run --rm --no-deps -T web sh -ec 'MYSQL_PASSWORD=$(cat); test -n "$MYSQL_PASSWORD"; export MYSQL_USER=root MYSQL_PASSWORD; exec python manage.py migrate --noinput'
)
rh run --rm --no-deps web python manage.py createsuperuser
rh up -d --no-build web nginx
rh ps
```

MySQL 镜像在空目录创建库与应用账号，并由随包的初始化脚本将该账号限制为业务读写。一次性迁移容器临时从数据库容器读取 MySQL root 密码，不将其写入 Web / Scheduler 的配置；Django `migrate` 创建业务表、权限和数据库触发器。保留 MySQL root 作为触发器定义者和备份账号，不对宿主机发布 MySQL 端口。业务账号不持有 DROP 等 DDL 权限，延续项目既有审计约定。这一步不加载样例 Offer、测试账号、会话、POP 文件或开发数据。`createsuperuser` 交互创建首个生产管理员，不打包账号。出现 MySQL 初始化失败时先用 `rh logs --tail=100 db` 定位，检查目录权限、空间和配置；不要通过删目录或卷来重试。网站启动失败则用 `rh logs --tail=100 web nginx` 检查。

正式 HTTPS 模式下，用正式域名访问 `https://实际域名/healthz`，应返回 `{"status": "ok"}`；再用刚创建的账号登录后台，验证真实页面与静态资源。要启用 AD，另外验真实员工登录及权限落点；健康检查不验证 AD 或其他外部依赖。

## 4. 独立初始化生产业务数据

- 店铺主数据：配置正式 DWH，或将正式 `stores.csv` 放到 `/data/retailhub/inbox/`，确保容器 UID 1000 可读。先运行 `rh exec web python manage.py sync_stores --dry-run`，确认后运行 `rh exec web python manage.py sync_stores`。需要强制更新已有店铺状态时按既有业务流程确认，不默认使用 `--force`。
- 模板 / Logo：从后台配置已确认的正式模板和 Logo，不复制开发 `media`。如果批准使用项目内置模板，可选执行 `rh exec web python manage.py load_pop_template pop_templates/village_a4.pptx --name 'Village A4 POP' --activate`。模板加载不代表排版、实际渲染或打印验收。
- 历史 LY Offer：无需从开发库导出整表。把确认过的原始 Excel 放到 inbox，先 dry-run 核对购物村、活动年份、品牌匹配与数量，再去掉 `--dry-run` 正式导入。以下命令以 2025 年上海村为例，实际参数按文件修改：

  ```bash
  rh exec web python manage.py import_ly_offers /data/inbox/official-ly.xlsx --village SHV --year 2025 --dry-run
  ```

  同购物村、同文件名来源的记录可能被替换，生产复跑前确认影响范围。
- 本地已人工改过的本期 Master Offer：不能用 LY 导入替代。另行确认购物村、期次、来源记录和要保留的文案，针对批准记录做一次性导入；本包不包含这类数据及其迁移工具。不恢复本地整库。
- Brand Service v1.1：本包已包含按上游 ID 同步源记录与业务 Offer、保护人工 Master，以及一键运行。首发先不启动 Scheduler；接通真实依赖、确认起始时间和批次行为后，再决定是否启动：`rh up -d --no-build scheduler`。它会执行同步、AI、审计等已有计划，不是单纯的后台监控。运行后一并检查日志与实际数据结果。`rh stop scheduler` 可停止后续调度，不影响数据库文件。

## 5. MySQL 备份与下一次更新

可以复用 Infra 备份能力。以下是在 Bash 中手动落地一份逻辑备份的示例；失败只留下 `.partial`，不要当作成功备份。它不包含 `/data/retailhub/media`，媒体文件需另行备份。配置已有备份监控、异机留存，并在独立库上验证恢复。首次初始化完成和正式数据导入后各做一次备份。

```bash
(
  set -o pipefail
  backup="/data/retailhub-backup/mysql/retailhub-$(date +%Y%m%d-%H%M%S).sql.gz"
  rh exec -T db sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump -uroot --single-transaction --no-tablespaces --routines --triggers --set-gtid-purged=OFF "$MYSQL_DATABASE"' \
    | gzip | sudo tee "$backup.partial" >/dev/null &&
    sudo gzip -t "$backup.partial" && sudo mv -- "$backup.partial" "$backup"
)
```

升级保留同一 Compose 项目名、数据目录和两份服务器配置，只更换 release 镜像标签及必要的发布文件，备份后按版本说明执行迁移；使用第 3 节同一套一次性迁移命令，不给运行账号加 DDL 权限。保留上一版镜像和配置；如果新版本有数据库结构变更，应用镜像回退不等于数据库回退，按相应版本的迁移与恢复说明操作。不要执行 `down -v`、删数据目录或清理仍用于回退的镜像。

## 6. 临时 HTTP 测试与恢复 HTTPS

当前测试地址：`http://192.0.2.39/admin/`。原模板的 80 端口只跳转到 HTTPS，443 拒绝裸 IP 的 TLS 握手，所以只把 `.env` 填成 IP 不会开启 HTTP 登录。以下仅用于受控内网的初始化测试，不需要域名、证书或对客户端放通 443；不更改 Compose 的端口映射，也不开放 MySQL 或 Web 的内部端口。**HTTP 传输的密码和会话没有加密，不得使用公司 AD 密码或长期生产密码，也不要在这阶段录入正式业务数据。** 两次切换均只重建 Web、Nginx，不重启 MySQL、不重新迁移、不启动 Scheduler。

### 6.1 临时启用 IP + HTTP

**1. 进入 Ubuntu 的实际部署目录，再定义 `rh`。** 以下是首发目录；换版本后按实际目录修改。新开 SSH 会话需要重新定义。

```bash
cd ~/retailhub-offline-20261119-112e312
rh() { sudo docker compose -f compose.offline.yaml "$@"; }
```

**2. 先备份原 HTTPS 模板。** 只在当前模板确实是原 HTTPS 模板、且备份尚不存在时复制，避免把临时 HTTP 模板误当成恢复源：

```bash
if [ ! -e deploy/nginx.conf.template.https.bak ]; then
  grep -q 'ssl_reject_handshake on;' deploy/nginx.conf.template &&
    cp -p deploy/nginx.conf.template deploy/nginx.conf.template.https.bak
fi
grep -n 'ssl_reject_handshake on;' deploy/nginx.conf.template.https.bak
```

确认最后一条有输出再往下走。若已经切过 HTTP 却没有备份，从原始离线包单独提取 `deploy/nginx.conf.template` 到另一个空目录作为恢复源；不要重新初始化数据库或覆盖 `.env`。

**3. 编辑 `.env`**（`nano .env`）。更改现有键或补上缺少的键，不保留重复项，不改数据库凭据和目录：

```dotenv
RETAILHUB_DOMAIN=192.0.2.39
DJANGO_ALLOWED_HOSTS=192.0.2.39
DJANGO_SECURE_COOKIES=false
LDAP_ENABLED=false
```

`DJANGO_SECURE_COOKIES=false` 只在测试期间使用，让会话和 CSRF Cookie 能在 HTTP 下工作；保持 `DJANGO_DEBUG` 关闭。`nano` 用 **Ctrl+O、Enter** 保存，再用 **Ctrl+X** 退出。

**4. 写入临时 Nginx 模板。** 整段复制，保留 `<<'EOF'` 的引号和最后的 `EOF`，避免 Shell 展开 Nginx 变量：

```bash
cat > deploy/nginx.conf.template <<'EOF'
server_tokens off;

log_format retailhub '$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent '
                     '"$http_referer" "$http_user_agent" rt=$request_time host=$host';

server {
    listen 80 default_server;
    server_name 192.0.2.39;
    access_log /var/log/nginx/access.log retailhub;
    client_max_body_size 20m;

    location / {
        proxy_pass http://web:8000;
        proxy_set_header Host              $http_host;
        proxy_set_header X-Real-IP         $remote_addr;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_connect_timeout 10s;
        proxy_send_timeout    120s;
        proxy_read_timeout    120s;
    }
}
EOF
```

**5. 检查并应用。** 以下命令针对已启动过 Web 的实例；如果是全新安装，先按第 3 节完成 MySQL 初始化和迁移，并运行 `rh up -d --no-build --no-deps web`，供一次性 Nginx 容器解析 `web`。`nginx -t` 用一次性容器检查，不占用站点端口。检查失败就停下来，先处理报错。

```bash
rh config --quiet &&
rh run --rm --no-deps nginx nginx -t &&
rh up -d --no-build --no-deps --force-recreate web nginx &&
rh ps
```

**6. 验证登录。** 先在 Ubuntu 上执行：

```bash
curl --noproxy '*' -fsS --max-time 5 http://192.0.2.39/healthz
```

返回 `{"status":"ok"}` 后，在办公电脑用无痕窗口打开 `http://192.0.2.39/admin/`，避免浏览器沿用之前缓存的跳转。如果只有办公电脑打不开，在其 PowerShell 执行 `Test-NetConnection 192.0.2.39 -Port 80`，交由 Infra 核对网络。若连服务端检查也失败，用 `rh ps -a` 和 `rh logs --tail=80 nginx web` 定位，不要重启数据库或贴出 `.env` 内容。

如果还没有临时管理员，创建一次，交互输入独立的测试密码：

```bash
rh exec web python manage.py createsuperuser --username admin-init-test
```

### 6.2 切回正式域名 + HTTPS

**1. 确认三个前提：** 正式内网域名解析到 `192.0.2.39`，办公网或 VPN 可以访问 TCP 443，公司电脑信任包含该域名的证书。按第 2 节把正式证书链和私钥放到 `/data/retailhub/certs/fullchain.pem` 与 `/data/retailhub/certs/privkey.pem`，对私钥执行 `sudo chmod 600 /data/retailhub/certs/privkey.pem`。

**2. 恢复原 HTTPS 模板。** 如果换了 SSH 会话，先回部署目录并重新定义 `rh`：

```bash
grep -q 'ssl_reject_handshake on;' deploy/nginx.conf.template.https.bak &&
cp -p deploy/nginx.conf.template.https.bak deploy/nginx.conf.template
```

**3. 编辑 `.env`（`nano .env`）**，把示例换成实际域名，不带 `https://` 或路径；从 `DJANGO_ALLOWED_HOSTS` 移除 IP，并恢复安全 Cookie：

```dotenv
RETAILHUB_DOMAIN=retailhub.your-company.example
DJANGO_ALLOWED_HOSTS=retailhub.your-company.example
DJANGO_SECURE_COOKIES=true
```

如果之前添加过 `http://192.0.2.39` 到 `DJANGO_CSRF_TRUSTED_ORIGINS`，也移除该条。标准 443 同源登录无需专门增加信任来源。AD 按正式配置和联调计划启用，不随这次切换自动打开。

**4. 再执行 §6.1 第 5 步的检查和应用命令。** 切换后从办公电脑验证：

| 访问地址 | 预期结果 |
|---|---|
| `https://正式域名/healthz` | 无证书警告，返回 `{"status":"ok"}` |
| `https://正式域名/admin/` | 正式管理员可登录 |
| `http://192.0.2.39/admin/` | 只跳转到正式 HTTPS 域名，不在 HTTP 下显示 IP 登录页 |
| `https://192.0.2.39/admin/` | 裸 IP 的 TLS 握手被拒绝，不显示登录页 |

**5. 关闭测试账号。** 确认正式管理员登录成功后，在后台停用 `admin-init-test`。任何曾经在 HTTP 页面输入的长期密码，切到 HTTPS 后都应更换。
