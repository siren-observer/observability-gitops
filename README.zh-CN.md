# Siren · 关联与通知

[English](README.md) · **简体中文**

<!-- gitops-status:start -->
[![Siren release](https://github.com/siren-observer/observability-gitops/actions/workflows/static-release.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/static-release.yml?query=branch%3Amain)
[![Customer observation](https://github.com/siren-observer/observability-gitops/actions/workflows/siren-customer-observe.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/siren-customer-observe.yml?query=branch%3Amain)
[![Contract validation](https://github.com/siren-observer/observability-gitops/actions/workflows/validate.yml/badge.svg?branch=main)](https://github.com/siren-observer/observability-gitops/actions/workflows/validate.yml?query=branch%3Amain)

工作流徽章显示程序执行结果，客户资源状态见下表。
[Re8ch 重放报告](https://github.com/siren-observer/observability-gitops/actions/workflows/observability-metering-reconcile.yml?query=branch%3Amain) 列明可重放和已排除的发布单元。资源清单漂移时，受影响的单元需经审核重新发布后才能重放。
[Penrose 调度发布](https://github.com/siren-observer/penrose/actions/workflows/scheduling.yml?query=branch%3Amain) 需要私有仓库访问权限。
<!-- gitops-status:end -->

Siren 是一个独立的可观测产品，正在基于原生 Grafana、遥测、IncidentRelay 和 Secretary 组件建设完整平台。Re8ch 和 Atlantic 是客户。产品契约与发布保持与客户无关；本仓库存放经过评审的集成与交付声明，组件实现仍归各自产品所有。

[产品边界](docs/siren-product-boundary.md)覆盖从第一声告警到确认结束的全过程。Secretary 是 Siren 的组件；Grafana 和 IncidentRelay 是第三方上游。通过[数据访问契约](docs/native-data-access.md)复用组件原生的 CLI、MCP 和 API 接口；Siren 不需要单独的总括 CLI。

## 客户

<!-- customers:start -->
| 客户 | 原生安装 | 原生协调（reconcile） | 实时数据读取 |
| --- | --- | --- | --- |
| **Re8ch** | [![Re8ch installation](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fre8ch-installation.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) | [![Re8ch reconcile](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fre8ch-reconcile.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) | [![Re8ch live-read](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fre8ch-live-read.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) |
| **Atlantic** | [![Atlantic installation](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fatlantic-installation.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) | [![Atlantic reconcile](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fatlantic-reconcile.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) | [![Atlantic live-read](https://img.shields.io/endpoint?url=https%3A%2F%2Fsiren-observer.github.io%2Fobservability-gitops%2Fcustomer-status%2Fatlantic-live-read.json)](https://siren-observer.github.io/observability-gitops/customer-status/index.json) |
<!-- customers:end -->

每个徽章只反映其命名的组件范围。已注册但尚未接入观察的客户显示 `not onboarded`；在获得合格的原生证据之前，unknown 和 stale 状态会明确保留。旧版交付、原生安装与当前功能性数据读取是彼此独立的声明。表格各行由 [`customers/customers.json`](customers/customers.json) 生成；接入新客户请参见[客户证据契约](customers/README.md)。

## 权责

- `clusters/re8ch` 是当前旧版客户集成根目录，不代表产品身份。
- GitHub Actions 和有界的云端 SSA 执行器是唯一的交付路径。
- 密钥值、租户/资源映射和原始遥测数据不得出现在 Git、公开 Issue、Discussion、Wiki、Pages 或 Actions 制品中。

## 交付

经评审的变更会编译成确定性的、已签名的发布制品。`publish` 创建新制品；`reconcile` 校验并重放已被接受的 digest，不会重新构建。被阻断或暂停的发布以关闭方式失败（fail closed）。

运行时契约不能写入 RBAC，也不能 bind、escalate 或 impersonate。接管（adoption）要求每个声明的对象都已存在，并以其 resource version 作为并发前置条件。CRD、RBAC、生成的凭据、hook 以及平台自有的引导资源都不在重放所有权范围内。

SSA 结果证明的是交付已执行，而不是服务健康。另有一个只读观测记录 `healthy`、`degraded` 或 `unknown`，它不会改变已接受状态，也不会触发自动回滚。

## 证据与上下文

公开证据遵循共享的[隐私契约](https://github.com/re8ch/service-backend/blob/main/contracts/public-evidence-privacy/README.md)。只有粗粒度的签名声明和随机化承诺会公开；私有见证保存在 [Observability GitOps Observations Project](https://github.com/orgs/siren-observer/projects/1) 或经批准的证据系统中。

当前契约：

- [遥测关联](docs/telemetry-correlation-contract.md)
- [协作运行时](operations/releases/COLLABORATION.md)
- [跨组织上下文](docs/CROSS-ORGANIZATION-CONTEXT.md)
- [动态工具](docs/RE8CH-TOOLS.md)
- [长期产品建设与外部接入验收指标](docs/hybrid-acceptance.zh.md)

## 许可证

[Apache-2.0](LICENSE)。第三方文件和品牌素材见 [NOTICE](NOTICE)。
想用自己的指标运行数据端，见 [self-hosted](operations/self-hosted/README.md)。
