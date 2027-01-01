# 用自己的身份服务，在 Siren 官网看自己的集群

官网 <https://srn.observer/connect/> 是静态网页，不保存任何人的账号。你部署这个数据端，
网页就能用**你的** IdP 登录，再从**你的**数据端读数据。浏览器直接和这两处通信，不需要 RE8CH 账号。srn.observer 只会在回调地址里见到一次性授权码，没有留在浏览器里的 PKCE 校验值就用不了。

## 1. 在你的 IdP 里登记一个公开客户端

- 类型：公开客户端（无密钥），授权码加 PKCE（S256）。
- 回调地址：打开上面的页面，填入数据地址后会显示要登记的准确地址。
- 允许 `https://srn.observer` 跨域访问 OpenID 配置、`token_endpoint` 和 `jwks_uri`。
- ID 令牌用非对称算法签名。强制要求客户端密钥的 IdP 不能用。

## 2. 运行数据端

```bash
docker build -f operations/self-hosted/Dockerfile -t siren-data .
docker run -p 8080:8080 \
  -e SIREN_PROMETHEUS_URL=http://prometheus:9090 \
  -e SIREN_OIDC_ISSUER=https://id.example.org/realms/main \
  -e SIREN_OIDC_CLIENT_ID=siren \
  -e SIREN_PUBLIC_URL=https://siren-data.example.org \
  -e SIREN_ALLOWED_SUBJECTS=your-subject \
  siren-data
```

前面放一个提供 HTTPS 的反向代理。只有 `localhost` 可以用 HTTP。

| 变量 | 含义 |
| --- | --- |
| `SIREN_PROMETHEUS_URL` | Prometheus 或兼容服务的地址，只读查询 |
| `SIREN_ALERTS_URL` | 存放 `ALERTS` 序列的地址，默认同上 |
| `SIREN_OIDC_ISSUER` | 必须与 IdP 配置里的 `issuer` 逐字一致 |
| `SIREN_OIDC_CLIENT_ID` | 第 1 步登记的客户端 |
| `SIREN_PUBLIC_URL` | 浏览器访问数据端用的地址，不带路径 |
| `SIREN_ALLOWED_SUBJECTS` | 允许的 `sub`，逗号分隔。默认谁都不放行；`*` 表示该客户端能登录的所有人 |
| `SIREN_ALLOWED_SITES` | 允许跨域的网站，默认 `https://srn.observer`。自己托管网页时改成自己的地址 |
| `SIREN_POD_LABEL_PREFIX` | kube-state-metrics 没开 `honorLabels` 时填 `exported_` |

不知道自己的 `sub`：先登录一次，页面会显示被拒绝的 `sub`，把它加进名单后重启。

指标来自 kube-state-metrics、cAdvisor、kube-apiserver 和 node-exporter。节点图需要 node-exporter 的序列带 `node` 标签。没有的指标不显示。

## 数据端怎样决定放行

1. 凭证是 OpenID Connect 的 ID 令牌，受众必须是你登记的客户端。Kubernetes API server 的 OIDC 登录也是这样做的，所以任何标准 IdP 都能用，不要求访问令牌是 JWT。
2. 校验签名、`iss`、`aud`、`azp`、`exp`。
3. `nonce` 必须等于 `base64url(SHA-256(数据端地址 + "\n" + Siren-Binding))`。网页按你确认的数据地址生成它，因此交给别的数据端的凭证拿到这里无效。
4. `sub` 在名单里。不用邮箱或姓名匹配。

`/v1/views/*` 只接受固定的视图名和时间范围，不接受 PromQL。返回的是真实名称，没有匿名视图。
放行的人看到的是同一份数据；要按人分开，请各自部署一份。
