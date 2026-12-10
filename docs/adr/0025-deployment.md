# ADR-0025: Deployment on managed container services

- Status: Accepted
- Date: 2026-12-10

## Context

The candidate guide asks for a viable deployment approach but does not require a public cloud deployment. The system has two application processes from one image (ADR-0002), PostgreSQL, document storage and a static frontend.

## Decision

Proposed production deployment:

- `api` and `worker` as two services of the same image on a managed container platform (AWS ECS Fargate, Azure Container Apps or Google Cloud Run).
- Managed PostgreSQL with high availability and point-in-time recovery.
- Object storage for documents, served through short-lived signed URLs (ADR-0015).
- Static frontend behind a CDN.
- Secrets in the platform's secret manager; infrastructure defined with Terraform.

Operational behavior:

- `/healthz` reports the process is alive; `/readyz` reports the database is reachable and migrations are current.
- On SIGTERM the API stops reporting ready, closes SSE streams (clients reconnect elsewhere and refetch) and drains requests; the worker finishes or releases its job (its lease expires).
- Migrations run as a release job before new replicas start, following expand/contract (ADR-0005); deploys are rolling.
- The API autoscales on CPU and latency; workers scale on queue depth and the age of the oldest queued job.
- Retention: database point-in-time recovery, idempotency records kept at least seven days, lifecycle rules for documents.

## Alternatives considered

- **Kubernetes.** Portable and fine-grained, but operating a cluster is excessive for two services and a small team.
- **A single VM running Docker Compose.** Cheapest and identical to local, but a single point of failure with manual scaling; suitable for a demo or staging.

## Consequences

- No cluster to operate; scaling is configuration.
- Tied to one provider's managed services, mitigated by standard containers, PostgreSQL and S3-compatible storage.
