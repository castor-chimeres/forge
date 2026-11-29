# M1 — Intent-centric hybrid forge

Status: Organizational decisions agreed 2026-11-29; technical mechanisms proposed, subject to human review and empirical validation. No runtime enforcement is claimed.

## Agreed baseline

- Intent drives work. Work Item has one primary intent and optional secondary intent links; Contributions support human and agent collaboration. TaskSpec remains an execution contract. Intent evolves with version history and impact review; substantial changes require re-arbitration. No recursive intent model required. Done, Delivered and Satisfied are distinct; satisfaction combines explicit criteria and observed impact.
- Any collaborator may formulate an intent; admission is collective or delegated; execution requires separately authorized bounded mandates. Responsibility is adaptive, individual by default, tandem where useful, transferable and independent of session.
- Persistent and ephemeral agents coexist; identity, capability profile, session and underlying model are separate. Skills emerge mainly from experience, with on-demand skills where needed. Distinguish capability, demonstrated competence, experience and authorization. Collective knowledge and transmission serve human development; human competence is value. Chaos Engineering tests retention and resilience.
- Allocation balances resilience and immediate effectiveness (current priorities), learning and appetite. Pull dominates; negotiation complements it; push is exceptional. Contributors may refuse with rationale and propose alternatives.
- Individual availability and WIP limits apply to humans and AI. Observe systemic bottlenecks before introducing global limits. Non-preemption by default; negotiated interruption, exceptional immediate preemption; BOOKMARK on suspension requiring resumption. Receiving a message is not an interruption.
- Contextual communication dominates; informal discussion is essential; direct and event-driven communication as needed. Information, question, blocker and urgency differ. Presence is declarative and contextual; asynchronous autonomy bounded by mandate; daily convergence and PDCA monitor human absorption. Spontaneous exploration, capitalisation and social participation permitted within bounds; no obligation to stay active. Sequential, parallel, active pairing and opportunistic collaboration can be combined.
- Local/remote multi-model routing based on authorized capability and cost, independently verified outcomes, bounded escalation, no silent remote fallback. See issue #4. PDCA uses full cost per accepted outcome, not just tokens.
- Stop generic organizational design; dogfood, measure, improve. Godot remains the first external project profile. Existing M0 invariants and accepted ADRs stand.

## Audit: gaps to close before calling M1 operational

| Gap | Minimal M1 response |
| --- | --- |
| Task-centric PRD | Introduce Intent, WorkItem, Contribution; retain TaskSpec and existing manifests. |
| Durable identity and authority | Stable Actor ID, separate Session and Mandate; human authentication and agent credentials; permission checks outside model. |
| Concurrent work and interruption | Atomic individual WIP reservation, isolated workspace, idempotent commands, recoverable checkpoints and explicit handoff. BOOKMARK alone is not a transaction. |
| Multiple systems | One authority per data type; reconcile projections; no authorization inferred from chat. |
| Approval and evidence | Bind approval to immutable revision/commit and acceptance evidence; invalidate after material changes. Independent checks. |
| Human absorption | Observe pending review/decision age and counts, interruption frequency, re-entry effort, cognitive retention via exercises; no intrusive surveillance or individual productivity ranking. |
| Budget and confidentiality | Fail closed if mandate, budget or capabilities cannot be verified; no unauthorized remote fallback. |
| Untrusted content | Treat chat, repo, external skills and generated output as data; sandbox; never expose secrets in prompts/logs. |
| Recovery | Resume with stable execution IDs, validate current task/mandate/version and prevent repeated side effects. |

ADR-0001/0002/0003/0006 remain compatible. ADR-0004/0005/0007/0008 remain Proposed until human review; in particular Golden Thread principles are agreed but ADR-0007 is not formally accepted and runtime enforcement is not proven. This is a document audit, not a code/security audit.

## Proposed source-of-truth split (ADR required)
- Runtime: canonical intent/work/claim/mandate/approval and event state.
- GitHub: code, commits, PRs; issues/projects may project work state and capture intake.
- Zulip: conversations, contextual and informal. Stable references to work; structured commands validated by runtime.
- No dual-master write. Reconcile external event delivery, duplicates and failures. Manual adapter permissible for early experiments if authority remains explicit.

## M1 vertical slice and acceptance

Dogfood a small reversible Forge change first, then repeat on Godot to meet the existing PRD. Human intent -> contextual discussion -> admission -> linked Work Item -> pull within individual WIP -> authorized execution plan and model choice -> isolated run -> independent checks -> EvidenceManifest -> human gate on the exact revision -> retrospective and empirical satisfaction review. Record an out-of-scope signal without modifying it; invalidate an assumption and re-evaluate work without silently expanding permissions.

Suggested incremental lots:
1. Inventory existing files/services and local Zulip; reproducible bootstrap, durable state, actor/session identity, secrets outside logs, health/smoke test. Propose minimal ADRs before selecting stack.
2. Versioned contracts Intent, WorkItem, Contribution, TaskSpec, ContextManifest, ExecutionPlan, EvidenceManifest, Actor, Session, Mandate and events. State transitions, atomic WIP, version-bound approvals and negative tests.
3. Contextual and informal collaboration, linked GitHub issue/PR, claim/release, clarification and BOOKMARK; manually mediated external adapter if necessary.
4. Isolated runner, policy checks outside model, model registry/router with two classes and local/remote adapters as available, bounded escalation, independent checks and evidence. Demonstrate confidentiality denial and out-of-scope refusal.
5. Run dogfood and Godot scenarios, recovery without duplicate effects, WIP conflict, approval invalidation, observation of human supervision and PDCA. Document limits and actual observed tests. No merge/deployment/spend without applicable authorization.

First implementation task: lot 1 only. Do not generate all layers or a large agent swarm. Manual organizational conventions are acceptable until usage justifies automation, but permissions, scope and isolation cannot rely solely on prompts.

Deferred: full competency engine, automatic allocation optimisation, autonomous deployment, complex rituals, global WIP regulation, broad skill ingestion. Use PDCA and chaos experiments before adding them.
