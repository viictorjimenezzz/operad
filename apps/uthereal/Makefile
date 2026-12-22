.PHONY: demo clean-runs schemas-check cassettes-check

# DEMO_ENTRY can be overridden, e.g. `make demo DEMO_ENTRY=./fixtures/entries/other.json`.
DEMO_ENTRY ?= fixtures/entries/demo_entry.json
# The demo feedback targets conv_talker: the DIRECT_ANSWER path needs no RAG service.
DEMO_FEEDBACK ?= fixtures/entries/demo_feedback.json
DEMO_ID_FILE := .uthereal-runs/.demo_id

demo:
	uv run apps-uthereal run --entry $(DEMO_ENTRY) | tee /tmp/apps-uthereal-demo.log
	@grep -oE 'entry_id=[0-9a-f]+' /tmp/apps-uthereal-demo.log | head -1 | cut -d= -f2 > $(DEMO_ID_FILE)
	uv run apps-uthereal show --run $$(cat $(DEMO_ID_FILE))
	cp $(DEMO_FEEDBACK) .uthereal-runs/$$(cat $(DEMO_ID_FILE))/feedback.json
	uv run apps-uthereal blame --run $$(cat $(DEMO_ID_FILE))
	uv run apps-uthereal fix --run $$(cat $(DEMO_ID_FILE)) --dry-run
	uv run apps-uthereal fix --run $$(cat $(DEMO_ID_FILE))
	uv run apps-uthereal verify --run $$(cat $(DEMO_ID_FILE))

clean-runs:
	rm -rf .uthereal-runs

schemas-check:
	PYTHONPATH=. uv run python scripts/schemas_check.py

cassettes-check:
	@if [ -d .uthereal-runs ]; then \
		find .uthereal-runs -name 'cassette.jsonl' -size 0 -print -exec false {} +; \
	fi
