# Native dashboard sources

The exact source revisions are recorded in each upstream directory.

- [Pigsty](https://github.com/pgsty/pigsty/tree/8164558ee863b87f77807469ea6eeafb20f2a6a5/files/grafana/pgsql) PostgreSQL suite, Apache 2.0. Keep the upstream license and original JSON.
- Re8ch service-backend, clusters/re8ch/components/qianwen-ops/grafana-dashboards/qianwen. The Kubernetes board contains the Harbor row.

Run `python grafana/library.py` then `python operations/releases/compile_domain.py`.
The adapter rewrites job names, recovery metrics, datasource identifiers and Nuclio log syntax. SQL panels require a separately authorized PostgreSQL monitoring datasource. Installing files never grants a role or copies database credentials.

The first-party popup reads the current session's organization and paginated dashboard search. Only approved Siren origins can request titles and identifiers. No catalog or session is persisted by the site.

Pigsty recording formulas come from files/victoria/rules/pgsql.yml in the same
pinned revision. Compile reachable expressions as MetricsQL WITH templates
on the raw VM store. Do not install the upstream alert groups or assume raw
queries can read chained recording results stored only in Analytics.

Only https://srn.observer may request a PNG through the opener. The bridge checks the current organization, reads the dashboard as the signed-in user, validates variables against that dashboard and rechecks the account before returning the image. Do not return credentials or proxy arbitrary URLs.
