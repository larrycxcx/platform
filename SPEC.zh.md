# 平台：共用的部署约定（草稿）

> 本文是 `SPEC.md` 的中文译本，供阅读参考。以英文版为准。

状态：草稿，第 4 版（2026-12-11）。第 4 版加入 PostgreSQL 模板（§6），记录 zonebreaker 和
chess-coach 已完成迁移（§11），并纳入 chess-coach 对云上阶段提出的问题（§10、§13、§14）。
第 3 版记录了已实现的局域网模式（§4.1）和实测的网关超时
（§3.2）。第 2 版纳入了 chess-coach（`docs/platform-requirements.md`）和
zonebreaker（`deploy/zonebreaker-platform-spec.md`）提出的需求，以及迁移 order-ops 的经验。本文档
由所有运行在这个平台上的项目共用（目前有 order-ops、zonebreaker、chess-coach，以后还有
homepage）。各项目自己的 SPEC 引用本文档，不再重复其内容。修改在这里（`platform` 仓库）进行，
然后推广到各个项目。标注 **待定** 的部分，需要在用到它的阶段之前做出决定。

## 1. 目标

- **到处都是同一种结构。** 本地集群、CI 集群和云上集群有相同的分层、相同的 Kubernetes 发行版
  和版本、相同的入口。差异只放在 overlay 里。
- **各项目是独立的租户。** 每个项目拥有一个命名空间，可以单独部署、更新或删除，不影响其他项目。
- **共用的部分只有一个负责方。** 网关、网关控制器和其他集群级组件只在这里定义一次；检查应用层
  是否越界的工具也一样。

暂时不做：多节点集群、服务网格、GitOps 控制器（Argo CD、Flux）、集中的日志和监控（见 §13）。

## 2. 环境

| 环境 | 集群 | 用途 |
|---|---|---|
| 本地 | 开发者电脑上一个共用的 k3d 集群 `apps`，所有项目都在里面 | 日常开发；同时也是云上环境的演练 |
| CI | 每个项目每次运行时建一个临时的 k3d 集群 | 单独对一个项目做部署冒烟测试 |
| 云 | Oracle Cloud Ampere A1 虚拟机（2 OCPU、12 GB、arm64）上一个单节点 k3s 集群，所有项目都在里面 | 公开部署 |

- **发行版和版本相同。** k3d 是在 Docker 里运行 k3s，所以三个环境运行的都是 k3s。k3s 的版本
  在本仓库里统一固定，本地、CI 和云上都使用它：`rancher/k3s:v1.36.6-k3s1`（写在
  `k3d/cluster.yaml` 里；k3d 自带的默认版本更旧，所以必须明确固定）。
- **项目面向 Kubernetes，而不是 k3s。** k3s 是经过认证的 Kubernetes 发行版；项目的清单只使用
  标准的 Kubernetes API，不能依赖 k3s 自带的组件（ServiceLB、Traefik、`local-path` 存储类）。这些
  由平台层负责，所以平台以后换到别的集群（例如 OKE）时，项目不用改动。
- **k3d 版本：** v5.9.0，固定在本仓库的 CI 里。Windows 上用 `winget install k3d.k3d` 安装，并用
  `k3d version` 确认；各项目的 Makefile 只通过平台的 `make up` 调用 `k3d`，k3d 还不在 `PATH`
  上时传 `K3D=<路径>`。
- k3s 自带 Traefik，所有环境都把它关闭（`--disable traefik`），因为平台使用 Envoy Gateway（§3）。
- k3s 自带一个简单的负载均衡实现（ServiceLB）。它让 `type: LoadBalancer` 的 Service 在本地和
  虚拟机上以相同方式工作，所以网关不需要 NodePort 之类的变通做法。

## 3. 分层

| 层 | 内容 | 由谁负责和部署 |
|---|---|---|
| 平台层 | Envoy Gateway（v1.10.0）、GatewayClass `envoy`、`gateway` 命名空间里唯一的 Gateway `public` 及其监听器和证书、本地镜像仓库、ConfigMap `gateway/platform-info`，以后还有 cert-manager 和 TLS 证书签发配置 | 本仓库，每个集群部署一次 |
| 应用层 | 每个项目一个命名空间，以及它的 ResourceQuota 和 LimitRange、Deployment、StatefulSet、Job、CronJob、ClusterIP Service、ConfigMap、Secret、PVC、挂到 `public` Gateway 上的 HTTPRoute，以及作用在这些路由上的策略（§3.1） | 各项目，在各自的仓库里 |

### 3.1 应用层的规则

应用层 **不能** 包含：

- Gateway、GatewayClass、EnvoyProxy、ClientTrafficPolicy、EnvoyPatchPolicy、
  EnvoyExtensionPolicy，以及任何作用在 Gateway 或监听器上的策略；
- NodePort 或 LoadBalancer 类型的 Service、主机端口或 `hostNetwork`；
- 集群级资源（CRD、ClusterRole、PersistentVolume、除自己以外的命名空间）；
- 自己命名空间以外的资源。

应用层 **可以** 包含 Envoy Gateway 的 **路由策略**：`SecurityPolicy`（例如还没有账号功能的项目
在前面加 basic auth 或 OIDC 登录）和 `BackendTrafficPolicy`（例如限流）。每个策略的 `targetRefs`
只能指向同一个应用层里的 HTTPRoute。它们用到的 Secret（htpasswd 文件、OIDC 客户端凭据）放在
项目自己的命名空间里。

应用层 **必须**：

- 只创建一个以项目命名的命名空间（`order-ops`、`zonebreaker`、`chess-coach`、`homepage`），
  加上标签 `gateway-access: "true"`，以及 Pod 安全标签
  `pod-security.kubernetes.io/enforce: restricted`；
- 为该命名空间提供 ResourceQuota 和 LimitRange（§8）；
- 只通过 HTTPRoute 对外提供访问：`parentRefs` 指向 `gateway` 命名空间里的 Gateway `public`，
  并且一定要设置 `hostnames`（§4）。不允许匹配所有域名的路由。路由可以设置自己的 `timeouts`
  （例如为了大文件下载）。

**规则检查。** 本仓库提供 `tools/check_app_layer.py`：从标准输入读入渲染好的 manifests，报告
所有违反本节和 §6 Pod 规则的地方：

```bash
kubectl kustomize deploy/k8s/overlays/local | python3 platform/tools/check_app_layer.py --namespace zonebreaker
```

它需要 Python 3.10+ 和 PyYAML（GitHub 的 Ubuntu runner 已预装）。每个项目在 CI 里，从按固定
tag 检出的本仓库调用它，检查自己的每个 overlay（§9）。项目可以在此之上加自己的检查（配额是否
放得下、探针路径、引擎内存）；order-ops 保留它用 pytest 写的同类检查。cloud overlay 还要加上
`--cloud` 再检查一次，它会加上 §10 的公开路由规则。

### 3.2 Gateway

- 只有一个 Gateway `public`，在 `gateway` 命名空间里。
- 监听器只接受带有标签 `gateway-access: "true"` 的命名空间里的路由。
- Envoy 的 Service 是 `type: LoadBalancer`（Envoy Gateway 的默认值）；ServiceLB 把它发布到节点
  的 80 和 443 端口。
- **监听器：**

  | 环境 | 监听器 |
  |---|---|
  | 本地和 CI | `http`，端口 80，发布在 `127.0.0.1:8088` |
  | 本地，打开局域网模式（§4.1） | 另加 `lan`，HTTPS，端口 443，域名 `*.<局域网域名>`，发布在 `0.0.0.0:8443` |
  | 云上 | HTTP 和 HTTPS；HTTP 重定向到 HTTPS；证书由 cert-manager 从 Let's Encrypt 申请。**待定：** 监听器和证书的具体配置，在云上阶段决定 |

- **网关原样转发流量。** 不添加响应头（特别是不加 COOP/COEP，zonebreaker 的单线程网页导出不
  需要），不缓存，不改写 `Content-Type`，不压缩，所有请求方法和请求体都原样转发（chess-coach
  的 Apple 登录回调是跨站表单 POST）。响应头由项目自己在响应里设置。如果要给所有项目统一加某个
  头，先在这里记录决定。
- **超时和大小：** 几十 MB 的静态下载（zonebreaker 的 `.wasm` 和 `.pck`）必须能在手机的慢速网络
  上下载完。**第 3 阶段实测：** Envoy Gateway 默认在请求开始 15 秒后结束每个响应（Envoy 的路由
  超时；访问日志里是 `response_timeout`，标志 `UT`），所以以 1 MB/s 下载 50 MB 的文件会被截断。
  平台保留这个默认值：路由要提供大文件的项目，在该路由规则上调大超时（`timeouts.request`，例如
  `300s`），检查应用就是这样做的。`make verify-lan` 以 1 MB/s 下载 50 MB 来验证。

## 4. 域名和端口

| 项目 | 本地 | 本地，局域网模式 | 云上 |
|---|---|---|---|
| homepage | `localhost` | `home.<局域网域名>` | `<域名>` |
| order-ops | `order-ops.localhost` | （不需要） | `order-ops.<域名>` |
| zonebreaker | `zonebreaker.localhost` | `zonebreaker.<局域网域名>` | `zonebreaker.<域名>` |
| chess-coach | `chess.localhost` | `chess.<局域网域名>` | `chess.<域名>` |

- **云上域名：`lcxwork.com`**（2026-12-11 决定，§14 Q1），所以上表的 `<domain>` 就是
  `lcxwork.com`：`chess.lcxwork.com`、`zonebreaker.lcxwork.com`、`order-ops.lcxwork.com`，
  homepage 用根域名。在 Namecheap 注册，开启了 WHOIS 隐私保护和自动续费；DNS 托管在 Cloudflare
  免费版（nameserver 是 `emely` 和 `gerald.ns.cloudflare.com`）。各项目在自己的 cloud overlay
  里设置自己的域名，别的地方不写死域名。
- 本地集群的入口是 `http://<域名>:8088`。8088 端口由 k3d 发布（`127.0.0.1:8088:80@loadbalancer`，
  只有本机能访问）；它是一个配置项（`HOST_HTTP_PORT`），因为 8080 经常被占用。
- 浏览器把 `http://*.localhost` 视为安全上下文，所以需要安全上下文的功能（service worker、
  Godot 网页加载器、全屏）在开发者电脑上不用 HTTPS 也能用。
- 域名是各项目 overlay 的配置项；base 里从不写死域名。
- **Windows 上的域名解析。** 浏览器和 curl 会把 `*.localhost` 解析到 127.0.0.1，但 Windows 系统
  的解析器不会：Python（httpx、requests）和其他使用系统解析器的程序会报错 "getaddrinfo failed"。
  这类客户端需要在 hosts 文件（`C:\Windows\System32\drivers\etc\hosts`，需要管理员权限）里为每个
  域名加一行，例如 `127.0.0.1 order-ops.localhost`。本仓库的 `make hosts` 会打印需要添加的行，
  但不会修改文件。只用浏览器访问的项目（zonebreaker）不需要加。测试和 CI 改用
  `curl --resolve` 或 `Host` 请求头。

### 4.1 局域网模式：在手机上测试

手机访问不到 `127.0.0.1`，而 `http://<局域网 IP>` 又不是安全上下文，所以需要安全上下文的网页
应用（zonebreaker 的游戏、PWA）在手机上起不来。局域网模式为本地网络加一个 HTTPS 入口，默认关闭：

- `make lan`（检测到的地址不对时传 `LAN_IP=<地址>`）：
  - 在 k3d 的负载均衡器上发布 `0.0.0.0:8443 → 443`（`LAN_HTTPS_PORT`）；
  - 局域网域名设为 `<IP，点换成横线>.sslip.io`，例如 `192-168-0-17.sslip.io`。公共 DNS（sslip.io）
    会把 `zonebreaker.192-168-0-17.sslip.io` 解析成 `192.168.0.17`，所以按域名路由照样成立；
  - 用 [mkcert](https://github.com/FiloSottile/mkcert) 生成通配证书 `*.<局域网域名>`，存为 Secret
    `gateway/lan-tls`；手机装一次 mkcert 的根证书之后就信任它（自签名证书不够用：证书报错时，
    浏览器不会注册 service worker）；
  - 加上 `lan` 监听器（§3.2），并把 `lanDomain` 写入 ConfigMap `gateway/platform-info`
    （`make up` 会创建这个空的 ConfigMap）。
  - 先检查端口是否空闲（`LAN_HTTPS_PORT=<端口>` 可以换一个）：k3d v5.9.0 发布端口失败时会让它的
    负载均衡器停着，这会让所有项目的 8088 都断掉。
- **归属。** 平台层和局域网模式都用 server-side apply 应用，分属两个字段管理者：`platform` 和
  `platform-lan`。Gateway 的监听器按名字合并，所以 `make up` 会保留 `lan` 监听器，`make lan-off`
  也只删除局域网模式加上的内容。
- `make lan-off` 删除这个监听器、Secret、`lanDomain` 和端口。
- `make lan-ca` 打印 mkcert 根证书的位置；README 说明了在 Android 和 iOS 上怎么安装。`make lan`
  不会在主机上运行 `mkcert -install`。
- `make verify-lan` 让检查应用以 `check.<lanDomain>` 提供服务，用 mkcert 的根证书连接局域网地址，
  并做 §3.2 的慢速下载。平台的 CI 会依次运行 `make lan`、`make up`、`make verify-lan` 和
  `make lan-off`。
- **项目自己选择是否加入。** 想在手机上访问的项目，在它的 `make deploy` 里读取
  `gateway/platform-info` 的 `lanDomain`，有值时把 `<名字>.<lanDomain>` 加到自己 HTTPRoute 的
  `hostnames` 里。不加入的项目从局域网访问不到。
- 地址就是 `https://zonebreaker.192-168-0-17.sslip.io:8443`。电脑的 IP 变了以后，重新执行
  `make lan`，并重新部署加入的项目（在路由器上做 DHCP 地址保留可以避免这种情况）。
- **限制：** 只在可信的网络上使用局域网模式（Windows 会询问防火墙规则，只允许专用网络）。有些
  路由器会拦截指向私有地址的公共 DNS 结果（"DNS 重绑定保护"），这时手机需要换一个 DNS 服务器，
  或者在路由器上加例外。

## 5. 镜像

- 本地和 CI 的镜像按构建它的机器的架构构建。云上的镜像只构建 `linux/arm64`，在 arm64 runner 上
  原生构建，由 CI 的 `publish` 任务发布到 GHCR（§9）：GHCR 上的镜像只有云上节点使用，而它是
  arm64。开发者电脑从不向 GHCR 推送，也不需要有写权限的 token（2026-12-11 决定）。
- Tag：git 短 SHA；工作区有未提交的修改时，加上 `-dirty-<时间戳>`。部署的 manifests 里从不使用
  `latest`，也不使用 `local`、`dev` 这类固定 tag：tag 不变就不会触发滚动更新。（项目可以在
  overlay 里保留一个占位 tag，由 `make deploy` 在部署前替换掉，order-ops 就是这样做的。）每个
  项目都是 git 仓库。
- 镜像仓库：

  | 环境 | 镜像仓库 | 集群怎么获取镜像 |
  |---|---|---|
  | 本地 | `localhost:5005`（镜像仓库容器 `apps-registry`，由 `make up` 创建） | `docker push localhost:5005/<镜像>:<tag>`；节点通过镜像仓库的 mirror 配置拉取同一个地址 |
  | CI | 同上，在 `make up` 创建的 CI 集群里 | 和本地一样 |
  | 云 | GHCR（`ghcr.io/<owner>/<镜像>`） | 由 CI 发布（§9 `publish`），tag 是该 commit 的短 SHA；私有镜像包由节点用自己的凭证拉取（§14 Q6） |

  manifests 里的镜像地址是 `${REGISTRY}/<镜像>:<tag>`，由 overlay 或部署命令填入。如果镜像仓库
  出问题，退回使用 `k3d image import`。
- 项目的构建可能需要在 `docker build` 之前先做一些步骤（zonebreaker 用 Godot 导出游戏，
  chess-coach 构建前端）；这些步骤放在它自己的 `make image` 里。
- 运行规则：精简基础镜像、非 root 用户、只读根文件系统（需要写的路径用 `emptyDir` 卷）、去掉
  所有 capabilities、`seccompProfile: RuntimeDefault`，镜像里不放任何密钥。

## 6. 工作负载标准

- **Pod 设置：** 每个 Pod（包括 Job）都设置 `automountServiceAccountToken: false` 和
  `enableServiceLinks: false`。Service links 会为每个 Service 注入环境变量，名为 `chess-coach`
  的 Service 会产生 `CHESS_COACH_PORT=tcp://…`，和以 `CHESS_COACH_` 开头的配置项冲突，曾导致
  Pod 启动崩溃。
- **探针：** liveness 只检查进程本身；readiness 还检查必需的依赖（例如数据库，或者打包进镜像的
  引擎能否启动）。依赖故障应该让 Pod 变成未就绪，而不是让它重启。
- **资源：** 每个容器（包括 init container 和 Job）都设置 CPU 和内存的 requests 与 limits。
- **发布方式：**
  - 默认：`strategy: RollingUpdate`，`maxUnavailable: 0`、`maxSurge: 1`，加一个短暂的 `preStop`
    等待，发布时不中断服务。
  - 例外：项目的 SPEC 写明 **单写者理由**（例如一个卷上的 SQLite，或者两个 Pod 会重复执行的
    后台任务），并接受发布时短暂中断服务时，可以用 `strategy: Recreate`。项目的 SPEC 还要写明
    满足什么条件后改回滚动更新（chess-coach：换成 PostgreSQL，并在数据库里认领复盘任务）。
- **数据库迁移和一次性任务：** 用 Job，而不是应用的 init container，由 `make deploy` 在新版本
  接收流量之前运行：
  - 滚动更新时：先部署除 Deployment 以外的所有资源，等 Job 运行完成，再部署 Deployment。迁移
    失败时旧 Pod 继续服务；迁移必须兼容旧代码（先加，后删）；
  - `Recreate` 时：先把 Deployment 缩到 0，运行 Job，再部署 Deployment。没有旧代码运行在新的
    数据库结构上，所以迁移不需要兼容旧代码。
- **状态：** 每个项目把自己的数据库放在自己的命名空间里。删除命名空间就会删除该项目的数据。
  共用的数据库服务器是以后的选项（§13），不是默认做法。
- **存储：** PersistentVolumeClaim（包括 StatefulSet 的 `volumeClaimTemplates` 和临时卷）不写
  `storageClassName`，也不写 `""`，这样就使用集群默认的存储类（现在 k3s 上是 `local-path`，换了
  集群就是别的）。默认存储类由平台决定；`tools/check_app_layer.py` 会拒绝这个字段。
- **PostgreSQL：** 各项目从本仓库复制 `templates/postgres.yaml`（StatefulSet、名为 `postgres` 的
  headless Service、PVC、`pg_isready` 探针、restricted 安全设置、数据放在卷的子目录里），放进自己
  的 base。用复制而不是远程 Kustomize base，是为了让项目的 manifests 不联网也能渲染，并且各项目
  按自己的节奏升级。
  - 占位符：`PROJECT_NAMESPACE`（命名空间）和 `PROJECT_DB`（数据库用户名和库名）；模板开头写了
    替换用的 `sed` 命令。
  - 密码来自项目的 Secret `<project>-secrets`，键名 `postgres-password`。
  - 资源：请求 100m / 256Mi，上限 250m / 512Mi。项目可以在自己的副本里调整，以符合配额（§8）。
    order-ops 的副本早于这个模板（键名 `POSTGRES_PASSWORD`，上限 1 CPU / 1Gi），保持不变。
  - 模板为所有项目固定大版本（`postgres:16`）；大版本升级先在这里做，再到各项目里通过导出和导入
    完成。
  - `make test` 用规则检查工具检查模板；`make verify-postgres`（CI 里也运行）在启用 restricted
    配置的命名空间里启动它并执行一次查询。
  - 云上的每个数据库都用 `templates/postgres-backup.yaml` 每晚备份（§10）。
- **密钥：** 每个项目一个名为 `<project>-secrets` 的 Secret。它的键名写在项目的 SPEC 里，在所有
  环境中都相同；只有来源不同（§7）。可以有可选的键（缺少时应用不启用对应功能）。按键逐个读取
  （`secretKeyRef`），不用 `envFrom`，所以不是合法变量名的键，例如 basic auth 用的 `.htpasswd`
  （§10），也可以放在同一个 Secret 里。

## 7. 项目仓库的目录结构

```
deploy/
  k8s/
    base/              应用层，与环境无关（§3.1）
    overlays/
      local/           域名 *.localhost、本地镜像仓库、来自 secret.env 的开发用 Secret
      cloud/           域名 *.<域名>、GHCR、适合虚拟机的副本数和资源大小
```

- CI 使用 `local` overlay；除非确有需要，不单独建 overlay。
- 本地的 Secret 来自 git 忽略的 `secret.env`，通过 Kustomize 的 `secretGenerator` 生成。
  **待定：** 云上 Secret 的来源（用脚本从密码管理器创建、Sealed Secrets，或 SOPS），在云上阶段
  决定。

### 7.1 每个项目提供的 make 命令

| 命令 | 作用 |
|---|---|
| `make image` | 为当前机器构建镜像（包括构建前的步骤），tag 按 §5 |
| `make deploy` | 构建、推送到 `REGISTRY`、运行数据库迁移（§6）、用新 tag 部署 overlay、等待发布完成；项目加入了局域网模式时加上局域网域名（§4.1） |
| `make undeploy` | 删除项目的命名空间（项目的数据也随之删除） |
| `make status` | 项目命名空间里的 Pod、路由和最近的事件 |

变量及默认值：`CONTEXT`（`k3d-apps`）、`REGISTRY`（`localhost:5005`）、`OVERLAY`（`local`）。
项目可以增加自己的命令（例如 `make deploy-seed`）。

`OVERLAY=cloud` 时，`make deploy` 不构建也不推送：它部署 CI 已经发布的
`ghcr.io/<owner>/<镜像>:<HEAD 的短 SHA>`。工作区有未提交的修改，或者 HEAD 不在 `origin/main` 上
时，它会拒绝部署，因为 CI 没有为这样的版本发布镜像。

### 7.2 本仓库的 make 命令

| 命令 | 作用 |
|---|---|
| `make up` | 用固定版本的 k3s 创建 k3d 集群 `apps`，以及镜像仓库和 8088 端口，然后安装平台层；已经存在的部分保留 |
| `make down` | 删除集群和镜像仓库 |
| `make status` | 节点、网关、所有路由、各命名空间的配额 |
| `make hosts` | 打印本地域名需要加到 hosts 文件里的行（§4） |
| `make test` | 渲染平台层的 overlay，运行规则检查工具自己的测试 |
| `make verify` | 通过镜像仓库和网关部署一个检查用的应用，检查 200 和 404，然后删除它 |
| `make lan` / `make lan-off` | 打开或关闭局域网模式（§4.1） |
| `make lan-ca` | 打印 mkcert 根证书的位置，用来装到手机上 |
| `make verify-lan` | 通过局域网监听器访问检查应用，再慢速下载 50 MB（§3.2、§4.1） |
| `make verify-postgres` | 在 restricted 命名空间里运行 `templates/postgres.yaml`，查询一次后删除 |
| `make verify-basic-auth` | 给检查应用加上 `templates/basic-auth.yaml`：没有密码和密码错误时 401，密码正确时 200 |
| `make verify-backup` | 用模拟的 bucket 测试 `templates/postgres-backup.yaml`：能存入、上传被拒时失败、能在损坏的数据上恢复 |
| `make backup-restore-check DUMP=<文件>` | 恢复演练（§10）：把下载的备份恢复到本地临时数据库，显示每张表的行数 |
| `make cloud-backup-url PROJECT=<ns> EXPIRES=<日期>` | 从隐藏提示录入项目的 bucket URL（Secret `postgres-backup`） |
| `make cloud-backup PROJECT=<ns>` | 立即备份项目的数据库，例如在迁移之前 |
| `make cloud-table-counts PROJECT=<ns>` | 云上每张表的行数，用来和演练结果对比 |
| `make cloud-host` | 云上虚拟机：防火墙、系统更新、固定版本的 k3s（`cloud/host-setup.sh`，可重复运行） |
| `make cloud-reboot` | 重启云上虚拟机，等节点重新 Ready |
| `make cloud-kubeconfig` | 把 context `oci`（经隧道访问 API）加入开发者的 kubeconfig |
| `make cloud-tunnel` | 从 `127.0.0.1:16443` 到虚拟机 Kubernetes API 的 SSH 隧道；使用期间保持运行 |
| `make cloud-up` | 在 context `oci` 上安装 Envoy Gateway、cert-manager 和 `k8s/overlays/cloud`（可重复运行） |
| `make cloud-dns-token` | 用隐藏输入把 Cloudflare token 存给 cert-manager（`tools/put_secret.py`） |
| `make cloud-ghcr-token` | 用隐藏输入把 `ghcr.io` 凭证写进 k3s 的 `registries.yaml`，整个节点通用；会重启 k3s |
| `make cloud-status` | 云上的证书、Gateway、路由和配额；数据库缺少备份或备份过期时失败 |
| `make cloud-verify` | 检查应用 `https://check.lcxwork.com`：HTTPS 返回 200，HTTP 返回 301，未知域名返回 404，然后删除 |

## 8. 资源预算

云上虚拟机有 2 OCPU（2 个核心）和 12 GB 内存（§10）。各命名空间的初始配额（之后再调整）：

| 命名空间 | CPU requests | 内存 requests | CPU limits | 内存 limits |
|---|---|---|---|---|
| 系统和平台（k3s、Envoy，以后的 cert-manager） | 约 0.5 | 约 1.5 Gi | 不适用 | 不适用 |
| order-ops | 500m | 1Gi | 3000m | 2560Mi |
| chess-coach | 600m | 1Gi（云上 1152Mi） | 2000m（云上 2250m） | 3Gi |
| zonebreaker | 100m | 128Mi | 500m | 512Mi |
| homepage | 50m | 64Mi | 250m | 256Mi |
| **合计**（云上） | 约 1.75 | 约 3.8 Gi | | |

- 每个项目按发布时最紧张的时刻来设定配额，而不是按平时。这个时刻要算上：
  - 滚动更新时：多出来的那个 Pod（`maxSurge`），**以及** 正在终止、仍然占用配额的旧 Pod；
  - 同时运行的 Job。先运行迁移 Job、再滚动更新（§6），可以把两者错开；
  - `Recreate` 时：一个应用 Pod，或者应用缩到 0 时运行的 Job。

  否则新 Pod 会因为 "exceeded quota" 被拒绝。每个项目的 SPEC 写明自己的计算过程，并由测试检查；
  上表以它们为准（order-ops 见其 SPEC §14.3；chess-coach 见其平台需求 §3.2；zonebreaker：滚动
  更新时 4 个 Pod，每个 requests 20m / 32Mi、limits 120m / 128Mi，合计 requests 80m / 128Mi、
  limits 480m / 512Mi；内存正好等于配额，所以加 sidecar 或调大内存 limit 之前要先改配额）。
- **没有余量的配额。** 有两个项目在发布最紧张的时刻，内存 requests 正好等于配额，所以任何调大
  内存 requests 的改动都要先改配额：
  - zonebreaker：128Mi / 128Mi（见上）；
  - chess-coach，滚动更新时：PostgreSQL 256Mi 加两个 384Mi 的应用 Pod = 1024Mi / 1Gi；CPU
    500m / 600m。迁移 Job 运行时（在滚动更新之前）：400m / 768Mi。每晚的备份（§10）如果正好在最
    紧张的时刻运行，requests 要多 100m / 64Mi，limits 要多 500m / 256Mi，所以只有 cloud overlay
    （CronJob 只在那里）把配额提高到内存 requests 1152Mi、CPU limits 2250m（滚动更新 1750m 加 500m）。
- requests 的总和必须放得进节点（CPU requests 总和约不超过 1.8 核，目前约 1.75）。limits 可以
  超过，这叫超额分配（overcommit），对访问量小的个人项目可以接受。
- chess-coach 是 CPU 密集型的（引擎分析），自己限制并发数（引擎池大小，每个引擎一个线程），
  避免让其他项目得不到 CPU；它的配额规定了上限。
- 本地使用相同的配额，所以超出预算的项目会先在本地失败。

## 9. CI

每个项目的流水线包括：

1. **test**：lint 和测试，并对每个渲染后的 overlay 运行 `tools/check_app_layer.py`（§3.1）。
2. **deploy-smoke**：按固定的 tag（`PLATFORM_REF`）检出本仓库，用它的 `make up` 建一个使用固定
   k3s 版本的临时集群，用项目自己的 `make deploy` 部署，然后用
   `curl --resolve <域名>:8088:127.0.0.1`（§4）通过网关发送请求。测试用到的密钥写入文件和被
   屏蔽的变量，从不出现在日志里。
3. **arm64**：在 GitHub 托管的 arm64 runner（`ubuntu-24.04-arm`，从 2026 年 1 月起私有仓库也
   可以使用，计入套餐的免费分钟数）上构建 arm64 镜像，并启动容器一次。有架构相关代码的项目再加
   一项能证明它正常工作的检查（chess-coach：用固定参数运行 `stockfish bench`，节点数必须和 amd64
   版本相同）。在 arm64 上跑完整的 deploy-smoke 是可选的。
4. **publish**：只在推送到 `main`、并且上面的任务都通过后运行。在 `ubuntu-24.04-arm` 上构建 arm64
   镜像，用工作流自带的 `GITHUB_TOKEN`（`permissions: packages: write`）推送
   `ghcr.io/<owner>/<镜像>:<短 SHA>`，不用个人 token。镜像包保持私有，除非项目另有决定（§14 Q6）。
   也可以由 arm64 任务构建一次，publish 任务推送那次构建的结果。

本仓库公开（里面没有任何密钥），这样各项目的流水线不需要 token 就能按 tag 检出它。tag 格式为
`v<主版本>.<次版本>.<修订号>`；平台在 1.0 之前，会让项目部署失败的修改要升次版本号。

## 10. 云

- **虚拟机**（2026-12-11 创建）：Oracle Cloud，主区域多伦多（`ca-toronto-1`，只有一个可用域），
  `apps-1`，Ampere A1，2 OCPU、12 GB，Ubuntu 24.04 aarch64，100 GB 启动盘，VCN `apps-vcn` 和公有
  子网 `apps-public`，保留公网 IP `140.238.143.247`。这些都在永久免费额度内。免费账号创建 A1 时
  即使 1 OCPU 也提示 "out of host capacity"，所以账号升级成了按量付费（Pay As You Go）；升级后
  永久免费额度不变，并设了每月 $1 的预算提醒。不创建任何超出永久免费额度的资源。
- **虚拟机规格和费用。** 2026-12-25 之前是 4 OCPU、24 GB。Oracle 的页面对 A1 免费额度说法不一：Always
  Free 页面写每月 1,500 核时、9,000 GB 时（2 OCPU、12 GB），A1 页面和价目表写 3,000 和 18,000。虚拟机按
  较低的额度设定，31 天用 1,488 和 8,928，几乎用满，所以不能再开第二台 A1。实际适用哪个，看 Cost Analysis。
- **k3s** 使用固定版本（`K3S_VERSION`，与 `k3d/cluster.yaml` 镜像的版本相同），加上
  `--disable=traefik`；保留 ServiceLB，由它把 Envoy 的 Service 绑定到节点的 80 和 443 端口，和
  本地 k3d 负载均衡器的作用一样。`make cloud-host` 通过 SSH 运行 `cloud/host-setup.sh`：防火墙、
  系统升级、每天自动安装安全更新、k3s。
- **防火墙。** VCN 的 Security List 对所有来源开放 80 和 443；22（只允许密钥登录）目前也对所有
  来源开放，是否只对所有者的地址开放待定，因为家里的地址会变。Oracle 的镜像在 iptables 里拒绝
  其他所有连接，也不转发任何流量：配置脚本在最后的 REJECT 之前加入 80、443 以及 Pod 和 Service
  网段（10.42.0.0/16、10.43.0.0/16），并删掉 FORWARD 的 REJECT，`/etc/iptables/rules.v4` 和当前
  生效的规则都会改。
- **Kubernetes API**（6443）不对外开放。`make cloud-tunnel` 通过 SSH 把 `127.0.0.1:16443` 转发到
  它，`make cloud-kubeconfig` 加入指向那里的 context `oci`。
- **HTTPS**（2026-12-11 完成）。`make cloud-up` 安装和本地相同的 Envoy Gateway，以及 cert-manager
  （`CERT_MANAGER_VERSION`，v1.21.3），然后应用 `k8s/overlays/cloud`：ClusterIssuer `letsencrypt`
  （通过 Cloudflare 做 DNS-01，ACME 账号不填邮箱）；Certificate `gateway/lcxwork`，覆盖
  `lcxwork.com` 和 `*.lcxwork.com`（ECDSA，Secret `lcxwork-tls`，到期前 30 天自动续期）；Gateway
  `public` 有两个监听器：443 上的 `https` 用这张证书，对所有项目命名空间开放；80 上的 `http` 只接受
  跳转路由 `gateway/https-redirect`（301 到 HTTPS）。项目路由不用写 `sectionName`：它们会挂到
  `https` 上，`http` 会拒绝它们。Cloudflare token 存在 Secret `cert-manager/cloudflare-api-token`，
  用 `make cloud-dns-token` 设置。DNS：`lcxwork.com` 和 `*.lcxwork.com` 的 A 记录指向保留 IP，
  设为 DNS only。`make cloud-verify` 用 `check-cloud/` 从公网检查以上全部内容。
- 各项目用相同的命令部署，加上 `CONTEXT=oci OVERLAY=cloud`；部署的 commit 要已经推送，并且 CI
  已经发布了它的镜像（§5、§9）。
- 需要知道自己公开地址的应用（登录回调），从 cloud overlay 里获得，例如 `https://chess.<域名>`。
  OAuth 服务商只接受 HTTPS 的回调地址，所以登录功能要等到这个阶段。
- **每个公开路由要么有保护，要么声明公开。** cloud overlay 里的每个 HTTPRoute，要么是某个
  `SecurityPolicy`（basic auth 或 OIDC，§3.1）的目标，要么带上注解 `platform.lcxwork.com/public`，
  注解的值写明为什么可以公开，例如：

  ```yaml
  metadata:
    annotations:
      platform.lcxwork.com/public: "static web game, no user data, no paid backend"
  ```

  适合公开的是：本来就给所有人用、没有要保护的东西的内容（zonebreaker），或者自带认证的应用
  （order-ops 的 API Key、chess-coach 的 Google 登录）。有数据或有付费后端、又没有自己账号系统的项目必须加
  `SecurityPolicy`。`check_app_layer.py --cloud` 会拒绝两者都没有的路由；`BackendTrafficPolicy`
  （例如限流）不算保护，但很适合加在公开路由上。
- **已决定**（§14）：域名 `lcxwork.com`，DNS 托管在 Cloudflare；TLS 由 cert-manager 用 DNS-01
  签发通配证书；Secret 用脚本创建，GHCR 凭证放在节点上；虚拟机前面不加负载均衡器，DNS 记录指向虚拟机
  的保留公网 IP。
- **数据库备份**（§14 Q4）。有数据库的项目把 `templates/postgres-backup.yaml` 复制到自己的 cloud
  overlay：CronJob 在每天 UTC 08:30 执行 `pg_dump`（custom 格式），用 `pg_restore` 完整读一遍，再上传到
  多伦多的私有 Object Storage bucket `apps-backups`，不放在虚拟机上。
  - 对象名：`<项目>/daily/<UTC 时间>.dump`，每月 1 号另存 `<项目>/monthly/<UTC 时间>.dump`。清理规则在
    35 天后删除每日备份，400 天后删除月度备份；每个项目两条规则，各自限定前缀，并需要 IAM 策略
    `Allow service objectstorage-ca-toronto-1 to manage object-family in tenancy`。bucket 上的
    30 天保留规则（不锁定）禁止覆盖和删除；对象版本控制保持关闭，两者不能同时使用。
  - 权限：每个项目一个预授权 URL，只能在 `<项目>/` 下写入。它是 Secret `postgres-backup` 的 `url` 键，
    用 `make cloud-backup-url` 录入；它属于平台，所以不放进 `<项目>-secrets`。集群里没有 Oracle 凭证，
    URL 泄露也读不到、删不掉备份。它会过期，日期写在 Secret 的注解里，到期前要换新的。
  - 监控：数据库没有备份、最近一次成功超过 26 小时，或 URL 在 30 天内到期时，`make cloud-status`
    会失败。目前还不会主动发通知（§13）。
  - 演练：在 Oracle 控制台下载一份备份，运行 `make backup-restore-check DUMP=<文件>`，和
    `make cloud-table-counts` 对比。项目的备份上线时做一次，之后每季度一次；下载的文件也是 Oracle
    之外的一份副本。
  - 已上线：chess-coach，2026-12-25（UTC）起，URL 有效期到 2027-12-24。当天完成第一次演练：17 张表
    全部恢复，行数和线上数据库一致。下次演练：2027 年 3 月。
  - 真正恢复会覆盖线上数据，必须先得到所有者同意：先运行 `make cloud-backup`，把应用缩到 0，再把备份
    通过管道传给 `kubectl exec -i postgres-0 -- pg_restore --clean --if-exists --no-owner
    --single-transaction`（加上数据库的用户和库名），最后恢复应用。`--clean` 会保留备份之后才新建的表；
    要跨迁移回退，先重建 schema `public`，并部署与备份对应的应用版本。
  - 最多可能丢失 24 小时的数据。部署数据库迁移之前先运行 `make cloud-backup`。
  - 配额：运行时请求 100m / 64Mi（上限 500m / 256Mi），可能和滚动更新同时发生。
- **Basic auth：** 各项目把 `templates/basic-auth.yaml` 复制到自己的 cloud overlay（占位符
  `PROJECT_NAMESPACE` 和 `PROJECT_ROUTE`）。它是挂在项目路由上的 `SecurityPolicy`，从项目的 Secret
  `<project>-secrets` 的 `.htpasswd` 键读取用户（这是 Envoy Gateway 要求的键名）。Envoy 只接受 SHA
  格式（`htpasswd -nbs <用户> <密码>`，不加盐的 SHA-1），所以密码要长、要随机、不能重复使用；HTTPS
  保证它在传输中是安全的。`make verify-basic-auth`（CI 里也运行）检查没有密码和密码错误时返回
  401、密码正确时返回 200。项目有了自己的账号系统后，删掉这个文件，改为声明公开。
- **云上阶段计划提供：** 有项目需要单点登录时，提供 OIDC 示例。

## 11. 迁移现有项目

每个项目的通用检查清单：

- [x] 从 manifests 里移除网关相关的部分（Gateway、GatewayClass、EnvoyProxy、NodePort 和
      LoadBalancer 类型的 Service、主机端口、项目自带的 TLS 端口和证书）。
- [x] 加上命名空间标签、ResourceQuota 和 LimitRange（§3.1、§8）。
- [x] 加上挂到 `gateway/public` 并设置了域名的 HTTPRoute（§4）。
- [x] §6 的 Pod 设置，包括 `enableServiceLinks: false`。
- [x] 把 overlay 改名为 `local`，并加一个空壳的 `cloud` overlay。
- [x] 镜像 tag 按 §5，通过本地镜像仓库部署。
- [x] 提供 §7.1 的 make 命令。
- [x] 在 CI 里运行 `tools/check_app_layer.py`，按 §9 更新 CI，更新 README。
- [x] 删除原来每个项目单独的 kind 集群。

现有的三个项目都已完成这份清单（order-ops 2026-12-10，zonebreaker 和 chess-coach
2026-12-11）；homepage 一开始就使用这个结构。

各项目的说明：

- **order-ops**（已在它的第 9 阶段完成）：只含应用层；迁移在滚动更新之前运行；主机上的 MCP
  服务器需要在 hosts 文件里加 `order-ops.localhost`（§4）。不需要局域网访问。
- **zonebreaker**（2026-12-11 完成）：静态 nginx（`nginx-unprivileged`），没有数据库、Job 和
  Secret。ClusterIP Service，HTTPRoute 为 `.wasm` 和 `.pck` 下载设置了 `timeouts.request`（§3.2），
  两个副本，每个 CPU limit 为 120m（§8），并用局域网模式（§4.1）在手机上测试，替代了它原来的
  8443 端口。它的 CI 在构建镜像前先用 Godot 导出游戏。云上（2026-12-11 决定）：它的路由声明为
  公开（§10）；镜像在 GHCR 上保持私有，用节点上的凭证拉取（§14 Q6），因为镜像里以文件形式带着
  CraftPix 素材。
- **chess-coach**（2026-12-11 完成，分两步）：一个 FastAPI 进程加一个 Stockfish 进程池。先在
  SQLite 上用 `Recreate`；然后改用 `templates/postgres.yaml` 的 PostgreSQL（和模板一致），把 SQLite
  数据导入一次，在滚动更新之前用 Job 运行 Alembic 迁移（§6），在数据库里认领复盘任务，并改用
  滚动更新。云上它的路由用 `templates/basic-auth.yaml` 保护（2026-12-11 决定），直到它自己的账号
  系统（它的 SPEC §13）上线；之后删掉 SecurityPolicy，把路由声明为公开（§10）。备份在云上阶段做。
  它的 LLM 服务商是 Claude API。
- **homepage**：一开始就使用本结构。


## 12. 本仓库的开发阶段

1. **本地平台**（已完成）：使用固定 k3s 版本和镜像仓库的 k3d 集群、Envoy Gateway、Gateway
   `public`、`make up/down/status/hosts/test/verify`，以及在临时集群里运行 `make up` 的 CI。
2. **迁移第一个项目**：order-ops 改成新结构（已完成），规则里加入 `enableServiceLinks` 和路由
   策略，`tools/check_app_layer.py` 及其测试，第一个 tag `v0.1.0`。
3. **局域网模式**（已完成）：`make lan` / `make lan-off` / `make lan-ca` / `make verify-lan`、
   `gateway/platform-info`、mkcert 证书、§3.2 的大文件下载检查（它发现了 15 秒的默认超时），以及
   在 Android 和 iOS 上安装根证书的说明。
4. **迁移其余项目**：zonebreaker（已完成）、chess-coach（已完成，使用 `v0.3.0` 的
   `templates/postgres.yaml` 运行 PostgreSQL），然后是 homepage。
5. **云**：A1 虚拟机上的 k3s（已完成）、带 HTTPS 和 cert-manager 的平台层云上 overlay（已完成）、
   basic auth 模板（已完成，`v0.5.0`）、节点上的 GHCR 凭证（已完成）、由 CI 发布的镜像（zonebreaker 已完成）、Secret、备份 CronJob 模板（已完成），以及第一次公开
   部署（zonebreaker，https://zonebreaker.lcxwork.com，2026-12-11）。

## 13. 以后

备份失败或中断时主动发通知（现在只有 `make cloud-status` 能看到）；共用的 PostgreSQL 服务器，每个项目一个数据库；集中的日志和监控（例如 Loki 和 Prometheus）；
云上集群使用 GitOps（Argo CD 或 Flux）；命名空间之间的 NetworkPolicy，默认拒绝出站流量，每个
项目的允许列表写在各自的 SPEC 里（chess-coach：现在是 Claude API 的 `api.anthropic.com` 和 DNS，
以后加上 Google 和 Apple 的登录接口）。普通的 NetworkPolicy 只能按 IP 地址匹配，不能按域名，所以
按域名放行需要一个出站代理，或者支持 DNS 规则的 CNI；这也是这一项要决定的内容。

## 14. 待定问题

1. ~~域名。~~ **已决定：** `lcxwork.com`，DNS 托管在 Cloudflare（§4）。
2. ~~云上的 Secret。~~ **已决定：** 用脚本，不用 Sealed Secrets 或 SOPS（只有一个集群、一个
   维护者）。每个项目的 `make cloud-secret` 从开发者的密码管理器读取各个值（或者提示输入，不回显），
   通过 SSH 隧道（context `oci`）创建 `<project>-secrets`。密钥的值不写进 git、不进 shell 历史，
   除了 git 忽略的本地文件之外也不写进任何文件。`make cloud-secret` 是各项目自己的命令，平台只在
   这里规定约定。目前已知的键：chess-coach 的 `llm-api-key`、`postgres-password` 和 `.htpasswd`
   （basic auth，§10）；order-ops 的两个键（见它的 SPEC）。平台自己的密钥是给 cert-manager 用的
   Cloudflare API token（Q3）。等有了第二个维护者或第二个集群时再重新考虑。
3. ~~TLS 监听器和证书配置。~~ **已决定：** cert-manager 配合 Let's Encrypt；一张通配证书
   `*.lcxwork.com`（加上根域名），通过 DNS-01 签发，用的 Cloudflare API token 只有 `lcxwork.com`
   的 Zone → DNS → Edit 权限；Gateway `public` 上一个使用这张证书的 HTTPS 监听器，HTTP 监听器跳转到
   HTTPS。Cloudflare 的记录设为 "DNS only"（不走代理），让 TLS 在 Envoy 终止，§3.2 的原样透传规则
   继续成立；新项目只需要加一条 DNS 记录，不用再签证书。
4. ~~数据库备份。~~ **已决定：** 每个项目每晚执行 `pg_dump`，通过只写的预授权 URL 存到主区域的 Oracle
   Object Storage（§10）。在 Always Free 额度内（付费账号的 Standard 存储为 10 GB）。除 Oracle 自带的
   加密外不再加自管密钥：密钥丢失会让所有备份作废。
5. ~~Network Load Balancer。~~ **已决定：** 暂时不加。虚拟机使用保留公网 IP，Cloudflare 的 A 记录
   指向它，k3s 的 ServiceLB 在虚拟机上发布 80 和 443 端口。只有在需要更换虚拟机又不想改 DNS，或者
   要加第二个节点时，才重新考虑。
6. ~~私有镜像。~~ **已决定：** 私有的 GHCR 镜像包保持私有。节点用一个只有 `read:packages` 权限的
   GitHub classic personal access token 拉取它们（GHCR 不接受 fine-grained token）；这个 token 由
   `make cloud-ghcr-token` 写进 k3s 的 `registries.yaml`，作为 `ghcr.io` 的凭证（隐藏输入，文件权限
   600，会重启 k3s；2026-12-11 由"每个命名空间一个 `ghcr-pull` Secret"改为这个做法）。这样每个
   命名空间都能拉取，manifests 里不用写 `imagePullSecrets`；只有一个维护者，而且这个 token 本来就
   能读账号下所有的镜像包，按命名空间分开放并不能多隔离什么。token 过期后，重新运行这个命令。
   也可以把镜像包设成公开，由项目自己决定：chess-coach 的镜像里带有 Stockfish（GPL），公开镜像就
   意味着也要公开对应的源码。
7. **不保存密钥调用 Claude API（可选）。** Pod 可以不用 `llm-api-key` Secret，而是用自己的
   Kubernetes ServiceAccount 令牌换取短期的 Claude API 令牌（身份联合）。k3s 的令牌签发地址只在
   集群内部可达，所以要把集群的公钥手动登记到 Claude Console 里。这是整个集群层面的设置；做不做在
   云上阶段决定，先查阅 Claude 的文档。
