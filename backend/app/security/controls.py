"""Static ISO 27001 and OWASP control mapping matrix for Super Admin evidence exports."""

CONTROL_MATRIX: tuple[dict[str, str], ...] = (
    {
        "framework": "ISO 27001",
        "control_id": "A.5.15",
        "title": "Access Control",
        "implementation": "Role-based JWT enforcement (admin, super_admin) and DB RLS with no anon/auth policies",
        "status": "implemented",
    },
    {
        "framework": "ISO 27001",
        "control_id": "A.8.2",
        "title": "Privileged Access Rights",
        "implementation": "PIN-locked Security Mode (10-min security=true JWT) required for alerts, audit logs, and evidence export",
        "status": "implemented",
    },
    {
        "framework": "ISO 27001",
        "control_id": "A.8.5",
        "title": "Secure Authentication",
        "implementation": "Argon2id hashing for passwords, login codes, and PINs; 5-failure 15-min lockout; token_version revocation",
        "status": "implemented",
    },
    {
        "framework": "ISO 27001",
        "control_id": "A.8.15",
        "title": "Logging",
        "implementation": "PostgreSQL BEFORE UPDATE OR DELETE append-only triggers on audit_log, prompt_hash_log, uploads, ask_log, exported_paper_hashes",
        "status": "implemented",
    },
    {
        "framework": "ISO 27001",
        "control_id": "A.8.24",
        "title": "Use of Cryptography",
        "implementation": "SHA-256 and HMAC-SHA256 verification on draft/final paper PDFs; tamper_suspected alerting",
        "status": "implemented",
    },
    {
        "framework": "OWASP LLM",
        "control_id": "LLM01",
        "title": "Prompt Injection",
        "implementation": "Unicode NFKC normalization, override pattern guard_text(), <document_data> wrapping, and 422 blocking",
        "status": "implemented",
    },
    {
        "framework": "OWASP LLM",
        "control_id": "LLM02",
        "title": "Sensitive Information Disclosure",
        "implementation": "Central AI harness output redaction for API keys, bearer tokens, and DB password; prompt SHA-256 logging only",
        "status": "implemented",
    },
    {
        "framework": "OWASP Top 10",
        "control_id": "A01",
        "title": "Broken Access Control",
        "implementation": "Every endpoint validates active DB user and token_version; Super Admin-only approval gate",
        "status": "implemented",
    },
    {
        "framework": "OWASP Top 10",
        "control_id": "A04",
        "title": "Insecure Design / File Upload",
        "implementation": "Extension + magic-byte allowlist, traversal check, UPLOAD_MAX_MB size cap, in-memory parsing only",
        "status": "implemented",
    },
)
