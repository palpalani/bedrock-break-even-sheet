PYTHON ?= $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3; fi)

.PHONY: help gen-xlsx test scenarios clean

help:  ## List available targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

gen-xlsx:  ## Regenerate bedrock-break-even.xlsx from the current pricing constants
	$(PYTHON) bedrock-break-even.py --gen-xlsx

test:  ## Run the pytest suite (validates the 5 blog scenarios)
	$(PYTHON) -m pytest -q

scenarios:  ## Print the 5 worked scenarios as a table
	$(PYTHON) bedrock-break-even.py --scenarios

clean:  ## Remove generated artifacts and caches
	rm -rf __pycache__ tests/__pycache__ .pytest_cache
