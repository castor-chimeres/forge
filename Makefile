# Forge — operational entry points. See docs/experiments/EXP-001.md.
PYTHON ?= python3
RECONCILE := $(PYTHON) scripts/reconcile-zulip.py
ZULIP_ARGS ?=

.PHONY: zulip-inventory zulip-plan zulip-apply zulip-drift zulip-test zulip-test-integration

zulip-inventory: ## Observed state of the Zulip workspace (read-only)
	$(RECONCILE) inventory $(ZULIP_ARGS)

zulip-plan: ## What zulip-apply would change (read-only)
	$(RECONCILE) plan $(ZULIP_ARGS)

zulip-apply: ## Show plan, ask for confirmation, create/add only
	$(RECONCILE) apply $(ZULIP_ARGS)

zulip-drift: ## Exit 2 if the server differs from infrastructure/zulip (read-only)
	$(RECONCILE) drift $(ZULIP_ARGS)

zulip-test: ## Simulated tests (no network); integration tests run only if FORGE_ZULIP_INTEGRATION=1
	$(PYTHON) -m pytest tests/zulip -q

zulip-test-integration: ## Integration tests against the live instance (writes a test channel)
	FORGE_ZULIP_INTEGRATION=1 $(PYTHON) -m pytest tests/zulip -q -m integration
