{{- if and .Values.tenantPlatform.provider.enabled .Values.tenantPlatform.provider.githubEnterpriseGovernance.enabled }}
---
apiVersion: v1
kind: ServiceAccount
metadata: {name: agent-federation-controller, namespace: tenant-infrastructure}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: agent-federation-controller}
rules:
  - {apiGroups: [mitos.run], resources: [sandboxes], verbs: [get, list, create]}
  - {apiGroups: [sandbox.opensandbox.io], resources: [batchsandboxes], verbs: [get, list, create]}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {name: agent-federation-controller}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: agent-federation-controller}
subjects: [{kind: ServiceAccount, name: agent-federation-controller, namespace: tenant-infrastructure}]
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: agent-federation-controller, namespace: tenant-infrastructure}
spec:
  replicas: 1
  strategy: {type: Recreate}
  selector: {matchLabels: {app: agent-federation-controller}}
  template:
    metadata:
      annotations: {saas.re8ch.com/credential-rollout: agent-federation-collaboration-webhook-v2}
      labels: {app: agent-federation-controller, saas.re8ch.com/tenant: platform}
    spec:
      serviceAccountName: agent-federation-controller
      imagePullSecrets: [{name: harbor-registry-pull}]
      tolerations: {{- toYaml .Values.tenantPlatform.tolerations | nindent 8 }}
      affinity:
        nodeAffinity:
          requiredDuringSchedulingIgnoredDuringExecution:
            nodeSelectorTerms:
              - matchExpressions:
                  - {key: kubernetes.io/hostname, operator: In, values: {{ .Values.tenantPlatform.placement.nodeNames | toJson }}}
      containers:
        - name: controller
          image: {{ default .Values.tenantPlatform.provider.image .Values.tenantPlatform.agentFederation.image | quote }}
          command: [python, /app/agent_federation_controller.py]
          env:
            - {name: IDENTITY_REST_URL, value: "http://supabase-identity-rest.supabase-identity.svc:3000"}
            - {name: IDENTITY_SERVICE_KEY, valueFrom: {secretKeyRef: {name: tenant-provider-identity, key: service-role-key}}}
            - {name: GITHUB_COLLABORATION_APP_ID, valueFrom: {secretKeyRef: {name: github-enterprise-collaboration-app, key: app-id}}}
            - {name: GITHUB_COLLABORATION_PRIVATE_KEY, valueFrom: {secretKeyRef: {name: github-enterprise-collaboration-app, key: private-key}}}
            - {name: GITHUB_DELIVERY_APP_ID, valueFrom: {secretKeyRef: {name: github-enterprise-delivery-app, key: app-id}}}
            - {name: GITHUB_DELIVERY_PRIVATE_KEY, valueFrom: {secretKeyRef: {name: github-enterprise-delivery-app, key: private-key}}}
            - {name: GITHUB_FEDERATION_WEBHOOK_SECRET, valueFrom: {secretKeyRef: {name: agent-federation-webhook, key: secret, optional: true}}}
            - {name: GITHUB_COLLABORATION_WEBHOOK_SECRET, valueFrom: {secretKeyRef: {name: agent-federation-collaboration-webhook, key: secret, optional: true}}}
            - {name: ALIGNMENT_DISPATCH, value: "enabled"}
            - {name: AGENT_FEDERATION_REPOSITORIES, value: "re8ch/service-backend"}
            - {name: AGENT_FEDERATION_INTAKE_LABEL, value: agent-town}
            - {name: AGENT_FEDERATION_DISPATCH_CONCURRENCY, value: "8"}
            - {name: HTTP_PROXY, value: "http://identity-egress-gitops-headless.egress-fabric.svc.cluster.local:17893"}
            - {name: HTTPS_PROXY, value: "http://identity-egress-gitops-headless.egress-fabric.svc.cluster.local:17893"}
            - {name: NO_PROXY, value: "127.0.0.1,localhost,::1,.svc,.svc.cluster.local,.cluster.local,10.0.0.0/8,100.64.0.0/10,172.16.0.0/12,192.168.0.0/16"}
          ports: [{name: http, containerPort: 8080}]
          startupProbe: {httpGet: {path: /healthz, port: http}, failureThreshold: 30, periodSeconds: 2}
          readinessProbe: {httpGet: {path: /healthz, port: http}, failureThreshold: 3, periodSeconds: 10}
          livenessProbe: {httpGet: {path: /healthz, port: http}, failureThreshold: 3, periodSeconds: 30}
          resources: {requests: {cpu: 25m, memory: 64Mi}, limits: {cpu: 500m, memory: 256Mi}}
          securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
        - name: push-subscriptions
          image: {{ default .Values.tenantPlatform.provider.image .Values.tenantPlatform.agentFederation.image | quote }}
          command: [python, /app/agent_federation_controller.py]
          env:
            - {name: PUSH_HOOK_SYNC, value: "enabled"}
            - {name: GITHUB_GOVERNANCE_APP_ID, valueFrom: {secretKeyRef: {name: github-enterprise-governance-app, key: app-id}}}
            - {name: GITHUB_GOVERNANCE_PRIVATE_KEY, valueFrom: {secretKeyRef: {name: github-enterprise-governance-app, key: private-key}}}
            - {name: GITHUB_COLLABORATION_WEBHOOK_SECRET, valueFrom: {secretKeyRef: {name: agent-federation-collaboration-webhook, key: secret, optional: true}}}
            - {name: HTTPS_PROXY, value: "http://identity-egress-gitops-headless.egress-fabric.svc.cluster.local:17893"}
            - {name: NO_PROXY, value: "127.0.0.1,localhost,::1,.svc,.svc.cluster.local,.cluster.local,10.0.0.0/8,100.64.0.0/10,172.16.0.0/12,192.168.0.0/16"}
          resources: {requests: {cpu: 25m, memory: 64Mi}, limits: {cpu: 500m, memory: 256Mi}}
          securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
---
apiVersion: v1
kind: Service
metadata: {name: agent-federation-controller, namespace: tenant-infrastructure}
spec: {selector: {app: agent-federation-controller}, ports: [{name: http, port: 80, targetPort: http}]}
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata: {name: agent-federation-github-webhook, namespace: tenant-infrastructure}
spec:
  parentRefs: [{name: re8ch-gateway-canary, namespace: kube-system, sectionName: api-https}]
  hostnames: [api.re8ch.com]
  rules:
    - matches: [{path: {type: Exact, value: /hooks/agent-federation/github}}]
      filters:
        - type: URLRewrite
          urlRewrite: {path: {type: ReplaceFullPath, replaceFullPath: /hooks/github}}
      backendRefs: [{name: agent-federation-controller, port: 80}]
    - matches: [{path: {type: Exact, value: /hooks/agent-federation/github-app}}]
      filters:
        - type: URLRewrite
          urlRewrite: {path: {type: ReplaceFullPath, replaceFullPath: /hooks/github-app}}
      backendRefs: [{name: agent-federation-controller, port: 80}]
    - matches: [{path: {type: Exact, value: /hooks/agent-federation/push}}]
      filters:
        - type: URLRewrite
          urlRewrite: {path: {type: ReplaceFullPath, replaceFullPath: /hooks/push}}
      backendRefs: [{name: agent-federation-controller, port: 80}]
    - matches: [{path: {type: Exact, value: /agents/alignment/pillars-infra/mcp}}]
      filters:
        - type: URLRewrite
          urlRewrite: {path: {type: ReplaceFullPath, replaceFullPath: /alignment/pillars-infra/mcp}}
      backendRefs: [{name: agent-federation-controller, port: 80}]
    - matches: [{path: {type: Exact, value: /agents/alignment/strata-silica/mcp}}]
      filters:
        - type: URLRewrite
          urlRewrite: {path: {type: ReplaceFullPath, replaceFullPath: /alignment/strata-silica/mcp}}
      backendRefs: [{name: agent-federation-controller, port: 80}]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: agent-federation-controller, namespace: tenant-infrastructure}
spec:
  podSelector: {matchLabels: {app: agent-federation-controller}}
  policyTypes: [Ingress, Egress]
  ingress:
    - from:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}
      ports: [{port: 8080, protocol: TCP}]
    - from:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: ai-operations}}
          podSelector: {matchLabels: {app: re8ch-release-journal}}
      ports: [{port: 8080, protocol: TCP}]
  egress:
    - to:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: ai-operations}}
          podSelector: {matchLabels: {app: re8ch-release-journal}}
      ports: [{port: 19443, protocol: TCP}]
    - to:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: supabase-identity}}
          podSelector: {matchLabels: {app.kubernetes.io/component: rest}}
      ports: [{port: 3000, protocol: TCP}]
    - to:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: kube-system}}
          podSelector: {matchLabels: {app.kubernetes.io/name: advanced-fabric-doh}}
        - ipBlock: {cidr: 10.43.0.10/32}
      ports: [{port: 53, protocol: UDP}, {port: 53, protocol: TCP}]
    - to: [{ipBlock: {cidr: 10.43.0.1/32}}]
      ports: [{port: 443, protocol: TCP}]
    - to:
        - namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: egress-fabric}}
          podSelector: {matchLabels: {app.kubernetes.io/name: identity-egress}}
      ports: [{port: 17893, protocol: TCP}]
---
apiVersion: cilium.io/v2
kind: CiliumNetworkPolicy
metadata: {name: agent-federation-controller, namespace: tenant-infrastructure}
spec:
  endpointSelector: {matchLabels: {app: agent-federation-controller}}
  ingress:
    - fromEntities: [ingress]
      toPorts:
        - ports: [{port: "8080", protocol: TCP}]
{{- end }}
