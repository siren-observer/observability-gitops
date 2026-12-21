// Only emit fixed vocabulary. A workload declaration is not evidence of ingestion.
export function signals(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw Error('Expected a JSON object.');
  const {kind, interfaces = [], requires = []} = input;
  const objects = kind === 'List' ? input.items : [input];
  if (![objects,interfaces,requires].every(Array.isArray) || objects.length === 0)
    throw Error('Check the items, interfaces and requires arrays.');
  const platform = new Set(), app = new Set(), hints = new Set();
  const protocol = value => {
    switch (String(value).toLowerCase()) {
      case 'http': case 'https': case 'http2':
        app.add('HTTP · request rate, status class, duration histogram and in-flight requests');
        hints.add('Compare edge and application latency. Propagate W3C trace context.');
        break;
      case 'grpc': case 'kubernetes.io/h2c':
        app.add('RPC · call duration and outcome. Check whether the endpoint serves gRPC.');
        break;
      case 's3': case 'block': case 'posix': case 'oci':
        app.add('Storage · operation duration, errors and bytes transferred');
        break;
    }
  };
  if (!kind && !interfaces.length && !requires.length) throw Error('Supply a workload, service interfaces or dependencies.');
  for (const row of interfaces) {
    protocol(row.protocol || (row.method && row.path ? 'http' : ''));
    if (row.path === '/metrics') hints.add('Validate the declared metrics endpoint and scope before scraping.');
  }
  for (const dep of requires) protocol(dep.protocol);
  for (const obj of objects) {
    if (!obj || typeof obj !== 'object' || !obj.kind && kind) throw Error('Invalid resource.');
    if (!obj.kind) continue;
    const spec = obj.kind === 'CronJob' ? obj.spec?.jobTemplate?.spec : obj.spec;
    if (!spec) throw Error('Resource spec missing.');
    if (obj.kind === 'Service') {
      platform.add('Service · ready endpoints and ingress health where available');
      for (const p of spec.ports || []) protocol(p.appProtocol);
      continue;
    }
    if (!['Pod','Deployment','StatefulSet','DaemonSet','Job','CronJob'].includes(obj.kind))
      throw Error('Only workloads, Services and their Lists are supported.');
    const template = obj.kind === 'Pod' ? obj : spec.template;
    const pod = template?.spec;
    if (!Array.isArray(pod?.containers) || !pod.containers.length) throw Error('Pod containers missing.');
    platform.add('Runtime · CPU usage, working-set memory, network bytes and container restarts');
    platform.add('Health · readiness, pending pods, scheduling failures and OOM events');
    if (['Job','CronJob'].includes(obj.kind)) platform.add('Batch · completion, failures and duration');
    if (obj.kind === 'CronJob') platform.add('Schedule · last successful run and missed intervals');
    if (['Deployment','StatefulSet','DaemonSet'].includes(obj.kind)) platform.add('Rollout · desired vs ready replicas and unavailable instances');
    if (spec.volumeClaimTemplates?.length || pod.volumes?.some(v=>v.persistentVolumeClaim))
      platform.add('Volume · bound state, available bytes and inode headroom where CSI reports them');
    const scrape = template.metadata?.annotations?.['prometheus.io/scrape'];
    if (scrape === 'false') hints.add('Scraping explicitly disabled. Preserve this choice.');
    else if (scrape === 'true') hints.add('Scrape requested. Verify target discovery, authorization and sample freshness.');
    for (const c of pod.containers) {
      if (c.readinessProbe?.httpGet || c.livenessProbe?.httpGet) protocol('http');
      if (c.readinessProbe?.grpc || c.livenessProbe?.grpc) protocol('grpc');
      if (c.env?.some(e=>/^OTEL_EXPORTER_OTLP(_(TRACES|METRICS|LOGS))?_ENDPOINT$/.test(e.name)))
        hints.add('OTLP configuration detected. Check collector acceptance and dropped data.');
    }
  }
  if (!platform.size && !app.size) throw Error('No supported protocol or workload found.');
  hints.add('Verify baseline signals against the authorized cluster datasource and recent events.');
  hints.add('Use Prometheus/OpenMetrics or OTLP over HTTP or gRPC. Keep request IDs and paths out of metric labels.');
  return {platform:[...platform],instrumentation:[...app],checks:[...hints]};
}
