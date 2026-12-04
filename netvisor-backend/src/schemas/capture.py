"""Pydantic schemas for the machine-facing capture-agent endpoints.

These are consumed by Ansible-deployed agents (CSR flow), not by the
browser UI, so fields stay snake_case (no camelCase aliases).
"""

from pydantic import BaseModel


class AgentCsrRequest(BaseModel):
    """Body of POST /api/agents/csr.

    csr_pem: PEM-encoded PKCS#10 CSR generated ON the agent host (the
    private key never leaves the host — design decision #10). The optional
    listen address/port is the agent's dial-in endpoint as declared at
    deploy time, stored in the agent registry.
    """

    csr_pem: str
    listen_addr: str | None = None
    listen_port: int | None = None


class AgentCsrResponse(BaseModel):
    """Issued host client certificate (PEM), signed by the capture CA."""

    cert_pem: str
