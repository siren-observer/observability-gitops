{{- if and .Values.tenantPlatform.provider.enabled .Values.tenantPlatform.provider.githubEnterpriseGovernance.enabled }}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: agent-town-supervisor, namespace: tenant-infrastructure}
spec:
  replicas: 1
  strategy: {type: Recreate}
  selector: {matchLabels: {app: agent-town-supervisor}}
  template:
    metadata: {labels: {app: agent-town-supervisor, saas.re8ch.com/tenant: platform}}
    spec:
      automountServiceAccountToken: false
      imagePullSecrets: [{name: harbor-registry-pull}]
      tolerations: {{- toYaml .Values.tenantPlatform.tolerations | nindent 8 }}
      affinity:
        nodeAffinity:
          requiredDuringSchedulingIgnoredDuringExecution:
            nodeSelectorTerms:
              - matchExpressions:
                  - {key: kubernetes.io/hostname, operator: In, values: {{ .Values.tenantPlatform.placement.nodeNames | toJson }}}
      containers:
        - name: supervisor
          image: {{ .Values.tenantPlatform.provider.image | quote }}
          command: [python, /app/agent_town_supervisor.py]
          env:
            - {name: IDENTITY_REST_URL, value: "http://supabase-identity-rest.supabase-identity.svc:3000"}
            - {name: IDENTITY_SERVICE_KEY, valueFrom: {secretKeyRef: {name: tenant-provider-identity, key: service-role-key}}}
            - {name: AGENT_FEDERATION_CHANNEL_REF, value: re8ch-github-enterprise}
            - {name: AGENT_TOWN_MAX_ACTIVE, value: "3"}
            - {name: AGENT_TOWN_POLL_SECONDS, value: "45"}
          resources: {requests: {cpu: 10m, memory: 32Mi}, limits: {cpu: 100m, memory: 96Mi}}
          securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
---
apiVersion: cilium.io/v2
kind: CiliumNetworkPolicy
metadata: {name: agent-town-supervisor, namespace: tenant-infrastructure}
spec:
  endpointSelector: {matchLabels: {app: agent-town-supervisor}}
  egress:
    - toEndpoints:
        - matchLabels: {k8s:io.kubernetes.pod.namespace: supabase-identity, k8s:app.kubernetes.io/component: rest}
      toPorts: [{ports: [{port: "3000", protocol: TCP}]}]
    - toEndpoints:
        - matchLabels: {k8s:io.kubernetes.pod.namespace: kube-system, k8s:k8s-app: kube-dns}
      toPorts:
        - ports: [{port: "53", protocol: UDP}, {port: "53", protocol: TCP}]
          rules: {dns: [{matchName: supabase-identity-rest.supabase-identity.svc.cluster.local}]}
{{- end }}
