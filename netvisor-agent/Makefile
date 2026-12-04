# NetVisor capture agent.
#
# The agent is stdlib-only Go: no third-party modules, CGO always disabled.
# Development happens on Windows; production targets are Linux amd64/arm64.

GO      ?= go
BINARY  ?= netvisor-agent
BINDIR  ?= bin
VERSION ?= $(shell git describe --tags --always --dirty 2>/dev/null || echo dev)
LDFLAGS  = -s -w -X main.version=$(VERSION)

.PHONY: all build build-linux-amd64 build-linux-arm64 test vet fmt check clean

all: check

build:
	CGO_ENABLED=0 $(GO) build -trimpath -ldflags "$(LDFLAGS)" -o $(BINDIR)/$(BINARY) ./cmd/agent

# Production targets: static Linux binaries.
build-linux-amd64:
	CGO_ENABLED=0 GOOS=linux GOARCH=amd64 $(GO) build -trimpath -ldflags "$(LDFLAGS)" -o $(BINDIR)/netvisor-agent-linux-amd64 ./cmd/agent

build-linux-arm64:
	CGO_ENABLED=0 GOOS=linux GOARCH=arm64 $(GO) build -trimpath -ldflags "$(LDFLAGS)" -o $(BINDIR)/netvisor-agent-linux-arm64 ./cmd/agent

test:
	$(GO) test ./...

vet:
	$(GO) vet ./...

fmt:
	gofmt -l -w .

# Full gate used before committing (works on the Windows dev box):
check: test vet
	gofmt -l .

clean:
	$(RM) -r $(BINDIR)
