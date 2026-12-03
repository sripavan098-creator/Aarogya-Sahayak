PYTHON ?= python3
DB ?= arogya.db
Q ?= how to prepare ORS at home
CASES ?= data/sample_cases.jsonl

.PHONY: help install ingest register ask demo test bench evaluate evaluate-cases validate compile android-assets clean

help:
	@echo "Targets:"
	@echo "  install   install core dependencies"
	@echo "  ingest    build the SQLite index and load the sample register"
	@echo "  register  show the daily visit list"
	@echo "  ask       ask one question (Q='...')"
	@echo "  demo      run the scripted offline demo"
	@echo "  test      run the full test suite"
	@echo "  bench     run the footprint gate"
	@echo "  evaluate  run the local acceptance harness"
	@echo "  evaluate-cases  run a JSON/JSONL case file through the pipeline"
	@echo "  validate  validate the protocol corpus and sample register"
	@echo "  compile   byte-compile every Python package"
	@echo "  android-assets  copy the built database into the Android assets"
	@echo "  clean     remove the local database and caches"

install:
	$(PYTHON) -m pip install -r requirements.txt

ingest:
	$(PYTHON) -m app.cli_or_ui ingest --db $(DB) --register data/sample_register.csv

register:
	$(PYTHON) -m app.cli_or_ui register --db $(DB) --limit 20

ask:
	$(PYTHON) -m app.cli_or_ui ask --db $(DB) "$(Q)"

demo:
	$(PYTHON) -m app.cli_or_ui demo --db $(DB)

test:
	$(PYTHON) -m pytest

bench:
	$(PYTHON) -m app.cli_or_ui bench --db $(DB) --iterations 50 --assert

evaluate:
	$(PYTHON) scripts/evaluate_local.py --db $(DB) --iterations 20

evaluate-cases:
	$(PYTHON) scripts/evaluate_cases.py --cases $(CASES) --db $(DB)

validate:
	$(PYTHON) scripts/validate_protocols.py
	$(PYTHON) scripts/validate_register.py data/sample_register.csv

compile:
	$(PYTHON) -m compileall -q src app scripts tests

android-assets: ingest
	mkdir -p android/app/src/main/assets
	cp $(DB) android/app/src/main/assets/arogya.db

clean:
	rm -f $(DB) $(DB)-wal $(DB)-shm
	rm -rf .pytest_cache .sms_outbox voice_out __pycache__ src/__pycache__ app/__pycache__ tests/__pycache__ scripts/__pycache__
