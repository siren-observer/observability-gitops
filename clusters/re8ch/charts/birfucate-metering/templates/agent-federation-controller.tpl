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
    metadata: {labels: {app: agent-federation-controller, saas.re8ch.com/tenant: platform}}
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
          image: {{ .Values.tenantPlatform.provider.image | quote }}
          command: [python, /app/agent_federation_controller.py]
          env:
            - {name: IDENTITY_REST_URL, value: "http://supabase-identity-rest.supabase-identity.svc:3000"}
            - {name: IDENTITY_SERVICE_KEY, valueFrom: {secretKeyRef: {name: tenant-provider-identity, key: service-role-key}}}
            - {name: GITHUB_COLLABORATION_APP_ID, valueFrom: {secretKeyRef: {name: github-enterprise-collaboration-app, key: app-id}}}
            - {name: GITHUB_COLLABORATION_PRIVATE_KEY, valueFrom: {secretKeyRef: {name: github-enterprise-collaboration-app, key: private-key}}}
            - {name: GITHUB_DELIVERY_APP_ID, valueFrom: {secretKeyRef: {name: github-enterprise-delivery-app, key: app-id}}}
            - {name: GITHUB_DELIVERY_PRIVATE_KEY, valueFrom: {secretKeyRef: {name: github-enterprise-delivery-app, key: private-key}}}
            - {name: GITHUB_FEDERATION_WEBHOOK_SECRET, valueFrom: {secretKeyRef: {name: agent-federation-webhook, key: secret, optional: true}}}
            - {name: AGENT_FEDERATION_REPOSITORIES, value: "re8ch/service-backend"}
            - {name: AGENT_FEDERATION_INTAKE_LABEL, value: agent-town}
          ports: [{name: http, containerPort: 8080}]
          startupProbe: {httpGet: {path: /healthz, port: http}, failureThreshold: 30, periodSeconds: 2}
          readinessProbe: {httpGet: {path: /healthz, port: http}, failureThreshold: 3, periodSeconds: 10}
          livenessProbe: {httpGet: {path: /healthz, port: http}, failureThreshold: 3, periodSeconds: 30}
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
---
apiVersion: cilium.io/v2
kind: CiliumNetworkPolicy
metadata: {name: agent-federation-controller, namespace: tenant-infrastructure}
spec:
  endpointSelector: {matchLabels: {app: agent-federation-controller}}
  ingress:
    - fromEndpoints:
        - matchLabels: {k8s:io.kubernetes.pod.namespace: kube-system}
      toPorts: [{ports: [{port: "8080", protocol: TCP}]}]
  egress:
    - toEntities: [kube-apiserver]
    - toEndpoints:
        - matchLabels: {k8s:io.kubernetes.pod.namespace: supabase-identity, k8s:app.kubernetes.io/component: rest}
      toPorts: [{ports: [{port: "3000", protocol: TCP}]}]
    - toEndpoints:
        - matchLabels: {k8s:io.kubernetes.pod.namespace: kube-system, k8s:k8s-app: kube-dns}
      toPorts:
        - ports: [{port: "53", protocol: UDP}, {port: "53", protocol: TCP}]
          rules: {dns: [{matchName: api.github.com}, {matchName: supabase-identity-rest.supabase-identity.svc.cluster.local}]}
    - toFQDNs: [{matchName: api.github.com}]
      toPorts: [{ports: [{port: "443", protocol: TCP}]}]
{{- end }}
