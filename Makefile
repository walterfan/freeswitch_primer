DOC_DIR ?= docs
TUTORIAL_DIR ?= tutorial
MANUAL_PORT ?= 7008
MANUAL_PID_FILE ?= man/_build/manual.pid
MANUAL_LOG_FILE ?= man/_build/manual.log
MANUAL_SITE := $(abspath man/_build/unified)
PYTHON ?= python3

.DEFAULT_GOAL := help

.PHONY: help all deps build-manual build-tutorial start-manual stop-manual start-tutorial stop-tutorial clean
.PHONY: docs-zh sip-tools sip-native sip-console sip-test agent-test agent-web code-browser code-browser-serve

help:
	@printf '%s\n' \
		'FreeSWITCH Primer:' \
		'  make deps       Install docs Python dependencies' \
		'  make build-manual Build the official manual and developer knowledge base' \
		'  make docs-zh     Build the unified manual, including the Chinese edition' \
		'  make build-tutorial Build tutorial checks ' \
		'  make start-manual   Build and serve the manual at http://127.0.0.1:7008/' \
		'  make stop-manual    Stop the manual server' \
		'  make start-tutorial Start the tutorial site at http://127.0.0.1:7009/' \
		'  make sip-tools     Prepare the uv SIP Lab environment' \
		'  make sip-native    Build the pinned PJSUA2 Python binding' \
		'  make sip-console   Start SIP Lab Web Console on loopback :7010' \
		'  make sip-test      Run SIP Lab offline checks' \
		'  make stop-tutorial  Stop the tutorial site' \
		'  make agent-test   Run fs-agent (auto coding agent) unit tests' \
		'  make code-browser        Build the FreeSWITCH code browser (long first run)' \
		'  make code-browser-serve  Serve it on 127.0.0.1:7013' \
		'  make agent-web    fs-agent web UI on 127.0.0.1:7011 (open the printed URL)' \
		'  make all        Build manual, tutorial' \
		'  make clean      Remove manual and tutorial build directories'

all: build-manual build-tutorial

deps:
	$(MAKE) -C man deps

build-manual:
	$(MAKE) -C man html-unified MANUAL_REPOSITORY="$(abspath $(DOC_DIR))"

docs-zh: build-manual

build-tutorial:
	$(MAKE) -C $(TUTORIAL_DIR) build

start-manual: build-manual
	@case "$(MANUAL_PORT)" in ''|*[!0-9]*) echo "ERROR: MANUAL_PORT must be numeric." >&2; exit 1;; esac
	@mkdir -p "$(dir $(MANUAL_PID_FILE))"
	@if [ -f "$(MANUAL_PID_FILE)" ]; then \
		pid="$$(cat "$(MANUAL_PID_FILE)")"; \
		command="$$(ps -p "$$pid" -o command= 2>/dev/null || true)"; \
		case "$$command" in \
			*"http.server "*"$(MANUAL_SITE)"*) echo "manual already running (pid $$pid)"; exit 0 ;; \
			*) rm -f "$(MANUAL_PID_FILE)" ;; \
		esac; \
	fi
	@nohup "$(PYTHON)" -m http.server "$(MANUAL_PORT)" --bind 127.0.0.1 --directory "$(MANUAL_SITE)" \
		>"$(MANUAL_LOG_FILE)" 2>&1 </dev/null & echo $$! >"$(MANUAL_PID_FILE)"
	@sleep 1
	@pid="$$(cat "$(MANUAL_PID_FILE)")"; \
	if ! kill -0 "$$pid" 2>/dev/null; then \
		echo "manual server failed to start; inspect $(MANUAL_LOG_FILE)" >&2; \
		rm -f "$(MANUAL_PID_FILE)"; exit 1; \
	fi; \
	echo "manual started: http://127.0.0.1:$(MANUAL_PORT)/ (pid $$pid)"

stop-manual:
	@if [ ! -f "$(MANUAL_PID_FILE)" ]; then echo "manual is not running"; exit 0; fi
	@pid="$$(cat "$(MANUAL_PID_FILE)")"; \
	case "$$pid" in ''|*[!0-9]*) echo "invalid manual PID file; removing it" >&2; rm -f "$(MANUAL_PID_FILE)"; exit 1;; esac; \
	command="$$(ps -p "$$pid" -o command= 2>/dev/null || true)"; \
	case "$$command" in \
		*"http.server "*"$(DOC_DIR)/_build/html"*) \
			kill "$$pid"; \
			for attempt in $$(seq 1 30); do kill -0 "$$pid" 2>/dev/null || break; sleep 0.1; done; \
			if kill -0 "$$pid" 2>/dev/null; then echo "manual server did not stop (pid $$pid)" >&2; exit 1; fi; \
			echo "manual stopped (pid $$pid)" ;; \
		*) echo "removing stale manual PID file" ;; \
	esac; \
	rm -f "$(MANUAL_PID_FILE)"

start-tutorial:
	$(MAKE) -C $(TUTORIAL_DIR) start

stop-tutorial:
	$(MAKE) -C $(TUTORIAL_DIR) stop

sip-tools:
	./tool/scripts/bootstrap.sh

sip-native:
	./tool/scripts/build-pjsip.sh

sip-console:
	./tool/scripts/start-console.sh

sip-test:
	./tool/scripts/test.sh -m 'not native'

agent-test:
	$(PYTHON) -m unittest discover -s agent/tests

code-browser:
	bash codebrowser/codebrowser.sh all

code-browser-serve:
	bash codebrowser/codebrowser.sh serve

agent-web:
	$(PYTHON) agent/bin/fs-agent web --port 7011

clean:
	rm -rf "$(MANUAL_SITE)"
	$(MAKE) -C $(TUTORIAL_DIR) clean
