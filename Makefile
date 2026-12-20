.PHONY: test test-docker test-extended lint run lab validate-fireworks

test:
	python3 -m unittest -v

test-docker:
	CRASHLENS_DOCKER_TEST=1 python3 -m unittest -v

test-extended:
	CRASHLENS_EXTENDED=1 python3 lab.py

lint:
	ruff check --no-cache .
	node --check frontend/app.js
	git diff --check

run:
	python3 -m uvicorn crashlens.api:app --host 127.0.0.1 --port 8765

lab:
	python3 lab.py

validate-fireworks:
	python3 scripts/validate_fireworks.py $(if $(KEY_FILE),--key-file "$(KEY_FILE)",)
