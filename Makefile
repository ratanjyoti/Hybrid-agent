# Thin wrappers around scripts/dev.sh (macOS / Linux). Windows: use scripts/dev.ps1.
.PHONY: init sandbox up dev down logs ps test test-all lint e2e gen-api smoke

init sandbox up dev down logs ps test test-all lint e2e gen-api smoke:
	@scripts/dev.sh $@
