# 平台：共用的部署约定（草稿）

> 本文是 `SPEC.md` 的中文译本，供阅读参考。以英文版为准。

状态：草稿，待审阅。本文档由所有运行在这个平台上的项目共用（目前有 order-ops、zonebreaker、
chess-coach，以后还有 homepage）。各项目自己的 SPEC 引用本文档，不再重复其内容。修改在这里
（`platform` 仓库）进行，然后推广到各个项目。标注 **待定** 的部分，需要在用到它的阶段之前做出
决定。

## 1. 目标

- **到处都是同一种结构。** 本地集群、CI 集群和云上集群有相同的分层、相同的 Kubernetes 发行版
  和版本、相同的入口。差异只放在 overlay 里。
- **各项目是独立的租户。** 每个项目拥有一个命名空间，可以单独部署、更新或删除，不影响其他项目。
- **共用的部分只有一个负责方。** 网关、网关控制器和其他集群级组件只在这里定义一次。

暂时不做：多节点集群、服务网格、GitOps 控制器（Argo CD、Flux）、集中的日志和监控（见 §13）。

## 2. 环境

| 环境 | 集群 | 用途 |
|---|---|---|
| 本地 | 开发者电脑上一个共用的 k3d 集群 `apps`，所有项目都在里面 | 日常开发；同时也是云上环境的演练 |
| CI | 每个项目每次运行时建一个临时的 k3d 集群 | 单独对一个项目做部署冒烟测试 |
| 云 | Oracle Cloud Ampere A1 虚拟机（2 OCPU、12 GB、arm64）上一个单节点 k3s 集群，所有项目都在里面 | 公开部署 |

- **发行版和版本相同。** k3d 是在 Docker 里运行 k3s，所以三个环境运行的都是 k3s。k3s 的版本
  在本仓库里统一固定（`K3S_VERSION`，撰写本文时为 `v1.36.x+k3s1` 的某个版本），本地、CI 和云上
  都使用它。k3d 的版本也同样固定。
- k3s 自带 Traefik，所有环境都把它关闭（`--disable traefik`），因为平台使用 Envoy Gateway（§3）。
- k3s 自带一个简单的负载均衡实现（ServiceLB）。它让 `type: LoadBalancer` 的 Service 在本地和
  虚拟机上以相同方式工作，所以网关不需要 NodePort 之类的变通做法。

## 3. 分层

| 层 | 内容 | 由谁负责和部署 |
|---|---|---|
| 平台层 | Envoy Gateway（固定版本）、GatewayClass `envoy`、`gateway` 命名空间里唯一的 Gateway `public`、本地镜像仓库，以后还有 cert-manager 和 TLS 证书签发配置 | 本仓库，每个集群部署一次 |
| 应用层 | 每个项目一个命名空间，以及它的 ResourceQuota 和 LimitRange、Deployment、StatefulSet、Job、ClusterIP Service、ConfigMap、Secret、PVC，和挂到 `public` Gateway 上的 HTTPRoute | 各项目，在各自的仓库里 |

### 3.1 应用层的规则

应用层 **不能** 包含：

- Gateway、GatewayClass、EnvoyProxy 或任何其他网关配置；
- NodePort 或 LoadBalancer 类型的 Service，或主机端口；
- 集群级资源（CRD、ClusterRole、PersistentVolume、除自己以外的命名空间）；
- 自己命名空间以外的资源。

应用层 **必须**：

- 只创建一个以项目命名的命名空间（`order-ops`、`zonebreaker`、`chess-coach`、`homepage`），
  加上标签 `gateway-access: "true"`，以及 Pod 安全标签
  `pod-security.kubernetes.io/enforce: restricted`；
- 为该命名空间提供 ResourceQuota 和 LimitRange（§8）；
- 只通过 HTTPRoute 对外提供访问：`parentRefs` 指向 `gateway` 命名空间里的 Gateway `public`，
  并且一定要设置 `hostnames`（§4）。不允许匹配所有域名的路由。

这些规则由各项目自己的测试检查（渲染 overlay 后检查生成的对象），和 order-ops 现在检查自己
manifests 的做法一样。

### 3.2 Gateway

- 只有一个 Gateway `public`，在 `gateway` 命名空间里。
- 监听器只接受带有标签 `gateway-access: "true"` 的命名空间里的路由。
- Envoy 的 Service 是 `type: LoadBalancer`（Envoy Gateway 的默认值）；ServiceLB 把它发布到节点
  的 80 端口（云上还有 443）。
- 本地和 CI：一个 HTTP 监听器，端口 80。
- 云上：HTTP 和 HTTPS 两个监听器；HTTP 重定向到 HTTPS；证书由 cert-manager 从 Let's Encrypt
  申请。**待定：** 监听器和证书的具体配置，在云上阶段决定。

## 4. 域名和端口

| 项目 | 本地 | 云上 |
|---|---|---|
| homepage | `localhost` | `<域名>` |
| order-ops | `order-ops.localhost` | `order-ops.<域名>` |
| zonebreaker | `zonebreaker.localhost` | `zonebreaker.<域名>` |
| chess-coach | `chess.localhost` | `chess.<域名>` |

- 本地集群的入口是 `http://<域名>:8088`。8088 端口由 k3d 发布（`8088:80@loadbalancer`）；它是
  一个配置项（`HOST_HTTP_PORT`），因为 8080 经常被占用。
- 域名是各项目 overlay 的配置项；base 里从不写死域名。
- **Windows 上的域名解析。** 浏览器和 curl 会把 `*.localhost` 解析到 127.0.0.1，但 Windows 系统
  的解析器不会：Python（httpx、requests）和其他使用系统解析器的程序会报错 "getaddrinfo failed"。
  这类客户端需要在 hosts 文件（`C:\Windows\System32\drivers\etc\hosts`，需要管理员权限）里为每个
  域名加一行，例如 `127.0.0.1 order-ops.localhost`。本仓库的 `make hosts` 会打印需要添加的行，
  但不会修改文件。测试和 CI 改用 `curl --resolve` 或 `Host` 请求头。

## 5. 镜像

- 每个镜像都构建 `linux/amd64` 和 `linux/arm64` 两种（`docker buildx`），因为云上节点是 arm64，
  而开发者电脑大多是 amd64。
- Tag：git 短 SHA；工作区有未提交的修改时，加上 `-dirty-<时间戳>`。部署的 manifests 里从不使用
  `latest`，也不使用 `local`、`dev` 这类固定 tag：tag 不变就不会触发滚动更新。
- 镜像仓库：

  | 环境 | 镜像仓库 | 集群怎么获取镜像 |
  |---|---|---|
  | 本地 | 本仓库创建的 k3d 镜像仓库 | `docker push`，然后由集群拉取，和云上一样 |
  | CI | CI 集群的 k3d 镜像仓库，或 `k3d image import` | 两种都可以；CI 集群是临时的 |
  | 云 | GHCR（`ghcr.io/<owner>/<project>`） | 拉取；如果镜像包是私有的，使用镜像拉取凭证（image pull secret） |

  manifests 里的镜像地址是 `${REGISTRY}/<project>:<tag>`，由 overlay 或部署命令填入。本地镜像
  仓库的具体名称和端口在本仓库的第 1 阶段确定；如果镜像仓库出问题，退回使用 `k3d image import`。
- 运行规则（和 order-ops 一样）：精简基础镜像、非 root 用户、只读根文件系统、去掉所有
  capabilities、`seccompProfile: RuntimeDefault`、`automountServiceAccountToken: false`，镜像里
  不放任何密钥。

## 6. 工作负载标准

- **探针：** liveness 只检查进程本身；readiness 还检查必需的依赖（例如数据库）。依赖故障应该让
  Pod 变成未就绪，而不是让它重启。
- **资源：** 每个容器都设置 CPU 和内存的 requests 与 limits。
- **滚动更新：** Deployment 使用 `maxUnavailable: 0`、`maxSurge: 1`，以及一个短暂的 `preStop`
  等待。
- **数据库迁移和一次性任务：** 用 Job，而不是应用的 init container。
- **状态：** 每个项目把自己的数据库放在自己的命名空间里（例如一个带 PVC 的 PostgreSQL
  StatefulSet）。删除命名空间就会删除该项目的数据。共用的数据库服务器是以后的选项（§13），
  不是默认做法。
- **密钥：** 每个项目一个名为 `<project>-secrets` 的 Secret。它的键名写在项目的 SPEC 里，在所有
  环境中都相同；只有来源不同（§7）。

## 7. 项目仓库的目录结构

```
deploy/
  k8s/
    base/              应用层，与环境无关（§3.1）
    overlays/
      local/           域名 *.localhost、本地镜像仓库、来自 secret.env 的开发用 Secret
      cloud/           域名 *.<域名>、GHCR、适合虚拟机的副本数和资源大小
```

- CI 使用 `local` overlay，配合 CI 的镜像仓库；除非确有需要，不单独建 overlay。
- 本地的 Secret 来自 git 忽略的 `secret.env`，通过 Kustomize 的 `secretGenerator` 生成。
  **待定：** 云上 Secret 的来源（用脚本从密码管理器创建、Sealed Secrets，或 SOPS），在云上阶段
  决定。

### 7.1 每个项目提供的 make 命令

| 命令 | 作用 |
|---|---|
| `make image` | 为当前机器构建镜像，tag 按 §5 |
| `make image-multiarch` | 构建 amd64 和 arm64，并推送到 `REGISTRY` |
| `make deploy` | 构建、推送到本地镜像仓库、用新 tag 部署 `local` overlay、运行数据库迁移、等待滚动更新完成 |
| `make undeploy` | 删除项目的命名空间（项目的数据也随之删除） |
| `make status` | 项目命名空间里的 Pod、路由和最近的事件 |

变量及默认值：`CONTEXT`（`k3d-apps`）、`REGISTRY`、`OVERLAY`（`local`）。项目可以增加自己的
命令（例如 `make seed`）。

### 7.2 本仓库的 make 命令

| 命令 | 作用 |
|---|---|
| `make up` | 用固定版本的 k3s 创建 k3d 集群 `apps`，以及镜像仓库和 8088 端口，然后安装平台层；已经存在的部分不重复创建 |
| `make down` | 删除集群和镜像仓库 |
| `make status` | 节点、网关、所有路由、各命名空间的配额 |
| `make hosts` | 打印本地域名需要加到 hosts 文件里的行（§4） |

## 8. 资源预算

云上虚拟机有 2 OCPU（2 个核心）和 12 GB 内存。各命名空间的初始配额（之后再调整）：

| 命名空间 | CPU requests | 内存 requests | CPU limits | 内存 limits |
|---|---|---|---|---|
| 系统和平台（k3s、Envoy，以后的 cert-manager） | 约 0.5 | 约 1.5 Gi | 不适用 | 不适用 |
| order-ops | 500m | 1Gi | 3000m | 2560Mi |
| chess-coach | 600m | 1Gi | 2000m | 3Gi |
| zonebreaker | 100m | 128Mi | 500m | 512Mi |
| homepage | 50m | 64Mi | 250m | 256Mi |

- 每个项目按发布时最紧张的时刻来设定配额，而不是按平时：滚动更新时多出来的那个 Pod
  （`maxSurge`），加上正在终止、仍然占用配额的旧 Pod，再加上同时运行的 Job。否则新 Pod 会因为
  "exceeded quota" 被拒绝。先让迁移 Job 跑完、再修改 Deployment，可以把 Job 和滚动更新错开
  （order-ops 就是这样做的）。每个项目的 SPEC 写明自己的计算过程，上表以它为准（order-ops 见其
  SPEC §14.3）。
- requests 的总和必须放得进节点（CPU requests 总和约不超过 1.8 核）。limits 可以超过，这叫超额
  分配（overcommit），对访问量小的个人项目可以接受。
- chess-coach 是 CPU 密集型的（引擎分析），必须自己限制并发数，避免让其他项目得不到 CPU；它的
  配额规定了上限。
- 本地使用相同的配额，所以超出预算的项目会先在本地失败。

## 9. CI

每个项目的流水线包括：

1. **test**：lint 和测试，包括在渲染后的 overlay 上检查 §3.1 的规则。
2. **deploy-smoke**：用固定版本的 k3s 建一个临时 k3d 集群，从本仓库按固定的 tag 安装平台层，部署
   该项目，然后用 `curl --resolve <域名>:<端口>:127.0.0.1`（§4）通过网关发送请求。测试用到的
   密钥写入文件和被屏蔽的变量，从不出现在日志里。
3. **arm64**：在 GitHub 托管的 arm64 runner（`ubuntu-24.04-arm`，从 2026 年 1 月起私有仓库也
   可以使用，计入套餐的免费分钟数）上构建 arm64 镜像，并启动容器一次。在 arm64 上跑完整的
   deploy-smoke 是可选的。

本仓库应该公开（里面没有任何密钥），这样各项目的流水线不需要 token 就能按 tag 检出它。

## 10. 云

- Oracle Cloud 永久免费层，Ampere A1 虚拟机：2 OCPU、12 GB、Ubuntu 24.04 arm64，k3s 使用固定
  版本并加上 `--disable traefik`。
- 虚拟机的防火墙（Oracle Ubuntu 镜像里的 iptables）和 VCN 的 Security List 对所有来源开放 80 和
  443，22 只对所有者的地址开放。Kubernetes API（6443）不对外开放；通过 SSH 隧道访问，在开发者
  的 kubeconfig 里作为 context `oci`。
- 各项目用相同的命令部署，加上 `CONTEXT=oci OVERLAY=cloud REGISTRY=ghcr.io/<owner>`。
- **待定：** 域名、TLS 配置（§3.2）、云上的 Secret（§7）、数据库备份（例如每晚用一个 CronJob 执行
  `pg_dump`，存到 Object Storage），以及是否在虚拟机前面加一个 Oracle Network Load Balancer。

## 11. 迁移现有项目

每个项目的通用检查清单：

- [ ] 从 manifests 里移除网关相关的部分（Gateway、GatewayClass、EnvoyProxy、NodePort 和
      LoadBalancer 类型的 Service）。
- [ ] 加上命名空间标签、ResourceQuota 和 LimitRange（§3.1、§8）。
- [ ] 加上挂到 `gateway/public` 并设置了域名的 HTTPRoute（§4）。
- [ ] 把 overlay 改名为 `local`，并加一个空壳的 `cloud` overlay。
- [ ] 镜像 tag 按 §5，通过本地镜像仓库部署。
- [ ] 提供 §7.1 的 make 命令。
- [ ] 更新测试以检查 §3.1，按 §9 更新 CI，更新 README。
- [ ] 删除原来每个项目单独的 kind 集群。

各项目的说明：

- **order-ops**：现在它的 base 里有 GatewayClass、Gateway 和 HTTPRoute，kind overlay 里有一个
  NodePort 30080 的 EnvoyProxy；`make kind-*` 命令会创建一个 kind 集群。MCP 服务器在主机上运行，
  用 httpx 调用 API，所以需要在 hosts 文件里加上 `order-ops.localhost`（§4）。它的 SPEC §14 和
  部署测试要相应修改。
- **zonebreaker**：现在在自己的 kind 集群里用 NodePort 30090 的 Service，镜像 tag 是 `local`。
  需要改成 ClusterIP Service，加上 HTTPRoute，tag 要每次不同，并加上配额。
- **chess-coach**：它的 kind overlay 照搬了 order-ops 的网关写法；在第一次部署之前改用本结构。
  它的 SPEC §12 引用本文档。
- **homepage**：一开始就使用本结构。

端口：现有的两个 kind 集群发布了 8088 和 8090。在执行 `make up` 之前先删除它们，因为共用集群
要使用 8088。

## 12. 本仓库的开发阶段

1. **本地平台**：使用固定 k3s 版本和镜像仓库的 k3d 集群、Envoy Gateway、Gateway `public`、
   `make up/down/status/hosts`、一个用来证明网关可用的小测试路由，以及在临时集群里运行
   `make up` 的 CI。
2. **迁移第一个项目**：把 order-ops 改成新结构，并根据这个过程中的经验调整约定。
3. **迁移其余项目**：zonebreaker、chess-coach，然后是 homepage。
4. **云**：A1 虚拟机上的 k3s、平台层的云上 overlay（HTTPS、cert-manager）、Secret、备份，以及
   第一次公开部署。

## 13. 以后

共用的 PostgreSQL 服务器，每个项目一个数据库；集中的日志和监控（例如 Loki 和 Prometheus）；
云上集群使用 GitOps（Argo CD 或 Flux）；命名空间之间的 NetworkPolicy。

## 14. 待定问题

1. 域名。
2. 云上的 Secret：用脚本从密码管理器创建、Sealed Secrets，还是 SOPS。
3. 云上的 TLS 监听器和证书配置。
4. 数据库备份，以及备份存在哪里。
5. 是否在虚拟机前面加一个 Network Load Balancer。
6. 本地镜像仓库的具体名称和端口（在第 1 阶段决定）。
